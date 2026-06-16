# Reuse a prior step's output (zero-token replay of step 0)

## Goal

Avoid paying tokens to regenerate a long program we already have. Let a run **inject a
previously generated program + its action call** as the output of its first planning step
(step 0), skipping the LLM call entirely. Every later step plans normally.

Decisions (from refinement):

- **Mode:** zero-token replay. Inject a prior step's `program` + `actions` as step 0's output;
  no LLM call for that step.
- **Source:** a viewer button (sibling of "Save as fixture") that saves a step's *output* to a
  reusable artifact, then a CLI flag `--reuse-from <id-or-path>` consumes it.
- **Scope:** step 0 only. Steps 1+ always plan with the LLM.
- **Fallback:** if the artifact is empty or the program fails to register, fall through to normal
  LLM planning for step 0 (no crash, no stop).
- **Persistence:** one-off. The artifact is read from disk at startup; no cross-run skill library.

## Why this is cheap and safe

The expensive part of a step is the LLM writing the program (we saw a step burn the entire 8192
output-token budget). The program and its call are already persisted per step in
`runs/<run_id>/planning.jsonl` (`program`, `actions`). Re-using them is pure disk I/O. Step 0 is
the natural injection point because it is the "write the big program" step; subsequent steps are
typically short follow-ups that the LLM should still decide based on live state.

---

## Artifact format

New top-level dir `replays/` (sibling of `fixtures/`). One artifact per saved step output:

```
replays/<replay_id>/
    replay.json
```

`replay.json`:

```json
{
  "id": "farming_clear_all_debris_in_farm__20260608_172857_..._step000000",
  "name": "clear debris — reusable program",
  "created_at": 1780912345.0,
  "source": { "run_id": "20260608_172857_farming_clear_all_debris_in_farm", "step_num": 0 },
  "task": { "name": "farming_clear_all_debris_in_farm" },
  "program": { "name": "clear_all_debris_in_farm", "code": "def clear_all_debris_in_farm(...):\n    ..." },
  "actions": ["clear_all_debris_in_farm()"]
}
```

Only `program` + `actions` are functionally required; the rest is provenance. No images (this is
output, not input — unlike a fixture).

---

## 1. Backend capture — `viewer/backend/replay_capture.py` (new)

Mirrors `fixture_capture.py`, but freezes the **output** of a step instead of its input. Reuses
the same path-safety + unique-id helpers (copied to keep the two capture modules independent).

```python
"""Capture a replay artifact from a run + step.

A *replay* freezes the generated OUTPUT of one step (the program + its action call) so a future
run can inject it as step 0 without calling the LLM. Pure disk I/O — no game, no LLM.

Layout written:

    replays/<replay_id>/replay.json
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Optional

PLANNING = "planning.jsonl"
_RUN_ID_RE = re.compile(r"^\d{8}_\d{6}_(.*)$")
_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class CaptureError(Exception):
    """Raised when a replay cannot be captured (bad run/step, or the step has no program)."""


def _task_from_run_id(run_id: str) -> str:
    m = _RUN_ID_RE.match(run_id)
    return m.group(1) if m else run_id


def _read_jsonl(path: str) -> list:
    out = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def _safe_run_dir(runs_root: str, run_id: str) -> str:
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise CaptureError(f"invalid run_id: {run_id!r}")
    root = os.path.abspath(runs_root)
    run_dir = os.path.abspath(os.path.join(root, run_id))
    if os.path.commonpath([root, run_dir]) != root or not os.path.isdir(run_dir):
        raise CaptureError(f"run not found: {run_id!r}")
    return run_dir


def _unique_dir(root: str, base_id: str) -> tuple[str, str]:
    n = 1
    while True:
        candidate = base_id if n == 1 else f"{base_id}-{n}"
        path = os.path.join(root, candidate)
        if not os.path.exists(path):
            return candidate, path
        n += 1


def capture_replay(
    *,
    runs_root: str,
    replays_root: str,
    run_id: str,
    step_num: int,
    name: Optional[str] = None,
) -> dict:
    """Freeze run ``run_id`` step ``step_num`` OUTPUT into ``replays/<replay_id>/replay.json``."""
    run_dir = _safe_run_dir(runs_root, run_id)

    planning = {p["step_num"]: p for p in _read_jsonl(os.path.join(run_dir, PLANNING)) if "step_num" in p}
    plan_row = planning.get(step_num)
    if plan_row is None:
        raise CaptureError(f"no planning record for step {step_num} in run {run_id!r}")

    # planning.jsonl stores the generated program as a raw code STRING (or None). Normalize it to
    # the {name, code} shape the agent injection consumes, deriving the name like the planner does.
    program_code = plan_row.get("program")
    actions = [a for a in (plan_row.get("actions") or []) if a]
    if not program_code and not actions:
        raise CaptureError(f"step {step_num} of run {run_id!r} produced no program/actions to reuse")

    program = None
    if program_code:
        m = _DEF_RE.search(program_code)   # _DEF_RE = re.compile(r"def\s+([A-Za-z_]\w*)\s*\(")
        program = {"name": m.group(1) if m else None, "code": program_code}

    task = _task_from_run_id(run_id)
    base_id = _SAFE_RE.sub("_", f"{task}__{run_id}__step{step_num:06d}")
    replay_id, replay_dir = _unique_dir(replays_root, base_id)
    os.makedirs(replay_dir, exist_ok=True)

    replay = {
        "id": replay_id,
        "name": name or f"{task} — run {run_id} step {step_num}",
        "created_at": time.time(),
        "source": {"run_id": run_id, "step_num": step_num},
        "task": {"name": task},
        "program": program,
        "actions": actions,
    }
    with open(os.path.join(replay_dir, "replay.json"), "w", encoding="utf-8") as f:
        json.dump(replay, f, ensure_ascii=False, indent=2)

    return {
        "id": replay_id,
        "name": replay["name"],
        "source": replay["source"],
        "program_name": (program or {}).get("name"),
        "num_actions": len(actions),
    }
```

## 2. Backend route — `viewer/backend/app.py`

Add a `REPLAYS_ROOT` constant next to `FIXTURES_ROOT`, and one POST route next to
`POST /api/fixtures`.

```python
from .replay_capture import CaptureError as ReplayCaptureError, capture_replay
...
REPLAYS_ROOT = os.environ.get("STARDOJO_REPLAYS_ROOT") or str(_REPO_ROOT / "replays")
...

@app.post("/api/replays")
def create_replay(body: dict = Body(...)):
    """Capture a reusable step output (program + actions) from a run + step.
    Body: `{ run_id, step_num, name? }`."""
    run_id, step_num = body.get("run_id"), body.get("step_num")
    if not run_id or step_num is None:
        raise HTTPException(400, "run_id and step_num are required")
    try:
        return capture_replay(
            runs_root=RUNS_ROOT,
            replays_root=REPLAYS_ROOT,
            run_id=run_id,
            step_num=int(step_num),
            name=body.get("name"),
        )
    except ReplayCaptureError as e:
        raise HTTPException(409, str(e))
```

(`fixture_capture.CaptureError` and `replay_capture.CaptureError` are distinct classes, so the
import is aliased to avoid a name clash.)

## 3. Frontend — `viewer/frontend/src/lib/api.ts`

```ts
// Capture a reusable step output (program + actions) from a run + step.
export async function saveReplay(runId: string, stepNum: number, name?: string) {
  const res = await fetch(`/api/replays`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ run_id: runId, step_num: stepNum, name: name || undefined }),
  })
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`)
  return res.json() as Promise<{ id: string; name: string }>
}
```

## 4. Frontend — `viewer/frontend/src/components/StepPanel.tsx`

A second button beside "Save as fixture". On success we show the `--reuse-from` id so it can be
copied straight into a CLI invocation.

```tsx
import { deleteRun, saveFixture, saveReplay, type Manifest, type Step } from "@/lib/api"
...
async function handleSaveReplay() {
  if (!run || !step) return
  const name = window.prompt(
    `Save step ${step.step_num} OUTPUT (program + actions) as a reusable replay. Optional name:`,
    `${run.task} — step ${step.step_num} program`,
  )
  if (name === null) return
  setSaving(true)
  try {
    const rp = await saveReplay(run.id, step.step_num, name)
    window.alert(`Saved replay: ${rp.id}\n\nReuse with:\n  --reuse-from ${rp.id}`)
  } catch {
    window.alert("Failed to save replay (does this step have a generated program?).")
  } finally {
    setSaving(false)
  }
}
```

```tsx
{/* next to the existing "Save as fixture" button */}
<Button
  variant="outline"
  size="sm"
  onClick={handleSaveReplay}
  disabled={!step || step.state === "active" || !step.program || saving}
>
  <Repeat />
  Save step output
</Button>
```

(`Repeat` imported from `lucide-react`; disabled when the step has no `program`.)

## 5. CLI flag — `env/llm_env.py`

Add the arg, thread it through `run_stardojo`, and stash it on the config singleton (same pattern
as `config.checkpoint_interval`).

```python
# argparse
parser.add_argument("--reuse-from", dest="reuse_from", type=str, default=None,
                    help="Replay id (under replays/) or path to a replay.json. Its program + "
                         "actions are injected as step 0's output, skipping that LLM call.")
...
run_stardojo(
    ...,
    obs_filtering=args.obs_filtering,
    reuse_from=args.reuse_from,
)
```

```python
def run_stardojo(
    ...,
    obs_filtering: bool = False,
    reuse_from: str | None = None,
):
    ...
    config.obs_filtering_enabled = obs_filtering
    config.reuse_from = reuse_from   # consumed by StalleyAgent at step 0
```

## 6. Agent — load + inject — `agent/stardojo/stardojo_stalley_agent.py`

### 6a. Resolve + load the artifact in `__init__`

```python
# Near the other module constants.
# get_project_root() returns the agent/ dir; replays/ lives at the REPO root (its parent),
# matching where the viewer backend writes them (_REPO_ROOT / "replays").
from stardojo.utils.file_utils import get_project_root
_REPLAYS_ROOT = os.path.join(os.path.dirname(get_project_root()), "replays")
```

```python
# End of __init__, after self.history is set up:
# Zero-token step-0 replay: optionally load a prior step's saved output. Consumed once, on the
# first planning step; any failure falls through to normal LLM planning.
self._reuse_artifact = self._load_reuse_artifact(getattr(config, "reuse_from", None))
self._reuse_consumed = False
```

```python
def _load_reuse_artifact(self, reuse_from):
    """Resolve --reuse-from (a replay id or a path to replay.json) and load it. Returns the
    artifact dict, or None when not provided / unreadable (so the run just plans normally)."""
    if not reuse_from:
        return None
    if os.path.isfile(reuse_from):
        path = reuse_from
    else:
        path = os.path.join(_REPLAYS_ROOT, reuse_from, "replay.json")
    try:
        with open(path, encoding="utf-8") as f:
            artifact = json.load(f)
        logger.write(f"Loaded reuse artifact {artifact.get('id', reuse_from)} for step-0 injection.")
        return artifact
    except Exception as e:
        logger.warn(f"--reuse-from {reuse_from!r} could not be loaded ({e}); planning normally.")
        return None
```

### 6b. Inject at the top of `run_planning`

```python
def run_planning(self, obs, step_num, image_obs=True):
    # Zero-token replay: on the first planning step, inject a saved program + actions instead of
    # calling the LLM. Returns the same shape (skill_steps) as the normal path. Any miss (no
    # artifact / wrong step / empty / registration failure) returns None and we plan normally.
    injected = self._maybe_inject_reused_plan(obs, step_num)
    if injected is not None:
        return injected

    # ... existing LLM planning path unchanged ...
```

### 6c. The injection helper

Mirrors the post-`plan_once` tail of `run_planning` (register skill → build actions string →
record history → log), but with no model call.

```python
def _maybe_inject_reused_plan(self, obs, step_num):
    if step_num != 0 or self._reuse_artifact is None or self._reuse_consumed:
        return None
    self._reuse_consumed = True  # attempt at most once; on failure we fall back to the LLM

    artifact = self._reuse_artifact
    program = (artifact.get("program") or {}).get("code") or ""
    actions = [a for a in (artifact.get("actions") or []) if a]
    if not program and not actions:
        logger.warn("reuse artifact has no program/actions; falling back to LLM planning.")
        return None

    logger.write(f"Injecting reused output from {artifact.get('id')} "
                 f"(source {artifact.get('source')}); skipping LLM call for step 0.")

    created_skill = None
    if program:
        register_success, register_info = self.gm.add_new_skill(skill_code=program)
        if not register_success:
            logger.warn(f"Reused skill registration failed: {register_info}; falling back to LLM.")
            return None
        created_skill, _ = self.skill_registry.convert_code_to_skill_info(program)
        self._refresh_skill_library()

    skill_steps = actions or [""]
    actions_str = "[" + ",".join(skill_steps) + "]" if len(skill_steps) > 1 else str(skill_steps[0])
    reasoning = f"(reused from {artifact.get('id')}; no LLM call)"
    print(f"Actions:\n {actions_str}")
    print(f"Action Planning Reasoning:\n {reasoning}")

    self._record_history(step_num, reasoning, created_skill, skill_steps)
    # raw_response=None marks this step as injected (no prompt/response). We deliberately skip
    # _log_observation: there was no rendered prompt, so there is nothing to reconstruct.
    self._log_planning(step_num, obs, None, reasoning, program, skill_steps, error=None)
    return skill_steps
```

Notes:
- `_log_planning` already accepts `raw_response=None`; the viewer will show an empty LLM
  output for the step, which is accurate (no call was made).
- We skip `_log_observation` for the injected step so the viewer doesn't try to reconstruct a
  prompt that never existed. (Alternative: log a stub with `render_hash=None` — left out to keep
  "no prompt" honest. Flag if you'd prefer a visible "reused" marker in the LLM-input pane.)
- Token/usage logging is naturally skipped (no `result.usage`), so `usage.jsonl` correctly has no
  row for step 0.

---

## Control flow summary

```
run_stardojo(--reuse-from X)
  └─ config.reuse_from = X
       └─ StalleyAgent.__init__  → self._reuse_artifact = load(X)
            └─ step 0: run_planning
                 ├─ _maybe_inject_reused_plan → register + execute saved program  (0 tokens)
                 │     └─ on any miss/failure → return None → normal LLM planning
                 └─ step 1+: normal LLM planning (artifact already consumed)
```

## Files touched

| File | Change |
|---|---|
| `viewer/backend/replay_capture.py` | **new** — `capture_replay()` |
| `viewer/backend/app.py` | `REPLAYS_ROOT` + `POST /api/replays` |
| `viewer/frontend/src/lib/api.ts` | `saveReplay()` |
| `viewer/frontend/src/components/StepPanel.tsx` | "Save step output" button + handler |
| `env/llm_env.py` | `--reuse-from` arg → `run_stardojo` → `config.reuse_from` |
| `agent/stardojo/stardojo_stalley_agent.py` | load artifact + `_maybe_inject_reused_plan` |

## Tests (`specs/`)

- `replay_capture_test.py`: round-trip — write a fake run with `planning.jsonl`, capture, assert
  `replay.json` has the program + actions; assert `CaptureError` when the step has neither.
- `stalley_agent_planning_test.py` (extend): with `_reuse_artifact` set, `run_planning(step_num=0)`
  registers the program and returns its actions **without** calling `plan_once`/the provider;
  `step_num=1` ignores the artifact and goes through the provider; an artifact whose program
  fails to register falls back to the provider.

## Out of scope (call out, not building)

- Multi-step / full-run replay (we chose step 0 only).
- A persistent cross-run skill library (we chose one-off).
- A replays browser in the viewer (only a save button + CLI consume for now).
```
