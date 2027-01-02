"""Checks for monitor.py. Run from the repository folder: python -m unittest discover tests"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor  # noqa: E402
import requests  # noqa: E402

RULE = "Electrical items can be left in your hand luggage for the security search."
LIMIT = "You can pack liquids in your hand luggage, as long as each liquid is under 100ml."
FILLER = "<p>" + "Arrive early and have your boarding pass ready. " * 6 + "</p>"


def page(*paragraphs, nav="Home"):
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return f"<html><nav>{nav} liquids</nav><body>{FILLER}{body}</body></html>"


class Response:
    def __init__(self, html, status=200):
        self.content = html.encode("utf-8")
        self.status = status
        self.headers = {"Content-Type": "text/html"}

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.exceptions.HTTPError(f"{self.status} error")


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.old_dir = os.getcwd()
        self.folder = tempfile.mkdtemp()
        os.chdir(self.folder)
        monitor.write_json(monitor.RULES_FILE, {"airports": [
            {"airport": "Test", "source": "https://example.test/",
             "liquids_last_verified": "2027-01-01"}]})
        monitor.write_json(monitor.WATCH_FILE, {"Test": {
            "liquids": ["as long as each liquid is under 100ml"],
            "electronics": ["Electrical items can be left in your hand luggage"]}})
        self.rules_before = monitor.RULES_FILE.read_bytes()

    def tearDown(self):
        # Automation must never touch the approved rules.
        self.assertEqual(monitor.RULES_FILE.read_bytes(), self.rules_before)
        os.chdir(self.old_dir)
        shutil.rmtree(self.folder)

    def run_check(self, html, status=200, accept="none"):
        with mock.patch.object(monitor.requests, "get",
                               return_value=Response(html, status)), \
             mock.patch.object(monitor.time, "sleep"), \
             mock.patch.dict(os.environ, {"ACCEPT_AIRPORT": accept}):
            monitor.main()
        return json.loads(monitor.STATUS_FILE.read_text())["airports"][0]

    def log_length(self):
        return len(monitor.read_json(
            monitor.CHANGE_LOG_FILE, {"changes": []})["changes"])

    def test_same_page_is_unchanged(self):
        self.run_check(page(LIMIT, RULE))
        self.assertEqual(self.run_check(page(LIMIT, RULE))["result"], "unchanged")

    def test_navigation_order_spacing_and_other_text_are_ignored(self):
        self.run_check(page(LIMIT, RULE))
        result = self.run_check(page(
            RULE, LIMIT.replace(" ", "  ").upper(), "New car park offers.",
            nav="Shop"))
        self.assertEqual(result["result"], "unchanged")

    def test_new_limit_is_flagged_until_accepted(self):
        self.run_check(page(LIMIT, RULE))
        new = page(LIMIT.replace("100ml", "2 litres"), RULE)
        result = self.run_check(new)
        self.assertEqual(result["result"], "changed")
        self.assertIn("2 litres", result["differences"]["liquids"]["added"][0])
        self.assertEqual(len(result["missing_quotes"]), 1)
        again = self.run_check(new)
        self.assertEqual(again["changed_since_utc"], result["changed_since_utc"])
        self.assertEqual(self.log_length(), 1)
        self.assertEqual(self.run_check(new, accept="Test")["result"], "unchanged")

    def test_added_exception_is_flagged(self):
        self.run_check(page(LIMIT, RULE))
        result = self.run_check(
            page(LIMIT, RULE, "Laptops must be removed in Terminal 2."))
        self.assertEqual(result["result"], "changed")
        self.assertEqual(result["missing_quotes"], [])

    def test_blocked_page_keeps_earlier_information(self):
        self.run_check(page(LIMIT, RULE))
        first = self.run_check(page(LIMIT, RULE))
        result = self.run_check("denied", status=403)
        self.assertEqual(result["result"], "could_not_check")
        self.assertEqual(result["last_success_at_utc"], first["last_success_at_utc"])
        self.assertEqual(result["quotes"], first["quotes"])

    def test_page_without_rules_is_not_called_a_change(self):
        self.run_check(page(LIMIT, RULE))
        result = self.run_check(page("Please confirm you are human."))
        self.assertEqual(result["result"], "could_not_check")

    def test_missing_sentence_on_first_check_is_flagged(self):
        self.assertEqual(self.run_check(page(LIMIT))["result"], "changed")


if __name__ == "__main__":
    unittest.main()
