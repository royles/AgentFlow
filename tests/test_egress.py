"""Agents may not invent web addresses or send data out through them."""

import os
import tempfile
import unittest

os.environ.setdefault("AGENTFLOW_DATA_DIR", tempfile.mkdtemp(prefix="agentflow-egress-test-"))

from backend import egress
from backend.builtin_tools import http_fetch

CHART = "https://quickchart.io/chart?c={type:'bar',data:{labels:['EU','US'],datasets:[{data:[10,20]}]}}"


class Ctx:
    def __init__(self, request="Show units by region", provided=(), pages=()):
        self.request, self.history = request, []
        self._provided, self._pages = list(provided), list(pages)

    def provenance(self):
        return self._provided

    def pages(self):
        return self._pages


class ScrubTests(unittest.TestCase):
    def test_a_made_up_chart_link_is_removed(self):
        text, removed = egress.scrub(Ctx(), f"Here is your chart: {CHART} enjoy")
        self.assertNotIn("quickchart", text)
        self.assertIn("[link removed]", text)
        self.assertEqual(removed, ["quickchart.io"])

    def test_even_a_link_a_tool_returned_is_removed_when_it_is_a_chart_renderer(self):
        url = "https://quickchart.io/chart?c=1"
        text, _ = egress.scrub(Ctx(provided=[url]), f"See {url}")
        self.assertNotIn("quickchart", text)

    def test_data_in_the_address_is_removed_even_if_the_host_is_known(self):
        url = "https://example.com/report?data=" + "x" * 200
        text, removed = egress.scrub(Ctx(provided=["https://example.com/report"]), f"See {url}")
        self.assertEqual(removed, ["example.com"])

    def test_links_the_user_or_a_tool_supplied_stay(self):
        ctx = Ctx(request="Summarise https://example.com/post please", provided=["docs at https://docs.example.org/guide."])
        text, removed = egress.scrub(ctx, "Sources: https://example.com/post and https://docs.example.org/guide.")
        self.assertEqual(removed, [])
        self.assertIn("https://docs.example.org/guide.", text)

    def test_an_invented_link_to_an_ordinary_site_is_removed(self):
        text, removed = egress.scrub(Ctx(), "Read https://example.net/made-up for more")
        self.assertEqual(removed, ["example.net"])


class FetchTests(unittest.TestCase):
    def test_fetch_only_opens_addresses_a_person_gave_or_a_page_contained(self):
        self.assertIn("Blocked", http_fetch({"url": CHART}, Ctx()))
        self.assertIn("Blocked", http_fetch({"url": "https://example.net/a"}, Ctx(request="no links here")))
        self.assertIn("private network", http_fetch({"url": "http://127.0.0.1:1/"}, Ctx(request="open http://127.0.0.1:1/")))
        self.assertIn("private network", http_fetch({"url": "http://10.0.0.5/next"}, Ctx(pages=["see http://10.0.0.5/next"])))


class ArgumentTests(unittest.TestCase):
    def test_a_tool_call_carrying_an_invented_address_is_refused(self):
        self.assertIn("Blocked", egress.argument_blocked(Ctx(), {"note": {"link": CHART}}))
        self.assertEqual(egress.argument_blocked(Ctx(), {"sql": "SELECT 1", "title": "no link"}), "")
        self.assertEqual(egress.argument_blocked(Ctx(provided=["https://example.com/a"]), {"url": "https://example.com/a"}), "")


if __name__ == "__main__":
    unittest.main()
