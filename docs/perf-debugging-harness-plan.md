# Perf debugging harness: deterministic replay + perf-data capture

## Goal

Make it possible to **debug the per-program execution latency** of a Stalley-generated program
without LLM noise. Two parts:

- **Part A — deterministic repro.** Run a *saved step-output program* against *one of the initial
  saved game states*, exactly once, with **zero LLM calls**, so every run executes the same
  primitives in the same order. This is the controlled experiment we measure against.
- **Part B — perf-data capture.** Instrument the three layers a primitive crosses (Python env →
  TCP → C# mod → game) so we can **attribute** wall-clock time to a layer instead of guessing,
  then an analysis script turns the raw logs into an attribution table.

The guiding principle: **measure the production execution path.** We deliberately reuse the real
`run_stardojo` → `gm.execute_actions` path (not a divergent harness) so the numbers reflect real
runs. We only add a stop condition + timing taps.

---

## Background: what already exists (we build on this)

These are already implemented — Part A is mostly *wiring*, not new machinery:

- **Replay capture.** A step's generated output (program + action call) is frozen to
  `replays/<id>/replay.json` by [`viewer/backend/replay_capture.py`](../viewer/backend/replay_capture.py)
  (viewer button "Save step output"). Functionally it stores `program.code` + `actions` + the
  source `task.name`.
- **Zero-token injection.** `--reuse-from <id|path>` loads that artifact and injects it as **step 0's
  output, skipping the LLM** — see `_maybe_inject_reused_plan` in
  [`agent/stardojo/stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py) (line ~428)
  and the arg wiring in [`env/llm_env.py`](../env/llm_env.py) (`config.reuse_from`).
- **Save selection by task.** Each task names its initial save via the `save:` field in
  [`env/tasks/task_suite/farming.yaml`](../env/tasks/task_suite/farming.yaml) (e.g. `save: save_new`).
  The harness copies that template into the live slot on boot (documented in
  [`env/tasks/saves/README.md`](../env/tasks/saves/README.md)), so the initial state is fresh and
  identical every run.
- **Per-skill timing.** `execute_actions` already records `[{skill_name, exec_start, exec_end}]`
  per step into `steps.jsonl` via `_append_step_record` — see
  [`agent/stardojo/gameio/game_manager.py`](../agent/stardojo/gameio/game_manager.py) (line ~196)
  and [`env/llm_env.py`](../env/llm_env.py) (line ~322).

The one gap for a repro: `--reuse-from` injects step 0 but the run loop then **continues to step 1,
which calls the LLM**. We need it to stop after the injected program.

---

## Part A — deterministic repro runner

### A1. Stop after N executed steps — `env/llm_env.py`

**Context.** With `--reuse-from X` the saved program runs as step 0 with no LLM, but the
`while not terminated` loop then proceeds to step 1 and plans with the model. For a perf repro we
want *exactly* the saved program, once, then exit — otherwise the measurement is polluted by an LLM
call and by whatever step 1 decides to execute.

The loop **already** has a step cap, `config.max_turn_count` (set from task difficulty: 30/50/200),
so we do not add a parallel knob. We just (a) expose it as a CLI override and (b) tighten the cap
check from `>` to `>=` so a cap of N runs exactly N steps. Then `--reuse-from X --max-turn-count 1`
is a fully deterministic, zero-LLM single-step run.

**Change** in [`env/llm_env.py`](../env/llm_env.py) — add the override parameter to `run_stardojo`,
apply it after the difficulty defaults, collapse the two break points into one `>=` check, and
expose the CLI flag.

```python
def run_stardojo(
    port: int,
    save_index: int,
    ...
    reuse_from: str | None = None,
    max_turn_count: int | None = None,   # NEW: CLI override of the difficulty-based cap
):
```

After the difficulty-based defaults:

```python
    if max_turn_count is not None:
        config.max_turn_count = max_turn_count
```

In the run loop, the old `max_turn_count` break used `step > config.max_turn_count` placed after the
checkpoint block (off-by-one: a cap of 1 ran 2 steps). Collapse to a single `>=` check:

```python
            obs, reward, terminated, truncated, info = stardojo_env.step()
            step += 1

            if step % checkpoint_interval == 0:
                ...

            # >= (not >) so a cap of N runs exactly N steps; --max-turn-count 1 -> one step.
            if step >= config.max_turn_count:
                print(f'Reached max_turn_count ({config.max_turn_count}), exiting.')
                break
```

In `__main__` argparse + the `run_stardojo(...)` call:

```python
    parser.add_argument("--max-turn-count", dest="max_turn_count", type=int, default=None,
                        help="Override the difficulty-based step cap. Stops after exactly this "
                             "many executed steps. With --reuse-from <replay> --max-turn-count 1 "
                             "this runs the saved program once with zero LLM calls (perf repro).")
```

```python
    run_stardojo(
        ...,
        reuse_from=args.reuse_from,
        max_turn_count=args.max_turn_count,
    )
```

### A2. Choosing the initial saved game state

**Context.** The initial state is not chosen by a save path on the CLI — it is chosen by the
**task**. The replay artifact records its source `task.name`; run with the `--task_name`/`--task_id`
whose `save:` field (in [`farming.yaml`](../env/tasks/task_suite/farming.yaml)) is the initial state
you want to debug against. No code change — this is the operating contract, documented here so the
repro is reproducible. See [`env/tasks/saves/README.md`](../env/tasks/saves/README.md) for how a
template save maps to the live slot.

### A3. The repro command

```bash
cd agent
uv run python ../env/llm_env.py \
  --task_name farming_clear_all_debris_in_farm --task_id 0 \
  --reuse-from farming_clear_all_debris_in_farm__..._step000000 \
  --max-turn-count 1 \
  --port 6000
```

This boots the game on the task's `save_new` template, injects the saved program as step 0 (no LLM),
executes it once, and exits. The per-primitive perf log (Part B) is written automatically to
`agent/runs/<run_id>/perf.jsonl` — no env var needed. Re-run it 3× (each run gets its own dir, so the
logs don't collide) — the save is re-copied fresh each boot, so the only variance is real system
timing. To override the destination (e.g. a scratch path), set `STARDOJO_PERF_LOG`.

---

## Part B — perf-data capture

### B1. Per-primitive boundary timing — `env/actions.py`

**Context.** Every primitive crosses exactly one socket call, `ActionProxy._post_message`, which
currently opens a **fresh TCP connection per command**. This is the single best choke point to
separate *connect overhead* from *transfer + in-game execution*. The timing print there is currently
commented out (line ~186). We add a structured JSONL record whose destination defaults to the
per-run dir (`agent/runs/<run_id>/perf.jsonl`, set by `run_stardojo` via `actions.set_perf_log_path`
once `work_dir` exists); `STARDOJO_PERF_LOG` overrides it. When the path is unset (a bare `env`
import outside a run) recording is a no-op.

We record only what we can trust cheaply: total round-trip and the connect portion. We do not wrap
every branch in try/except — if the file write fails we want to see it, not swallow it.

**Change** in [`env/actions.py`](../env/actions.py) — module-level sink + taps inside `_post_message`.

```python
# module level
import os
_PERF_LOG = os.environ.get("STARDOJO_PERF_LOG")

def _perf_record(rec: dict) -> None:
    if not _PERF_LOG:
        return
    with open(_PERF_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
```

Inside `_post_message`, capture monotonic markers and emit one record in `finally`:

```python
    def _post_message(self, message: str, print_message: bool = True) -> str:
        client_socket = None
        start_perf = time.perf_counter()
        action = message.split("%", 1)[0]
        t_conn = None
        try:
            ...
            # immediately after the connect_ex retry loop succeeds:
            t_conn = time.perf_counter()
            client_socket.sendall(message.encode('utf-8'))
            ...
        finally:
            if client_socket:
                client_socket.close()
            end_perf = time.perf_counter()
            _perf_record({
                "action": action,
                "ts": time.time(),                                   # wall-clock, joins to mod log
                "connect_ms": (t_conn - start_perf) * 1000 if t_conn else None,
                "total_ms": (end_perf - start_perf) * 1000,
            })
```

`transfer+exec ms ≈ total_ms - connect_ms`. A large `connect_ms` is the signal that a persistent
socket would pay off.

### B2. Split the fixed sleep out of per-skill timing — `agent/stardojo/gameio/game_manager.py`

**Context.** `execute_actions` records per-skill time, but the `_t0 … time.time()` window is taken
*after* `post_action_wait()`, so the hardcoded 3s sleep is **folded into the measured time** — see
[`game_manager.py`](../agent/stardojo/gameio/game_manager.py) (lines ~182–196).

Important nuance about *what* this loop iterates: `actions` is the planning step's **top-level**
action list, not the in-game primitives. In the one-shot program paradigm a step emits a **single**
program call (e.g. `["clear_all_debris_in_farm()"]`), so this loop runs **once** and
`post_action_wait()` fires **once per step** — a fixed 3s of per-step overhead, *not* 3s per move.
The hundreds of `move`/`do_action` primitives inside the program go straight through
`SkillExecutor → actionproxy → TCP` with **no sleep** (see
[`basic_skills.py`](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py): `move` just
calls `actionproxy.move`). The 3s-per-action behavior only existed in the older *react* paradigm,
where `actions` was a list of many atomic skills.

So this split is still worth doing — it cleanly separates the per-step 3s overhead from the
program's real execution time — but the dominant cost of a long program lives in the **per-primitive
boundary log (B1)** and the **mod phases (B3)**, not here. Do not assume the sleep dominates; the
attribution table decides.

**Change** — capture the moment the skill finishes, before the wait:

```python
                _t0 = time.time()
                skill_response = self.skill_registry.execute_skill(
                    skill_name=skill_name, skill_params=skill_params, executer=executer)
                _t_skill_end = time.time()          # NEW: skill done, before the fixed wait
                ...
                self.post_action_wait()
                timings.append({
                    "skill_name": skill_name,
                    "exec_start": _t0,
                    "skill_end": _t_skill_end,       # NEW
                    "exec_end": time.time(),
                })
```

Now `skill_ms = skill_end - exec_start` is real work and `wait_ms = exec_end - skill_end` is the
fixed sleep, per skill, already flowing to `steps.jsonl`.

### B3. Mod-side phase timing — `StardojoMod/ModEntry.cs`

**Context.** The mod already has ad-hoc `time_point_0..14` `Console.WriteLine` markers (in
[`ModEntry.cs`](../StardojoMod/ModEntry.cs) and [`Actions.cs`](../StardojoMod/actions/Actions.cs))
that are unlabeled and not correlated to a command. Replace them with a `Stopwatch` around the two
phases that matter on the main thread: `waitForReady` (idle-polling, prime suspect for "move took
4s") and the reflection `Invoke` (the actual skill). We log one structured line per command with a
wall-clock timestamp so it joins to the Python record by time (no wire-protocol change needed).

**Change** in `HandleMessageInMain` ([`ModEntry.cs`](../StardojoMod/ModEntry.cs), around the
`waitForReady` call at line ~362 and the `Invoke` at ~376–383):

```csharp
var sw = System.Diagnostics.Stopwatch.StartNew();
var busy = await waitForReady(methodName);
long waitMs = sw.ElapsedMilliseconds;
if (busy != null) { /* existing busy:* return */ }

sw.Restart();
res = method.Invoke(null, parameters);
long execMs = sw.ElapsedMilliseconds;

LogToFile($"PERF,{DateTime.Now:HH:mm:ss.fff},{methodName},wait_ms={waitMs},exec_ms={execMs}");
```

This replaces the scattered `time_point_*` lines. `wait_ms` isolates readiness polling (governed by
the 100ms `Task.Delay` in `waitForReady`) from `exec_ms` (the skill itself, including observe's
serialize/screenshot cost).

### B4. Correlating the two timelines

**Context.** Python (`time.time()`) and the mod (`DateTime.Now`) are both wall-clock on the same
machine, so records join by **nearest timestamp / per-action order** — no request id threaded
through the `method%args` protocol (changing the wire format is risky and unnecessary). The analysis
script (B5) does this join. Threading an explicit request id is **out of scope** unless timestamp
joins prove ambiguous.

### B5. Attribution report — `cli/analyze_perf.py` (new)

**Context.** Raw logs are not a diagnosis. This script turns the perf logs into the table that ends
the investigation. It reads **both** perf sources and auto-detects which by sniffing the first line:

- **Python RPC log** (B1, `agent/runs/<run_id>/perf.jsonl`) — JSON per line → per-action count,
  total/mean ms, connect share, **% of RPC wall clock**, slowest calls. This is the **end-to-end**
  round trip (connect + transfer + in-game exec) as the agent sees it.
- **Mod phase log** (B3, `Mods/StardojoMod/MyModLog.txt`) — `PERF,` lines → per-method `exec_ms` vs
  `wait_ms`. This is the **in-game** view (readiness polling vs the skill itself).

Comparing the two is the point: if a method's Python `total_ms` ≫ its mod `exec_ms`, the time is in
transport (connect/serialize/socket), not in-game. (Indeed, the first real run showed `observe_v2`
at ~150ms mod-side exec but ~5.4s Python-side total → the ~11MB base64 screenshot transfer over the
1024-byte-chunked socket dominates.)

**New file** [`cli/analyze_perf.py`](../cli/analyze_perf.py) (sketch; see the file for both parsers):

```python
#!/usr/bin/env python3
"""Summarize a perf log into a per-action attribution table. Handles both the Python RPC jsonl
(agent/runs/<run_id>/perf.jsonl) and the mod phase log (Mods/StardojoMod/MyModLog.txt), auto-
detected by sniffing the first line.

Usage:
    uv run python cli/analyze_perf.py agent/runs/<run_id>/perf.jsonl
    uv run python cli/analyze_perf.py "<Stardew>/Mods/StardojoMod/MyModLog.txt"
"""
import json, sys
from collections import defaultdict

def main(path: str) -> int:
    lines = open(path, encoding="utf-8", errors="replace").readlines()
    first = next((l for l in lines if l.strip()), "")
    # '{' => Python RPC jsonl; otherwise parse 'PERF,<ts>,<method>,wait_ms=,exec_ms=' lines.
    ...
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
```

---

## Procedure (the measurement loop)

1. **Capture** a replay of the program once (viewer "Save step output" → `replays/<id>`).
2. **Repro**: run the A3 command 3×, each writing its own `STARDOJO_PERF_LOG`.
3. **Attribute**: `uv run python cli/analyze_perf.py runs/perf_<ts>.jsonl` → which action type and
   which bucket (sleep / connect / exec / observe) dominates.
4. **Drill** into the worst bucket:
   - sleep-bound → it is `post_action_wait` (config, not profiling); question whether the mod's
     `waitForReady` already covers it.
   - exec/observe-bound → read the mod `PERF,` lines (B3); if CPU-bound inside the mod, sample with
     `dotnet-trace` (cross-platform, `DOTNET_ROOT=/opt/homebrew/opt/dotnet/libexec`).
   - connect-bound → `connect_ms` is large → persistent socket.
5. **Fix one thing**, re-run the *same* replay, and A/B the table. One change at a time.

### Supporting tools

| Layer | Tool | For |
|---|---|---|
| Python whole-run | `pyinstrument` | wall-clock profile that shows sleeps/IO (cProfile hides them) |
| Python timeline | `viztracer` | flame timeline, open in Perfetto |
| .NET mod | `dotnet-trace`, `dotnet-counters` | sampled CPU profile + GC/alloc rate of the game process |

---

## Files touched

| File | Change |
|---|---|
| [`env/llm_env.py`](../env/llm_env.py) | `--max-turn-count` CLI override of `config.max_turn_count` + unify cap to `>=` (Part A) |
| [`env/actions.py`](../env/actions.py) | `_perf_record` + per-primitive taps in `_post_message`, gated by `STARDOJO_PERF_LOG` (B1) |
| [`agent/stardojo/gameio/game_manager.py`](../agent/stardojo/gameio/game_manager.py) | split `skill_end` from `exec_end` in `action_timings` (B2) |
| [`StardojoMod/ModEntry.cs`](../StardojoMod/ModEntry.cs) | `Stopwatch` phase log replacing `time_point_*` markers (B3) |
| [`StardojoMod/actions/Actions.cs`](../StardojoMod/actions/Actions.cs) | remove the `time_point_*` lines in observe (B3) |
| [`cli/analyze_perf.py`](../cli/analyze_perf.py) | **new** — attribution table (B5) |

## Tests (`specs/`)

- `perf_log_test.py` (new): with `STARDOJO_PERF_LOG` set to a temp file, a fake `_post_message`
  round-trip writes one record with `action`, `total_ms`, `connect_ms`; with it unset, nothing is
  written (zero-overhead contract).
- `analyze_perf_test.py` (new): a known jsonl produces the expected per-action totals and `%wall`
  sums to ~100.
- Extend an existing `game_manager`/execution spec: `action_timings` entries now carry `skill_end`
  between `exec_start` and `exec_end`.

## Out of scope (called out, not building)

- Threading an explicit request id through the `method%args` wire protocol (B4 uses timestamp joins).
- Multi-step replay (Part A is single-program by design; `--max-turn-count 1`).
- Fixing the bottlenecks themselves — this plan only *measures*. Fixes (persistent socket, replacing
  the 3s `post_action_wait` with event-driven readiness, lean observe) are follow-ups justified by
  the attribution table.
- Rebuilding the mod is required for B3 (`cd StardojoMod && dotnet build -c Release`).
