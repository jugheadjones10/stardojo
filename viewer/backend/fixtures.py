"""FixtureParser — read-only (+ lazy-render) surface over the ``fixtures/`` directory.

Mirrors ``RunParser`` for runs. Fixtures and their trials are produced elsewhere (the capture
helper and ``cli/run_fixture_eval.py``); this module only reads them and re-renders prompts on
demand via the shared renderer, so no prompt text is ever stored.

    fixtures/<fixture_id>/
        fixture.json
        images/*.jpeg
        trials/<trial_id>.json
"""

from __future__ import annotations

import json
import os
from typing import Optional

from .agent_bridge import render_text_messages
from .pricing import step_cost

FIXTURE_JSON = "fixture.json"
TRIALS_DIR = "trials"
IMAGES_DIR = "images"


def _read_json(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


class FixtureParser:
    def __init__(self, fixtures_root: str, pricing: dict):
        self.fixtures_root = fixtures_root
        self.pricing = pricing

    # -- locating fixtures -------------------------------------------------

    def fixture_dir(self, fixture_id: str) -> str:
        return os.path.join(self.fixtures_root, fixture_id)

    def _safe_id(self, fixture_id: str) -> bool:
        return bool(fixture_id) and not any(c in fixture_id for c in ("/", "\\", "..",))

    def is_fixture(self, fixture_id: str) -> bool:
        return self._safe_id(fixture_id) and os.path.isfile(
            os.path.join(self.fixture_dir(fixture_id), FIXTURE_JSON)
        )

    def list_fixture_ids(self) -> list:
        if not os.path.isdir(self.fixtures_root):
            return []
        return [
            name
            for name in os.listdir(self.fixtures_root)
            if os.path.isfile(os.path.join(self.fixtures_root, name, FIXTURE_JSON))
        ]

    # -- fixtures ----------------------------------------------------------

    def list_fixtures(self) -> list:
        out = []
        for fid in self.list_fixture_ids():
            fx = _read_json(os.path.join(self.fixture_dir(fid), FIXTURE_JSON)) or {}
            out.append(
                {
                    "id": fid,
                    "name": fx.get("name", fid),
                    "task": fx.get("task"),
                    "source": fx.get("source"),
                    "created_at": fx.get("created_at"),
                    "num_trials": len(self._trial_files(fid)),
                }
            )
        out.sort(key=lambda r: (r.get("created_at") or 0), reverse=True)
        return out

    def get_fixture(self, fixture_id: str) -> Optional[dict]:
        if not self.is_fixture(fixture_id):
            return None
        fx = _read_json(os.path.join(self.fixture_dir(fixture_id), FIXTURE_JSON)) or {}
        context = fx.get("context", {})
        return {
            "id": fixture_id,
            "name": fx.get("name", fixture_id),
            "task": fx.get("task"),
            "source": fx.get("source"),
            "created_at": fx.get("created_at"),
            "notes": fx.get("notes"),
            "prompt_version": context.get("prompt_version"),
            "params": context.get("params", {}),
            "images": context.get("image_paths", []),
            "num_trials": len(self._trial_files(fixture_id)),
        }

    # -- trials ------------------------------------------------------------

    def _trial_files(self, fixture_id: str) -> list:
        d = os.path.join(self.fixture_dir(fixture_id), TRIALS_DIR)
        if not os.path.isdir(d):
            return []
        return sorted(f for f in os.listdir(d) if f.endswith(".json"))

    def list_trials(self, fixture_id: str) -> list:
        out = []
        for fname in self._trial_files(fixture_id):
            t = _read_json(os.path.join(self.fixture_dir(fixture_id), TRIALS_DIR, fname)) or {}
            usage = t.get("usage") or {}
            program = t.get("program") or {}
            out.append(
                {
                    "trial_id": t.get("trial_id", fname[:-5]),
                    "model": t.get("model"),
                    "prompt_version": t.get("prompt_version"),
                    "status": "error" if t.get("error") else "ok",
                    "tokens": usage.get("total_tokens"),
                    "cost_usd": t.get("cost_usd"),
                    "latency_ms": t.get("latency_ms"),
                    "program_name": program.get("name"),
                    "created_at": t.get("created_at"),
                }
            )
        out.sort(key=lambda r: (r.get("created_at") or 0))
        return out

    def get_trial(self, fixture_id: str, trial_id: str) -> Optional[dict]:
        if not self.is_fixture(fixture_id) or not self._safe_id(trial_id):
            return None
        path = os.path.join(self.fixture_dir(fixture_id), TRIALS_DIR, f"{trial_id}.json")
        trial = _read_json(path)
        if trial is None:
            return None

        # Re-render the prompt lazily from the fixture context + this trial's prompt version.
        fx = _read_json(os.path.join(self.fixture_dir(fixture_id), FIXTURE_JSON)) or {}
        params = fx.get("context", {}).get("params", {})
        version = trial.get("prompt_version")
        messages, recomputed = render_text_messages(params, version)
        stored = trial.get("render_hash")
        trial["prompt_messages"] = messages
        trial["render_drift"] = bool(stored and recomputed and stored != recomputed)
        return trial
