"""Worker lease repository tests; database calls are mocked."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import MagicMock, Mock
from uuid import uuid4

from oauth_investigation_api.worker.lease import (
    WorkerLease,
    WorkerLeaseProtocolError,
    WorkerLeaseRepository,
)


class WorkerLeaseRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.run_id = uuid4()
        self.investigation_id = uuid4()
        self.capability = "a" * 64
        self.expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    def repository(self, connect):
        return WorkerLeaseRepository(
            "postgresql://oauth_worker:secret@db.invalid/oauth",
            "worker-test-1",
            lease_duration_seconds=300,
            connect=connect,
        )

    def connection(self, row):
        connection = MagicMock()
        connection.__enter__ = Mock(return_value=connection)
        connection.__exit__ = Mock(return_value=False)
        connection.execute.return_value.fetchone.return_value = row
        return connection

    def test_claim_calls_only_approved_function_and_returns_secret_lease(self):
        connection = self.connection((
            self.run_id, self.investigation_id, 2, "resume", 7,
            self.expires_at, self.capability,
        ))
        connect = Mock(return_value=connection)
        lease = self.repository(connect).claim_next()

        self.assertEqual(lease.run_id, self.run_id)
        self.assertEqual(lease.investigation_id, self.investigation_id)
        self.assertEqual(lease.run_number, 2)
        self.assertEqual(lease.execution_mode, "resume")
        self.assertEqual(lease.lease_generation, 7)
        self.assertEqual(lease.lease_capability, self.capability)
        self.assertNotIn(self.capability, repr(lease))
        sql = connection.execute.call_args.args[0]
        self.assertIn("private.oauth_claim_next_run", sql)
        self.assertEqual(connection.execute.call_args.args[1], ("worker-test-1", 300))
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 3)

    def test_empty_queue_returns_none(self):
        connection = self.connection(None)
        self.assertIsNone(self.repository(Mock(return_value=connection)).claim_next())

    def test_invalid_claim_response_fails_closed(self):
        connection = self.connection((
            self.run_id, self.investigation_id, 1, "initial", 1,
            self.expires_at, "not-a-capability",
        ))
        with self.assertRaises(WorkerLeaseProtocolError):
            self.repository(Mock(return_value=connection)).claim_next()

    def test_renew_passes_exact_worker_generation_and_capability(self):
        heartbeat = datetime.now(timezone.utc)
        renewed_expiry = heartbeat + timedelta(minutes=5)
        connection = self.connection((heartbeat, renewed_expiry))
        lease = WorkerLease(
            self.run_id, self.investigation_id, 1, "initial", 3,
            self.expires_at, self.capability,
        )

        result = self.repository(Mock(return_value=connection)).renew(lease)

        self.assertEqual(result.heartbeat_at, heartbeat)
        self.assertEqual(result.lease_expires_at, renewed_expiry)
        sql, params = connection.execute.call_args.args
        self.assertIn("private.oauth_renew_run_lease", sql)
        self.assertEqual(params, (self.run_id, "worker-test-1", 3, self.capability, 300))

    def test_renew_database_rejection_is_not_swallowed(self):
        connection = self.connection(None)
        connection.execute.side_effect = RuntimeError("stale lease")
        lease = WorkerLease(
            self.run_id, self.investigation_id, 1, "initial", 3,
            self.expires_at, self.capability,
        )
        with self.assertRaisesRegex(RuntimeError, "stale lease"):
            self.repository(Mock(return_value=connection)).renew(lease)

    def test_fenced_transaction_sets_context_then_locks_active_run_row(self):
        connection = self.connection((self.run_id,))
        lease = WorkerLease(
            self.run_id, self.investigation_id, 1, "initial", 3,
            self.expires_at, self.capability,
        )

        with self.repository(Mock(return_value=connection)).fenced_transaction(lease) as yielded:
            self.assertIs(yielded, connection)

        self.assertEqual(connection.execute.call_count, 2)
        context_sql, context_params = connection.execute.call_args_list[0].args
        self.assertIn("set_config('oauth.run_id', %s, true)", context_sql)
        self.assertIn("set_config('oauth.worker_id', %s, true)", context_sql)
        self.assertIn("set_config('oauth.lease_generation', %s, true)", context_sql)
        self.assertIn("set_config('oauth.lease_capability', %s, true)", context_sql)
        self.assertEqual(
            context_params,
            (str(self.run_id), "worker-test-1", "3", self.capability),
        )

        lock_sql, lock_params = connection.execute.call_args_list[1].args
        self.assertIn("FROM private.oauth_investigation_runs", lock_sql)
        self.assertIn("lease_expires_at > clock_timestamp()", lock_sql)
        self.assertIn("FOR SHARE", lock_sql)
        self.assertEqual(lock_params, (self.run_id,))

    def test_fenced_transaction_rejects_missing_or_expired_run_before_yield(self):
        connection = self.connection(None)
        lease = WorkerLease(
            self.run_id, self.investigation_id, 1, "initial", 3,
            self.expires_at, self.capability,
        )
        repository = self.repository(Mock(return_value=connection))

        with self.assertRaises(WorkerLeaseProtocolError):
            with repository.fenced_transaction(lease):
                self.fail("Protected transaction must not be yielded without a live run lock.")

        self.assertEqual(connection.execute.call_count, 2)

    def test_worker_configuration_rejects_invalid_lease_durations(self):
        for value in (True, 29, 3601, 1.5, "300"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    WorkerLeaseRepository(
                        "postgresql://worker", "worker-1",
                        lease_duration_seconds=value,
                    )

    def test_worker_configuration_rejects_blank_identity_or_dsn(self):
        for dsn, worker_id in (("", "worker-1"), ("postgresql://worker", "  ")):
            with self.subTest(dsn=dsn, worker_id=worker_id):
                with self.assertRaises(ValueError):
                    WorkerLeaseRepository(dsn, worker_id)


if __name__ == "__main__":
    unittest.main()
