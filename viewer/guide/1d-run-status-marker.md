# Step 1d — Write a run status marker

> Part of the Stalley Log Viewer build. Fourth and final backend-instrumentation step
> (after 1a's per-run directory, 1b's per-step video, and 1c's token/cost usage). This is
> the last piece before the FastAPI backend: a tiny `status.json` so the viewer can tell a
> **live** run from a finished one — and know *how* a finished one ended.

## Objective

The viewer polls in-progress runs (new steps/tokens/cost appear live). To do that without
guessing, each run should declare its own state in a single file:

```
agent/runs/<run_id>/
  logs/stardojo.log
  steps.jsonl          # 1b
  usage.jsonl          # 1c
  status.json          # <- this step
```

`status.json` holds the current run state — `running`, `completed`, `truncated`, `error`, or
`interrupted` — plus enough metadata to show a run-list row (task, start time, pid, and on
exit, end time). Unlike `steps.jsonl`/`usage.jsonl` (append-only logs), `status.json` is a
**single current-state document that we overwrite**: `running` at the start, then a terminal
state on the way out.

> We deliberately split the "normal end" into two terminal states: **`completed`** means the
> task evaluator actually marked the task done (`terminated`), while **`truncated`** means the
> run hit the step ceiling (`step > max_turn_count`) or the env signalled `truncated` — i.e.
> it stopped without finishing. This extends the plan's original four-state schema
> (`running|completed|error|interrupted`) with a fifth, `truncated`, because "finished the
> task" and "ran out of turns" are very different outcomes for analytics.

---

## Background: the run lifecycle and its exit paths

`run_stardojo(...)` in [`env/llm_env.py`](../../env/llm_env.py) sets the per-run dir (1a),
builds the agent + env + recorder, then loops `stardojo_env.step()` until done. The loop can
leave in **four** ways:

```444:473:env/llm_env.py
    while not terminated and not truncated:
        try:
            logging.info(f"Running Task: {task.llm_description}, Step {step}")
            obs, reward, terminated, truncated, info = stardojo_env.step()
            step += 1

            if step % checkpoint_interval == 0:
                checkpoint_path = os.path.join(
                    react_agent.checkpoint_path, f"checkpoint_{step:06d}.json"
                )
                # react_agent.memory.save(checkpoint_path)

            if step > config.max_turn_count:
                print("Max steps reached, exiting.")
                break

            if terminated:
                stardojo_env.action_proxy.exit_to_title()
                print("Task completed, exiting.")
                break

        except KeyboardInterrupt:
            print("Interrupted by user.")
            react_agent.pipeline_shutdown()
            stardojo_env.exit()
            break

    recorder.finish_capture()
    react_agent.pipeline_shutdown()
    stardojo_env.exit()
```

The four exits:

1. **Task finished** — `terminated` is true → break.
2. **Max steps / truncated** — `step > config.max_turn_count` or `truncated` → break.
3. **Ctrl-C** — `KeyboardInterrupt` caught inside the loop.
4. **An unexpected error** — any other exception. Note this path is **not handled at all**
   today: it propagates out, so `recorder.finish_capture()` / `pipeline_shutdown()` never
   run, and the half-written clip/log are left dangling.

Two problems for a status marker:

- There's **no single place** that always runs on the way out, so writing a terminal status
  reliably means restructuring.
- The current code has a quirk: on Ctrl-C it runs `pipeline_shutdown()` + `exit()` **twice**
  (once in the `except`, then again after the loop). We'll fix that for free.

The clean fix is to wrap the loop in `try/except/finally`: decide the terminal status in the
handlers, and do shutdown + the status write **once** in `finally`. That guarantees a
finalized `status.json` no matter how the run ends — including the previously-unhandled error
path.

---

## Edit 1 — a small status writer

File: [`env/llm_env.py`](../../env/llm_env.py)

`json`, `os.path`, and `logging` are already imported at the top; `time` is available via the
`from stardew_env import *` star-import (it's already used for `time.sleep(1)` in
`run_stardojo`). Add a module-level helper near `run_stardojo`:

```python
def write_run_status(status, **fields):
    """Overwrite runs/<run_id>/status.json with the run's current state.

    Single current-state doc (not append-only): we write "running" at start and a terminal
    state on exit. Best-effort — status I/O must never crash or mask a run's real outcome.
    """
    record = {"status": status, **fields}
    try:
        path = os.path.join(config.work_dir, "status.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False)
            f.flush()
    except Exception as e:
        logging.warning(f"status write failed ({status}): {e}")
```

Why this shape:

- **`config.work_dir`** already points at the per-run folder (1a), so the file lands beside
  `steps.jsonl`/`usage.jsonl`.
- **Mode `"w"`** (overwrite), not append: there is only ever one current status.
- **Best-effort `try/except`**: a status write must never take down a run or, worse, swallow
  the real exception we're trying to record (see Edit 3's `finally`).

---

## Edit 2 — mark the run `running` at the start

File: [`env/llm_env.py`](../../env/llm_env.py)

Right after the run id is applied (1a's `config.set_work_dir_base(run_id)`), capture the run
metadata once and write the first status. Putting `started_at`/`task`/`pid` in a `run_meta`
dict lets us reuse the exact same fields in the terminal write (Edit 3):

```python
    config.set_work_dir_base(run_id)
    logging.info(f"Run output directory: {config.work_dir}")

    # Run-status metadata, reused for the terminal write in the finally below.
    run_meta = {
        "task": task.llm_description,
        "started_at": time.time(),
        "pid": os.getpid(),
    }
    write_run_status("running", **run_meta)
```

`pid` lets the backend/you detect a dead run (process gone but status still `running` —
e.g. a `kill -9` that skipped the `finally`). `started_at` is an epoch float, matching the
`ts` in `usage.jsonl` (1c) and the exec epochs in `steps.jsonl` (1b).

---

## Edit 3 — finalize the status on every exit path

File: [`env/llm_env.py`](../../env/llm_env.py)

Replace the loop + trailing shutdown (lines shown in Background) with a `try/except/finally`
that records the outcome and shuts down exactly once:

```python
    final_status = "error"  # overwritten below; stays "error" only if we never classify
    terminated = truncated = False
    step = 0
    try:
        while not terminated and not truncated:
            logging.info(f"Running Task: {task.llm_description}, Step {step}")
            obs, reward, terminated, truncated, info = stardojo_env.step()
            step += 1

            if step % checkpoint_interval == 0:
                checkpoint_path = os.path.join(
                    react_agent.checkpoint_path, f"checkpoint_{step:06d}.json"
                )
                # react_agent.memory.save(checkpoint_path)

            if step > config.max_turn_count:
                print("Max steps reached, exiting.")
                break

            if terminated:
                stardojo_env.action_proxy.exit_to_title()
                print("Task completed, exiting.")
                break

        # Loop ended without an exception. Classify the outcome:
        #   task evaluator said done  -> completed
        #   ran out of turns / env truncated (terminated still False) -> truncated
        final_status = "completed" if terminated else "truncated"

    except KeyboardInterrupt:
        print("Interrupted by user.")
        final_status = "interrupted"
    except Exception as e:
        logging.exception("Run failed")
        final_status = "error"
        run_meta["error"] = str(e)
    finally:
        recorder.finish_capture()
        react_agent.pipeline_shutdown()
        stardojo_env.exit()
        write_run_status(final_status, **run_meta, ended_at=time.time())
```

What changed and why:

- **One shutdown, always.** `recorder.finish_capture()` / `pipeline_shutdown()` / `exit()`
  now live in `finally`, so they run on *every* exit — including the error path that
  previously skipped them entirely, and without the old double-shutdown on Ctrl-C.
- **Outcome is recorded, not just acted on.** `KeyboardInterrupt → interrupted`,
  any other exception → `error` (with its message), and a clean loop exit is split into
  `completed` vs `truncated` by the single post-loop line.
- **`completed` vs `truncated` keys off `terminated`.** All three normal exits funnel through
  `final_status = "completed" if terminated else "truncated"`: the `terminated` break sets
  `terminated=True` → `completed`; the max-steps break leaves `terminated=False` → `truncated`;
  and an env-signalled `truncated` (caught by the `while` condition, no break) also leaves
  `terminated=False` → `truncated`.
- **`finally` writes the terminal status last**, after cleanup, reusing `run_meta` plus
  `ended_at` so the backend can compute duration.

> Why the default is `"error"`: the post-loop classification line only runs if the loop exits
> *normally*. If anything between entering the `try` and that line raises, we fall into an
> `except` (which sets `interrupted`/`error`); the pessimistic default just guarantees a run
> that somehow bypasses classification is never silently reported as `completed`.

---

## Backend fallback (for when `status.json` is absent)

Old runs (and any run killed so hard the `finally` never executed) won't have a
`status.json`. The backend should degrade gracefully rather than assume:

- **No `status.json`** → infer `running` if `logs/stardojo.log` was modified very recently
  (e.g. mtime < ~30s ago) **and** the `<task>_log.md` markdown export (written by
  `pipeline_shutdown`) is absent; otherwise treat it as a finished run. Note the fallback
  *cannot* tell `completed` from `truncated` (that distinction only exists in `status.json`),
  so default legacy/finished runs to a generic finished state rather than guessing `completed`.
- **`status.json` says `running` but `pid` is dead** → treat as `error`/stale, so a crashed
  run doesn't poll forever in the UI.

This keeps live detection working for legacy runs without backfilling files.

---

## Verify it works

**Mid-run (it should say `running`):** start a task and, while it's going, read the file:

```bash
RUN=$(ls -td agent/runs/*/ | head -1)
cat "$RUN"status.json
# {"status": "running", "task": "...", "started_at": 1780299396.6, "pid": 12345}
```

**After the task actually finishes (`terminated`):**

```bash
cat "$RUN"status.json
# {"status": "completed", "task": "...", "started_at": ..., "pid": ..., "ended_at": ...}
```

**Ran out of turns:** set a tiny `config.max_turn_count` (or run a task it can't finish) so the
loop breaks on max steps, then confirm:

```bash
cat "$RUN"status.json   # "status": "truncated", with ended_at
```

**Interrupted:** start a run, hit **Ctrl-C**, then confirm:

```bash
cat "$RUN"status.json   # "status": "interrupted", with ended_at
```

**Error:** temporarily `raise RuntimeError("boom")` inside the loop, run, and confirm
`"status": "error"` with an `"error": "boom"` field — then remove the test raise.

In all five cases the run should also still shut down cleanly (recorder finalized, markdown
log written) — that's the `finally` doing its job.

---

## Gotchas & notes

- **`status.json` is overwritten, not appended.** It's the *current* state. The append-only
  history lives in `steps.jsonl`/`usage.jsonl`.
- **`finally` runs even on `KeyboardInterrupt`/most exceptions**, but **not** on `os._exit`,
  `SIGKILL`, or a power loss. That's why the backend keeps the log-mtime + `pid` fallback.
- **Don't let the status write raise.** It's intentionally wrapped in `try/except`; if it
  threw inside the `finally`, it could mask the real exception that ended the run.
- **`atexit.register(exit_cleanup, ...)`** still fires after `run_stardojo` returns; it's
  independent of this and not affected by the restructure.
- **Order in `finally` matters:** finalize the recorder and run the shutdown/markdown export
  *before* writing the terminal status, so a consumer that sees `completed` can trust the
  clips and `_log.md` are already on disk.

---

## Done when

- [ ] `write_run_status` exists and writes `runs/<run_id>/status.json` (overwrite, best-effort)
      (Edit 1).
- [ ] `run_stardojo` writes `running` with `task`/`started_at`/`pid` right after the run id is
      set (Edit 2).
- [ ] The loop is wrapped in `try/except/finally`; shutdown happens once in `finally`, and a
      terminal status (`completed`/`truncated`/`interrupted`/`error`) with `ended_at` is always
      written (Edit 3).
- [ ] `completed` vs `truncated` is keyed off `terminated` (task finished vs ran out of
      turns / env-truncated).
- [ ] Manually verified all five outcomes produce the right `status.json` and a clean
      shutdown.

Next step: **Part 2 — the FastAPI backend** (`RunParser` segments `stardojo.log` into steps
and merges `steps.jsonl` / `usage.jsonl` / `status.json` into a cached `manifest.json`).
```