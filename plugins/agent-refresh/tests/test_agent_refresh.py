#!/usr/bin/env python3
"""Unit tests: token count, handoff detection, the Stop decision, and the hook outputs.

Run: python3 plugins/agent-refresh/tests/test_agent_refresh.py
"""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
os.environ["AGENT_REFRESH_STATE"] = tempfile.mkdtemp()
os.environ["AGENT_REFRESH_TOKENS"] = "300000"
os.environ["AGENT_REFRESH_BACKOFF"] = "100000"
sys.path.insert(0, str(HERE.parent / "bin"))
import agent_refresh as ar  # noqa: E402


def assistant(text=None, used=None, sidechain=False):
    content = [{"type": "text", "text": text}] if text is not None else [{"type": "tool_use", "name": "Bash"}]
    msg = {"content": content}
    if used is not None:
        msg["usage"] = {"input_tokens": 2, "cache_read_input_tokens": used - 1002,
                        "cache_creation_input_tokens": 1000, "output_tokens": 500}
    return {"type": "assistant", "isSidechain": sidechain, "message": msg}


def transcript(entries):
    f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
    for e in entries:
        f.write(json.dumps(e) + "\n")
    f.close()
    return f.name


class Tokens(unittest.TestCase):
    def test_sums_input_and_cache(self):
        self.assertEqual(ar.tokens_used([assistant("hi", used=350000)]), 350000)

    def test_skips_sidechain(self):
        self.assertEqual(ar.tokens_used([assistant("a", used=200000), assistant("b", used=900000, sidechain=True)]),
                         200000)

    def test_empty(self):
        self.assertEqual(ar.tokens_used([]), 0)


class Handoff(unittest.TestCase):
    def test_marker_first_line(self):
        self.assertEqual(ar.handoff_from("CONTEXT-READY\n- Goal: x"), "- Goal: x")

    def test_marker_in_bold(self):
        self.assertEqual(ar.handoff_from("**CONTEXT-READY**\nGoal: x"), "Goal: x")

    def test_marker_not_first_line(self):
        self.assertIsNone(ar.handoff_from("Sure.\nCONTEXT-READY\nGoal: x"))

    def test_marker_with_empty_body(self):
        self.assertIsNone(ar.handoff_from("CONTEXT-READY\n"))

    def test_last_text_skips_tool_only_turns(self):
        self.assertEqual(ar.last_text([assistant("the reply"), assistant(None)]), "the reply")


class Decide(unittest.TestCase):
    def test_below_threshold(self):
        self.assertEqual(ar.decide(None, 299999, False)[0], None)

    def test_asks_at_threshold(self):
        action, st = ar.decide(None, 300000, False)
        self.assertEqual(action, "ask")
        self.assertTrue(st["asked"])

    def test_gives_up_after_one_ignored_ask(self):
        action, st = ar.decide({"asked": True}, 310000, False)
        self.assertEqual(action, "gave_up")
        self.assertEqual(st, {"asked": False, "next": 410000})

    def test_backoff_holds_until_next(self):
        self.assertIsNone(ar.decide({"next": 410000}, 400000, False)[0])
        self.assertEqual(ar.decide({"next": 410000}, 410000, False)[0], "ask")

    def test_manual_never_asks(self):
        self.assertIsNone(ar.decide(None, 900000, True)[0])


class StopHook(unittest.TestCase):
    def run_stop(self, entries, env, sid="s1", **extra):
        with mock.patch.object(ar.subprocess, "Popen") as popen:
            out = ar.stop({"session_id": sid, "cwd": "/tmp/x", "transcript_path": transcript(entries), **extra}, env)
        return out, popen

    def test_asks_then_gives_up(self):
        env = {"HERDR_PANE_ID": "w1:p1"}
        out, _ = self.run_stop([assistant("done", used=320000)], env, sid="giveup")
        self.assertEqual(out["decision"], "block")
        self.assertIn("320k", out["reason"])
        out, popen = self.run_stop([assistant("I'd rather keep going", used=321000)], env, sid="giveup")
        self.assertIsNone(out)
        popen.assert_not_called()
        out, _ = self.run_stop([assistant("still going", used=330000)], env, sid="giveup")
        self.assertIsNone(out)

    def test_no_pane_no_automatic_ask(self):
        out, _ = self.run_stop([assistant("done", used=900000)], {}, sid="nopane")
        self.assertIsNone(out)

    def test_manual_pane_no_automatic_ask(self):
        out, _ = self.run_stop([assistant("done", used=900000)], {"HERDR_PANE_ID": "w1:p2", "AGENT_REFRESH": "manual"})
        self.assertIsNone(out)

    def test_handoff_saved_and_clear_started(self):
        env = {"HERDR_PANE_ID": "w1:p3", "AGENT_REFRESH": "manual"}
        out, popen = self.run_stop([assistant("CONTEXT-READY\nGoal: ship it", used=50000)], env, sid="hand")
        self.assertIsNone(out)
        args = popen.call_args[0][0]
        self.assertEqual(args[-3:], ["clear", "w1:p3", "hand"])
        saved = ar.load(ar.path("handoffs", "pane-w1_p3.json"))
        self.assertEqual(saved["text"], "Goal: ship it")

    def test_prefers_last_assistant_message_field(self):
        _, popen = self.run_stop([assistant("old text", used=50000)], {"HERDR_PANE_ID": "w1:p4"},
                                   last_assistant_message="CONTEXT-READY\nGoal: from field")
        popen.assert_called_once()

    def test_no_pane_handoff_tells_you_to_clear(self):
        out, popen = self.run_stop([assistant("CONTEXT-READY\nGoal: x", used=50000)], {})
        popen.assert_not_called()
        self.assertIn("/clear", out["systemMessage"])


class SessionStartHook(unittest.TestCase):
    def setUp(self):
        self.p = ar.path("handoffs", "pane-w2_p1.json")
        ar.save(self.p, {"text": "Goal: resume me", "at": time.time()})

    def test_injects_once_on_clear(self):
        env = {"HERDR_PANE_ID": "w2:p1"}
        out = ar.session_start({"source": "clear", "session_id": "n"}, env)
        self.assertIn("Goal: resume me", out["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(ar.session_start({"source": "clear", "session_id": "n"}, env))

    def test_ignores_other_sources(self):
        self.assertIsNone(ar.session_start({"source": "startup"}, {"HERDR_PANE_ID": "w2:p1"}))
        self.assertTrue(os.path.exists(self.p))

    def test_drops_stale(self):
        ar.save(self.p, {"text": "old", "at": time.time() - 7200})
        self.assertIsNone(ar.session_start({"source": "clear"}, {"HERDR_PANE_ID": "w2:p1"}))
        self.assertFalse(os.path.exists(self.p))


class Draft(unittest.TestCase):
    # Captured from a real pane with `herdr pane read --source visible --ansi`.
    EMPTY = "\u276f\xa0\x1b[0m\x1b[2mTry \"edit <filepath> to\u2026\"\x1b[0m\r"
    TYPED = "\u276f\xa0typed draft\r"

    def test_placeholder_is_not_a_draft(self):
        self.assertFalse(ar.has_draft("\u276f earlier prompt\n" + self.EMPTY))

    def test_typed_text_is_a_draft(self):
        self.assertTrue(ar.has_draft(self.TYPED))

    def test_only_the_last_prompt_line_counts(self):
        self.assertFalse(ar.has_draft(self.TYPED + "\nreply\n" + self.EMPTY))

    def test_no_prompt_line(self):
        self.assertFalse(ar.has_draft("Schlepping..."))


class RefreshCommand(unittest.TestCase):
    def test_command_carries_the_same_spec(self):
        text = (HERE.parent / "commands" / "refresh.md").read_text()
        self.assertIn(ar.HANDOFF_SPEC, text)


if __name__ == "__main__":
    unittest.main()
