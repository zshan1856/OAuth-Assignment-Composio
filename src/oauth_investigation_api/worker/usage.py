"""Per-run OpenAI token usage and approximate cost.

Every OpenAI Responses API reply carries a ``usage`` block. Callers hand the
decoded reply to :func:`record_openai_response`; the orchestrator opens one
ledger per run execution and attaches its summary to the terminal event, so
API 5 can show how many tokens a run used and roughly what it cost.

Costs are estimates from list prices (USD per 1M tokens) and are labelled as
such. Override or extend the table with ``OPENAI_PRICES_JSON``, for example
``{"gpt-6-luna": [0.10, 0.01, 0.50]}`` (input, cached input, output).
"""

from __future__ import annotations

import json
import os
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

PRICES_AS_OF = "2026-12-17"
# USD per 1M tokens: (input, cached input, output). Source: OpenAI API pricing page.
DEFAULT_PRICES: dict[str, tuple[float, float, float]] = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-6.3-astra": (8.00, 0.40, 40.00),
}
WEB_SEARCH_USD_PER_CALL = 0.01  # $10 per 1k web search tool calls


def _prices() -> dict[str, tuple[float, float, float]]:
    table = dict(DEFAULT_PRICES)
    raw = os.environ.get("OPENAI_PRICES_JSON")
    if raw:
        try:
            extra = json.loads(raw)
        except ValueError:
            extra = {}
        if isinstance(extra, dict):
            for model, values in extra.items():
                if (
                    isinstance(model, str) and isinstance(values, (list, tuple)) and len(values) == 3
                    and all(isinstance(v, (int, float)) and v >= 0 for v in values)
                ):
                    table[model] = (float(values[0]), float(values[1]), float(values[2]))
    return table


def price_for(model: str) -> tuple[float, float, float] | None:
    """Longest-prefix match, so dated snapshots ("gpt-6-luna-2026-10-01") resolve."""
    table = _prices()
    matches = [name for name in table if model == name or model.startswith(name + "-")]
    return table[max(matches, key=len)] if matches else None


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


@dataclass
class _Bucket:
    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    web_search_calls: int = 0
    cost_usd: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "web_search_calls": self.web_search_calls,
            "estimated_cost_usd": round(self.cost_usd, 6),
        }


@dataclass
class UsageLedger:
    stage: str = "unknown"
    by_stage: dict[str, _Bucket] = field(default_factory=dict)
    models: set[str] = field(default_factory=set)
    unpriced_models: set[str] = field(default_factory=set)

    def record(self, response: Any) -> None:
        if not isinstance(response, dict):
            return
        usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
        model = response.get("model") if isinstance(response.get("model"), str) else "unknown"
        input_tokens = _int(usage.get("input_tokens"))
        output_tokens = _int(usage.get("output_tokens"))
        details = usage.get("input_tokens_details")
        cached = min(_int(details.get("cached_tokens")) if isinstance(details, dict) else 0, input_tokens)
        output = response.get("output") if isinstance(response.get("output"), list) else []
        searches = sum(
            1 for item in output if isinstance(item, dict) and item.get("type") == "web_search_call"
        )
        cost = searches * WEB_SEARCH_USD_PER_CALL
        price = price_for(model)
        if price is None:
            if input_tokens or output_tokens:
                self.unpriced_models.add(model)
        else:
            cost += (
                (input_tokens - cached) * price[0] + cached * price[1] + output_tokens * price[2]
            ) / 1_000_000
        self.models.add(model)
        bucket = self.by_stage.setdefault(self.stage, _Bucket())
        bucket.calls += 1
        bucket.input_tokens += input_tokens
        bucket.cached_input_tokens += cached
        bucket.output_tokens += output_tokens
        bucket.web_search_calls += searches
        bucket.cost_usd += cost

    def summary(self) -> dict[str, Any]:
        total = _Bucket()
        for bucket in self.by_stage.values():
            total.calls += bucket.calls
            total.input_tokens += bucket.input_tokens
            total.cached_input_tokens += bucket.cached_input_tokens
            total.output_tokens += bucket.output_tokens
            total.web_search_calls += bucket.web_search_calls
            total.cost_usd += bucket.cost_usd
        return {
            **total.as_dict(),
            "cost_is_estimate": True,
            "prices_as_of": PRICES_AS_OF,
            "models": sorted(self.models),
            "unpriced_models": sorted(self.unpriced_models),
            "by_stage": {name: bucket.as_dict() for name, bucket in self.by_stage.items()},
        }


_CURRENT: ContextVar[UsageLedger | None] = ContextVar("oauth_usage_ledger", default=None)


def start_ledger() -> UsageLedger:
    ledger = UsageLedger()
    _CURRENT.set(ledger)
    return ledger


def current_ledger() -> UsageLedger | None:
    return _CURRENT.get()


def set_stage(stage: str) -> None:
    ledger = _CURRENT.get()
    if ledger is not None:
        ledger.stage = stage


def record_openai_response(response: Any) -> None:
    """Add one decoded Responses API reply to the current run's ledger (never raises)."""
    ledger = _CURRENT.get()
    if ledger is None:
        return
    try:
        ledger.record(response)
    except Exception:  # usage accounting must never break a run
        return
