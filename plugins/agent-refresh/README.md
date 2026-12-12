# agent-refresh

A Claude Code agent that runs low on context writes a handoff as its last reply. The plugin
saves it, types `/clear` into the agent's herdr pane, and gives the handoff back to the fresh
session. Workers do this on their own past a token threshold; any agent does it on `/refresh`.

The idea comes from [Benjmhart/agent-refresh](https://github.com/Benjmhart/agent-refresh).
That tool is a Linux timer that reads every pane's screen. This one runs on Claude Code
hooks, so it works on macOS too and only touches a pane after the agent has handed off.

## How it works

1. **Stop hook.** At the end of each turn it reads the context size from the transcript. Past
   `AGENT_REFRESH_TOKENS` (300k) it blocks the stop and asks the agent for a handoff: first
   line `CONTEXT-READY`, then goal, current step, decisions with reasons, what is verified and
   how, what waits on whom, the exact next action, and files touched, in about 400 words.
2. **Saving.** When the agent's reply starts with `CONTEXT-READY`, the hook saves the rest by
   herdr pane id. The agent writes no file and commits nothing, so no permission prompt can
   stall it.
3. **Clearing.** The hook starts a detached job that waits for the pane to go idle and for its
   input box to be empty, sends `/clear`, checks that the session id changed, then sends
   "Continue from your handoff." Only one job runs at a time per pane and session, and a job
   stops if the pane has already moved on to another session.
4. **SessionStart hook** (`source=clear`). It adds the saved handoff to the new session's
   context once, then deletes it. A handoff older than an hour is dropped.

An agent that ignores the ask is left alone until it has used another
`AGENT_REFRESH_BACKOFF` (100k) tokens. Auto-compact stays on as the backstop.

## Settings

| Env var | Default | Meaning |
|---|---|---|
| `AGENT_REFRESH` | unset | `manual`: never ask automatically; `/refresh` still works. Set it on planner tabs. |
| `AGENT_REFRESH_TOKENS` | `300000` | Context size that triggers the ask |
| `AGENT_REFRESH_BACKOFF` | `100000` | Tokens to wait after an ignored ask |
| `AGENT_REFRESH_STATE` | `~/.local/state/agent-refresh` | Handoffs, per-session state, and `log` |

Outside herdr (no `$HERDR_PANE_ID`) nothing is automatic. `/refresh` still saves the handoff
and tells you to type `/clear`.

## Log

One line per event in `~/.local/state/agent-refresh/log`: `asked`, `saved`, `cleared`,
`injected`, `gave-up`, `stale`, `clear-queued`, `clear-skipped`, `clear-failed`,
`continue-failed`, `error`. `clear-queued` and most `clear-failed` lines end with the bottom
lines of the pane's screen.

```
tail -f ~/.local/state/agent-refresh/log
```

## Things that will look wrong

- **The first turn of a session is never asked.** The transcript has no token count yet when
  that turn's Stop hook runs, and after that the count lags one turn.
- **The clear job checks for a draft itself.** `herdr agent prompt` appends to text already in
  the input box and submits both. The job reads the pane and treats the dim placeholder
  suggestion as empty; it waits up to 30 minutes for a real draft to go away. An exit or
  confirmation prompt, or a screen with no input box, counts as not ready too.
- **One session can log `asked` and `saved` several times before one `cleared`.** A message
  queued during the handoff starts another turn, and the agent is asked again at its end. The
  newest handoff wins. The extra jobs log `clear-skipped`.
- **`clear-queued` can come minutes before `cleared`.** Claude queues a `/clear` that arrives
  during a turn and runs it when the turn ends. The job waits up to an hour for that and does
  not send a second one.
- **The wait matches `done` as well as `idle`.** herdr reports a finished turn nobody has
  looked at as `done`.

## Tests

```
python3 plugins/agent-refresh/tests/test_agent_refresh.py   # unit
bash plugins/agent-refresh/tests/live.sh                    # a real Haiku agent in a throwaway herdr workspace, ~1 minute
```

Requires python3, herdr, and Claude Code.
