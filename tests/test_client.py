"""Offline tests: the real runtime, bridge, shim and hook script against
tests/fake_agy.py (no agy, no network).

Run (repo root): python -m unittest -v tests.test_client
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "agy_acp"
sys.path.insert(0, str(PLUGIN))

import client as C  # noqa: E402
from runtime import AgyError, AgyRuntime  # noqa: E402

FAKE = Path(__file__).resolve().parent / "fake_agy.py"


def tool(name, desc="a tool"):
    return {"type": "function", "function": {"name": name, "description": desc,
                                             "parameters": {"type": "object", "properties": {}}}}


def assistant_with(completion):
    msg = completion.choices[0].message
    return {"role": "assistant", "content": msg.content,
            "tool_calls": [{"id": tc.id, "type": "function",
                            "function": {"name": tc.function.name,
                                         "arguments": tc.function.arguments}}
                           for tc in msg.tool_calls or []]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        self.prompt_log = self.home / "prompts.jsonl"
        env = {"FAKE_AGY_HOME": str(self.home), "FAKE_AGY_LOG": str(self.prompt_log)}
        self.created = []

        def factory(**kw):
            rt = AgyRuntime(agy_path=[sys.executable, str(FAKE)], home=self.home,
                            extra_env=env, **kw)
            self.created.append(rt)
            return rt

        self.engine = C.Engine("oauth", runtime_factory=factory)
        self.client = C.HermesAgyClient(engine=self.engine)

    def tearDown(self):
        self.engine.close()
        self.tmp.cleanup()

    def create(self, messages, tools=None, sid="s1", **kw):
        return self.client.chat.completions.create(
            model="fake-pro", messages=messages, tools=tools, _hagy_session_id=sid,
            timeout=20, **kw)

    def prompts(self):
        if not self.prompt_log.is_file():
            return []
        return [json.loads(l) for l in self.prompt_log.read_text(encoding="utf-8").splitlines()]


class TestChat(Base):
    def test_first_turn_is_flattened_with_the_system_prompt(self):
        r = self.create([{"role": "system", "content": "Be terse."},
                         {"role": "user", "content": "hello"}])
        self.assertEqual(r.choices[0].message.content, "ECHO: hello")
        self.assertEqual(r.choices[0].finish_reason, "stop")
        p = self.prompts()
        self.assertEqual(len(p), 1)
        self.assertIn("Be terse.", p[0]["text"])
        self.assertIn("# Current user message", p[0]["text"])

    def test_follow_up_sends_only_the_new_message(self):
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "one"}]
        r1 = self.create(msgs)
        msgs += [assistant_with(r1), {"role": "user", "content": "two"}]
        r2 = self.create(msgs)
        self.assertEqual(r2.choices[0].message.content, "ECHO: two")
        p = self.prompts()
        self.assertEqual([x["text"] for x in p][1], "two")
        self.assertEqual(p[0]["sid"], p[1]["sid"])

    def test_edited_history_opens_a_new_session(self):
        r1 = self.create([{"role": "user", "content": "one"}])
        self.create([{"role": "user", "content": "ONE (edited)"}, assistant_with(r1),
                     {"role": "user", "content": "two"}])
        p = self.prompts()
        self.assertNotEqual(p[0]["sid"], p[1]["sid"])
        self.assertIn("ONE (edited)", p[1]["text"])
        self.assertIn("# Conversation so far", p[1]["text"])

    def test_stream_returns_chunks(self):
        chunks = list(self.create([{"role": "user", "content": "hi"}], stream=True))
        text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
        self.assertEqual(text, "ECHO: hi")
        self.assertEqual([c.choices[0].finish_reason for c in chunks if c.choices][-1], "stop")
        self.assertGreater(chunks[-1].usage.prompt_tokens, 0)

    def test_stream_tool_calls_then_continue(self):
        tools = [tool("add")]
        msgs = [{"role": "user", "content": 'CALL add {"a": 1}'}]
        chunks = list(self.create(msgs, tools, stream=True))
        final = [c for c in chunks if c.choices][-1].choices[0]
        self.assertEqual(final.finish_reason, "tool_calls")
        tc = final.delta.tool_calls[0]
        msgs += [{"role": "assistant", "content": "", "tool_calls": [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.function.name, "arguments": tc.function.arguments}}]},
                 {"role": "tool", "tool_call_id": tc.id, "content": "1"}]
        r = self.create(msgs, tools)
        self.assertEqual(r.choices[0].message.content.strip(), "RESULT add: 1")

    def test_abandoned_stream_frees_the_conversation(self):
        msgs = [{"role": "user", "content": "one"}]
        s = self.create(msgs, stream=True)
        next(iter(s))
        s.close()
        r = self.create(msgs + [{"role": "assistant", "content": "x"},
                                {"role": "user", "content": "two"}])
        self.assertEqual(r.choices[0].message.content, "ECHO: two")
        p = self.prompts()                 # the abandoned turn's session is not reused
        self.assertNotEqual(p[0]["sid"], p[1]["sid"])
        self.assertIn("# Conversation so far", p[1]["text"])

    def test_failed_turn_is_not_continued(self):
        msgs = [{"role": "user", "content": "one"}]
        self.create(msgs)
        conv = self.engine.convs["hermes:s1"]
        conv.broken = True                 # as after a timeout or an agy error
        self.create(msgs + [{"role": "assistant", "content": "x"},
                            {"role": "user", "content": "two"}])
        p = self.prompts()
        self.assertNotEqual(p[0]["sid"], p[1]["sid"])

    def test_usage_reported(self):
        r = self.create([{"role": "user", "content": "hi"}])
        self.assertGreater(r.usage.prompt_tokens, 0)

    def test_image_blocks_forwarded(self):
        self.create([{"role": "user", "content": [
            {"type": "text", "text": "what is this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]}])
        self.assertEqual(self.prompts()[0]["images"], 1)


class TestTools(Base):
    def test_tool_round_trip_continues_the_same_agy_turn(self):
        tools = [tool("add")]
        msgs = [{"role": "user", "content": 'CALL add {"a": 1, "b": 2}'}]
        r1 = self.create(msgs, tools)
        tc = r1.choices[0].message.tool_calls
        self.assertEqual(r1.choices[0].finish_reason, "tool_calls")
        self.assertEqual([t.function.name for t in tc], ["add"])
        self.assertEqual(json.loads(tc[0].function.arguments), {"a": 1, "b": 2})
        self.assertTrue(tc[0].id.startswith("hagy_"))
        msgs += [assistant_with(r1), {"role": "tool", "tool_call_id": tc[0].id, "content": "3"}]
        r2 = self.create(msgs, tools)
        self.assertEqual(r2.choices[0].message.content.strip(), "RESULT add: 3")
        self.assertEqual(len(self.prompts()), 1)          # nothing re-sent

    def test_parallel_calls_come_back_together(self):
        tools = [tool("a"), tool("b")]
        msgs = [{"role": "user", "content": "CALL a {}\nCALL b {}"}]
        r1 = self.create(msgs, tools)
        names = sorted(t.function.name for t in r1.choices[0].message.tool_calls)
        self.assertEqual(names, ["a", "b"])

    def test_call_without_result_gets_an_error(self):
        tools = [tool("a"), tool("b")]
        msgs = [{"role": "user", "content": "CALL a {}\nCALL b {}"}]
        r1 = self.create(msgs, tools)
        tcs = {t.function.name: t.id for t in r1.choices[0].message.tool_calls}
        msgs += [assistant_with(r1), {"role": "tool", "tool_call_id": tcs["a"], "content": "A!"}]
        r2 = self.create(msgs, tools)
        text = r2.choices[0].message.content
        self.assertIn("RESULT a: A!", text)
        self.assertIn("RESULT b: ERROR hermes-agy: Hermes did not run this call", text)

    def test_user_text_with_tool_results_rides_the_last_result(self):
        tools = [tool("a")]
        msgs = [{"role": "user", "content": "CALL a {}"}]
        r1 = self.create(msgs, tools)
        tid = r1.choices[0].message.tool_calls[0].id
        msgs += [assistant_with(r1), {"role": "tool", "tool_call_id": tid, "content": "ok"},
                 {"role": "user", "content": "also check b"}]
        r2 = self.create(msgs, tools)
        self.assertIn("also check b", r2.choices[0].message.content)

    def test_retry_of_the_same_request_opens_a_new_session(self):
        tools = [tool("a")]
        msgs = [{"role": "user", "content": "CALL a {}"}]
        self.create(msgs, tools)
        r2 = self.create(msgs, tools)          # Hermes retried after an error
        self.assertEqual(r2.choices[0].finish_reason, "tool_calls")
        p = self.prompts()
        self.assertEqual(len(p), 2)
        self.assertNotEqual(p[0]["sid"], p[1]["sid"])

    def test_new_tool_name_restarts_agy_when_idle(self):
        self.create([{"role": "user", "content": "hi"}], [tool("a")])
        r = self.create([{"role": "user", "content": "CALL b {}"}], [tool("a"), tool("b")], sid="s2")
        self.assertEqual(len(self.created), 2)
        self.assertEqual(r.choices[0].message.tool_calls[0].function.name, "b")

    def test_tool_offered_later_with_the_same_names_needs_no_restart(self):
        self.create([{"role": "user", "content": "hi"}], [tool("a", "v1")])
        r = self.create([{"role": "user", "content": "CALL a {}"}], [tool("a", "v2")], sid="s2")
        self.assertEqual(len(self.created), 1)
        self.assertEqual(r.choices[0].message.tool_calls[0].function.name, "a")

    def test_tool_from_another_conversation_is_refused(self):
        self.create([{"role": "user", "content": "hi"}], [tool("a"), tool("secret")], sid="other")
        r = self.create([{"role": "user", "content": "CALL secret {}"}], [tool("a")], sid="mine")
        self.assertIsNone(r.choices[0].message.tool_calls)
        self.assertIn("RESULT secret: ERROR hermes-agy: tool secret is not available",
                      r.choices[0].message.content)

    def test_two_conversations_at_once(self):
        import threading
        tools = [tool("a")]
        out = {}

        def run(sid):
            out[sid] = self.create([{"role": "user", "content": "CALL a {}"}], tools, sid=sid)

        self.create([{"role": "user", "content": "warm up"}], tools, sid="w")
        ts = [threading.Thread(target=run, args=(s,)) for s in ("x", "y")]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        for sid in ("x", "y"):
            m = out[sid]
            msgs = [{"role": "user", "content": "CALL a {}"}, assistant_with(m),
                    {"role": "tool", "tool_call_id": m.choices[0].message.tool_calls[0].id,
                     "content": f"for {sid}"}]
            r = self.create(msgs, tools, sid=sid)
            self.assertIn(f"RESULT a: for {sid}", r.choices[0].message.content)


class TestSafety(Base):
    def test_missing_agent_refuses(self):
        rt = AgyRuntime(agy_path=[sys.executable, str(FAKE)], home=self.home,
                        extra_env={"FAKE_AGY_HOME": str(self.home)})
        try:
            (rt.gemini_home / "agents" / "hermes-agy.md").unlink()
            with self.assertRaises(AgyError):
                rt.open_session()
        finally:
            rt.close()

    def test_hook_allows_only_hermes_tools(self):
        hook = PLUGIN / "hagy_hook.py"
        log = self.home / "denied.jsonl"

        def decide(name):
            p = subprocess.run([sys.executable, "-I", str(hook), "mcp_h_", str(log)],
                               input=json.dumps({"toolCall": {"name": name}}),
                               capture_output=True, text=True, encoding="utf-8", timeout=20)
            return json.loads(p.stdout)["decision"]

        self.assertEqual(decide("mcp_h_terminal"), "allow")
        self.assertEqual(decide("read_file"), "deny")
        self.assertEqual(decide("mcp_other_x"), "deny")
        self.assertIn("read_file", log.read_text(encoding="utf-8"))


class TestHelpers(unittest.TestCase):
    def test_start_lock_excludes_a_second_holder(self):
        import runtime as R
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "start.lock"
            with R._StartLock(path):
                with self.assertRaises(AgyError):
                    with R._StartLock(path, wait_s=0.5):
                        pass
            with R._StartLock(path, wait_s=0.5):    # free again
                pass

    def test_file_login_is_shared_into_own_dir(self):
        import runtime as R
        with tempfile.TemporaryDirectory() as d:
            src, own = Path(d) / "src", Path(d) / "own"
            src.mkdir()
            (src / "antigravity-oauth-token").write_text("opaque", encoding="utf-8")
            (own).mkdir()
            (own / "antigravity-oauth-token").write_text("stale", encoding="utf-8")
            done = R._share_login(own, src)
            self.assertEqual(len(done), 1)
            self.assertEqual((own / "antigravity-oauth-token").read_text(encoding="utf-8"), "opaque")
            self.assertEqual(R._share_login(own, src), done if "copy" in done[0] or "hardlink" in done[0]
                             else ["antigravity-oauth-token: linked"])
            self.assertFalse((own / "jetski-standalone-oauth-token").exists())

    def test_normalize_ignores_assistant_text(self):
        a = [{"role": "assistant", "content": "x", "tool_calls": [{"id": "1"}]}]
        b = [{"role": "assistant", "content": "y (tidied)", "tool_calls": [{"id": "1"}]}]
        self.assertEqual(C.normalize(a), C.normalize(b))

    def test_normalize_keeps_one_entry_per_message(self):
        msgs = [{"role": "user", "content": "a"}, {"role": "function", "content": "f"},
                {"role": "assistant", "content": "b"}]
        self.assertEqual(len(C.normalize(msgs)), len(msgs))

    def test_key_prefers_session_id(self):
        self.assertEqual(C.conversation_key([], "abc"), "hermes:abc")
        k1 = C.conversation_key([{"role": "user", "content": "q"}], None)
        self.assertTrue(k1.startswith("anon:"))


if __name__ == "__main__":
    unittest.main()
