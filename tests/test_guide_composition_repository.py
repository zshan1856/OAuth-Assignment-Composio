from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from uuid import uuid4
import unittest

from oauth_investigation_api.worker.guide_composition_repository import (
    load_guide_composition_input,
)
from oauth_investigation_api.worker.guide_composition import GuideCompositionError
from oauth_investigation_api.worker.lease import WorkerLease, WorkerLeaseRepository
from test_guide_composition import snapshot


class FakeConnection:
    def __init__(self, fixture):
        self.fixture = fixture

    def execute(self, query, params=()):
        normalized = " ".join(query.split())
        if "FROM private.oauth_investigation_runs r" in normalized:
            return FakeCursor(self.fixture["run"])
        if "FROM private.oauth_investigation_stage_runs" in normalized:
            return FakeCursor(self.fixture["stages"])
        if "FROM private.oauth_guide_sources gs" in normalized:
            return FakeCursor(self.fixture["sources"])
        if "FROM private.oauth_evidence_claims" in normalized:
            return FakeCursor(self.fixture["claims"])
        if "FROM private.oauth_test_runs" in normalized:
            if len(params) >= 3:
                rows = [row for row in self.fixture["tests"] if row[3] == params[2]]
                return FakeCursor(rows)
            return FakeCursor(self.fixture["tests"])
        raise AssertionError(f"Unexpected SQL in loader test: {normalized}")


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakeLeaseRepository(WorkerLeaseRepository):
    def __init__(self, fixture):
        super().__init__("postgresql://unused", "stage7-test-worker")
        self.connection = FakeConnection(fixture)

    @contextmanager
    def fenced_transaction(self, lease):
        yield self.connection


def database_fixture():
    value = snapshot()
    stages = [
        (
            stage.stage_run_id, stage.stage_name, stage.attempt_number,
            stage.status, stage.output_json,
        )
        for stage in value.stages
    ]
    sources = [
        (
            source.id, source.investigation_id, source.run_id, source.stage_run_id,
            source.stage_name, source.source_url, source.canonical_url, source.title,
            source.source_authority, source.retrieval_status, source.retrieved_at,
            source.content_hash, source.content_excerpt, source.metadata,
        )
        for source in value.sources
    ]
    claims = [
        (
            claim.id, claim.investigation_id, claim.run_id, claim.stage_run_id,
            claim.test_run_id, claim.claim_key, claim.claim_text,
            claim.contradiction_group, claim.evidence_level, claim.confidence,
            claim.verification, [ref.model_dump(mode="python") for ref in claim.source_refs],
            claim.observed_at, claim.metadata,
        )
        for claim in value.claims
    ]
    tests = [
        (
            test.id, test.investigation_id, test.run_id, test.stage_run_id,
            test.test_name, test.test_type, test.status, test.test_plan,
            test.execution_result, test.assertions, test.artifacts,
            test.browser_metadata, test.started_at, test.completed_at,
        )
        for test in value.tests
    ]
    # A stale test from an earlier Stage 5 attempt must not leak into the latest snapshot.
    tests.append((
        uuid4(), value.investigation_id, value.run_id, uuid4(),
        "Stale prior-attempt test", "documentation_verification", "planned",
        {}, {}, [], [], {}, None, None,
    ))
    return {
        "value": value,
        "run": [(
            value.investigation_id, value.application.application_id,
            value.scenario_input, value.application.canonical_name,
            value.application.canonical_domain, value.application.website_url,
            value.application.developer_url, value.application.composio_toolkit_slug,
        )],
        "stages": stages, "sources": sources, "claims": claims, "tests": tests,
    }


class GuideCompositionRepositoryTests(unittest.TestCase):
    def test_loader_builds_reconciled_snapshot_from_existing_rows(self):
        fixture = database_fixture()
        value = fixture["value"]
        lease = WorkerLease(
            run_id=value.run_id, investigation_id=value.investigation_id,
            run_number=1, execution_mode="initial", lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            lease_capability="a" * 64,
        )
        loaded = load_guide_composition_input(FakeLeaseRepository(fixture), lease)
        self.assertEqual(loaded.run_id, value.run_id)
        self.assertEqual(loaded.application.application_id, value.application.application_id)
        self.assertEqual(len(loaded.stages), 6)
        self.assertEqual(len(loaded.sources), 1)
        self.assertEqual(len(loaded.claims), 1)
        self.assertEqual(len(loaded.tests), 1)

    def test_loader_rejects_missing_upstream_stage(self):
        fixture = database_fixture()
        fixture["stages"] = fixture["stages"][:-1]
        value = fixture["value"]
        lease = WorkerLease(
            run_id=value.run_id, investigation_id=value.investigation_id,
            run_number=1, execution_mode="initial", lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            lease_capability="b" * 64,
        )
        with self.assertRaises(GuideCompositionError):
            load_guide_composition_input(FakeLeaseRepository(fixture), lease)

    def test_loader_rejects_nonterminal_latest_stage(self):
        fixture = database_fixture()
        latest = list(fixture["stages"][0])
        latest[3] = None
        fixture["stages"][0] = tuple(latest)
        value = fixture["value"]
        lease = WorkerLease(
            run_id=value.run_id, investigation_id=value.investigation_id,
            run_number=1, execution_mode="initial", lease_generation=1,
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            lease_capability="c" * 64,
        )
        with self.assertRaises(GuideCompositionError):
            load_guide_composition_input(FakeLeaseRepository(fixture), lease)
