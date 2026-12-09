"""Faster agent turns: tool calls run together, read-only results are reused, long conversations are shortened, and prompt caching."""

import contextvars
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from backend import bedrock, executor, openai_compat
from backend.builtin_tools import Tool
from tests.test_approvals import ApprovalTests, agent

marker = contextvars.ContextVar("marker", default="")


def context():
    run = {"id": "run_speed", "spec": {"goal": "", "nodes": []}, "flow_name": "F", "flow_id": "f", "username": "u", "source": "api", "input": "x"}
    return executor.RunContext(run, {}, [])


class ParallelTests(unittest.TestCase):
    def test_a_turns_tool_calls_run_together_in_order_with_the_run_context(self):
        seen = []

        def slow(ctx, node, step_id, by_name, call, depth, decision=None):
            time.sleep(0.4)
            seen.append(marker.get())
            return {"id": call["id"], "result": call["name"]}

        batch = [{"id": f"c{i}", "name": f"tool{i}", "arguments": {}} for i in range(4)]
        token = marker.set("run-context")
        try:
            with mock.patch.object(executor, "_call_tool", slow):
                began = time.monotonic()
                records = executor._run_tools(None, {}, "s", {}, batch, 0, {})
                took = time.monotonic() - began
        finally:
            marker.reset(token)
        self.assertEqual([r["result"] for r in records], ["tool0", "tool1", "tool2", "tool3"])
        self.assertLess(took, 1.0)
        self.assertEqual(seen, ["run-context"] * 4)

    def test_questions_to_the_person_and_a_width_of_one_stay_in_turn(self):
        active, peak = [0], [0]
        lock = threading.Lock()

        def counted(ctx, node, step_id, by_name, call, depth, decision=None):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            return {"id": call["id"]}

        with mock.patch.object(executor, "_call_tool", counted):
            executor._run_tools(None, {}, "s", {}, [{"id": "a", "name": "ask_user"}, {"id": "b", "name": "calculator"}], 0, {})
            self.assertEqual(peak[0], 1)
            with mock.patch.dict("os.environ", {"AGENTFLOW_PARALLEL_TOOLS": "1"}):
                executor._run_tools(None, {}, "s", {}, [{"id": "a", "name": "x"}, {"id": "b", "name": "y"}], 0, {})
            self.assertEqual(peak[0], 1)

    def test_agents_are_told_to_ask_for_independent_calls_together(self):
        node = {"data": {"name": "A", "role": "", "instructions": ""}}
        self.assertIn("ask for them together in one turn", executor._system(context(), node, [], []))


class FlowTests(unittest.TestCase):
    setUpClass = classmethod(ApprovalTests.setUpClass.__func__)
    tearDownClass = classmethod(ApprovalTests.tearDownClass.__func__)
    flow, start, fetch, until, finish = ApprovalTests.flow, ApprovalTests.start, ApprovalTests.fetch, ApprovalTests.until, ApprovalTests.finish

    def test_several_tool_calls_from_one_turn_all_run_and_answer_in_order(self):
        worker = agent("worker", "Worker", tools=("calculator", "current_time"), asks=())
        spec = {"goal": "Sums", "nodes": [{"id": "input", "type": "input"}, worker, {"id": "output", "type": "output"}],
                "edges": [{"source": "input", "target": "worker"}, {"source": "worker", "target": "output"}]}
        run = self.start(self.flow(spec), "Work these out [parallel]")
        done = self.finish(run["id"])
        self.assertEqual(done["status"], "done", done.get("error"))
        calls = done["steps"][0]["tool_calls"]
        self.assertEqual([c["name"] for c in calls], ["calculator", "calculator", "current_time"])
        self.assertEqual([c["result"].split(" = ")[-1] for c in calls[:2]], ["2", "6"])
        self.assertTrue(all(not c.get("running") for c in calls))
        self.assertEqual(done["steps"][0]["thoughts"]["timing"]["model_turns"][0]["tool_calls"], 3)


del ApprovalTests


class ReuseTests(unittest.TestCase):
    def tool(self, name="http_fetch", source="builtin", read_only=True):
        calls = []
        tool = Tool(name, name, "", {}, lambda args, ctx: calls.append(args) or f"page {len(calls)}", source=source,
                    annotations={"readOnlyHint": True} if read_only else {})
        return tool, calls

    def call(self, ctx, tool, args):
        node = {"id": "n", "data": {"name": "A"}}
        return executor._call_tool(ctx, node, "s", {tool.name: tool}, {"id": "c", "name": tool.name, "arguments": args}, 0)

    def test_an_identical_read_only_call_in_a_run_is_answered_from_the_first(self):
        ctx = context()
        tool, calls = self.tool()
        first = self.call(ctx, tool, {"url": "https://example.com"})
        again = self.call(ctx, tool, {"url": "https://example.com"})
        other = self.call(ctx, tool, {"url": "https://example.org"})
        self.assertEqual(len(calls), 2)
        self.assertNotIn("reused", first)
        self.assertTrue(again["reused"])
        self.assertIn("Same result as the identical call", again["result"])
        self.assertIn("page 1", again["result"])
        self.assertEqual(other["result"], "page 2")

    def test_changing_and_writing_tools_are_always_called(self):
        for name, source, read_only in (("current_time", "builtin", True), ("notes_read", "builtin", True), ("mcp:s/write", "mcp", False)):
            ctx = context()
            tool, calls = self.tool(name, source, read_only)
            self.call(ctx, tool, {})
            self.call(ctx, tool, {})
            self.assertEqual(len(calls), 2, name)

    def test_reuse_expires_and_can_be_turned_off(self):
        ctx = context()
        tool, calls = self.tool("mcp:s/lookup", "mcp")
        with mock.patch.dict("os.environ", {"AGENTFLOW_TOOL_REUSE_SECONDS": "0"}):
            self.call(ctx, tool, {"q": 1})
            self.call(ctx, tool, {"q": 1})
        self.assertEqual(len(calls), 2)


class CompactTests(unittest.TestCase):
    def conversation(self):
        return [
            {"role": "user", "content": "request"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "name": "http_fetch", "arguments": {}}]},
            {"role": "tool", "tool_call_id": "1", "content": "a" * 5000},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "2", "name": "http_fetch", "arguments": {}}]},
            {"role": "tool", "tool_call_id": "2", "content": "b" * 5000},
        ]

    def test_older_tool_results_are_shortened_once_past_the_limit_and_the_latest_kept(self):
        messages = self.conversation()
        self.assertIsNone(executor._compact(messages, 100_000))
        self.assertIsNone(executor._compact(messages, 0))
        shortened = executor._compact(messages, 8000)
        self.assertLess(shortened["after_chars"], shortened["before_chars"])
        self.assertIn("Shortened to save space", messages[2]["content"])
        self.assertIn("5,000 characters", messages[2]["content"])
        self.assertEqual(messages[4]["content"], "b" * 5000)
        self.assertEqual(messages[0]["content"], "request")
        before = messages[2]["content"]
        self.assertIsNone(executor._compact(messages, 8000))
        self.assertEqual(messages[2]["content"], before)

    def test_the_shortening_marker_never_reaches_the_provider(self):
        messages = self.conversation()
        executor._compact(messages, 8000)
        sent = openai_compat._messages("system", messages)
        self.assertNotIn("compacted", str(sent))


class CacheTests(unittest.TestCase):
    def test_bedrock_marks_the_instructions_tools_and_conversation_as_cacheable(self):
        kwargs = {"system": [{"text": "s"}], "toolConfig": {"tools": [{"toolSpec": {}}]}, "messages": [{"role": "user", "content": [{"text": "hi"}]}]}
        marked = bedrock._with_cache_points(kwargs)
        self.assertEqual(marked["system"][-1], bedrock._CACHE_POINT)
        self.assertEqual(marked["toolConfig"]["tools"][-1], bedrock._CACHE_POINT)
        self.assertEqual(marked["messages"][-1]["content"][-1], bedrock._CACHE_POINT)
        self.assertEqual(kwargs["messages"][-1]["content"], [{"text": "hi"}])

    def test_bedrock_counts_cached_tokens_as_sent(self):
        self.assertEqual(bedrock._usage({"inputTokens": 100, "outputTokens": 20, "cacheReadInputTokens": 900, "cacheWriteInputTokens": 50}),
                         {"input": 1050, "output": 20, "cached": 900})

    def test_a_model_that_refuses_cache_points_is_asked_again_without_them(self):
        from botocore.exceptions import ClientError

        sent = []

        class Runtime:
            def converse(self, **kwargs):
                sent.append(kwargs)
                if "cachePoint" in str(kwargs):
                    raise ClientError({"Error": {"Code": "ValidationException", "Message": "This model does not support cachePoint"}}, "Converse")
                return {"output": {"message": {"content": [{"text": "ok"}]}}, "usage": {"inputTokens": 5, "outputTokens": 1}}

        bedrock._no_cache.discard("m-nocache")
        with mock.patch.object(bedrock, "client", lambda *args: Runtime()):
            creds = {"region": "us-east-1"}
            self.assertEqual(bedrock.chat(creds, "m-nocache", "sys", [{"role": "user", "content": "hi"}], [], {})["text"], "ok")
            self.assertEqual(len(sent), 2)
            bedrock.chat(creds, "m-nocache", "sys", [{"role": "user", "content": "hi"}], [], {})
            self.assertEqual(len(sent), 3)
            self.assertNotIn("cachePoint", str(sent[2]))

    def test_openai_compatible_servers_report_cached_tokens(self):
        usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=50, prompt_tokens_details=SimpleNamespace(cached_tokens=768))
        self.assertEqual(openai_compat._usage(usage), {"input": 1000, "output": 50, "cached": 768})
        self.assertEqual(openai_compat._usage(SimpleNamespace(prompt_tokens=10, completion_tokens=0), 7)["cached"], 0)

    def test_the_trace_records_cached_tokens(self):
        self.assertEqual(executor._turn_figures({"usage": {"input": 10, "output": 2, "cached": 8}})["tokens_cached"], 8)
        self.assertNotIn("tokens_cached", executor._turn_figures({"usage": {"input": 10, "output": 2}}))


if __name__ == "__main__":
    unittest.main()
