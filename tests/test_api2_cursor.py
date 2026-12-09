"""API 2 cursor integrity and canonical decoding tests."""

import unittest
from datetime import datetime, timezone
from uuid import UUID

from oauth_investigation_api.api2_cursor import (
    CursorSigningKeyError,
    InvalidCursorError,
    decode_cursor,
    encode_cursor,
)


KEY = b"test-only-api2-cursor-signing-key-32-bytes"
CREATED_AT = datetime(2026, 12, 8, 12, 30, 45, 123456, tzinfo=timezone.utc)
WORKSPACE_A = bytes.fromhex('11' * 32)
WORKSPACE_B = bytes.fromhex('22' * 32)
INVESTIGATION_ID = UUID("d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a")


class Api2CursorTests(unittest.TestCase):
    def test_round_trip_preserves_sort_tuple(self):
        cursor = encode_cursor(CREATED_AT, INVESTIGATION_ID, KEY)
        self.assertEqual(
            decode_cursor(cursor, KEY),
            (CREATED_AT, INVESTIGATION_ID),
        )

    def test_tampered_payload_is_rejected(self):
        cursor = encode_cursor(CREATED_AT, INVESTIGATION_ID, KEY)
        payload, signature = cursor.split(".")
        replacement = ("A" if payload[0] != "A" else "B") + payload[1:]
        with self.assertRaises(InvalidCursorError):
            decode_cursor(f"{replacement}.{signature}", KEY)

    def test_wrong_key_is_rejected(self):
        cursor = encode_cursor(CREATED_AT, INVESTIGATION_ID, KEY)
        with self.assertRaises(InvalidCursorError):
            decode_cursor(cursor, b"different-test-only-signing-key-32bytes")

    def test_malformed_cursor_is_rejected(self):
        for value in ("", "a", "a.b.c", "not a cursor", "." * 3000):
            with self.subTest(value=value):
                with self.assertRaises(InvalidCursorError):
                    decode_cursor(value, KEY)

    def test_workspace_bound_cursor_rejects_replay_in_another_workspace(self):
        cursor = encode_cursor(CREATED_AT, INVESTIGATION_ID, KEY, WORKSPACE_A)
        self.assertEqual(
            decode_cursor(cursor, KEY, WORKSPACE_A),
            (CREATED_AT, INVESTIGATION_ID),
        )
        with self.assertRaises(InvalidCursorError):
            decode_cursor(cursor, KEY, WORKSPACE_B)

    def test_workspace_bound_cursor_rejects_changed_filters(self):
        cursor = encode_cursor(
            CREATED_AT, INVESTIGATION_ID, KEY, WORKSPACE_A,
            {"status": "completed", "q": "notion"},
        )
        self.assertEqual(
            decode_cursor(cursor, KEY, WORKSPACE_A, {"status": "completed", "q": "notion"}),
            (CREATED_AT, INVESTIGATION_ID),
        )
        for changed in (
            {"status": "running", "q": "notion"},
            {"status": "completed", "q": "slack"},
            {"status": None, "q": "notion"},
        ):
            with self.subTest(filters=changed):
                with self.assertRaises(InvalidCursorError):
                    decode_cursor(cursor, KEY, WORKSPACE_A, changed)

    def test_workspace_bound_cursor_rejects_legacy_unscoped_cursor(self):
        cursor = encode_cursor(CREATED_AT, INVESTIGATION_ID, KEY)
        with self.assertRaises(InvalidCursorError):
            decode_cursor(cursor, KEY, WORKSPACE_A)

    def test_weak_or_missing_key_is_rejected(self):
        with self.assertRaises(CursorSigningKeyError):
            encode_cursor(CREATED_AT, INVESTIGATION_ID, b"short")


if __name__ == "__main__":
    unittest.main()
