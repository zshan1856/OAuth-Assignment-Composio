from __future__ import annotations

import unittest

from oauth_investigation_api.worker.official_identity import (
    clean_application_name,
    display_application_name,
)


class ApplicationNameRobustnessTests(unittest.TestCase):
    def test_clean_removes_invisible_characters_tags_and_edge_punctuation(self):
        self.assertEqual(clean_application_name("  ​Slack!! "), "Slack")
        self.assertEqual(clean_application_name("<b>Notion</b>"), "Notion")
        self.assertEqual(clean_application_name("Hugging  Face"), "Hugging Face")
        self.assertEqual(clean_application_name("🙂🙂"), "🙂🙂".strip())
        self.assertEqual(clean_application_name(None), "")

    def test_typos_take_the_official_spelling(self):
        self.assertEqual(display_application_name("Linaer", "Linear", "linear.app"), "Linear")
        self.assertEqual(display_application_name("notoin", "Notion", "notion.so"), "Notion")
        self.assertEqual(display_application_name("hugging face", "Hugging Face", "huggingface.co"), "Hugging Face")
        self.assertEqual(display_application_name("Slak", None, "slack.com"), "Slack")

    def test_extra_words_are_kept(self):
        self.assertEqual(display_application_name("Google Calendar", "Google", "google.com"), "Google Calendar")
        self.assertEqual(display_application_name("hubspot crm", "HubSpot", "hubspot.com"), "Hubspot Crm")
        self.assertEqual(display_application_name("facebook", None, "www.facebook.com"), "Facebook")

    def test_missing_url_or_symbol_only_name_falls_back_to_site(self):
        self.assertEqual(display_application_name("https://zoom.us", None, "zoom.us"), "Zoom")
        self.assertEqual(display_application_name("!!!", "Notion", "notion.so"), "Notion")
        self.assertEqual(display_application_name("", None, "example.com"), "Example")
