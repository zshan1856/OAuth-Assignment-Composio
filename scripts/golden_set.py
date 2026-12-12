#!/usr/bin/env python3
"""Golden-set evaluation for published OAuth guides.

Submit a fixed, deliberately varied set of providers, then score each
published guide for developer usefulness and for known facts a correct guide
must mention. Expected facts are a reviewer's checklist written by hand from
the providers' public documentation; they are regular expressions over the
guide text, so wording may differ.

Usage:
  export OAUTH_API_BASE=https://oauth-assignment-api-production.up.railway.app
  export OAUTH_WORKSPACE_TOKEN=...            # never commit this
  python scripts/golden_set.py submit  --out golden_runs.json
  python scripts/golden_set.py evaluate --runs golden_runs.json
  python scripts/golden_set.py evaluate --guide-file guide.json --app github

The share token for reading a guide is derived from the workspace token
(capability contract v1), so no other secret is needed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import urllib.request
import uuid
from typing import Any

# Varied on purpose: self-serve, two app types, heavy verification, store
# review for distribution, managed-auth availability, and a smaller provider.
GOLDEN_SET: dict[str, dict[str, Any]] = {
    "github": {
        "name": "GitHub", "url": "https://github.com",
        "why": "Two app types (OAuth app vs GitHub App); self-serve, no review.",
        "facts": {
            "distinguishes OAuth apps from GitHub Apps": r"github app",
            "client secret is needed": r"client secret",
            "callback URL is registered": r"callback url|redirect ur[il]",
            "user tokens can expire / refresh": r"expir|refresh token",
        },
        "expected_difficulty": {"easy", "moderate"},
        "expected_approval": {"not_required", "conditional"},
    },
    "google": {
        "name": "Google", "url": "https://www.google.com",
        "description": "A web app that reads users' Google Calendar events via the Calendar API.",
        "why": "OAuth consent screen and verification for sensitive scopes.",
        "facts": {
            "OAuth consent screen": r"consent screen",
            "verification for sensitive or restricted scopes": r"verif",
            "test users or testing mode before verification": r"test user|testing",
            "client ID from the Cloud console": r"client id",
        },
        "expected_difficulty": {"moderate", "difficult", "very_difficult"},
        "expected_approval": {"required", "conditional"},
    },
    "slack": {
        "name": "Slack", "url": "https://slack.com",
        "why": "Bot vs user scopes; Marketplace review only for public distribution.",
        "facts": {
            "redirect URL is registered": r"redirect url|redirect ur[il]",
            "bot or user token scopes": r"bot|user token",
            "distribution or Marketplace review": r"marketplace|distribut|directory",
            "oauth.v2.access exchange": r"oauth\.v2\.access|token exchange|exchange the code",
        },
        "expected_difficulty": {"easy", "moderate"},
        "expected_approval": {"not_required", "conditional"},
    },
    "notion": {
        "name": "Notion", "url": "https://www.notion.so",
        "why": "Public integrations; page-level access chosen by the user.",
        "facts": {
            "public integration": r"public integration|public connection",
            "redirect URI": r"redirect ur[il]",
            "client secret / basic auth on token request": r"client secret|basic",
            "user picks pages to share": r"pages?",
        },
        "expected_difficulty": {"easy", "moderate"},
        "expected_approval": {"not_required", "conditional"},
    },
    "hubspot": {
        "name": "HubSpot", "url": "https://www.hubspot.com",
        "why": "Developer account apps; Marketplace listing review is optional.",
        "facts": {
            "developer account / app": r"developer account|app",
            "scopes": r"scope",
            "redirect URL": r"redirect",
            "marketplace listing or certification": r"marketplace|certif|listing",
        },
        "expected_difficulty": {"easy", "moderate"},
        "expected_approval": {"not_required", "conditional"},
    },
    "zoom": {
        "name": "Zoom", "url": "https://zoom.us",
        "why": "Marketplace app; review required before other accounts can install.",
        "facts": {
            "Zoom App Marketplace": r"marketplace",
            "app review / publishing": r"review|publish|submit",
            "redirect URL / allow list": r"redirect|allow ?list",
            "scopes": r"scope",
        },
        "expected_difficulty": {"moderate", "difficult"},
        "expected_approval": {"required", "conditional"},
    },
    "huggingface": {
        "name": "Hugging Face", "url": "https://huggingface.co",
        "why": "Smaller provider; OAuth apps, OpenID scopes, PKCE.",
        "facts": {
            "OAuth app created in settings": r"setting|connected app|oauth app",
            "openid scope": r"openid",
            "PKCE or public apps": r"pkce|public",
            "exact redirect URI": r"redirect ur[il]",
        },
        "expected_difficulty": {"easy", "moderate"},
        "expected_approval": {"not_required", "conditional"},
    },
}
# Suggested live demo of an app the agent has not seen before.
LIVE_DEMO = {"name": "Linear", "url": "https://linear.app"}


def derive_share_token(workspace_token: str, investigation_id: str) -> str:
    padded = workspace_token + "=" * (-len(workspace_token) % 4)
    key = base64.urlsafe_b64decode(padded)
    message = f"oauth-guide-share:v1:{investigation_id.lower()}".encode()
    digest = hmac.new(key, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _request(method: str, url: str, token: str, body: dict | None = None, headers: dict | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        **(headers or {}),
    })
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def _text(guide: dict[str, Any]) -> str:
    return json.dumps(guide, ensure_ascii=False).casefold()


def score_guide(guide: dict[str, Any], app_key: str | None = None) -> dict[str, Any]:
    """Return usefulness and fact-recall scores for one guide (0-100 each)."""
    overview = guide.get("overview", {})
    estimates = guide.get("estimates", {})
    effort = estimates.get("setup_effort", {})
    wait = estimates.get("approval_wait", {})
    oauth = guide.get("oauth_configuration", {})
    steps = guide.get("setup_steps", [])
    testing = guide.get("testing", {}).get("summary", {})
    checks = {
        "tldr present": bool(str(overview.get("tldr") or "").strip()),
        "difficulty estimated": overview.get("difficulty") not in (None, "unknown"),
        "effort range given": effort.get("minimum_hours") is not None and effort.get("maximum_hours") is not None,
        "approval wait estimated": wait.get("status") not in (None, "unknown"),
        "3+ actionable steps": len(steps) >= 3,
        "steps have portal links": any(step.get("portal_url") for step in steps),
        "endpoints listed": bool(oauth.get("endpoints")),
        "credentials listed": bool(oauth.get("credentials_required")),
        "redirect rules listed": bool(oauth.get("redirect_uri_requirements")),
        "pitfalls listed": len(overview.get("common_pitfalls") or []) >= 2,
        "readiness scored": guide.get("readiness", {}).get("score") is not None,
        "some checks passed": (testing.get("passed") or 0) > 0,
        "no 'clarify scenario' filler": not re.search(r"clarify (?:the )?(?:integration )?scenario", _text(guide)),
        "8 or fewer limitations": len(guide.get("limitations", [])) <= 8,
    }
    result: dict[str, Any] = {
        "usefulness": round(100 * sum(checks.values()) / len(checks)),
        "usefulness_checks": checks,
        "claims": guide.get("metadata", {}).get("claim_count"),
        "difficulty": overview.get("difficulty"),
        "effort_hours": [effort.get("minimum_hours"), effort.get("maximum_hours")],
        "approval": wait.get("status"),
        "readiness": guide.get("readiness", {}).get("score"),
    }
    spec = GOLDEN_SET.get(app_key or "")
    if spec:
        text = _text(guide)
        facts = {label: bool(re.search(pattern, text)) for label, pattern in spec["facts"].items()}
        result["fact_recall"] = round(100 * sum(facts.values()) / len(facts))
        result["facts"] = facts
        result["difficulty_plausible"] = overview.get("difficulty") in spec["expected_difficulty"]
        result["approval_plausible"] = wait.get("status") in spec["expected_approval"]
    return result


def cmd_submit(args: argparse.Namespace) -> int:
    base = os.environ["OAUTH_API_BASE"].rstrip("/")
    token = os.environ["OAUTH_WORKSPACE_TOKEN"]
    keys = args.apps or list(GOLDEN_SET)
    runs = {}
    for key in keys:
        spec = GOLDEN_SET[key]
        body = {"application_name": spec["name"], "official_website_url": spec["url"]}
        if spec.get("description"):
            body["scenario_description"] = spec["description"]
        created = _request("POST", f"{base}/api/v1/investigations", token, body,
                           {"Idempotency-Key": str(uuid.uuid4())})
        runs[key] = created["investigation_id"]
        print(f"{key}: {created['investigation_id']}")
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(runs, handle, indent=2)
    return 0


def _print_table(rows: list[tuple[str, dict[str, Any]]]) -> None:
    print("| App | Usefulness | Fact recall | Claims | Difficulty | Effort (h) | Approval | Readiness |")
    print("|---|---|---|---|---|---|---|---|")
    for key, item in rows:
        effort = item["effort_hours"]
        print(
            f"| {key} | {item['usefulness']} | {item.get('fact_recall', '-')} | {item['claims']} | "
            f"{item['difficulty']}{'' if item.get('difficulty_plausible', True) else ' (?)'} | "
            f"{effort[0]}-{effort[1]} | {item['approval']}{'' if item.get('approval_plausible', True) else ' (?)'} | "
            f"{item['readiness']} |"
        )


def cmd_evaluate(args: argparse.Namespace) -> int:
    rows: list[tuple[str, dict[str, Any]]] = []
    if args.guide_file:
        with open(args.guide_file, encoding="utf-8") as handle:
            guide = json.load(handle)
        guide = guide.get("guide_json", guide)
        rows.append((args.app or "guide", score_guide(guide, args.app)))
    else:
        base = os.environ["OAUTH_API_BASE"].rstrip("/")
        token = os.environ["OAUTH_WORKSPACE_TOKEN"]
        with open(args.runs, encoding="utf-8") as handle:
            runs = json.load(handle)
        for key, investigation_id in runs.items():
            share = derive_share_token(token, investigation_id)
            try:
                payload = _request("GET", f"{base}/api/v1/investigations/{investigation_id}/guide", share)
            except Exception as exc:  # not published yet, or still running
                print(f"{key}: guide not available ({exc})", file=sys.stderr)
                continue
            rows.append((key, score_guide(payload.get("guide_json", payload), key)))
    _print_table(rows)
    if args.verbose:
        print(json.dumps(dict(rows), indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    submit = sub.add_parser("submit")
    submit.add_argument("--out", default="golden_runs.json")
    submit.add_argument("--apps", nargs="*", choices=list(GOLDEN_SET))
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--runs", default="golden_runs.json")
    evaluate.add_argument("--guide-file")
    evaluate.add_argument("--app", choices=list(GOLDEN_SET))
    evaluate.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    return cmd_submit(args) if args.command == "submit" else cmd_evaluate(args)


if __name__ == "__main__":
    raise SystemExit(main())
