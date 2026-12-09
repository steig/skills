#!/usr/bin/env bash
# Live check: a real Haiku agent in a throwaway herdr workspace hands off, is cleared, and resumes
# with its handoff injected. Needs a running herdr and `claude` on PATH. About 2-4 minutes.
#
#   bash plugins/agent-refresh/tests/live.sh
set -euo pipefail

PLUGIN=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
STATE="$WORK/state"
CODEWORD="PINEAPPLE-$RANDOM"
mkdir -p "$WORK/sandbox"

# Threshold 1: the first turn asks for a handoff. The resumed agent would be asked again,
# so the workspace is closed as soon as the cycle has been seen once.
ws=$(herdr workspace create --cwd "$WORK/sandbox" --label agent-refresh-live --no-focus \
  --env AGENT_REFRESH_TOKENS=1 --env AGENT_REFRESH_STATE="$STATE" | jq -r '.result.workspace.workspace_id')
cleanup() { herdr workspace close "$ws" >/dev/null 2>&1 || true; }
trap cleanup EXIT
pane=$(herdr pane list --workspace "$ws" | jq -r '.result.panes[0].pane_id')
echo "workspace $ws pane $pane state $STATE"

herdr pane run "$pane" "claude --model haiku --plugin-dir '$PLUGIN' --strict-mcp-config --mcp-config '{\"mcpServers\":{}}'" >/dev/null
# A fresh directory asks for trust first.
if herdr pane wait-output "$pane" --match "trust" --timeout 30000 >/dev/null 2>&1; then
  herdr pane send-keys "$pane" enter >/dev/null
fi
herdr agent wait "$pane" --until idle --until done --timeout 60000 >/dev/null

herdr agent prompt "$pane" "Your goal: remember the codeword $CODEWORD. Reply with just OK." >/dev/null
herdr agent wait "$pane" --until idle --until done --timeout 60000 >/dev/null
# The transcript has no token count yet when the first turn's Stop hook runs, so the ask comes on turn two.
herdr agent prompt "$pane" "Reply with just OK2." >/dev/null

log="$STATE/log"
deadline=$((SECONDS + 240))
until grep -q " cleared " "$log" 2>/dev/null; do
  if ((SECONDS > deadline)); then
    echo "FAIL: no clear within 240s"; cat "$log" 2>/dev/null
    herdr pane read "$pane" --lines 40 2>&1 | tail -40; exit 1
  fi
  if grep -qE "clear-failed|continue-failed|gave-up|error" "$log" 2>/dev/null; then
    echo "FAIL:"; cat "$log"; exit 1
  fi
  sleep 2
done
cleanup
cat "$log"

new=$(grep " cleared " "$log" | sed -E 's/.*now session=([0-9a-f]+).*/\1/' | head -1)
transcript=$(ls ~/.claude/projects/*/"$new"*.jsonl 2>/dev/null | head -1)
for event in asked saved injected cleared; do
  grep -q " $event " "$log" || { echo "FAIL: no $event in log"; exit 1; }
done
grep -q "$CODEWORD" "$transcript" || { echo "FAIL: codeword not in the new session's transcript ($transcript)"; exit 1; }
echo "PASS: asked, saved, cleared, injected; new session $new carries $CODEWORD"
