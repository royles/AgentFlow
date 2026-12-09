"""The web_search tool and where its SerpApi key is kept."""

import json
import os
import unittest
from unittest import mock

import httpx

from backend import builtin_tools, egress, search_settings
from backend.builtin_tools import web_search
from tests import fake_openai
from tests.helpers import Server, shared_app_server
from tests.test_approvals import ApprovalTests, agent
from tests.test_agentflow import login, make_user

KEY = "serp-secret-key-123"
REPLY = {
    "organic_results": [
        {"position": 1, "title": "AgentFlow docs", "link": "https://example.com/docs", "snippet": "How  to\nrun flows", "date": "2026"},
        {"position": 2, "title": "No link"},
    ],
    "answer_box": {"answer": "42"},
}


def serving(handler):
    return mock.patch.object(builtin_tools, "_transport", httpx.MockTransport(handler))


class ToolTests(unittest.TestCase):
    def setUp(self):
        search_settings.save_update({"clear": True})
        os.environ.pop("AGENTFLOW_SERPAPI_KEY", None)

    def tearDown(self):
        search_settings.save_update({"clear": True})

    def test_it_says_when_no_key_is_set(self):
        self.assertIn("not set up", web_search({"query": "x"}))

    def test_results_are_compact_and_the_key_goes_only_to_serpapi(self):
        search_settings.save_update({"api_key": KEY})
        seen = []

        def handler(request):
            seen.append(request.url)
            return httpx.Response(200, json=REPLY)

        with serving(handler):
            result = json.loads(web_search({"query": "agentflow", "num": 3, "country": "GB"}))
        self.assertEqual(seen[0].host, "serpapi.com")
        self.assertEqual(seen[0].params["q"], "agentflow")
        self.assertEqual(seen[0].params["api_key"], KEY)
        self.assertEqual(seen[0].params["gl"], "gb")
        self.assertEqual(result["results"], [{"title": "AgentFlow docs", "url": "https://example.com/docs", "snippet": "How to run flows", "date": "2026"}])
        self.assertEqual(result["answer"], "42")
        self.assertNotIn(KEY, json.dumps(result))

    def test_personal_and_secret_details_are_never_sent(self):
        search_settings.save_update({"api_key": KEY})
        sent = []

        def handler(request):
            sent.append(request)
            return httpx.Response(200, json=REPLY)

        refused = [
            "contact jane.doe@example.com about invoices", "call 07700 900123 today", "card 4111 1111 1111 1111 limit", "password is hunter2 login",
            "sk-abcdefghijklmnop1234", "server at 10.1.2.3 down", "AB 12 34 56 C benefits", "123-45-6789 record", "token 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
            "ghp_abcdefghijklmnopqrstuvwx", f"what is {KEY}", "https://user:pass@host.example/x",
        ]
        with serving(handler):
            for text in refused:
                self.assertIn("not sent", web_search({"query": text}).lower(), text)
            self.assertEqual(sent, [])
            for fine in ("weather in London on 2026-12-08", "population of France 2024", "python 3.12 release notes", "world cup winners 2014 2018 2022",
                         "python 3.12.1.0 release", "supercalifragilistic-expialidocious-2024-update-notes-here"):
                self.assertNotIn("Error", web_search({"query": fine}), fine)

    def test_saved_model_and_mail_secrets_are_never_sent(self):
        from backend import model_settings

        model_settings.save_update({"openai": {"api_key": "sk-model-secret-value"}})
        search_settings.save_update({"api_key": KEY})
        with serving(lambda request: httpx.Response(200, json=REPLY)):
            self.assertIn("not sent", web_search({"query": "tell me about sk-model-secret-value"}).lower())
        model_settings.save_update({"clear": ["openai.api_key"]})

    def test_searches_are_capped_per_run_and_repeats_are_free(self):
        search_settings.save_update({"api_key": KEY})
        builtin_tools._searched.clear()
        builtin_tools._recent.clear()
        calls = []

        class Run:
            searches = 0

        def handler(request):
            calls.append(1)
            return httpx.Response(200, json=REPLY)

        run = Run()
        with serving(handler), mock.patch.dict(os.environ, {"AGENTFLOW_SEARCH_MAX_PER_RUN": "2"}):
            web_search({"query": "first"}, run)
            web_search({"query": "First "}, run)
            web_search({"query": "second"}, run)
            self.assertEqual(len(calls), 2)
            self.assertIn("already made", web_search({"query": "third"}, run))
            self.assertEqual(len(calls), 2)
            self.assertNotIn("Error", web_search({"query": "second"}, run))

    def test_the_hourly_limit_applies_to_everyone(self):
        search_settings.save_update({"api_key": KEY})
        builtin_tools._searched.clear()
        builtin_tools._recent.clear()
        with serving(lambda request: httpx.Response(200, json=REPLY)), mock.patch.dict(os.environ, {"AGENTFLOW_SEARCH_MAX_PER_HOUR": "1"}):
            self.assertNotIn("Error", web_search({"query": "one"}))
            self.assertIn("an hour", web_search({"query": "two"}))

    def test_the_key_is_kept_out_of_the_logs(self):
        search_settings.save_update({"api_key": KEY})
        with self.assertLogs("httpx", level="INFO") as logged:
            with mock.patch.object(builtin_tools, "_transport", None):
                try:
                    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=REPLY))) as client:
                        client.get(f"{builtin_tools.SERPAPI_URL}?q=x&api_key={KEY}")
                except Exception:
                    pass
        self.assertTrue(logged.output)
        self.assertNotIn(KEY, "\n".join(logged.output))

    def test_the_key_never_appears_in_an_error(self):
        search_settings.save_update({"api_key": KEY})

        def broken(request):
            raise httpx.ConnectError(f"cannot reach {request.url}")

        with serving(broken):
            self.assertNotIn(KEY, web_search({"query": "x"}))
        with serving(lambda request: httpx.Response(200, json={"error": f"Something failed for {KEY}"})):
            self.assertNotIn(KEY, web_search({"query": "x"}))
        with serving(lambda request: httpx.Response(401, json={"error": "Invalid API key."})):
            self.assertIn("refused the key", web_search({"query": "x"}))
        with serving(lambda request: httpx.Response(200, json={"search_metadata": {}, "error": "Google hasn't returned any results for this query."})):
            self.assertIn("Google", web_search({"query": "x"}))

    def test_an_environment_key_works_and_a_saved_key_wins(self):
        with mock.patch.dict(os.environ, {"AGENTFLOW_SERPAPI_KEY": "from-env"}):
            self.assertEqual(search_settings.public(), {"api_key_set": True, "source": "environment"})
            search_settings.save_update({"api_key": KEY})
            self.assertEqual(search_settings.api_key(), KEY)
            self.assertEqual(search_settings.public()["source"], "saved")

    def test_it_is_offered_to_agents_and_its_addresses_may_be_opened(self):
        self.assertIn("web_search", builtin_tools.BUILTINS)

        class Context:
            request = "find docs"
            history = []

            def pages(self):
                return ['{"results": [{"url": "https://example.com/docs"}]}']

        self.assertEqual(egress.fetch_blocked(Context(), "https://example.com/docs"), "")
        self.assertIn("Blocked", egress.fetch_blocked(Context(), "https://other.example/x"))


class ConfirmationTests(unittest.TestCase):
    tool = builtin_tools.BUILTINS["web_search"]
    node = {"id": "n", "data": {"name": "Researcher", "approval": {"tools": []}}}

    def test_it_always_asks_and_no_standing_permission_is_offered(self):
        from backend import approvals

        self.assertTrue(approvals.needs_approval(self.node, self.tool))
        self.assertEqual(approvals.grant_scopes("external", self.tool), [])
        self.assertTrue(approvals.grant_scopes("external", builtin_tools.BUILTINS["http_fetch"]))

    def test_the_person_is_shown_the_exact_words_sent(self):
        from backend import approvals

        summary = approvals.describe(self.tool, {"query": "  best   tide\ntimes  Dover ", "num": 3}, self.node, None)
        self.assertIn("\u201cbest tide times Dover\u201d", summary)
        self.assertIn("SerpApi", summary)
        long = approvals.describe(self.tool, {"query": "x" * 500}, self.node, None)
        self.assertIn("x" * builtin_tools.MAX_QUERY + "\u201d", long)
        self.assertNotIn("x" * (builtin_tools.MAX_QUERY + 1), long)

    def test_a_refused_query_is_not_put_to_the_person(self):
        self.assertTrue(self.tool.screen({"query": "mail jane@example.com"}))
        self.assertFalse(self.tool.screen({"query": "tide times in Dover"}))


class FlowTests(unittest.TestCase):
    """A real run: the search waits for a person, shows the exact words, and goes out only when accepted."""

    setUpClass = classmethod(ApprovalTests.setUpClass.__func__)
    tearDownClass = classmethod(ApprovalTests.tearDownClass.__func__)
    flow, start, fetch, until, waiting, decide, finish = (ApprovalTests.flow, ApprovalTests.start, ApprovalTests.fetch, ApprovalTests.until,
                                                           ApprovalTests.waiting, ApprovalTests.decide, ApprovalTests.finish)

    def setUp(self):
        fake_openai.judge_replies.clear()
        search_settings.save_update({"api_key": KEY})
        builtin_tools._searched.clear()
        builtin_tools._recent.clear()
        self.calls = []

        def handler(request):
            self.calls.append(request.url.params["q"])
            return httpx.Response(200, json=REPLY)

        patcher = mock.patch.object(builtin_tools, "_transport", httpx.MockTransport(handler))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: search_settings.save_update({"clear": True}))

    def spec(self):
        researcher = agent("researcher", "Researcher", tools=("web_search",), asks=())
        return {"goal": "Find things", "nodes": [{"id": "input", "type": "input"}, researcher, {"id": "output", "type": "output"}],
                "edges": [{"source": "input", "target": "researcher"}, {"source": "researcher", "target": "output"}]}

    def test_it_asks_even_when_the_agent_is_not_set_to_ask_and_shows_the_words(self):
        run = self.start(self.flow(self.spec()), "Find out [search: tide times Dover]")
        [ask] = self.waiting(run["id"])
        self.assertEqual(ask["tool"]["ref"], "web_search")
        self.assertEqual(ask["arguments"]["query"], "tide times Dover")
        self.assertIn("\u201ctide times Dover\u201d", ask["summary"])
        self.assertEqual(ask["grant_scopes"], [])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.decide(ask["id"], "always_accept", scope="tool").status_code, 400)
        self.assertEqual(self.decide(ask["id"], "accept").status_code, 200)
        self.assertEqual(self.finish(run["id"])["status"], "done")
        self.assertEqual(self.calls, ["tide times Dover"])

    def test_a_rejected_search_is_never_sent(self):
        run = self.start(self.flow(self.spec()), "Find out [search: tide times Dover]")
        [ask] = self.waiting(run["id"])
        self.decide(ask["id"], "reject")
        self.finish(run["id"])
        self.assertEqual(self.calls, [])

    def test_an_edited_search_is_what_goes_out(self):
        run = self.start(self.flow(self.spec()), "Find out [search: tide times Dover]")
        [ask] = self.waiting(run["id"])
        self.assertEqual(self.decide(ask["id"], "review", edits={"query": "Dover tides"}).status_code, 200)
        self.finish(run["id"])
        self.assertEqual(self.calls, ["Dover tides"])

    def test_a_query_with_personal_details_is_refused_without_asking(self):
        run = self.start(self.flow(self.spec()), "Find out [search: invoices for jane@example.com]")
        done = self.finish(run["id"])
        self.assertEqual(done["pending_approvals"], [])
        self.assertEqual(self.calls, [])
        self.assertIn("not sent", done["steps"][0]["tool_calls"][0]["result"].lower())


del ApprovalTests


class SettingsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = shared_app_server()
        make_user("search-admin", ["admin", "ux", "api"])
        make_user("search-user", ["ux", "api"])
        cls.admin = login(cls.app.url, "search-admin")
        cls.user = login(cls.app.url, "search-user")

    @classmethod
    def tearDownClass(cls):
        search_settings.save_update({"clear": True})
        cls.admin.close()
        cls.user.close()

    def test_only_an_admin_sets_the_key_and_it_never_comes_back(self):
        self.assertEqual(self.user.get("/api/search/settings").status_code, 403)
        self.assertEqual(self.user.put("/api/search/settings", json={"api_key": KEY}).status_code, 403)
        self.assertEqual(self.admin.get("/api/search/settings").json(), {"api_key_set": False, "source": "none"})
        saved = self.admin.put("/api/search/settings", json={"api_key": KEY})
        self.assertEqual(saved.json(), {"api_key_set": True, "source": "saved"})
        self.assertNotIn(KEY, saved.text)
        self.assertNotIn(KEY, self.admin.get("/api/search/settings").text)
        self.assertEqual(self.admin.put("/api/search/settings", json={"api_key": ""}).json()["api_key_set"], True)
        self.assertEqual(self.admin.put("/api/search/settings", json={"api_key": "has space"}).status_code, 400)
        self.assertEqual(self.admin.put("/api/search/settings", json={"clear": True}).json(), {"api_key_set": False, "source": "none"})

    def test_the_key_file_is_private(self):
        search_settings.save_update({"api_key": KEY})
        self.assertEqual(search_settings._path().stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
