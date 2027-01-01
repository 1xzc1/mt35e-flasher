"""Tests for donation text/link configuration."""

from __future__ import annotations

import unittest

from mt35e_flasher.donation import DONATION_TEXT, DONATION_URL, get_donation_url


class DonationTests(unittest.TestCase):
    def test_default_link_and_text(self):
        self.assertEqual(DONATION_URL, "https://boosty.to/bugaevegor")
        self.assertIn("кофе", DONATION_TEXT)
        self.assertEqual(get_donation_url(env={}), DONATION_URL)

    def test_env_override_and_invalid_fallback(self):
        self.assertEqual(
            get_donation_url(env={"MT35E_DONATION_URL": "https://example.org/donate"}),
            "https://example.org/donate",
        )
        self.assertEqual(
            get_donation_url(env={"MT35E_DONATION_URL": "javascript:alert(1)"}),
            DONATION_URL,
        )
        self.assertEqual(get_donation_url(env={"MT35E_DONATION_URL": "  "}), DONATION_URL)


if __name__ == "__main__":
    unittest.main()
