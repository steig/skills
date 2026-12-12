#!/usr/bin/env python3
"""agent-refresh: a Claude Code agent low on context hands off, gets /clear, and resumes from its handoff.

  agent_refresh.py stop            Stop hook: ask for a handoff past the threshold; save one when it arrives
  agent_refresh.py session-start   SessionStart hook (source=clear): inject the saved handoff once
  agent_refresh.py clear <pane> <session>
                                   detached job: wait for idle, /clear, check the session changed, continue

Settings (env): AGENT_REFRESH=manual (only /refresh, never automatic), AGENT_REFRESH_TOKENS (300000),
AGENT_REFRESH_BACKOFF (100000), AGENT_REFRESH_STATE (~/.local/state/agent-refresh).
"""
import fcntl, hashlib, json, os, re, subprocess, sys, time

TOKENS = int(os.environ.get("AGENT_REFRESH_TOKENS") or 300000)
BACKOFF = int(os.environ.get("AGENT_REFRESH_BACKOFF") or 100000)
STATE = os.environ.get("AGENT_REFRESH_STATE") or os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "agent-refresh")
MAX_AGE = 3600
MARKER = "CONTEXT-READY"
CONTINUE = "Continue from your handoff."

HANDOFF_SPEC = (
    "Start nothing new. Reply with your handoff and nothing else: first line exactly CONTEXT-READY, "
    "then these sections:\n"
    "- Goal: what this work is for\n"
    "- Current step: where it stands\n"
    "- Decisions: each with its reason\n"
    "- Verified: what is confirmed, and how\n"
    "- Waiting on: what waits on whom\n"
    "- Next action: the exact next thing to do\n"
    "- Files touched\n"
    "About 400 words. No recap of the conversation. Do not write it to a file and do not commit: "
    "your reply is saved and given back to you after /clear.")
ASK = "[agent-refresh] Your context holds %dk tokens. " + HANDOFF_SPEC


def log(event, pane="", sid="", detail=""):
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, "log"), "a") as f:
        f.write("%s %s pane=%s session=%s %s\n" % (
            time.strftime("%Y-%m-%dT%H:%M:%S"), event, pane or "-", (sid or "-")[:8], detail))


def tokens_used(entries):
    """Context size at the last main-thread assistant turn: input + cache read + cache creation."""
    for e in reversed(entries):
        if e.get("type") == "assistant" and not e.get("isSidechain"):
            u = (e.get("message") or {}).get("usage")
            if u:
                return sum(u.get(k) or 0 for k in
                           ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return 0


def last_text(entries):
    """Text of the last main-thread assistant message that has any."""
    for e in reversed(entries):
        if e.get("type") == "assistant" and not e.get("isSidechain"):
            content = (e.get("message") or {}).get("content")
            if isinstance(content, str):
                return content
            texts = [c.get("text", "") for c in content or [] if c.get("type") == "text"]
            if any(t.strip() for t in texts):
                return "\n".join(texts)
    return ""


def handoff_from(text):
    """The handoff after a leading CONTEXT-READY line, or None."""
    lines = text.strip().splitlines()
    if lines and lines[0].strip().strip("*`").strip() == MARKER:
        body = "\n".join(lines[1:]).strip()
        return body or None
    return None


def read_transcript(path):
    entries = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return entries


def key_for(pane, cwd):
    if pane:
        return "pane-" + pane.replace(":", "_").replace("/", "_")
    return "cwd-" + hashlib.sha1((cwd or "").encode()).hexdigest()[:12]


def path(*parts):
    p = os.path.join(STATE, *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def load(p):
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save(p, data):
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, p)


def decide(st, used, manual):
    """The pure Stop decision for a turn with no handoff in it.
    Returns (action, new_state); action is 'ask', 'gave_up' or None."""
    st = dict(st or {})
    if st.get("asked"):
        st["asked"] = False
        st["next"] = used + BACKOFF
        return "gave_up", st
    if manual:
        return None, st
    if used >= st.get("next", TOKENS):
        st["asked"] = True
        return "ask", st
    return None, st


def stop(inp, env):
    pane = env.get("HERDR_PANE_ID", "")
    sid = inp.get("session_id", "")
    cwd = inp.get("cwd") or os.getcwd()
    entries = read_transcript(inp.get("transcript_path", ""))
    text = inp.get("last_assistant_message")
    if not isinstance(text, str) or not text:
        text = last_text(entries)
    state_file = path("sessions", sid + ".json")

    handoff = handoff_from(text)
    if handoff:
        save(path("handoffs", key_for(pane, cwd) + ".json"), {"text": handoff, "at": time.time(), "cwd": cwd})
        try:
            os.remove(state_file)
        except OSError:
            pass
        if pane:
            log("saved", pane, sid, "%d chars" % len(handoff))
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "clear", pane, sid],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return None
        log("saved-no-pane", pane, sid, "%d chars" % len(handoff))
        return {"systemMessage": "agent-refresh: handoff saved. Type /clear to continue from it."}

    if not pane:
        return None
    used = tokens_used(entries)
    action, st = decide(load(state_file), used, env.get("AGENT_REFRESH") == "manual")
    save(state_file, st)
    if action == "ask":
        log("asked", pane, sid, "%dk tokens" % (used // 1000))
        return {"decision": "block", "reason": ASK % (used // 1000)}
    if action == "gave_up":
        log("gave-up", pane, sid, "no %s; next ask at %dk" % (MARKER, st["next"] // 1000))
    return None


def session_start(inp, env):
    if inp.get("source") != "clear":
        return None
    pane = env.get("HERDR_PANE_ID", "")
    p = path("handoffs", key_for(pane, inp.get("cwd") or os.getcwd()) + ".json")
    h = load(p)
    if not h:
        return None
    os.remove(p)
    if time.time() - h.get("at", 0) > MAX_AGE:
        log("stale", pane, inp.get("session_id", ""), "handoff dropped")
        return None
    log("injected", pane, inp.get("session_id", ""))
    return {"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": "[agent-refresh] Your handoff from before /clear:\n\n" + h["text"]}}


def herdr(*args, timeout=None):
    try:
        r = subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, r.stdout + r.stderr


def agent_state(pane):
    """(session id, status) of the pane's agent; (None, None) when herdr cannot say."""
    code, out = herdr("agent", "get", pane, timeout=10)
    if code:
        return None, None
    try:
        res = json.loads(out)["result"]
        agent = res.get("agent", res)
        return (agent.get("agent_session") or {}).get("value"), agent.get("agent_status")
    except (ValueError, KeyError, AttributeError):
        return None, None


def read_screen(pane):
    code, out = herdr("pane", "read", pane, "--source", "visible", "--ansi", timeout=10)
    return "" if code else out


DIM = re.compile(r"\x1b\[2m.*?(?:\x1b\[0m|$)")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
RULE = re.compile(r"[\u2500\u2501]{3}")
CONFIRM = re.compile(r"again to exit|enter to confirm|esc to cancel|\by/n\b", re.I)


def plain(line):
    return ANSI.sub("", line).replace("\xa0", " ").strip()


def input_box(screen):
    """(typed text, text below the box), or None when no line starts with \u276f.
    The box runs from the last such line to the rule under it. Claude's placeholder
    suggestion is drawn dim, so dim text does not count as typed."""
    lines = screen.splitlines()
    starts = [i for i, l in enumerate(lines) if plain(l).startswith("\u276f")]
    if not starts:
        return None
    start = starts[-1]
    end = next((i for i in range(start + 1, len(lines)) if RULE.match(plain(lines[i]))), start + 1)
    box = [lines[start].split("\u276f", 1)[1]] + lines[start + 1:end]
    return (" ".join(plain(DIM.sub("", l)) for l in box).strip(),
            "\n".join(plain(l) for l in lines[end:]))


def input_empty(screen):
    """True when an empty input box is on screen and nothing is asking for confirmation.
    A dialog replaces the box, and its selected option also starts with \u276f, so it reads as typed text."""
    box = input_box(screen)
    return bool(box) and not box[0] and not CONFIRM.search(box[1])


def busy(status, screen):
    """herdr can report idle between a Stop hook and the next queued message, so check Claude's footer too."""
    box = input_box(screen)
    return status in ("working", "blocked") or bool(box and "esc to interrupt" in box[1])


def snapshot(screen):
    """The bottom of the screen on one line, for the log."""
    lines = [" ".join(plain(l).split()) for l in screen.splitlines()]
    return " | ".join(l[:80] for l in [l for l in lines if l and not RULE.match(l)][-8:])[:500]


def wait_ready(pane, sid, idle):
    """Wait up to 30 minutes until session sid can take a prompt; herdr appends to a draft instead of
    refusing. Two good readings in a row are needed, because a queued message can start a turn right
    after the agent goes idle."""
    seen = False
    for _ in range(360):
        session, status = agent_state(pane)
        if session and session != sid:
            log("clear-skipped", pane, sid, "the pane already moved on to session=" + session[:8])
            return False
        screen = read_screen(pane)
        ready = session == sid and input_empty(screen)
        if idle:
            asked = (load(path("sessions", sid + ".json")) or {}).get("asked")
            ready = ready and not asked and not busy(status, screen)
        if ready and seen:
            return True
        seen = ready
        time.sleep(2 if ready else 5)
    log("clear-failed", pane, sid, "not ready for input for 30 minutes; screen: " + snapshot(read_screen(pane)))
    return False


def wait_cleared(pane, sid):
    """The new session id, or None. Claude queues a /clear that arrives during a turn and runs it when
    the turn ends, so keep waiting (up to an hour) while the agent is busy: giving up would let the next
    job send a second /clear that wipes the resumed session."""
    quiet = 0
    for i in range(780):
        time.sleep(0.5 if i < 60 else 5)
        session, status = agent_state(pane)
        if session and session != sid:
            return session
        if i < 60:
            continue
        screen = read_screen(pane)
        quiet = 0 if busy(status, screen) else quiet + 1
        if quiet == 2:
            break
        if i == 60 and not quiet:
            log("clear-queued", pane, sid, "agent is busy; screen: " + snapshot(screen))
    log("clear-failed", pane, sid, "session id did not change; screen: " + snapshot(read_screen(pane)))
    return None


def clear(pane, sid):
    """One job at a time per (pane, session). The agent can hand off again while a job is still waiting;
    that job then clears for the newest handoff. The lock goes away with the process."""
    with open(path("locks", key_for(pane, "") + "-" + sid + ".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("clear-skipped", pane, sid, "a clear job is already running for this session")
            return
        clear_locked(pane, sid)


def clear_locked(pane, sid):
    code, out = herdr("agent", "wait", pane, "--until", "idle", "--until", "done",
                      "--timeout", "600000", timeout=610)
    if code:
        log("clear-failed", pane, sid, "never idle: " + out.strip()[:200])
        return
    if not wait_ready(pane, sid, idle=True):
        return
    code, out = herdr("agent", "prompt", pane, "/clear", timeout=30)
    if code:
        log("clear-failed", pane, sid, "/clear refused: " + out.strip()[:200])
        return
    new = wait_cleared(pane, sid)
    if not new or not wait_ready(pane, new, idle=False):
        return
    code, out = herdr("agent", "prompt", pane, CONTINUE, timeout=30)
    if code:
        log("continue-failed", pane, new, out.strip()[:200])
        return
    log("cleared", pane, sid, "now session=" + new[:8])


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "clear":
        clear(argv[2], argv[3] if len(argv) > 3 else "")
        return 0
    if cmd not in ("stop", "session-start"):
        print(__doc__, file=sys.stderr)
        return 2
    # A hook that throws shows an error on every turn; log it and stay out of the way.
    try:
        inp = json.load(sys.stdin)
        out = (stop if cmd == "stop" else session_start)(inp, os.environ)
    except Exception as e:
        log("error", os.environ.get("HERDR_PANE_ID", ""), "", "%s: %r" % (cmd, e))
        return 0
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
