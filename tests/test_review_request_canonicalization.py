import hashlib
import json
import unittest
import uuid


def canonical_review_request_hash(investigation_id, review_id, action, response):
    normalized = {
        "investigation_id": str(uuid.UUID(str(investigation_id))),
        "review_id": str(uuid.UUID(str(review_id))),
        "action": action,
        "response": response,
    }
    if action not in ("complete", "dismiss"):
        raise ValueError("unsupported action")
    if action == "dismiss" and response is not None:
        raise ValueError("dismiss requires explicit null response")
    if action == "complete" and not isinstance(response, dict):
        raise ValueError("complete requires object response")
    canonical = json.dumps(
        normalized, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class CanonicalReviewRequestTests(unittest.TestCase):
    investigation_id = "8F8F8F8F-8F8F-4F8F-8F8F-8F8F8F8F8F8F"
    review_id = "7E7E7E7E-7E7E-4E7E-8E7E-7E7E7E7E7E7E"

    def test_uuid_values_are_canonicalized(self):
        a = canonical_review_request_hash(self.investigation_id, self.review_id, "dismiss", None)
        b = canonical_review_request_hash(self.investigation_id.lower(), self.review_id.lower(), "dismiss", None)
        self.assertEqual(a, b)

    def test_object_key_order_is_irrelevant(self):
        one = {"resolution": "selected_option", "submitted_inputs": {"scope": "read"}}
        two = {"submitted_inputs": {"scope": "read"}, "resolution": "selected_option"}
        self.assertEqual(
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", one),
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", two),
        )

    def test_array_order_is_preserved(self):
        one = {"items": ["a", "b"]}
        two = {"items": ["b", "a"]}
        self.assertNotEqual(
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", one),
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", two),
        )

    def test_unicode_is_serialized_as_utf8(self):
        value = {"summary": "café 東京"}
        digest = canonical_review_request_hash(self.investigation_id, self.review_id, "complete", value)
        self.assertEqual(len(digest), 64)

    def test_dismiss_requires_explicit_null(self):
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "dismiss", {})

    def test_complete_requires_object(self):
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", None)

    def test_nan_is_rejected(self):
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", {"x": float("nan")})


if __name__ == "__main__":
    unittest.main()
