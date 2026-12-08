import hashlib
import json
import unittest
import uuid


def canonical_review_request_hash(investigation_id, review_id, action, response):
    if action not in ("complete", "dismiss"):
        raise ValueError("unsupported action")

    if action == "dismiss":
        if response is not None:
            raise ValueError("dismiss requires explicit null response")
        normalized_response = None
    else:
        if not isinstance(response, dict):
            raise ValueError("complete requires object response")
        if set(response) != {"submitted_inputs", "resolution_summary"}:
            raise ValueError("complete response must contain only submitted_inputs and resolution_summary")
        submitted_inputs = response["submitted_inputs"]
        if not isinstance(submitted_inputs, dict):
            raise ValueError("submitted_inputs must be an object")
        if any(not isinstance(key, str) or not isinstance(value, str)
               for key, value in submitted_inputs.items()):
            raise ValueError("submitted_inputs must map string keys to string option values")
        resolution_summary = response["resolution_summary"]
        if not isinstance(resolution_summary, str) or not resolution_summary.strip():
            raise ValueError("resolution_summary must be a non-empty string")
        normalized_response = {
            "submitted_inputs": submitted_inputs,
            "resolution_summary": resolution_summary,
        }

    normalized = {
        "investigation_id": str(uuid.UUID(str(investigation_id))),
        "review_id": str(uuid.UUID(str(review_id))),
        "action": action,
        "response": normalized_response,
    }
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
        one = {"submitted_inputs": {"scope": "read"}, "resolution_summary": "Selected read-only access."}
        two = {"resolution_summary": "Selected read-only access.", "submitted_inputs": {"scope": "read"}}
        self.assertEqual(
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", one),
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", two),
        )

    def test_submitted_input_key_order_is_irrelevant(self):
        one = {"submitted_inputs": {"scope": "read", "region": "global"}, "resolution_summary": "Selected."}
        two = {"submitted_inputs": {"region": "global", "scope": "read"}, "resolution_summary": "Selected."}
        self.assertEqual(
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", one),
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", two),
        )

    def test_unicode_is_serialized_as_utf8(self):
        value = {"submitted_inputs": {"scope": "read"}, "resolution_summary": "café 東京"}
        digest = canonical_review_request_hash(self.investigation_id, self.review_id, "complete", value)
        self.assertEqual(len(digest), 64)

    def test_dismiss_requires_explicit_null(self):
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "dismiss", {})

    def test_complete_requires_object(self):
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", None)

    def test_server_derived_fields_are_not_accepted_from_client(self):
        value = {
            "submitted_inputs": {"scope": "read"},
            "resolution_summary": "Selected read-only access.",
            "resolution": "selected_option",
        }
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", value)

    def test_submitted_inputs_must_map_strings_to_strings(self):
        value = {"submitted_inputs": {"scope": 7}, "resolution_summary": "Selected."}
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", value)

    def test_resolution_summary_must_be_non_empty(self):
        value = {"submitted_inputs": {"scope": "read"}, "resolution_summary": "   "}
        with self.assertRaises(ValueError):
            canonical_review_request_hash(self.investigation_id, self.review_id, "complete", value)


if __name__ == "__main__":
    unittest.main()
