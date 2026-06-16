"""Capture a fixture from a run + step.

A *fixture* freezes the structured planning context of one step so models/prompts can be swept
against it offline. This is the **single** capture implementation, shared by the CLI
(``cli/make_fixture.py``) and the ``POST /api/fixtures`` endpoint, so the on-disk result is
identical regardless of entry point.

Layout written:

    fixtures/<fixture_id>/
        fixture.json
        images/0.jpeg, 1.jpeg, ...

Pure disk I/O — no game, no LLM.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from typing import Optional

PLANNING = "planning.jsonl"
OBSERVATIONS = "observations.jsonl"
IMAGES_DIR = "images"

_RUN_ID_RE = re.compile(r"^\d{8}_\d{6}_(.*)$")
_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class CaptureError(Exception):
    """Raised when a fixture cannot be captured (bad run/step, or missing structured obs)."""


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
            if not line:
                continue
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


def _unique_fixture_dir(fixtures_root: str, fixture_id: str) -> tuple[str, str]:
    """Return (fixture_id, dir), suffixing -2, -3, ... if the id already exists (never overwrite)."""
    base = fixture_id
    n = 1
    while True:
        candidate = base if n == 1 else f"{base}-{n}"
        path = os.path.join(fixtures_root, candidate)
        if not os.path.exists(path):
            return candidate, path
        n += 1


def capture_fixture(
    *,
    runs_root: str,
    fixtures_root: str,
    run_id: str,
    step_num: int,
    name: Optional[str] = None,
    full_obs: bool = False,
) -> dict:
    """Freeze run ``run_id`` step ``step_num`` into ``fixtures/<fixture_id>/``.

    Returns a small summary dict ``{id, name, source, task, num_images}``. Raises ``CaptureError``
    on bad input or when the run has no structured observation for the step (legacy runs).
    """
    run_dir = _safe_run_dir(runs_root, run_id)

    observations = {o["step_num"]: o for o in _read_jsonl(os.path.join(run_dir, OBSERVATIONS)) if "step_num" in o}
    obs_row = observations.get(step_num)
    if obs_row is None:
        raise CaptureError(
            f"no structured observation for step {step_num} in run {run_id!r} "
            f"(legacy run without observations.jsonl?)"
        )

    planning = {p["step_num"]: p for p in _read_jsonl(os.path.join(run_dir, PLANNING)) if "step_num" in p}
    plan_row = planning.get(step_num, {})
    run_images = plan_row.get("image_paths", [])  # run-relative, e.g. "images/step000000_0.jpeg"

    task = _task_from_run_id(run_id)
    fixture_id = _SAFE_RE.sub("_", f"{task}__{run_id}__step{step_num:06d}")
    fixture_id, fixture_dir = _unique_fixture_dir(fixtures_root, fixture_id)

    # Copy screenshots into the fixture so it is self-contained, renumbered 0,1,2,...
    img_out_dir = os.path.join(fixture_dir, IMAGES_DIR)
    os.makedirs(img_out_dir, exist_ok=True)
    fixture_image_paths = []
    for i, rel in enumerate(run_images):
        src = os.path.join(run_dir, os.path.basename(rel)) if os.path.dirname(rel) == "" else os.path.join(run_dir, rel)
        if not os.path.isfile(src):
            continue
        dst_name = f"{i}.jpeg"
        shutil.copy2(src, os.path.join(img_out_dir, dst_name))
        fixture_image_paths.append(f"{IMAGES_DIR}/{dst_name}")

    # Freeze the structured context. image_paths are rewritten to fixture-relative so the harness
    # can resolve them inside the fixture dir; the renderer only needs image_paths for embedding.
    params = dict(obs_row.get("params", {}))
    params["image_paths"] = list(fixture_image_paths)

    fixture = {
        "id": fixture_id,
        "name": name or f"{task} — run {run_id} step {step_num}",
        "created_at": time.time(),
        "source": {"run_id": run_id, "step_num": step_num},
        "task": {"name": task, "description": params.get("task_description")},
        "context": {
            "params": params,
            "prompt_version": obs_row.get("prompt_version"),
            "render_hash": obs_row.get("render_hash"),
            "image_paths": fixture_image_paths,
        },
        "notes": None,
    }

    os.makedirs(os.path.join(fixture_dir, "trials"), exist_ok=True)
    with open(os.path.join(fixture_dir, "fixture.json"), "w", encoding="utf-8") as f:
        json.dump(fixture, f, ensure_ascii=False, indent=2)

    return {
        "id": fixture_id,
        "name": fixture["name"],
        "source": fixture["source"],
        "task": fixture["task"],
        "num_images": len(fixture_image_paths),
    }
