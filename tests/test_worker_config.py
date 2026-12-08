"""Worker configuration tests; no credentials or live services are used."""
import os
import unittest
from unittest.mock import patch

from oauth_investigation_api.worker.config import WorkerConfigurationError, WorkerSettings


class WorkerSettingsTests(unittest.TestCase):
    def test_requires_worker_database_url_and_stable_worker_id(self):
        for env in (
            {},
            {"WORKER_DATABASE_URL": "postgresql://worker"},
            {"WORKER_ID": "worker-1"},
            {"WORKER_DATABASE_URL": "postgresql://worker", "WORKER_ID": "  "},
        ):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(WorkerConfigurationError):
                    WorkerSettings.from_environment()

    def test_loads_explicit_identity_and_safe_defaults(self):
        env = {
            "WORKER_DATABASE_URL": " postgresql://oauth_worker@db.invalid/oauth ",
            "WORKER_ID": "railway-worker-a",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = WorkerSettings.from_environment()
        self.assertEqual(settings.database_url, "postgresql://oauth_worker@db.invalid/oauth")
        self.assertEqual(settings.worker_id, "railway-worker-a")
        self.assertEqual(settings.lease_duration_seconds, 300)
        self.assertEqual(settings.poll_interval_seconds, 2.0)

    def test_loads_optional_composio_api_key_without_requiring_it(self):
        base = {"WORKER_DATABASE_URL": "postgresql://worker", "WORKER_ID": "worker-1"}
        with patch.dict(os.environ, base, clear=True):
            self.assertIsNone(WorkerSettings.from_environment().composio_api_key)
        with patch.dict(os.environ, {**base, "COMPOSIO_API_KEY": "  synthetic-key  "}, clear=True):
            self.assertEqual(WorkerSettings.from_environment().composio_api_key, "synthetic-key")
        with patch.dict(os.environ, {**base, "COMPOSIO_API_KEY": "   "}, clear=True):
            self.assertIsNone(WorkerSettings.from_environment().composio_api_key)

    def test_rejects_oversized_composio_api_key(self):
        env = {"WORKER_DATABASE_URL": "postgresql://worker", "WORKER_ID": "worker-1", "COMPOSIO_API_KEY": "x" * 4097}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(WorkerConfigurationError):
                WorkerSettings.from_environment()

    def test_loads_valid_overrides(self):
        env = {
            "WORKER_DATABASE_URL": "postgresql://worker",
            "WORKER_ID": "worker:instance-01",
            "WORKER_LEASE_DURATION_SECONDS": "900",
            "WORKER_POLL_INTERVAL_SECONDS": "0.5",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = WorkerSettings.from_environment()
        self.assertEqual(settings.lease_duration_seconds, 900)
        self.assertEqual(settings.poll_interval_seconds, 0.5)

    def test_rejects_invalid_worker_identity(self):
        for worker_id in ("has spaces", "../worker", "x" * 129, "-starts-with-dash"):
            env = {"WORKER_DATABASE_URL": "postgresql://worker", "WORKER_ID": worker_id}
            with self.subTest(worker_id=worker_id), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(WorkerConfigurationError):
                    WorkerSettings.from_environment()

    def test_loads_bounded_renewal_timing(self):
        env = {
            "WORKER_DATABASE_URL": "postgresql://worker",
            "WORKER_ID": "worker-1",
            "WORKER_LEASE_DURATION_SECONDS": "300",
            "WORKER_RENEWAL_INTERVAL_SECONDS": "10",
            "WORKER_RENEWAL_TIMEOUT_SECONDS": "3",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = WorkerSettings.from_environment()
        self.assertEqual(settings.renewal_interval_seconds, 10.0)
        self.assertEqual(settings.renewal_timeout_seconds, 3.0)

    def test_rejects_unsafe_renewal_timing(self):
        for interval, timeout in (("300", "1"), ("10", "10"), ("nan", "1"), ("10", "inf")):
            env = {
                "WORKER_DATABASE_URL": "postgresql://worker",
                "WORKER_ID": "worker-1",
                "WORKER_LEASE_DURATION_SECONDS": "300",
                "WORKER_RENEWAL_INTERVAL_SECONDS": interval,
                "WORKER_RENEWAL_TIMEOUT_SECONDS": timeout,
            }
            with self.subTest(interval=interval, timeout=timeout), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(WorkerConfigurationError):
                    WorkerSettings.from_environment()

    def test_rejects_out_of_range_or_malformed_timing(self):
        for lease, poll in (("29", "2"), ("3601", "2"), ("abc", "2"), ("300", "0.01"), ("300", "61"), ("300", "nan")):
            env = {
                "WORKER_DATABASE_URL": "postgresql://worker",
                "WORKER_ID": "worker-1",
                "WORKER_LEASE_DURATION_SECONDS": lease,
                "WORKER_POLL_INTERVAL_SECONDS": poll,
            }
            with self.subTest(lease=lease, poll=poll), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(WorkerConfigurationError):
                    WorkerSettings.from_environment()


if __name__ == "__main__":
    unittest.main()
