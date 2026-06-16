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
_DEF_RE = re.compile(r"def\s+([A-Za-z_]\w*)\s*\(")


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

    # planning.jsonl stores the generated program as a raw code string (or None); normalize it to
    # the {name, code} shape the agent injection consumes, deriving the name like the planner does.
    program_code = plan_row.get("program")
    actions = [a for a in (plan_row.get("actions") or []) if a]
    if not program_code and not actions:
        raise CaptureError(f"step {step_num} of run {run_id!r} produced no program/actions to reuse")

    program = None
    if program_code:
        m = _DEF_RE.search(program_code)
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
