#!/usr/bin/env python3
"""Unit tests: token count, handoff detection, the Stop decision, the hook outputs, and the clear job.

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


RULE = "\x1b[0m\x1b[38;2;136;136;136m" + "\u2500" * 40 + "\x1b[0m"


def screen(typed="", footer="bypass permissions on"):
    """A Claude pane, laid out as `herdr pane read --source visible --ansi` returns it."""
    return "\n".join(["\u276f earlier prompt", "", "\u23fa a reply", RULE,
                      "\x1b[0m\x1b[38;2;153;153;153m\u276f\xa0\x1b[0m" + typed, RULE, "  " + footer])


EXIT_DIALOG = "\n".join([
    "\u276f earlier prompt", "Background work is running", "The following will stop when you exit:",
    "shell \u00b7 sleep 300", "\u276f 1. Exit and stop tasks", "  2. Move to background and exit",
    "Enter to confirm \u00b7 Esc to cancel"])


class InputEmpty(unittest.TestCase):
    # Captured from a real pane with `herdr pane read --source visible --ansi`.
    EMPTY = "\u276f\xa0\x1b[0m\x1b[2mTry \"edit <filepath> to\u2026\"\x1b[0m\r"
    TYPED = "\u276f\xa0typed draft\r"

    def test_placeholder_counts_as_empty(self):
        self.assertTrue(ar.input_empty("\u276f earlier prompt\n" + self.EMPTY))

    def test_typed_text(self):
        self.assertFalse(ar.input_empty(self.TYPED))
        self.assertFalse(ar.input_empty(screen("/exit")))

    def test_only_the_last_prompt_line_counts(self):
        self.assertTrue(ar.input_empty(self.TYPED + "\nreply\n" + self.EMPTY))

    def test_empty_box_with_footer(self):
        self.assertTrue(ar.input_empty(screen()))

    def test_draft_whose_first_line_is_blank(self):
        self.assertFalse(ar.input_empty(screen("\n  second line")))

    def test_exit_dialog(self):
        self.assertFalse(ar.input_empty(EXIT_DIALOG))

    def test_ctrl_c_exit_prompt_under_an_empty_box(self):
        self.assertFalse(ar.input_empty(screen(footer="Press Ctrl-C again to exit")))

    def test_no_input_box_on_screen(self):
        self.assertFalse(ar.input_empty("Continue? (y/n)"))
        self.assertFalse(ar.input_empty(""))


class FakePane:
    """Stands in for the herdr CLI. Like Claude, it queues a /clear sent while busy until the turn ends.
    `busy_for` is how many seconds (counted through time.sleep) the agent stays busy after the first /clear."""

    def __init__(self, sid="old", screens=(), busy_for=0, swallow=False):
        self.sid, self.screens, self.busy_for, self.swallow = sid, list(screens), busy_for, swallow
        self.sent, self.clears, self.queued, self.now = [], 0, 0, 0.0

    def run_clears(self, n):
        for _ in range(n):
            self.clears += 1
            self.sid = "new%d" % self.clears

    def sleep(self, seconds):
        self.now += seconds
        if self.queued and self.now >= self.busy_for:
            self.run_clears(self.queued)
            self.queued = 0

    def herdr(self, *args, timeout=None):
        if args[:2] == ("agent", "get"):
            status = "working" if self.queued else "idle"
            return 0, json.dumps({"result": {"agent": {"agent_session": {"value": self.sid}, "agent_status": status}}})
        if args[:2] == ("pane", "read"):
            return 0, self.screens.pop(0) if len(self.screens) > 1 else (self.screens or [screen()])[0]
        if args[:2] == ("agent", "prompt"):
            self.sent.append(args[3])
            if args[3] == "/clear" and not self.swallow:
                if self.now < self.busy_for:
                    self.queued += 1
                else:
                    self.run_clears(1)
        return 0, ""


class ClearJob(unittest.TestCase):
    def setUp(self):
        self.log = Path(ar.path("log"))
        self.log.write_text("")

    def clear(self, pane, sid="old"):
        with mock.patch.object(ar, "herdr", pane.herdr), mock.patch.object(ar.time, "sleep", pane.sleep):
            ar.clear("w3:p1", sid)
        return self.log.read_text()

    def test_clears_and_continues(self):
        pane = FakePane()
        self.assertIn(" cleared ", self.clear(pane))
        self.assertEqual(pane.sent, ["/clear", ar.CONTINUE])

    def test_second_job_after_the_clear_does_nothing(self):
        pane = FakePane()
        self.clear(pane)
        log = self.clear(pane)
        self.assertEqual(pane.sent, ["/clear", ar.CONTINUE])
        self.assertEqual(log.count(" cleared "), 1)
        self.assertIn("clear-skipped", log)

    def test_second_job_while_the_first_runs_does_nothing(self):
        pane, second = FakePane(), FakePane()
        sleep = pane.sleep

        def start_second(seconds):
            pane.sleep = sleep
            self.clear(second)
            sleep(seconds)
        pane.sleep = start_second
        with mock.patch.object(ar, "herdr", pane.herdr), \
                mock.patch.object(ar.time, "sleep", lambda s: pane.sleep(s)):
            ar.clear("w3:p1", "old")
        self.assertEqual(second.sent, [])
        self.assertEqual(pane.sent, ["/clear", ar.CONTINUE])
        self.assertIn("already running", self.log.read_text())

    def test_queued_clear_is_waited_for_not_repeated(self):
        pane = FakePane(busy_for=250)
        log = self.clear(pane)
        self.assertEqual(pane.sent, ["/clear", ar.CONTINUE])
        self.assertEqual(pane.clears, 1)
        self.assertIn("clear-queued", log)
        self.assertIn(" cleared ", log)
        self.assertNotIn("clear-failed", log)

    def test_waits_for_a_prompt_or_draft_to_go_away(self):
        for blocker in (EXIT_DIALOG, screen("/exit"), screen(footer="Press Ctrl-C again to exit"), "Continue? (y/n)"):
            pane = FakePane(screens=[blocker, blocker, screen()])
            sent_when = []
            herdr = pane.herdr
            pane.herdr = lambda *a, **k: (a[1] == "prompt" and sent_when.append(len(pane.screens))) or herdr(*a, **k)
            self.clear(pane)
            self.assertEqual(pane.sent, ["/clear", ar.CONTINUE])
            self.assertEqual(sent_when[0], 1, "sent /clear while the screen still showed: " + blocker)

    def test_never_sends_while_a_prompt_stays(self):
        for blocker in (EXIT_DIALOG, screen("/exit")):
            pane = FakePane(screens=[blocker])
            log = self.clear(pane)
            self.assertEqual(pane.sent, [])
            self.assertIn("not ready for input for 30 minutes", log)
            self.assertGreaterEqual(pane.now, 1800)

    def test_waits_for_a_newer_handoff_in_progress(self):
        state = ar.path("sessions", "old.json")
        ar.save(state, {"asked": True})
        self.addCleanup(os.remove, state)
        pane = FakePane()
        self.clear(pane)
        self.assertEqual(pane.sent, [])

    def test_waits_while_the_footer_shows_a_running_turn(self):
        pane = FakePane(screens=[screen(footer="esc to interrupt")])
        self.clear(pane)
        self.assertEqual(pane.sent, [])

    def test_failure_log_has_the_screen(self):
        pane = FakePane(screens=[screen(), screen(), EXIT_DIALOG], swallow=True)
        log = self.clear(pane)
        self.assertEqual(pane.sent, ["/clear"])
        failed = [l for l in log.splitlines() if "clear-failed" in l]
        self.assertEqual(len(failed), 1)
        self.assertIn("session id did not change", failed[0])
        self.assertIn("1. Exit and stop tasks", failed[0])
        self.assertLess(len(failed[0]), 700)

    def test_missing_herdr_is_an_error_not_a_crash(self):
        with mock.patch.object(ar.subprocess, "run", side_effect=FileNotFoundError("herdr")):
            self.assertEqual(ar.agent_state("w3:p1"), (None, None))


class RefreshCommand(unittest.TestCase):
    def test_command_carries_the_same_spec(self):
        text = (HERE.parent / "commands" / "refresh.md").read_text()
        self.assertIn(ar.HANDOFF_SPEC, text)


if __name__ == "__main__":
    unittest.main()
