#!/usr/bin/env bash
# Profile the running Stardew Valley game with dotnet-trace for the lifetime of an agent run.
#
# The game is a long-lived .NET process. We start your agent command, wait for the Stardew
# process to exist (it may be launched by that command via --new_game, or already be running),
# attach a CPU trace to its PID, then stop the trace as soon as the command returns. dotnet-trace
# finalizes its output on SIGINT, which is what we send.
#
# Output is a speedscope flame graph (open at https://speedscope.app) plus the raw .nettrace.
#
# Usage:
#   cli/trace_game.sh uv run env/llm_env.py --task_id 1 --max-turn-count 1 --reuse-from <run>
#
# Tip: for the cleanest graph, start the game ONCE first (so boot/load time isn't captured), then
# run a deterministic repro (--reuse-from + --max-turn-count 1) WITHOUT --new_game. That window is
# almost entirely in-game action execution (the game is paused during planning anyway).
#
# Note: no `set -e` here on purpose - a no-match from `grep` must not silently kill the script.
set -uo pipefail

if [ "$#" -eq 0 ]; then
  echo "usage: cli/trace_game.sh <command to run the agent...>" >&2
  exit 2
fi

# The dotnet global tools (dotnet-trace) don't bundle a runtime and can't find one on this Mac
# unless DOTNET_ROOT points at Homebrew's install. That install only ships the latest major
# runtime, while the tool targets net8.0, so allow roll-forward across majors to run it.
export DOTNET_ROOT="${DOTNET_ROOT:-/opt/homebrew/opt/dotnet/libexec}"
export DOTNET_ROLL_FORWARD="${DOTNET_ROLL_FORWARD:-LatestMajor}"

TRACE="$(command -v dotnet-trace || echo "$HOME/.dotnet/tools/dotnet-trace")"
if [ ! -x "$TRACE" ]; then
  echo "dotnet-trace not found. Install with: dotnet tool install --global dotnet-trace" >&2
  exit 1
fi

# Resolve the Stardew game PID, tolerating "no match" (grep exit 1) under pipefail.
find_stardew_pid() {
  { "$TRACE" ps 2>/dev/null || true; } | grep -i "stardew" | awk '{print $1}' | head -1
}

OUT="trace_$(date +%Y%m%d_%H%M%S).nettrace"

# Start the agent run in the background. With --new_game it launches the game itself, so we can't
# attach until afterwards; if the game is already running, the poll below finds it immediately.
echo "[trace] starting workload: $*"
"$@" &
WORKLOAD_PID=$!

echo "[trace] waiting for a Stardew process (up to 120s)..."
PID=""
for _ in $(seq 1 120); do
  PID="$(find_stardew_pid)"
  [ -n "$PID" ] && break
  # Stop waiting if the workload already finished/failed.
  kill -0 "$WORKLOAD_PID" 2>/dev/null || break
  sleep 1
done

if [ -z "$PID" ]; then
  echo "[trace] never found a Stardew process via 'dotnet-trace ps'; running untraced." >&2
  "$TRACE" ps >&2 || true
  wait "$WORKLOAD_PID"; exit $?
fi
echo "[trace] attaching to Stardew PID $PID -> $OUT"

"$TRACE" collect -p "$PID" --format speedscope -o "$OUT" &
TRACE_PID=$!

# Always stop the tracer (SIGINT finalizes the file), even on Ctrl+C or workload failure.
cleanup() {
  if kill -0 "$TRACE_PID" 2>/dev/null; then
    echo "[trace] stopping (SIGINT) and finalizing..."
    kill -INT "$TRACE_PID" 2>/dev/null || true
    wait "$TRACE_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

wait "$WORKLOAD_PID"
WSTATUS=$?
echo "[trace] workload exited ($WSTATUS). Open ${OUT%.nettrace}.speedscope.json at https://speedscope.app"
