import base64
import hashlib
import hmac
import unittest
from uuid import UUID

from fastapi import Request

from oauth_investigation_api.capabilities import (
    InvalidCapability,
    derive_guide_share_token,
    token_hash,
    workspace_bearer,
)


TOKEN_BYTES = bytes(range(32))
TOKEN = base64.urlsafe_b64encode(TOKEN_BYTES).rstrip(b"=").decode("ascii")
INVESTIGATION_ID = UUID("d4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10a")


class CapabilityTests(unittest.TestCase):
    def test_token_hash_is_sha256_of_decoded_32_byte_token(self):
        self.assertEqual(token_hash(TOKEN), hashlib.sha256(TOKEN_BYTES).digest())

    def test_noncanonical_or_wrong_length_tokens_are_rejected(self):
        for token in ("", "x" * 43, TOKEN + "=", TOKEN[:-1], "a.b"):
            with self.subTest(token=token):
                with self.assertRaises(InvalidCapability):
                    token_hash(token)

    def test_guide_token_is_deterministic_and_domain_separated(self):
        expected = base64.urlsafe_b64encode(
            hmac.new(
                TOKEN_BYTES,
                f"oauth-guide-share:v1:{str(INVESTIGATION_ID)}".encode(),
                hashlib.sha256,
            ).digest()
        ).rstrip(b"=").decode()
        actual = derive_guide_share_token(TOKEN, INVESTIGATION_ID)
        self.assertEqual(actual, expected)
        self.assertNotEqual(actual, TOKEN)
        self.assertNotEqual(
            actual,
            derive_guide_share_token(TOKEN, UUID("e4f5e0d2-79bb-4c4b-8a66-18e8c2f5b10b")),
        )

    def test_workspace_bearer_requires_exact_bearer_scheme_and_canonical_token(self):
        def request(value):
            scope = {
                "type": "http",
                "headers": [(b"authorization", value.encode())] if value is not None else [],
            }
            return Request(scope)

        self.assertEqual(workspace_bearer(request(f"Bearer {TOKEN}")), TOKEN)
        for value in (None, TOKEN, f"Basic {TOKEN}", f"Bearer {TOKEN}=", f"Bearer  {TOKEN}"):
            with self.subTest(value=value):
                with self.assertRaises(Exception):
                    workspace_bearer(request(value))


if __name__ == "__main__":
    unittest.main()
