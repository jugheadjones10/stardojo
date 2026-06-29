# Checkpoints: save, resume, and replay a run mid-task

## What this feature is

A **checkpoint** is a self-contained snapshot of an in-progress run that lets us
stop after any step and later resume from exactly that point — same Stardew save,
same generated skills, same agent history, same step counter.

Before this, a run was all-or-nothing: if it crashed on step 30 or you wanted to
inspect "what would the agent do from step 4", you had to re-run from step 0,
burning LLM calls and wall-clock time, and you could never reproduce the exact
world state because `init_task` + the agent's stochastic behavior never replays
identically.

A checkpoint captures the two halves of run state that matter:

1. **Game world** — the Stardew `SaveGame`, bundled into the run directory.
2. **Agent brain** — the dynamically generated skills and the rolling action
   history the planner conditions on.

Everything lives in one module, [`env/tasks/utils/checkpoints.py`](../env/tasks/utils/checkpoints.py),
and is wired into the run loop in [`env/llm_env.py`](../env/llm_env.py).

---

## Mental model

```
runs/<run_id>/
  checkpoints/
    initial/                         <- phase=initial, before step 0
      checkpoint.json
      save/SDCheckpoint_<run>_initial_initial/   <- bundled Stardew save
    step_000004_end/                 <- phase=end, after step 4 completed
      checkpoint.json
      save/SDCheckpoint_<run>_step000004_end/
    step_000007_abort/               <- phase=abort, crash/interrupt on step 7
      checkpoint.json
      save/...
```

Each checkpoint is a directory with:

- `checkpoint.json` — the **manifest** (metadata + agent brain snapshot).
- `save/<game_record_name>/` — a **bundled copy** of the Stardew save folder.

The manifest is the source of truth; the bundled save is referenced by a
relative path inside it so the whole checkpoint directory is movable/copyable.

---

## Why checkpoints are written after every step

Originally there was a `--checkpoint_interval N` knob. We dropped interval-based
writing: a checkpoint is now taken at the end of **every completed step** plus
once before step 0 (`initial`) and once on abort. The interval flag is kept only
as a deprecated no-op so old invocations don't break.

The write happens at the very end of `StarDojoLLM.step()`, after the task
evaluator has run, so the checkpoint always reflects a fully-settled world:

```494:498:env/llm_env.py
        self._write_checkpoint(
            phase="end",
            step_num=step_num,
            resume_step_num=self.step_num,
        )
```

Note the two step numbers. `step_num` is the step that just finished;
`resume_step_num` is `self.step_num` (already incremented), i.e. the step a
resume should *start* from. Keeping both means a checkpoint taken "at end of step
4" resumes cleanly into step 5.

`_write_checkpoint` is a thin, defensive wrapper: if there's no live game record
yet it does nothing, and any failure is logged but never crashes the run (a
checkpoint failure should not kill an otherwise-healthy run):

```397:423:env/llm_env.py
    def _write_checkpoint(self, phase, step_num, resume_step_num, abort_stage=None, error=None):
        if not self.current_game_record_name:
            return None
        try:
            manifest = checkpoints.write_checkpoint(
                proxy=self.task_proxy,
                agent=self.agent,
                work_dir=config.work_dir,
                current_game_record_name=self.current_game_record_name,
                task_name=self.task_name,
                task_id=self.task_id,
                phase=phase,
                step_num=step_num,
                resume_step_num=resume_step_num,
                abort_stage=abort_stage,
                error=error,
            )
            ...
        except Exception as e:
            logging.warning("checkpoint write failed for phase %s step %s: %s", phase, step_num, e)
            return None
```

The three phases (`initial`, `end`, `abort`) are written from three call sites in
`run_stardojo`: `initial` before the loop (only when not resuming), `end` inside
`step()`, and `abort` in the `KeyboardInterrupt` / `Exception` handlers, which
also record `abort_stage` (planning / execution / evaluation) and the error.

---

## The write path: `write_checkpoint`

This is the orchestrator. It does four things in order: pick names, tell the mod
to save the game (which reports the folder it *actually* wrote), bundle that
folder, and write the JSON manifest.

```108:169:env/tasks/utils/checkpoints.py
def write_checkpoint(
    *,
    proxy,
    agent,
    work_dir: str,
    current_game_record_name: str,
    ...
) -> dict:
    run_id = os.path.basename(os.path.abspath(work_dir))

    ckpt_dir = os.path.join(work_dir, "checkpoints", f"step_{int(step_num):06d}_{phase}")
    os.makedirs(ckpt_dir, exist_ok=True)

    record_name = f"SDCheckpoint_{run_id}_step{int(step_num):06d}_{phase}"

    # Stardew ignores the requested name and saves to <farmName>_<uniqueID>, so the mod
    # reports the folder it actually wrote. Bundle that folder into the checkpoint dir
    # under save/<record_name>/.
    actual_game_record_name = proxy.save_game_record(current_game_record_name)
    saves_root = load_save.get_save_path()
    bundled_game_record_path = os.path.join("save", record_name)
    _copy_game_record_dir(
        os.path.join(saves_root, actual_game_record_name),
        actual_game_record_name,
        os.path.join(ckpt_dir, bundled_game_record_path),
        record_name,
    )

    manifest = {
        "run_id": run_id,
        ...
        "game_record_name": record_name,
        "bundled_game_record_path": bundled_game_record_path,
        "source_game_record_name": actual_game_record_name,
        "generated_skills": snapshot_generated_skills(agent),
        "agent_history": snapshot_agent_history(agent),
    }
    if actual_game_record_name != current_game_record_name:
        manifest["requested_source_game_record_name"] = current_game_record_name
    ...
    return manifest
```

`phase` is always `"end"` (per-step) or `"abort"` (crash/interrupt); the directory
(`step_<NNNNNN>_<phase>`) and `record_name` are derived inline from `run_id` and
`step_num`.

### Telling the mod to save — and getting the real folder name

`proxy.save_game_record(...)` drives Stardew's incremental save coroutine to
completion, then returns the folder Stardew actually wrote to:

```375:389:StardojoMod/actions/ActionsAPI.cs
        // Returns the actual save-folder name Stardew wrote to. SaveGame.Save() ignores any
        // requested name and writes to <farmName>_<uniqueIDForThisGame>, so the caller cannot
        // know the destination ahead of time. Constants.SaveFolderName is that exact folder.
        public async static Task<string> save_game_record(string record_name, Mod mod)
        {
            mod.Monitor.Log($"Try saving current game for checkpoint: {record_name}");
            IEnumerator<int> save = SaveGame.Save();
            while (save.MoveNext())
            {
                await Task.Yield();
            }
            string savedName = StardewModdingAPI.Constants.SaveFolderName;
            mod.Monitor.Log($"Saved current game to record folder: {savedName}");
            return savedName;
        }
```

The dispatcher serializes the method's return value with `ToString()`, so the
string travels back over the socket and `InitTaskProxy.save_game_record` returns
it to Python.

---

## Why the mod reports the name (the subtle part)

`SaveGame.Save()` takes **no destination argument**. It always writes to a folder
derived from the loaded game's identity — `<farmName>_<uniqueIDForThisGame>` — and
that identity is baked into the save XML, not into the folder we loaded from.

So the name we pass to `save_game_record` is only a hint, and it routinely does
**not** match where the bytes land:

- **Fresh run.** The harness loads a *per-port* copy like `StarDojo_123_Port_6000`
  (see `copy_save_folder` in [`load_save.py`](../env/tasks/utils/load_save.py)),
  but `SaveGame.Save()` writes the canonical `StarDojo_123`.
- **Resumed run.** We load a materialized checkpoint folder like
  `SDCheckpoint_<run>_step000004_end`, whose internal uniqueID is still the
  original — so the save *still* lands in `StarDojo_123`. Worse, the materialized
  folder is deleted right after load, so guessing "the requested name" would point
  at a folder that no longer exists.

Rather than guess from the Python side (we previously scanned every save folder and
picked whichever was modified most recently), the mod simply reports
`Constants.SaveFolderName` — SMAPI's name for the current save's folder, exactly
what `SaveGame.Save()` used. `write_checkpoint` bundles from there and records both
names: `source_game_record_name` (what was actually saved) and, when it differs,
`requested_source_game_record_name` (what we asked for).

> **Note on parallelism.** Checkpoints are only written from the single-instance
> runner (`llm_env.py`); the multi-task/parallel harnesses never call
> `write_checkpoint`. This matters because per-port copies of one template share the
> same uniqueID, so parallel instances would all save to the *same* canonical folder —
> a collision neither the old nor the new scheme resolves.

---

## Bundling: making a checkpoint self-contained

We don't want checkpoints to depend on the global Stardew saves directory (which
gets overwritten by the next run). `bundle_game_record` copies the live save
*into the checkpoint directory* under `save/<dest_record_name>/` and returns the
**relative** path that goes into the manifest:

```76:89:env/tasks/utils/checkpoints.py
def bundle_game_record(
    source_record_name: str,
    dest_record_name: str,
    checkpoint_path: str,
) -> str:
    saves_root = load_save.get_save_path()
    relative_path = os.path.join("save", dest_record_name)
    _copy_game_record_dir(
        os.path.join(saves_root, source_record_name),
        source_record_name,
        os.path.join(checkpoint_path, relative_path),
        dest_record_name,
    )
    return relative_path
```

The shared `_copy_game_record_dir` copies the folder and renames the inner main
save file to the destination record name. Stardew stores the world in a file
named identically to its folder, so the inner file must be renamed (the
destination folder name is already chosen by the caller's `dest` path) for the
save to be loadable under the new name:

```13:30:env/tasks/utils/checkpoints.py
def _copy_game_record_dir(
    src: str,
    source_record_name: str,
    dest: str,
    dest_record_name: str,
) -> str:
    if not os.path.isdir(src):
        raise FileNotFoundError(f"source save record not found: {source_record_name}")
    if os.path.exists(dest):
        shutil.rmtree(dest)
    shutil.copytree(src, dest)

    src_main = os.path.join(dest, source_record_name)
    dest_main = os.path.join(dest, dest_record_name)
    if os.path.exists(src_main):
        os.rename(src_main, dest_main)
    return dest
```

`test_write_checkpoint_bundles_actual_saved_record_in_run` asserts the bundled
file contains the *live* state and that nothing leaks into the global saves dir.

---

## Snapshotting the agent brain

Two pairs of pure functions capture and restore the non-world half of run state.

**Generated skills.** Only skills the agent *wrote during the run* are captured —
the built-in registry is excluded by diffing against `skill_registered`:

```188:208:env/tasks/utils/checkpoints.py
def snapshot_generated_skills(agent) -> list[dict]:
    registry = agent.skill_registry
    builtins = set(getattr(registry, "skill_registered", {}) or {})
    skills = []
    for name, skill in registry.skills.items():
        if name in builtins:
            continue
        code = getattr(skill, "skill_code", "") or ""
        if code:
            skills.append({"name": name, "code": code})
    return skills


def restore_generated_skills(agent, skills: list[dict]) -> None:
    for skill in skills or []:
        code = skill.get("code") if isinstance(skill, dict) else None
        if code:
            agent.skill_registry.register_program_from_code(code, overwrite=True)
    ...
```

**Action history.** The planner conditions on a bounded rolling history; we save
it as a plain list and restore it back into a `deque` capped at the agent's
`history_max_steps`:

```211:217:env/tasks/utils/checkpoints.py
def snapshot_agent_history(agent) -> list[dict]:
    return list(getattr(agent, "history", []) or [])


def restore_agent_history(agent, history: list[dict]) -> None:
    max_steps = getattr(agent, "history_max_steps", 20)
    agent.history = deque(history or [], maxlen=max_steps)
```

---

## The resume path

Resuming is the write path in reverse, driven by `--resume-from-checkpoint` in
`run_stardojo`.

### 1. Resolve the checkpoint id to a manifest

Pass the `game_record_name` from `checkpoint.json` — e.g.
`SDCheckpoint_20260624_173626_open_complete_spring_task_bundle_step000004_end`.
`resolve_checkpoint` parses that id into a direct path under `runs/` (no globbing),
loads the manifest, and stamps `_checkpoint_path` so later steps can find the
bundled save:

```173:207:env/tasks/utils/checkpoints.py
_CHECKPOINT_ID_RE = re.compile(r"^SDCheckpoint_(.+)_step(\d{6})_(end|abort)$")

def resolve_checkpoint(checkpoint_id: str, runs_root: str) -> dict:
    ...
    run_id, step_num, phase = match.groups()
    path = os.path.join(
        runs_root,
        run_id,
        "checkpoints",
        f"step_{step_num}_{phase}",
        "checkpoint.json",
    )
    ...
```

The id encodes everything needed: `runs/<run_id>/checkpoints/step_<NNNNNN>_<phase>/checkpoint.json`.

### 2. Restore the brain, then the step counter

```603:613:env/llm_env.py
    if resume_checkpoint is not None:
        checkpoints.restore_generated_skills(
            react_agent,
            resume_checkpoint.get("generated_skills", []),
        )
        checkpoints.restore_agent_history(
            react_agent,
            resume_checkpoint.get("agent_history", []),
        )

    initial_step_num = int((resume_checkpoint or {}).get("resume_step_num", 0))
```

### 3. Materialize the bundled save back into the global saves dir

Stardew can only load saves from its real saves directory, so the bundled copy is
expanded back out — but tracked so we can delete it afterward and not pollute the
global dir:

```92:115:env/tasks/utils/checkpoints.py
def materialize_checkpoint_game_record(manifest: dict) -> str:
    record_name = manifest["game_record_name"]
    bundled_path = manifest.get("bundled_game_record_path")
    if not bundled_path:
        return record_name

    checkpoint_file = manifest.get("_checkpoint_path")
    if not checkpoint_file:
        raise ValueError("bundled checkpoint is missing _checkpoint_path")

    checkpoint_root = os.path.abspath(os.path.dirname(checkpoint_file))
    source = os.path.abspath(os.path.join(checkpoint_root, bundled_path))
    if os.path.commonpath([checkpoint_root, source]) != checkpoint_root:
        raise ValueError("bundled game record path escapes checkpoint directory")
    ...
    _MATERIALIZED_GAME_RECORDS.add(record_name)
    return record_name
```

The `commonpath` guard is a path-traversal check: a manifest can't point
`bundled_game_record_path` outside its own checkpoint directory. If a manifest has
no bundled path (legacy checkpoints), it falls back to assuming a global record of
that name already exists — covered by
`test_materialize_old_checkpoint_uses_existing_global_record`.

### 4. Load it and hand off to the env

The materialized name is passed into `StarDojoLLM`, which loads it instead of
running `init_task`, and adopts it as the live record so the *next* checkpoint
chains correctly:

```200:206:env/llm_env.py
        if task is not None:
            self.action_proxy.wait_for_server()
            if resume_game_record_name:
                self.task_proxy.load_game_record_until_world_ready(resume_game_record_name)
                self.current_game_record_name = resume_game_record_name
            else:
                self.current_game_record_name = task.init_task(self.task_proxy)
```

### 5. Clean up the materialized copy

Immediately after construction (load is synchronous, so the world is in memory by
now) the temporary global copy is removed. Only records we materialized are
deletable — `remove_materialized_game_record` no-ops on anything else, so we can
never accidentally delete a real save:

```638:640:env/llm_env.py
    finally:
        if resume_game_record_name is not None:
            checkpoints.remove_materialized_game_record(resume_game_record_name)
```

```118:126:env/tasks/utils/checkpoints.py
def remove_materialized_game_record(record_name: str) -> bool:
    if record_name not in _MATERIALIZED_GAME_RECORDS:
        return False

    save_dir = os.path.join(load_save.get_save_path(), record_name)
    if os.path.isdir(save_dir):
        shutil.rmtree(save_dir)
    _MATERIALIZED_GAME_RECORDS.discard(record_name)
    return True
```

When resuming, `run_stardojo` also skips the `initial` checkpoint and records
`resumed_from_checkpoint` / `resumed_from_game_record` in the run status so the
provenance of a resumed run is visible.

---

## Manifest reference

A real `end` manifest (trimmed) from a run:

```json
{
  "run_id": "20260619_121306_open_complete_spring_task_bundle",
  "task_name": "open",
  "task_id": 1,
  "created_at": 1781844100.65,
  "phase": "end",
  "step_num": 4,
  "resume_step_num": 5,
  "game_record_name": "StarDojo_406041616",
  "bundled_game_record_path": "save/SDCheckpoint_..._step000004_end",
  "source_game_record_name": "StarDojo_406041616_Port_6000",
  "generated_skills": [ { "name": "inventory_slot", "code": "def ..." } ],
  "agent_history": [ ... ]
}
```

| Field | Meaning |
|-------|---------|
| `phase` | `initial` / `end` / `abort` |
| `step_num` | Step that produced this checkpoint |
| `resume_step_num` | Step a resume should start from |
| `game_record_name` | Checkpoint-local save name (used when materializing) |
| `bundled_game_record_path` | Relative path to the bundled save in the checkpoint dir |
| `source_game_record_name` | Folder Stardew actually wrote |
| `requested_source_game_record_name` | Only present if it differed from above |
| `generated_skills` | Agent-authored skills, restored on resume |
| `agent_history` | Rolling planner history, restored on resume |
| `abort_stage` / `error` | Only on `abort` checkpoints |

---

## CLI usage

```bash
# Normal run — checkpoints written automatically after every step.
python -m env.llm_env --task_name open --task_id 1

# Resume using the game_record_name from checkpoint.json.
python -m env.llm_env --task_name open --task_id 1 \
  --resume-from-checkpoint SDCheckpoint_20260624_173626_open_complete_spring_task_bundle_step000004_end
```

The wiring for the flag:

```555:560:env/llm_env.py
    resume_checkpoint = None
    if resume_from_checkpoint:
        resume_checkpoint = checkpoints.resolve_checkpoint(
            resume_from_checkpoint,
            runs_root=assemble_project_path("./runs"),
        )
```

`--checkpoint_interval` still parses but is documented as deprecated and has no
effect.

---

## Tests

[`specs/checkpoints_test.py`](../specs/checkpoints_test.py) covers the three
behaviors most likely to silently break:

- **Bundling** — `write_checkpoint` bundles the folder the mod reports (not the
  per-port name the harness loaded from); the bundled file holds live state,
  nothing leaks into the global saves dir, and both source names are recorded.
- **Materialize + remove round-trip** — a bundled record expands into the saves
  dir and is fully cleaned up.
- **Legacy fallback** — a manifest without a bundled path uses an existing global
  record and is not deleted.

---

## Design notes / gotchas

- **Checkpoint failures are non-fatal.** `_write_checkpoint` swallows and logs
  errors; a bad checkpoint never kills a healthy run.
- **The mod reports the actual save folder.** Never assume the requested
  `record_name` is where Stardew wrote — `SaveGame.Save()` ignores it and writes
  to `<farmName>_<uniqueID>`. `save_game_record` returns `Constants.SaveFolderName`
  so the caller knows the real destination.
- **Materialized records are tracked, not name-matched.** Cleanup only touches
  folders this process created, so a resume can never delete a template or live
  save.
- **`resume_step_num` vs `step_num`.** Resuming uses `resume_step_num` (the next
  step), so a chain of resumes advances correctly instead of repeating a step.
- **Self-containment.** A checkpoint directory carries its own save, so you can
  copy a `runs/<id>/checkpoints/<ckpt>/` folder elsewhere and still resume from
  it (as long as the run dir structure around it is intact for globbing, or you
  pass the `checkpoint.json` path directly).
