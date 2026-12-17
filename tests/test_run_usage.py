from __future__ import annotations

import asyncio
import unittest

from oauth_investigation_api.api5_projection import _project_usage
from oauth_investigation_api.worker.usage import (
    current_ledger, price_for, record_openai_response, set_stage, start_ledger,
)


def reply(model, input_tokens, output_tokens, cached=0, searches=0):
    return {
        "model": model,
        "status": "completed",
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "input_tokens_details": {"cached_tokens": cached},
        },
        "output": [{"type": "web_search_call"}] * searches + [{"type": "message"}],
    }


class RunUsageTests(unittest.TestCase):
    def test_tokens_and_cost_are_summed_per_stage(self):
        async def run():
            start_ledger()
            set_stage("application_resolution")
            record_openai_response(reply("gpt-6-luna-2026-10-01", 1_000_000, 0, searches=2))
            set_stage("guide_composition")
            # Concurrent calls (asyncio.gather) share the run's ledger.
            await asyncio.gather(
                asyncio.to_thread(record_openai_response, reply("gpt-6-luna", 1_000_000, 1_000_000, cached=500_000)),
                asyncio.sleep(0),
            )
            record_openai_response(reply("mystery-model", 10, 10))
            return current_ledger().summary()

        summary = asyncio.run(run())
        self.assertEqual(summary["calls"], 3)
        self.assertEqual(summary["input_tokens"], 2_000_010)
        self.assertEqual(summary["web_search_calls"], 2)
        # 1M luna input = $0.10 + 2 searches $0.02; then 0.5M input $0.05 + 0.5M cached $0.005 + 1M output $0.50
        self.assertAlmostEqual(summary["estimated_cost_usd"], 0.675, places=6)
        self.assertEqual(summary["unpriced_models"], ["mystery-model"])
        self.assertEqual(summary["by_stage"]["application_resolution"]["calls"], 1)
        self.assertTrue(summary["cost_is_estimate"])

    def test_no_ledger_and_bad_replies_are_ignored(self):
        record_openai_response({"usage": "nonsense"})  # no ledger in this context
        ledger = start_ledger()
        record_openai_response(None)
        record_openai_response({"usage": {"input_tokens": -5, "output_tokens": True}})
        self.assertEqual(ledger.summary()["total_tokens"], 0)

    def test_dated_snapshot_matches_base_price_only(self):
        self.assertEqual(price_for("gpt-6-luna-2026-10-01"), price_for("gpt-6-luna"))
        self.assertIsNone(price_for("gpt-6-lunar"))

    def test_api5_projection_keeps_only_safe_fields(self):
        start_ledger()
        set_stage("evidence_extraction")
        record_openai_response(reply("gpt-6-luna", 100, 50))
        summary = current_ledger().summary()
        summary["by_stage"]["not_a_stage"] = summary["by_stage"]["evidence_extraction"]
        summary["secret"] = "x"
        projected = _project_usage(summary)
        self.assertEqual(projected["total_tokens"], 150)
        self.assertNotIn("not_a_stage", projected["by_stage"])
        self.assertNotIn("secret", projected)
        self.assertIsNone(_project_usage({"calls": -1}))
