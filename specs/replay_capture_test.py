import importlib.util
import json
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# replay_capture.py uses only the stdlib (no relative imports), so load it directly by path to
# avoid depending on the viewer package being importable.
_spec = importlib.util.spec_from_file_location(
    "replay_capture", PROJECT_ROOT / "viewer" / "backend" / "replay_capture.py"
)
replay_capture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(replay_capture)


def _write_run(runs_root: Path, run_id: str, planning_rows: list[dict]) -> None:
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True)
    with open(run_dir / "planning.jsonl", "w", encoding="utf-8") as f:
        for row in planning_rows:
            f.write(json.dumps(row) + "\n")


def test_capture_replay_freezes_program_and_actions(tmp_path):
    runs_root = tmp_path / "runs"
    replays_root = tmp_path / "replays"
    run_id = "20260608_172857_farming_clear_all_debris_in_farm"
    # planning.jsonl stores program as a raw code STRING (not a dict).
    _write_run(runs_root, run_id, [
        {"step_num": 0,
         "program": "def clear_all_debris_in_farm():\n    pass",
         "actions": ["clear_all_debris_in_farm()"]},
    ])

    summary = replay_capture.capture_replay(
        runs_root=str(runs_root), replays_root=str(replays_root),
        run_id=run_id, step_num=0, name="my reusable program",
    )

    assert summary["program_name"] == "clear_all_debris_in_farm"
    assert summary["num_actions"] == 1

    saved = json.loads((replays_root / summary["id"] / "replay.json").read_text())
    assert saved["name"] == "my reusable program"
    assert saved["source"] == {"run_id": run_id, "step_num": 0}
    assert saved["program"]["code"] == "def clear_all_debris_in_farm():\n    pass"
    assert saved["actions"] == ["clear_all_debris_in_farm()"]
    assert saved["task"]["name"] == "farming_clear_all_debris_in_farm"


def test_capture_replay_raises_when_step_has_no_program_or_actions(tmp_path):
    runs_root = tmp_path / "runs"
    replays_root = tmp_path / "replays"
    run_id = "20260608_000000_task"
    _write_run(runs_root, run_id, [{"step_num": 0, "program": None, "actions": []}])
    # (program is a string or None in real runs; None + no actions => nothing to reuse)

    with pytest.raises(replay_capture.CaptureError, match="no program/actions"):
        replay_capture.capture_replay(
            runs_root=str(runs_root), replays_root=str(replays_root),
            run_id=run_id, step_num=0,
        )


def test_capture_replay_raises_for_missing_step(tmp_path):
    runs_root = tmp_path / "runs"
    replays_root = tmp_path / "replays"
    run_id = "20260608_000000_task"
    _write_run(runs_root, run_id, [{"step_num": 0, "actions": ["a()"]}])

    with pytest.raises(replay_capture.CaptureError, match="no planning record for step 5"):
        replay_capture.capture_replay(
            runs_root=str(runs_root), replays_root=str(replays_root),
            run_id=run_id, step_num=5,
        )


def test_capture_replay_never_overwrites(tmp_path):
    runs_root = tmp_path / "runs"
    replays_root = tmp_path / "replays"
    run_id = "20260608_000000_task"
    _write_run(runs_root, run_id, [{"step_num": 0, "actions": ["a()"]}])

    first = replay_capture.capture_replay(
        runs_root=str(runs_root), replays_root=str(replays_root), run_id=run_id, step_num=0)
    second = replay_capture.capture_replay(
        runs_root=str(runs_root), replays_root=str(replays_root), run_id=run_id, step_num=0)

    assert first["id"] != second["id"]
    assert second["id"].endswith("-2")
