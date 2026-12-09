"""Regression tests for process-wide bearer redaction and Uvicorn access logs."""

import logging
import unittest

from uvicorn.logging import AccessFormatter

# Importing the API installs its process-wide LogRecord factory.
import oauth_investigation_api.app  # noqa: F401


class LogRedactionTests(unittest.TestCase):
    def setUp(self):
        self.token = "A" * 42 + "B"

    def test_uvicorn_access_formatter_keeps_five_structured_arguments_and_redacts(self):
        logger = logging.getLogger("uvicorn.access")
        record = logger.makeRecord(
            logger.name,
            logging.INFO,
            __file__,
            42,
            "",
            (
                "127.0.0.1:54321",
                "GET",
                f"/api/v1/investigations?Authorization=Bearer {self.token}",
                "1.1",
                200,
            ),
            None,
        )

        self.assertEqual(len(record.args), 5)
        rendered = AccessFormatter('%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s').format(record)

        self.assertNotIn(self.token, rendered)
        self.assertIn("[REDACTED]", rendered)
        self.assertIn("200", rendered)
        self.assertEqual(len(record.args), 5)

    def test_ordinary_formatted_log_message_redacts_without_mutating_arguments(self):
        logger = logging.getLogger("oauth.redaction.test")
        record = logger.makeRecord(
            logger.name,
            logging.INFO,
            __file__,
            60,
            "Authorization: Bearer %s",
            (self.token,),
            None,
        )

        self.assertEqual(record.args, (self.token,))
        self.assertEqual(record.getMessage(), "Authorization: Bearer [REDACTED]")
        self.assertEqual(record.args, (self.token,))

    def test_non_secret_access_log_arguments_remain_unchanged(self):
        logger = logging.getLogger("uvicorn.access")
        args = (
            "127.0.0.1:54321",
            "GET",
            "/api/v1/health",
            "1.1",
            200,
        )
        record = logger.makeRecord(
            logger.name, logging.INFO, __file__, 80, "", args, None
        )

        rendered = AccessFormatter(
            '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s'
        ).format(record)

        self.assertIn("/api/v1/health", rendered)
        self.assertEqual(record.args, args)


if __name__ == "__main__":
    unittest.main()
