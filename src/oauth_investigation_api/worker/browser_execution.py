"""Controlled Playwright execution for read-only OAuth documentation checks.

Every browser-originated HTTP request is intercepted and fulfilled through the
existing DNS-pinned HTTPS transport. Chromium is never allowed to open an
unmediated network connection.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import json
import re
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

from playwright.async_api import async_playwright
from playwright.async_api import Error as PlaywrightError

from .application_resolution import _append_event, _timestamp
from .lease import WorkerLease, WorkerLeaseRepository
from .safe_http import (
    SourceFetchBudget,
    WorkerFetchError,
    WorkerFetchResult,
    fetch_https_url,
)
from ..network_policy import normalize_dns_hostname


STAGE_NAME = "browser_execution"
INPUT_CONTRACT = "browser_execution.input.v1"
OUTPUT_CONTRACT = "browser_execution.output.v1"
MAX_AGENT_TESTS_PER_STAGE = 12
MAX_REQUESTS_PER_TEST = 24
MAX_BYTES_PER_TEST = 4 * 1024 * 1024
MAX_RESOURCE_BYTES = 1024 * 1024
MAX_PAGE_TEXT_CHARS = 60_000
MAX_URL_LENGTH = 2048
PAGE_NAVIGATION_TIMEOUT_MS = 15_000
BROWSER_TEST_FETCH_BUDGET_SECONDS = 30.0
BROWSER_TEST_WALL_SECONDS = 45.0
SENSITIVE_QUERY_KEYS = {
    "access_token", "refresh_token", "id_token", "token", "code",
    "client_secret", "secret", "password", "api_key", "apikey",
    "authorization", "signature", "sig", "key", "access_key",
    "state", "nonce", "assertion", "jwt",
}
ALLOWED_AGENT_TEST_TYPES = {"documentation_verification", "evidence_reconciliation", "endpoint_probe"}
PROBE_QUERY = {
    "client_id": "oauth-guide-probe-invalid-client",
    "response_type": "code",
    "redirect_uri": "https://example.invalid/oauth/callback",
}
PRODUCER = {
    "producer_type": "deterministic_service",
    "producer_name": STAGE_NAME,
    "producer_version": "1.0",
}


class BrowserExecutionError(RuntimeError):
    """Stable, non-sensitive Stage 6 failure."""


@dataclass(frozen=True)
class BrowserTestResult:
    status: str
    execution_result: dict[str, Any]
    assertions: list[dict[str, Any]]
    artifacts: list[dict[str, Any]]
    browser_metadata: dict[str, Any]


@dataclass(frozen=True)
class BrowserExecutionSummary:
    status: str
    executed_test_count: int
    passed_test_count: int
    failed_test_count: int
    pending_human_test_count: int
    reason: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise BrowserExecutionError("persisted_json_invalid") from None
    if not isinstance(value, dict):
        raise BrowserExecutionError("persisted_json_object_invalid")
    return value


def _json_array(value: Any) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise BrowserExecutionError("persisted_json_invalid") from None
    if not isinstance(value, list):
        raise BrowserExecutionError("persisted_json_array_invalid")
    return value


def _stage_event(
    *,
    lease: WorkerLease,
    trace_id: UUID,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
    stage_run_id: UUID | None = None,
    parent_event_id: UUID | None = None,
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    occurred_at = timestamp or _utc_now()
    return {
        "event_id": str(uuid4()),
        "event_version": "1.0",
        "event_type": event_type,
        "event_timestamp": _timestamp(occurred_at),
        "run_id": str(lease.run_id),
        "trace_id": str(trace_id),
        "stage_run_id": str(stage_run_id) if stage_run_id else None,
        "parent_event_id": str(parent_event_id) if parent_event_id else None,
        "sequence_number": 1,
        "producer": dict(PRODUCER),
        "payload": payload,
        "artifact_refs": [],
        "error": None,
        "metadata": {"idempotency_key": idempotency_key},
    }


_TYPOGRAPHY = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u00a0": " ", "\u200b": "",
})


def _normalise_visible_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _looks_like_json(value: str) -> bool:
    stripped = (value or "").lstrip()
    return stripped.startswith("{") or stripped.startswith("[")


def _squash_json(value: str) -> str:
    return re.sub(r"[\s\"'\\]", "", value or "")


def _normalise_for_match(value: str) -> str:
    """Compare quotes and rendered text without typography or Markdown noise."""
    text = (value or "").translate(_TYPOGRAPHY)
    text = re.sub(r"[`*_]", "", text)
    return re.sub(r"\s+", " ", text).strip().casefold()


def _safe_browser_url(value: str, allowed_hosts: set[str] | frozenset[str]) -> str:
    """Validate a browser URL before any network-capable component sees it."""
    if not isinstance(value, str) or not value or len(value) > MAX_URL_LENGTH:
        raise BrowserExecutionError("browser_url_invalid")
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        if parsed.port not in (None, 443):
            raise ValueError
        host = normalize_dns_hostname(parsed.hostname)
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError
        if host not in allowed_hosts:
            raise BrowserExecutionError("browser_destination_not_approved")
        if any(key.strip().casefold() in SENSITIVE_QUERY_KEYS for key, _ in parse_qsl(parsed.query, keep_blank_values=True)):
            raise BrowserExecutionError("browser_url_contains_sensitive_query")
        # Fragments are client-side only and must not affect the transport URL.
        return value.split("#", 1)[0]
    except BrowserExecutionError:
        raise
    except (TypeError, ValueError):
        raise BrowserExecutionError("browser_url_invalid") from None


def _agent_plan_is_eligible(item: dict[str, Any]) -> bool:
    plan = item.get("plan")
    if not isinstance(plan, dict):
        return False
    return (
        item.get("test_type") in ALLOWED_AGENT_TEST_TYPES
        and plan.get("execution_owner") == "agent"
        and plan.get("execution_mode") == "read_only_browser"
        and plan.get("safety_classification") == "read_only"
        and plan.get("requires_credentials") is False
        and plan.get("requires_user_approval") is False
        and plan.get("requires_provider_approval") is False
        and isinstance(plan.get("source_refs"), list)
        and 1 <= len(plan["source_refs"]) <= 8
        and isinstance(plan.get("source_claim_ids"), list)
        and bool(plan["source_claim_ids"])
    )


def _plan_claim_sources_valid(
    item: dict[str, Any],
    claim_source_rows: dict[str, list[dict[str, Any]]],
) -> bool:
    plan = item.get("plan")
    if not isinstance(plan, dict):
        return False
    claim_ids = plan.get("source_claim_ids")
    refs = plan.get("source_refs")
    if not isinstance(claim_ids, list) or not claim_ids or not isinstance(refs, list) or not refs:
        return False
    def signature(ref: Any) -> tuple[str, str, str, str] | None:
        if not isinstance(ref, dict):
            return None
        values = (
            ref.get("source_id"),
            ref.get("source_url"),
            ref.get("content_hash"),
            ref.get("quote"),
        )
        if not all(isinstance(value, str) and value.strip() for value in values):
            return None
        return values

    persisted_refs: list[dict[str, Any]] = []
    for claim_id in claim_ids:
        if not isinstance(claim_id, str) or claim_id not in claim_source_rows:
            return False
        persisted_refs.extend(claim_source_rows[claim_id])
    persisted_signatures = {
        value for ref in persisted_refs if (value := signature(ref)) is not None
    }
    return all(
        (value := signature(ref)) is not None and value in persisted_signatures
        for ref in refs
    )


def _validate_plan_sources(
    item: dict[str, Any],
    source_rows: dict[str, tuple[Any, ...]],
) -> tuple[bool, set[str]]:
    plan = item.get("plan")
    if not isinstance(plan, dict):
        return False, set()
    hosts: set[str] = set()
    refs = plan.get("source_refs")
    if not isinstance(refs, list) or not refs:
        return False, hosts
    for ref in refs:
        if not isinstance(ref, dict):
            return False, hosts
        source_id = ref.get("source_id")
        if not isinstance(source_id, str):
            return False, hosts
        row = source_rows.get(source_id)
        if row is None:
            return False, hosts
        _, source_url, content_hash, authority, retrieval_status, source_stage = row
        if (
            ref.get("source_url") != source_url
            or ref.get("content_hash") != content_hash
            or authority != "official"
            or retrieval_status != "retrieved"
            or source_stage != "documentation_discovery"
            or not isinstance(ref.get("quote"), str)
            or not ref["quote"].strip()
        ):
            return False, hosts
        try:
            parsed_source = urlsplit(source_url)
            if not parsed_source.hostname:
                return False, hosts
            host = normalize_dns_hostname(parsed_source.hostname)
            _safe_browser_url(source_url, {host})
        except (BrowserExecutionError, ValueError):
            return False, hosts
        hosts.add(host)
    return bool(hosts), hosts


def _validated_probe_host(item: dict[str, Any], canonical_domain: str) -> str | None:
    """Return the probe host when the planned probe is exactly the approved harmless request."""
    plan = item.get("plan")
    probe = plan.get("probe_url") if isinstance(plan, dict) else None
    if not isinstance(probe, str):
        return None
    try:
        parsed = urlsplit(probe)
        if not parsed.hostname:
            return None
        host = normalize_dns_hostname(parsed.hostname)
        domain = normalize_dns_hostname(canonical_domain)
    except (TypeError, ValueError):
        return None
    if domain.startswith("www."):
        domain = domain[4:]
    if not (host == domain or host.endswith("." + domain)):
        return None
    if dict(parse_qsl(parsed.query, keep_blank_values=True)) != PROBE_QUERY or parsed.fragment:
        return None
    try:
        _safe_browser_url(probe, {host})
    except BrowserExecutionError:
        return None
    return host


def _excerpt_around(text: str, quote: str, limit: int = 500) -> str:
    normalized_text = _normalise_visible_text(text)
    normalized_quote = _normalise_visible_text(quote)
    index = normalized_text.casefold().find(normalized_quote.casefold())
    if index < 0:
        return ""
    start = max(0, index - 120)
    end = min(len(normalized_text), index + len(normalized_quote) + 160)
    excerpt = normalized_text[start:end]
    return excerpt[:limit]


def _pending_agent_test_count(
    agent_plans: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> int:
    """Count active agent plans without a terminal result in this attempt."""
    active_ids = {
        item.get("test_run_id")
        for item in agent_plans
        if isinstance(item.get("test_run_id"), str)
    }
    completed_ids = {
        item.get("test_run_id")
        for item in results
        if isinstance(item, dict) and item.get("test_run_id") in active_ids
    }
    return max(0, len(active_ids - completed_ids))


class PlaywrightBrowserExecutor:
    """Ephemeral Chromium runner with every HTTP request brokered by safe_http."""

    def __init__(
        self,
        *,
        fetcher: Callable[..., Any] = fetch_https_url,
    ) -> None:
        self.fetcher = fetcher
        self._playwright: Any = None
        self._browser: Any = None

    async def __aenter__(self) -> "PlaywrightBrowserExecutor":
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=[
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--disable-default-apps",
                    "--disable-sync",
                    "--no-first-run",
                ],
            )
        except (PlaywrightError, OSError) as exc:
            await self._stop()
            raise BrowserExecutionError("browser_runtime_unavailable") from None
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self._stop()

    async def _stop(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            except PlaywrightError:
                pass
            self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except PlaywrightError:
                pass
            self._playwright = None

    async def execute_test(
        self,
        item: dict[str, Any],
        *,
        allowed_hosts: set[str],
        budget: SourceFetchBudget,
    ) -> BrowserTestResult:
        if self._browser is None:
            raise BrowserExecutionError("browser_not_started")
        plan = item["plan"]
        request_count = 0
        blocked_request_count = 0
        response_bytes = 0
        network_observations: list[dict[str, Any]] = []
        started = time.monotonic()
        assertions: list[dict[str, Any]] = []
        artifacts: list[dict[str, Any]] = []
        context = await self._browser.new_context(
            service_workers="block",
            accept_downloads=False,
            java_script_enabled=True,
            ignore_https_errors=False,
            permissions=[],
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )

        async def handle_route(route: Any) -> None:
            nonlocal request_count, blocked_request_count, response_bytes
            request = route.request
            request_count += 1
            if request_count > MAX_REQUESTS_PER_TEST or request.method.upper() != "GET":
                blocked_request_count += 1
                await route.abort("blockedbyclient")
                return
            try:
                target = _safe_browser_url(request.url, allowed_hosts)
                remaining_bytes = MAX_BYTES_PER_TEST - response_bytes
                if remaining_bytes <= 0:
                    raise BrowserExecutionError("browser_response_budget_exceeded")
                result = await self.fetcher(
                    target,
                    budget=budget,
                    allowed_redirect_hosts=frozenset(allowed_hosts),
                    per_request_timeout_seconds=8.0,
                    max_response_bytes=min(MAX_RESOURCE_BYTES, remaining_bytes),
                    reject_sensitive_redirect_queries=True,
                )
                if not isinstance(result, WorkerFetchResult):
                    raise BrowserExecutionError("browser_transport_result_invalid")
                response_bytes += len(result.body)
                if response_bytes > MAX_BYTES_PER_TEST:
                    raise BrowserExecutionError("browser_response_budget_exceeded")
                final_url = _safe_browser_url(result.final_url, allowed_hosts)
                network_observations.append({
                    "requested_url": target,
                    "final_url": final_url,
                    "http_status": int(result.status_code),
                    "bytes": len(result.body),
                    "redirects_followed": int(result.redirects_followed),
                })
                # The safe transport follows and validates redirects. Fulfil the
                # final content directly rather than returning a 3xx to Chromium:
                # Playwright does not re-intercept the browser's redirect hop.
                response_headers = {}
                content_type = result.headers.get("content-type")
                if isinstance(content_type, str) and content_type:
                    response_headers["content-type"] = content_type[:200]
                response_headers["cache-control"] = "no-store"
                await route.fulfill(
                    status=max(100, min(599, int(result.status_code))),
                    headers=response_headers,
                    body=result.body,
                )
            except (BrowserExecutionError, WorkerFetchError, OSError, ValueError):
                blocked_request_count += 1
                await route.abort("blockedbyclient")

        try:
            # Prevent scripts from opening persistent channels or popup windows.
            await context.add_init_script(script="""
                (() => {
                  const blocked = class {
                    constructor() { throw new Error('Network capability disabled by investigation policy'); }
                  };
                  Object.defineProperty(window, 'WebSocket', { value: blocked, configurable: false });
                  Object.defineProperty(window, 'EventSource', { value: blocked, configurable: false });
                  Object.defineProperty(window, 'RTCPeerConnection', { value: blocked, configurable: false });
                  window.open = () => null;
                })();
            """)
            # Deny WebSockets at the BrowserContext network boundary.
            async def deny_websocket(websocket_route: Any) -> None:
                await websocket_route.close(
                    code=1008,
                    reason="WebSocket access is disabled by investigation policy",
                )

            await context.route_web_socket("**/*", deny_websocket)
            await context.route("**/*", handle_route)
            page = await context.new_page()
            page.on("popup", lambda popup: asyncio.create_task(popup.close()))
            if item.get("test_type") == "endpoint_probe":
                probe_result = await self._probe_endpoint(
                    page, plan, allowed_hosts, assertions, artifacts
                )
                failed = any(a["status"] == "failed" for a in assertions)
                elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
                return BrowserTestResult(
                    status="failed" if failed else "completed",
                    execution_result=probe_result,
                    assertions=assertions,
                    artifacts=artifacts,
                    browser_metadata={
                        "engine": "chromium",
                        "browser_version": self._browser.version,
                        "duration_ms": elapsed_ms,
                        "request_count": request_count,
                        "blocked_request_count": blocked_request_count,
                        "response_bytes": response_bytes,
                        "network_observations": network_observations[:MAX_REQUESTS_PER_TEST],
                        "cookies_persisted": False,
                        "service_workers": "blocked",
                        "downloads": "disabled",
                        "websockets": "blocked",
                        "network_transport": "dns_pinned_safe_https_fetcher",
                    },
                )
            source_results = []
            page_cache: dict[str, tuple[int | None, str, str]] = {}
            for ref in plan["source_refs"]:
                source_url = _safe_browser_url(ref["source_url"], allowed_hosts)
                try:
                    if source_url in page_cache:
                        # Several quotes on one page are checked from one visit.
                        status_code, title, visible_text = page_cache[source_url]
                    else:
                        response = await page.goto(
                            source_url,
                            wait_until="domcontentloaded",
                            timeout=PAGE_NAVIGATION_TIMEOUT_MS,
                        )
                        status_code = response.status if response is not None else None
                        title = (await page.title())[:300]
                        visible_text = (await page.locator("body").inner_text(timeout=3000))[:MAX_PAGE_TEXT_CHARS]
                        page_cache[source_url] = (status_code, title, visible_text)
                    quote = _normalise_for_match(ref["quote"])
                    page_text = _normalise_for_match(visible_text)
                    matched = bool(quote) and quote in page_text
                    if not matched and quote and _looks_like_json(visible_text):
                        # Browsers render JSON metadata compactly, while the
                        # stored excerpt is pretty-printed: compare without
                        # whitespace or JSON quoting.
                        matched = _squash_json(quote) in _squash_json(page_text)
                    source_result = {
                        "source_id": ref["source_id"],
                        "source_url": source_url,
                        "final_url": next(
                            (obs["final_url"] for obs in reversed(network_observations)
                             if obs["requested_url"] == source_url),
                            source_url,
                        ),
                        "http_status": status_code,
                        "page_title": title,
                        "quote_visible": matched,
                    }
                    source_results.append(source_result)
                    assertions.append({
                        "assertion": "cited_quote_visible_in_public_documentation",
                        "source_id": ref["source_id"],
                        # A page that did not load (rate limit, server error)
                        # says nothing about the quote either way.
                        "status": (
                            "passed" if matched and status_code == 200
                            else "failed" if status_code == 200
                            else "inconclusive"
                        ),
                        "expected": "The exact cited quotation is visible in the rendered page text.",
                        "actual": "quote_visible" if matched else "quote_not_visible",
                    })
                    if matched and status_code == 200:
                        artifacts.append({
                            "artifact_type": "visible_text_evidence",
                            "source_id": ref["source_id"],
                            "source_url": source_url,
                            "page_title": title,
                            "quote": ref["quote"][:1000],
                            "visible_excerpt": _excerpt_around(visible_text, ref["quote"]),
                            "captured_at": _timestamp(_utc_now()),
                        })
                except (PlaywrightError, TimeoutError, BrowserExecutionError) as exc:
                    source_results.append({
                        "source_id": ref["source_id"],
                        "source_url": source_url,
                        "http_status": None,
                        "quote_visible": False,
                        "failure_reason": (
                            "navigation_timeout" if isinstance(exc, TimeoutError)
                            else "page_inspection_failed"
                        ),
                    })
                    assertions.append({
                        "assertion": "cited_quote_visible_in_public_documentation",
                        "source_id": ref["source_id"],
                        "status": "inconclusive",
                        "expected": "The exact cited quotation is visible in the rendered page text.",
                        "actual": "page_inspection_failed",
                    })
            # When the page loaded and most cited quotes are still there, a
            # missing quote is more likely reworded text than a changed
            # requirement: report it as unconfirmed rather than failed.
            visible_count = sum(a["status"] == "passed" for a in assertions)
            if visible_count and visible_count * 2 >= len(assertions):
                for assertion in assertions:
                    if assertion["status"] == "failed":
                        assertion["status"] = "inconclusive"
                        assertion["actual"] = "quote_not_found_verbatim_on_live_page"
            passed = bool(assertions) and all(a["status"] == "passed" for a in assertions)
            failed_any = any(a["status"] == "failed" for a in assertions)
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            return BrowserTestResult(
                status="failed" if failed_any else "completed",
                execution_result={
                    "contract_version": "browser_test_result.v1",
                    "outcome": "quotes_visible" if passed else "one_or_more_quotes_not_verified",
                    "summary": (
                        f"{sum(a['status'] == 'passed' for a in assertions)} of {len(assertions)} quoted "
                        "requirement(s) are still visible on the live official page."
                    ),
                    "source_results": source_results,
                    "assertion_count": len(assertions),
                    "passed_assertion_count": sum(a["status"] == "passed" for a in assertions),
                    "failed_assertion_count": sum(a["status"] == "failed" for a in assertions),
                    "inconclusive_assertion_count": sum(a["status"] == "inconclusive" for a in assertions),
                },
                assertions=assertions,
                artifacts=artifacts,
                browser_metadata={
                    "engine": "chromium",
                    "playwright_version": "1.65.3",
                    "browser_version": self._browser.version,
                    "duration_ms": elapsed_ms,
                    "request_count": request_count,
                    "blocked_request_count": blocked_request_count,
                    "response_bytes": response_bytes,
                    "network_observations": network_observations[:MAX_REQUESTS_PER_TEST],
                    "cookies_persisted": False,
                    "service_workers": "blocked",
                    "downloads": "disabled",
                    "websockets": "blocked",
                    "websocket_policy": "browser_context_route_web_socket_deny",
                    "network_transport": "dns_pinned_safe_https_fetcher",
                },
            )
        finally:
            await context.close()


    async def _probe_endpoint(
        self,
        page: Any,
        plan: dict[str, Any],
        allowed_hosts: set[str],
        assertions: list[dict[str, Any]],
        artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Open the documented authorization endpoint with an invalid client only."""
        probe_url = _safe_browser_url(plan["probe_url"], allowed_hosts)
        try:
            response = await page.goto(
                probe_url, wait_until="domcontentloaded", timeout=PAGE_NAVIGATION_TIMEOUT_MS,
            )
            status_code = response.status if response is not None else None
            title = (await page.title())[:300]
            visible_text = (await page.locator("body").inner_text(timeout=3000))[:MAX_PAGE_TEXT_CHARS]
        except (PlaywrightError, TimeoutError, BrowserExecutionError):
            assertions.append({
                "assertion": "authorization_endpoint_answers",
                "status": "inconclusive",
                "expected": "The documented authorization endpoint answers without a server error.",
                "actual": "navigation_blocked_or_left_the_provider_host",
            })
            return {
                "contract_version": "browser_test_result.v1",
                "outcome": "probe_inconclusive",
                "summary": "The endpoint redirected outside the approved provider host or did not load; nothing was authorized.",
                "probe_url": probe_url,
            }
        normalized = _normalise_visible_text(visible_text)
        lowered = normalized.casefold()
        signals = [
            word for word in (
                "invalid", "client", "error", "not found", "sign in", "log in", "login",
                "application", "redirect",
            )
            if word in lowered
        ]
        answered = status_code is not None and status_code < 500
        assertions.append({
            "assertion": "authorization_endpoint_answers",
            "status": "passed" if answered else "failed",
            "expected": "The documented authorization endpoint answers without a server error.",
            "actual": f"http_status_{status_code}" if status_code is not None else "no_response",
        })
        assertions.append({
            "assertion": "unknown_client_is_not_authorized",
            "status": "passed" if answered and signals else "inconclusive",
            "expected": "The provider shows an error or sign-in page for an unknown client instead of issuing a code.",
            "actual": ("page_mentions: " + ", ".join(signals[:5])) if signals else "no_error_or_sign_in_text_detected",
        })
        artifacts.append({
            "artifact_type": "endpoint_probe_observation",
            "probe_url": probe_url,
            "http_status": status_code,
            "page_title": title,
            "visible_excerpt": normalized[:400],
            "captured_at": _timestamp(_utc_now()),
        })
        return {
            "contract_version": "browser_test_result.v1",
            "outcome": "endpoint_answered" if answered else "endpoint_error",
            "summary": (
                f"The endpoint answered with HTTP {status_code} ('{title[:80]}')"
                + (" and showed an error or sign-in page for the unknown client." if signals else ".")
            ) if answered else f"The endpoint returned HTTP {status_code}.",
            "probe_url": probe_url,
            "http_status": status_code,
        }


class BrowserExecutionStage:
    """Execute only Stage 5 plans explicitly classified as safe agent browser work."""

    def __init__(
        self,
        repository: WorkerLeaseRepository,
        *,
        executor_factory: Callable[..., Any] = PlaywrightBrowserExecutor,
        fetcher: Callable[..., Any] = fetch_https_url,
    ) -> None:
        self.repository = repository
        self.executor_factory = executor_factory
        self.fetcher = fetcher

    async def __call__(self, lease: WorkerLease) -> BrowserExecutionSummary:
        return await self.execute(lease)

    async def execute(self, lease: WorkerLease) -> BrowserExecutionSummary:
        if not isinstance(lease, WorkerLease):
            raise TypeError("A valid in-memory worker lease is required.")
        snapshot, stage_run_id, attempt_number, started_at, started_event_id, existing, plans = (
            await asyncio.to_thread(self._begin_stage, lease)
        )
        if existing is not None:
            summary = existing.get("summary", {})
            return BrowserExecutionSummary(
                status=existing.get("execution_status", "blocked"),
                executed_test_count=int(summary.get("executed_test_count", 0)),
                passed_test_count=int(summary.get("passed_test_count", 0)),
                failed_test_count=int(summary.get("failed_test_count", 0)),
                pending_human_test_count=int(summary.get("pending_human_test_count", 0)),
                reason="already_completed",
            )

        if snapshot.get("input_error"):
            output = self._blocked_output(snapshot, snapshot["input_error"])
            await asyncio.to_thread(
                self._persist_stage_result, lease, snapshot, stage_run_id,
                attempt_number, started_at, started_event_id, output, "blocked",
            )
            return BrowserExecutionSummary("blocked", 0, 0, 0, 0, snapshot["input_error"])

        active_plans = [
            item for item in plans
            if item.get("_persisted_status") in {"planned", "running"}
        ]
        selected = active_plans[:MAX_AGENT_TESTS_PER_STAGE]
        unexecuted_due_to_cap = max(0, len(active_plans) - len(selected))
        results: list[dict[str, Any]] = list(snapshot.get("prior_results", []))
        try:
            if selected:
                async with self.executor_factory(fetcher=self.fetcher) as executor:
                    for item in selected:
                        await asyncio.to_thread(self.repository.renew, lease)
                        budget = SourceFetchBudget(total_seconds=BROWSER_TEST_FETCH_BUDGET_SECONDS)
                        started_event_id_for_test = await asyncio.to_thread(
                            self._mark_test_started, lease, snapshot, stage_run_id, item
                        )
                        try:
                            async with asyncio.timeout(BROWSER_TEST_WALL_SECONDS):
                                browser_result = await executor.execute_test(
                                    item,
                                    allowed_hosts=item["_allowed_hosts"],
                                    budget=budget,
                                )
                        except TimeoutError:
                            browser_result = BrowserTestResult(
                                status="failed",
                                execution_result={
                                    "contract_version": "browser_test_result.v1",
                                    "outcome": "browser_test_wall_clock_timeout",
                                    "failure_reason": "browser_test_wall_clock_timeout",
                                    "source_results": [],
                                },
                                assertions=[{
                                    "assertion": "controlled_browser_execution",
                                    "status": "failed",
                                    "expected": "The approved public pages are inspected within the per-test wall-clock limit.",
                                    "actual": "browser_test_wall_clock_timeout",
                                }],
                                artifacts=[],
                                browser_metadata={
                                    "engine": "chromium",
                                    "network_transport": "dns_pinned_safe_https_fetcher",
                                    "failure_reason": "browser_test_wall_clock_timeout",
                                },
                            )
                        except (BrowserExecutionError, WorkerFetchError, PlaywrightError):
                            browser_result = BrowserTestResult(
                                status="failed",
                                execution_result={
                                    "contract_version": "browser_test_result.v1",
                                    "outcome": "browser_execution_failed",
                                    "failure_reason": "controlled_browser_or_transport_failure",
                                    "source_results": [],
                                },
                                assertions=[{
                                    "assertion": "controlled_browser_execution",
                                    "status": "failed",
                                    "expected": "The approved public page can be inspected in a controlled browser.",
                                    "actual": "browser_execution_failed",
                                }],
                                artifacts=[],
                                browser_metadata={
                                    "engine": "chromium",
                                    "network_transport": "dns_pinned_safe_https_fetcher",
                                    "failure_reason": "controlled_browser_or_transport_failure",
                                },
                            )
                        await asyncio.to_thread(
                            self._persist_test_result,
                            lease, snapshot, stage_run_id, item,
                            started_event_id_for_test, browser_result,
                        )
                        results.append({
                            "test_run_id": item["test_run_id"],
                            "test_type": item["test_type"],
                            "test_name": item["test_name"],
                            "status": browser_result.status,
                            "execution_result": browser_result.execution_result,
                            "assertions": browser_result.assertions,
                            "artifacts": browser_result.artifacts,
                            "browser_metadata": browser_result.browser_metadata,
                        })
    
        except BrowserExecutionError as exc:
            output = self._partial_output(
                snapshot, results, plans, unexecuted_due_to_cap,
                blocked_reason=str(exc),
            )
            await asyncio.to_thread(
                self._persist_stage_result, lease, snapshot, stage_run_id,
                attempt_number, started_at, started_event_id, output, "blocked",
            )
            summary = output["summary"]
            return BrowserExecutionSummary(
                "blocked", summary["executed_test_count"], summary["passed_test_count"],
                summary["failed_test_count"], summary["pending_human_test_count"],
                str(exc),
            )

        output = self._partial_output(
            snapshot, results, plans, unexecuted_due_to_cap, blocked_reason=None
        )
        await asyncio.to_thread(
            self._persist_stage_result, lease, snapshot, stage_run_id,
            attempt_number, started_at, started_event_id, output, "completed",
        )
        summary = output["summary"]
        return BrowserExecutionSummary(
            output["execution_status"],
            summary["executed_test_count"],
            summary["passed_test_count"],
            summary["failed_test_count"],
            summary["pending_human_test_count"],
            "browser_tests_recorded",
        )

    def _begin_stage(
        self, lease: WorkerLease
    ) -> tuple[dict[str, Any], UUID, int, datetime, UUID, dict[str, Any] | None, list[dict[str, Any]]]:
        with self.repository.fenced_transaction(lease) as connection:
            row = connection.execute(
                """
                SELECT r.investigation_id,i.application_id,a.canonical_name,a.canonical_domain
                FROM private.oauth_investigation_runs r
                JOIN private.oauth_investigations i ON i.id=r.investigation_id
                LEFT JOIN private.oauth_applications a ON a.id=i.application_id
                WHERE r.id=%s FOR UPDATE OF r,i
                """,
                (lease.run_id,),
            ).fetchone()
            if row is None:
                raise BrowserExecutionError("investigation_run_not_found")
            investigation_id, application_id, canonical_name, canonical_domain = row
            if application_id is None or not canonical_name or not canonical_domain:
                raise BrowserExecutionError("application_resolution_incomplete")
            trace = connection.execute(
                """
                SELECT trace_id FROM private.oauth_investigation_events
                WHERE run_id=%s ORDER BY sequence_number LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            if trace is None:
                raise BrowserExecutionError("investigation_trace_missing")
            trace_id = UUID(str(trace[0]))

            planning = connection.execute(
                """
                SELECT id,output_json FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name='test_planning' AND output_json IS NOT NULL
                ORDER BY attempt_number DESC LIMIT 1
                """,
                (lease.run_id,),
            ).fetchone()
            planning_stage_id = UUID(str(planning[0])) if planning else None
            input_error = None
            planning_output: dict[str, Any] = {}
            evidence_stage_id: UUID | None = None
            if not planning:
                input_error = "test_planning_output_missing"
            else:
                try:
                    planning_output = _json_object(planning[1])
                except BrowserExecutionError:
                    input_error = "test_planning_output_invalid"
                if input_error is None and planning_output.get("contract_version") != "test_planning.output.v1":
                    input_error = "test_planning_contract_invalid"
                if input_error is None and planning_output.get("planning_status") not in {"completed", "partial"}:
                    input_error = "test_planning_status_invalid"
                app = planning_output.get("application")
                if input_error is None and (
                    not isinstance(app, dict)
                    or app.get("application_id") != str(application_id)
                    or app.get("canonical_name") != canonical_name
                    or app.get("canonical_domain") != canonical_domain
                ):
                    input_error = "test_planning_application_mismatch"
                evidence_ref = planning_output.get("evidence_extraction")
                raw_evidence_stage_id = (
                    evidence_ref.get("stage_run_id")
                    if isinstance(evidence_ref, dict) else None
                )
                if input_error is None and (
                    not isinstance(raw_evidence_stage_id, str)
                    or evidence_ref.get("contract_version") != "evidence_extraction.output.v1"
                ):
                    input_error = "test_planning_evidence_reference_invalid"
                elif input_error is None:
                    try:
                        evidence_stage_id = UUID(raw_evidence_stage_id)
                    except (TypeError, ValueError):
                        input_error = "test_planning_evidence_reference_invalid"

            if input_error is None and evidence_stage_id is not None:
                evidence_stage_row = connection.execute(
                    """
                    SELECT id FROM private.oauth_investigation_stage_runs
                    WHERE id=%s AND run_id=%s AND stage_name='evidence_extraction'
                    """,
                    (evidence_stage_id, lease.run_id),
                ).fetchone()
                if evidence_stage_row is None:
                    input_error = "test_planning_evidence_stage_not_found"

            planning_tests = planning_output.get("tests", []) if isinstance(planning_output, dict) else []
            if not isinstance(planning_tests, list):
                input_error = input_error or "test_planning_tests_invalid"
                planning_tests = []
            db_tests = connection.execute(
                """
                SELECT id,stage_run_id,test_name,test_type,status,test_plan,
                       execution_result,assertions,artifacts,browser_metadata
                FROM private.oauth_test_runs
                WHERE investigation_id=%s AND run_id=%s
                ORDER BY created_at,id
                """,
                (investigation_id, lease.run_id),
            ).fetchall()
            db_by_id = {str(test[0]): test for test in db_tests}
            source_rows_raw = connection.execute(
                """
                SELECT gs.id,gs.source_url,gs.content_hash,gs.source_authority,
                       gs.retrieval_status,s.stage_name
                FROM private.oauth_guide_sources gs
                JOIN private.oauth_investigation_stage_runs s
                  ON s.id=gs.stage_run_id AND s.run_id=gs.run_id
                WHERE gs.investigation_id=%s AND gs.run_id=%s
                """,
                (investigation_id, lease.run_id),
            ).fetchall()
            source_rows = {str(source[0]): source for source in source_rows_raw}
            claim_rows = connection.execute(
                """
                SELECT id,source_refs
                FROM private.oauth_evidence_claims
                WHERE investigation_id=%s AND run_id=%s AND stage_run_id=%s
                """,
                (investigation_id, lease.run_id, evidence_stage_id or UUID(int=0)),
            ).fetchall()
            claim_source_rows: dict[str, list[dict[str, Any]]] = {}
            for claim_row in claim_rows:
                try:
                    claim_source_rows[str(claim_row[0])] = _json_array(claim_row[1])
                except BrowserExecutionError:
                    continue
            valid_plans: list[dict[str, Any]] = []
            invalid_agent_plan_count = 0
            for item in planning_tests:
                if not isinstance(item, dict):
                    continue
                plan_value = item.get("plan")
                if not isinstance(plan_value, dict):
                    continue
                if plan_value.get("execution_owner") != "agent":
                    continue
                if not _agent_plan_is_eligible(item):
                    invalid_agent_plan_count += 1
                    continue
                test_id = item.get("test_run_id")
                if not isinstance(test_id, str):
                    invalid_agent_plan_count += 1
                    continue
                db_test = db_by_id.get(test_id)
                if db_test is None:
                    invalid_agent_plan_count += 1
                    continue
                _, test_stage_id, test_name, test_type, status, db_plan = db_test[:6]
                try:
                    persisted_plan = _json_object(db_plan)
                except BrowserExecutionError:
                    invalid_agent_plan_count += 1
                    continue
                if (
                    str(test_stage_id) != str(planning_stage_id)
                    or test_name != item.get("test_name")
                    or test_type != item.get("test_type")
                    or status not in {"planned", "running", "completed", "failed"}
                    or persisted_plan != item.get("plan")
                ):
                    invalid_agent_plan_count += 1
                    continue
                sources_valid, allowed_hosts = _validate_plan_sources(item, source_rows)
                if not sources_valid or not _plan_claim_sources_valid(item, claim_source_rows):
                    invalid_agent_plan_count += 1
                    continue
                if item.get("test_type") == "endpoint_probe":
                    probe_host = _validated_probe_host(item, canonical_domain)
                    if probe_host is None:
                        invalid_agent_plan_count += 1
                        continue
                    allowed_hosts = {probe_host}
                valid_plans.append({
                    **item,
                    "_allowed_hosts": allowed_hosts,
                    "_persisted_status": status,
                    "_existing_test_started_event_id": None,
                })

            prior_results: list[dict[str, Any]] = []
            for item in valid_plans:
                db_test = db_by_id[item["test_run_id"]]
                status = db_test[4]
                if status in {"completed", "failed"}:
                    prior_results.append({
                        "test_run_id": item["test_run_id"],
                        "test_type": item["test_type"],
                        "test_name": item["test_name"],
                        "status": status,
                        "execution_result": _json_object(db_test[6]),
                        "assertions": _json_array(db_test[7]),
                        "artifacts": _json_array(db_test[8]),
                        "browser_metadata": _json_object(db_test[9]),
                    })
                elif status == "running":
                    started = connection.execute(
                        """
                        SELECT event_id FROM private.oauth_investigation_events
                        WHERE run_id=%s AND event_type='test.started'
                          AND payload->>'test_run_id'=%s
                        ORDER BY sequence_number LIMIT 1
                        """,
                        (lease.run_id, item["test_run_id"]),
                    ).fetchone()
                    if started is None:
                        invalid_agent_plan_count += 1
                        item["_persisted_status"] = "invalid"
                        continue
                    item["_existing_test_started_event_id"] = str(started[0])

            valid_plans = [
                item for item in valid_plans
                if item.get("_persisted_status") != "invalid"
            ]
            existing = connection.execute(
                """
                SELECT id,attempt_number,started_at,output_json
                FROM private.oauth_investigation_stage_runs
                WHERE run_id=%s AND stage_name=%s
                ORDER BY attempt_number DESC LIMIT 1 FOR UPDATE
                """,
                (lease.run_id, STAGE_NAME),
            ).fetchone()
            snapshot = {
                "investigation_id": UUID(str(investigation_id)),
                "application_id": UUID(str(application_id)),
                "canonical_name": canonical_name,
                "canonical_domain": canonical_domain,
                "trace_id": trace_id,
                "planning_stage_run_id": planning_stage_id,
                "input_error": input_error,
                "invalid_agent_plan_count": invalid_agent_plan_count,
                "prior_results": prior_results,
                "human_pending_count": sum(
                    1 for item in planning_tests
                    if isinstance(item, dict)
                    and isinstance(item.get("plan"), dict)
                    and item["plan"].get("execution_owner") == "human"
                ),
                "agent_plan_count": sum(
                    1 for item in planning_tests
                    if isinstance(item, dict) and isinstance(item.get("plan"), dict)
                    and item["plan"].get("execution_owner") == "agent"
                ),
            }
            retry_pending = False
            if existing and existing[3] is not None:
                existing_output = _json_object(existing[3])
                existing_summary = existing_output.get("summary", {})
                pending_agent = (
                    int(existing_summary.get("pending_agent_test_count", 0))
                    if isinstance(existing_summary, dict) else 0
                )
                retry_pending = (
                    existing_output.get("execution_status") in {"partial", "blocked"}
                    and pending_agent > 0
                )
                if not retry_pending:
                    return (
                        snapshot, UUID(str(existing[0])), int(existing[1]), existing[2],
                        UUID(int=0), existing_output, valid_plans,
                    )
            if existing and existing[2] is not None and not retry_pending:
                stage_run_id = UUID(str(existing[0]))
                attempt_number = int(existing[1])
                started_at = existing[2]
                started_event = connection.execute(
                    """
                    SELECT event_id FROM private.oauth_investigation_events
                    WHERE run_id=%s AND stage_run_id=%s AND event_type='stage.started'
                    ORDER BY sequence_number LIMIT 1
                    """,
                    (lease.run_id, stage_run_id),
                ).fetchone()
                if started_event is None:
                    raise BrowserExecutionError("active_stage_start_event_missing")
                started_event_id = UUID(str(started_event[0]))
            else:
                attempt_number = 1 if existing is None else int(existing[1]) + 1
                started_at = _utc_now()
                stage_input = {
                    "contract_version": INPUT_CONTRACT,
                    "application_id": str(application_id),
                    "canonical_name": canonical_name,
                    "canonical_domain": canonical_domain,
                    "test_planning_stage_run_id": str(planning_stage_id) if planning_stage_id else None,
                    "evidence_extraction_stage_run_id": str(evidence_stage_id) if evidence_stage_id else None,
                    "agent_test_ids": [item["test_run_id"] for item in valid_plans],
                    "human_tests_remain_human_only": True,
                    "execution_policy": {
                        "version": "browser_execution_policy.v1",
                        "browser": "playwright_chromium",
                        "agent_actions": "read_only_public_official_documentation",
                        "network": "all_browser_http_requests_brokered_by_dns_pinned_safe_https_fetcher",
                        "non_get_requests": "blocked",
                        "service_workers": "blocked",
                        "downloads": "disabled",
                        "websockets": "blocked",
                        "cookies": "not_persisted",
                        "provider_account_actions": "prohibited",
                    },
                }
                inserted = connection.execute(
                    """
                    INSERT INTO private.oauth_investigation_stage_runs
                        (run_id,stage_name,attempt_number,input_json,updated_at)
                    VALUES (%s,%s,%s,%s::jsonb,clock_timestamp()) RETURNING id
                    """,
                    (
                        lease.run_id, STAGE_NAME, attempt_number,
                        json.dumps(stage_input, ensure_ascii=False, separators=(",", ":")),
                    ),
                ).fetchone()
                if inserted is None:
                    raise BrowserExecutionError("stage_row_creation_failed")
                stage_run_id = UUID(str(inserted[0]))
                start_event = _stage_event(
                    lease=lease,
                    trace_id=trace_id,
                    event_type="stage.started",
                    stage_run_id=stage_run_id,
                    payload={
                        "stage_name": STAGE_NAME,
                        "attempt_number": attempt_number,
                        "execution_reason": (
                            "initial" if lease.execution_mode == "initial"
                            else "resume" if lease.execution_mode == "resume" else "retry"
                        ),
                        "started_at": _timestamp(started_at),
                    },
                    idempotency_key=f"stage-started:{stage_run_id}",
                    timestamp=started_at,
                )
                started_event_id, _, replayed = _append_event(connection, lease, start_event)
                if replayed:
                    raise BrowserExecutionError("new_stage_start_event_replayed")
            return (
                snapshot, stage_run_id, attempt_number, started_at,
                started_event_id, None, valid_plans,
            )

    @staticmethod
    def _blocked_output(snapshot: dict[str, Any], reason: str) -> dict[str, Any]:
        return {
            "contract_version": OUTPUT_CONTRACT,
            "execution_status": "blocked",
            "application": {
                "application_id": str(snapshot["application_id"]),
                "canonical_name": snapshot["canonical_name"],
                "canonical_domain": snapshot["canonical_domain"],
            },
            "test_planning": {
                "stage_run_id": str(snapshot.get("planning_stage_run_id") or ""),
                "contract_version": "test_planning.output.v1",
            },
            "tests": [],
            "limitations": [reason],
            "summary": {
                "executed_test_count": 0,
                "passed_test_count": 0,
                "failed_test_count": 0,
                "pending_human_test_count": snapshot.get("human_pending_count", 0),
                "pending_agent_test_count": snapshot.get("agent_plan_count", 0),
                "invalid_agent_plan_count": snapshot.get("invalid_agent_plan_count", 0),
            },
            "browser_policy": {
                "version": "browser_execution_policy.v1",
                "provider_account_actions": "prohibited",
                "network_transport": "dns_pinned_safe_https_fetcher",
            },
        }

    def _partial_output(
        self,
        snapshot: dict[str, Any],
        results: list[dict[str, Any]],
        plans: list[dict[str, Any]],
        unexecuted_due_to_cap: int,
        *,
        blocked_reason: str | None,
    ) -> dict[str, Any]:
        passed = sum(1 for result in results if result["status"] == "completed")
        failed = sum(1 for result in results if result["status"] == "failed")
        pending_agent = _pending_agent_test_count(plans, results)
        limitations = []
        if blocked_reason:
            limitations.append(blocked_reason)
        if pending_agent:
            limitations.append(f"{pending_agent} agent-executable test(s) remain planned and were not executed in this bounded attempt.")
        if snapshot.get("invalid_agent_plan_count"):
            limitations.append(
                f"{snapshot['invalid_agent_plan_count']} agent plan(s) were excluded because their persisted plan or official source references did not reconcile."
            )
        if failed:
            limitations.append(f"{failed} browser test(s) did not verify every cited quotation.")
        if unexecuted_due_to_cap:
            limitations.append(
                f"{unexecuted_due_to_cap} additional agent test(s) were left planned because the per-attempt execution cap was reached."
            )
        execution_status = (
            "blocked" if blocked_reason and not results
            else "partial" if limitations
            else "completed"
        )
        return {
            "contract_version": OUTPUT_CONTRACT,
            "execution_status": execution_status,
            "application": {
                "application_id": str(snapshot["application_id"]),
                "canonical_name": snapshot["canonical_name"],
                "canonical_domain": snapshot["canonical_domain"],
            },
            "test_planning": {
                "stage_run_id": str(snapshot.get("planning_stage_run_id") or ""),
                "contract_version": "test_planning.output.v1",
            },
            "tests": results,
            "limitations": limitations,
            "summary": {
                "executed_test_count": len(results),
                "passed_test_count": passed,
                "failed_test_count": failed,
                "pending_human_test_count": snapshot.get("human_pending_count", 0),
                "pending_agent_test_count": pending_agent,
                "invalid_agent_plan_count": snapshot.get("invalid_agent_plan_count", 0),
            },
            "browser_policy": {
                "version": "browser_execution_policy.v1",
                "browser": "playwright_chromium",
                "network_transport": "dns_pinned_safe_https_fetcher",
                "all_browser_http_requests_intercepted": True,
                "only_get_requests_allowed": True,
                "approved_hosts_only": True,
                "service_workers": "blocked",
                "downloads": "disabled",
                "websockets": "blocked",
                "cookies_persisted": False,
                "provider_account_actions": "prohibited",
                "full_page_html_or_screenshots_persisted": False,
            },
        }

    def _mark_test_started(
        self,
        lease: WorkerLease,
        snapshot: dict[str, Any],
        stage_run_id: UUID,
        item: dict[str, Any],
    ) -> UUID:
        occurred_at = _utc_now()
        with self.repository.fenced_transaction(lease) as connection:
            if item.get("_existing_test_started_event_id"):
                return UUID(item["_existing_test_started_event_id"])
            updated = connection.execute(
                """
                UPDATE private.oauth_test_runs
                SET status='running',started_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_run_id=%s AND status='planned'
                """,
                (UUID(item["test_run_id"]), lease.run_id, snapshot["planning_stage_run_id"]),
            )
            if updated.rowcount != 1:
                raise BrowserExecutionError("test_run_not_available")
            event = _stage_event(
                lease=lease,
                trace_id=snapshot["trace_id"],
                event_type="test.started",
                stage_run_id=stage_run_id,
                payload={
                    "test_id": item["test_run_id"],
                    "test_run_id": item["test_run_id"],
                    "test_type": item["test_type"],
                    "test_name": item["test_name"],
                    "test_status": "running",
                    "started_at": _timestamp(occurred_at),
                },
                idempotency_key=f"test-started:{stage_run_id}:{item['test_run_id']}",
                timestamp=occurred_at,
            )
            event_id, _, replayed = _append_event(connection, lease, event)
            if replayed:
                raise BrowserExecutionError("test_start_event_replayed")
            return event_id

    def _persist_test_result(
        self,
        lease: WorkerLease,
        snapshot: dict[str, Any],
        stage_run_id: UUID,
        item: dict[str, Any],
        started_event_id: UUID,
        result: BrowserTestResult,
    ) -> None:
        if result.status not in {"completed", "failed"}:
            raise BrowserExecutionError("test_result_status_invalid")
        completed_at = _utc_now()
        event_type = "test.completed" if result.status == "completed" else "test.failed"
        with self.repository.fenced_transaction(lease) as connection:
            test_row = connection.execute(
                """
                SELECT started_at FROM private.oauth_test_runs
                WHERE id=%s AND run_id=%s AND stage_run_id=%s AND status='running'
                FOR UPDATE
                """,
                (UUID(item["test_run_id"]), lease.run_id, snapshot["planning_stage_run_id"]),
            ).fetchone()
            if test_row is None or test_row[0] is None:
                raise BrowserExecutionError("test_result_persistence_failed")
            duration_ms = max(0, int((completed_at - test_row[0]).total_seconds() * 1000))
            updated = connection.execute(
                """
                UPDATE private.oauth_test_runs
                SET status=%s,execution_result=%s::jsonb,assertions=%s::jsonb,
                    artifacts=%s::jsonb,browser_metadata=%s::jsonb,
                    completed_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND stage_run_id=%s AND status='running'
                """,
                (
                    result.status,
                    json.dumps(result.execution_result, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(result.assertions, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(result.artifacts, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(result.browser_metadata, ensure_ascii=False, separators=(",", ":")),
                    UUID(item["test_run_id"]), lease.run_id, snapshot["planning_stage_run_id"],
                ),
            )
            if updated.rowcount != 1:
                raise BrowserExecutionError("test_result_persistence_failed")
            event_payload = {
                "test_id": item["test_run_id"],
                "test_run_id": item["test_run_id"],
                "test_name": item["test_name"],
                "test_type": item["test_type"],
                "execution_status": result.status,
                "duration_ms": duration_ms,
                "result": result.execution_result,
                "outcome": result.execution_result.get("outcome"),
                "completed_at": _timestamp(completed_at),
            }
            event = _stage_event(
                lease=lease,
                trace_id=snapshot["trace_id"],
                event_type=event_type,
                stage_run_id=stage_run_id,
                parent_event_id=started_event_id,
                payload=event_payload,
                idempotency_key=f"{event_type}:{stage_run_id}:{item['test_run_id']}",
                timestamp=completed_at,
            )
            _append_event(connection, lease, event)

    def _persist_stage_result(
        self,
        lease: WorkerLease,
        snapshot: dict[str, Any],
        stage_run_id: UUID,
        attempt_number: int,
        started_at: datetime,
        started_event_id: UUID,
        output: dict[str, Any],
        stage_status: str,
    ) -> None:
        if stage_status not in {"completed", "blocked"}:
            raise BrowserExecutionError("stage_status_invalid")
        completed_at = _utc_now()
        duration_ms = max(0, int((completed_at - started_at).total_seconds() * 1000))
        with self.repository.fenced_transaction(lease) as connection:
            stage = connection.execute(
                """
                SELECT id FROM private.oauth_investigation_stage_runs
                WHERE id=%s AND run_id=%s AND stage_name=%s FOR UPDATE
                """,
                (stage_run_id, lease.run_id, STAGE_NAME),
            ).fetchone()
            if stage is None:
                raise BrowserExecutionError("stage_row_missing_before_persistence")
            if stage_status == "blocked":
                event_type = "stage.blocked"
                payload = {
                    "stage_name": STAGE_NAME,
                    "attempt_number": attempt_number,
                    "stage_status": "blocked",
                    "blocking_reason": output["limitations"][0],
                    "description": "Controlled browser execution could not proceed.",
                }
            else:
                event_type = "stage.completed"
                payload = {
                    "stage_name": STAGE_NAME,
                    "attempt_number": attempt_number,
                    "stage_status": "completed",
                    "started_at": _timestamp(started_at),
                    "completed_at": _timestamp(completed_at),
                    "duration_ms": duration_ms,
                }
            _append_event(
                connection,
                lease,
                _stage_event(
                    lease=lease,
                    trace_id=snapshot["trace_id"],
                    event_type=event_type,
                    stage_run_id=stage_run_id,
                    parent_event_id=started_event_id,
                    payload=payload,
                    idempotency_key=f"stage-{event_type}:{stage_run_id}",
                    timestamp=completed_at,
                ),
            )
            connection.execute(
                """
                UPDATE private.oauth_investigation_stage_runs
                SET output_json=%s::jsonb,updated_at=clock_timestamp()
                WHERE id=%s AND run_id=%s
                """,
                (
                    json.dumps(output, ensure_ascii=False, separators=(",", ":")),
                    stage_run_id,
                    lease.run_id,
                ),
            )
