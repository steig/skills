#!/usr/bin/env python3
"""agent-refresh: a Claude Code agent low on context hands off, gets /clear, and resumes from its handoff.

  agent_refresh.py stop            Stop hook: ask for a handoff past the threshold; save one when it arrives
  agent_refresh.py session-start   SessionStart hook (source=clear): inject the saved handoff once
  agent_refresh.py clear <pane>    detached job: wait for idle, /clear, check the session changed, continue

Settings (env): AGENT_REFRESH=manual (only /refresh, never automatic), AGENT_REFRESH_TOKENS (300000),
AGENT_REFRESH_BACKOFF (100000), AGENT_REFRESH_STATE (~/.local/state/agent-refresh).
"""
import hashlib, json, os, re, subprocess, sys, time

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
    r = subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


def session_of(pane):
    code, out = herdr("agent", "get", pane, timeout=10)
    if code:
        return None
    try:
        res = json.loads(out)["result"]
        agent = res.get("agent", res)
        return (agent.get("agent_session") or {}).get("value")
    except (ValueError, KeyError, AttributeError):
        return None


DIM = re.compile(r"\x1b\[2m.*?(?:\x1b\[0m|$)")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def has_draft(screen):
    """True when the input box (the last line starting with ❯) holds typed text.
    Claude's placeholder suggestion is drawn dim, so dim text does not count."""
    lines = [l for l in screen.splitlines() if ANSI.sub("", l).lstrip().startswith("\u276f")]
    if not lines:
        return False
    rest = lines[-1].split("\u276f", 1)[1]
    return bool(ANSI.sub("", DIM.sub("", rest)).replace("\xa0", " ").strip())


def wait_no_draft(pane, sid):
    """Wait up to 30 minutes for an empty input box: herdr appends to a draft instead of refusing."""
    for _ in range(60):
        code, out = herdr("pane", "read", pane, "--source", "visible", "--ansi", timeout=10)
        if code == 0 and not has_draft(out):
            return True
        time.sleep(30)
    log("clear-failed", pane, sid, "a draft stayed in the input box for 30 minutes")
    return False


def clear(pane, sid):
    code, out = herdr("agent", "wait", pane, "--until", "idle", "--until", "done",
                      "--timeout", "600000", timeout=610)
    if code:
        log("clear-failed", pane, sid, "never idle: " + out.strip()[:200])
        return
    if not wait_no_draft(pane, sid):
        return
    code, out = herdr("agent", "prompt", pane, "/clear", timeout=30)
    if code:
        log("clear-failed", pane, sid, "/clear refused: " + out.strip()[:200])
        return
    for _ in range(60):
        time.sleep(0.5)
        new = session_of(pane)
        if new and new != sid:
            break
    else:
        log("clear-failed", pane, sid, "session id did not change")
        return
    if not wait_no_draft(pane, new):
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
