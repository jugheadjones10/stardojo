import importlib
import json
import sys
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "env"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


checkpoints = importlib.import_module("tasks.utils.checkpoints")


def _save_record(root: Path, name: str, content: str = "save") -> Path:
    record_dir = root / name
    record_dir.mkdir(parents=True)
    (record_dir / name).write_text(content, encoding="utf-8")
    (record_dir / "SaveGameInfo").write_text("info", encoding="utf-8")
    return record_dir


def test_write_checkpoint_bundles_actual_saved_record_in_run(tmp_path, monkeypatch):
    saves_root = tmp_path / "saves"
    saves_root.mkdir()
    _save_record(saves_root, "StarDojo_123_Port_6000", "stale state")
    _save_record(saves_root, "StarDojo_123", "live state")

    # The mod reports the folder Stardew actually wrote (canonical, not the per-port copy
    # the harness loaded from).
    class Proxy:
        def save_game_record(self, _record_name):
            return "StarDojo_123"

    class Registry:
        skill_registered = {}
        skills = {}

    class Agent:
        skill_registry = Registry()
        history = []

    monkeypatch.setattr(checkpoints.load_save, "get_save_path", lambda: str(saves_root))

    manifest = checkpoints.write_checkpoint(
        proxy=Proxy(),
        agent=Agent(),
        work_dir=str(tmp_path / "run"),
        current_game_record_name="StarDojo_123_Port_6000",
        task_name="open",
        task_id=1,
        phase="end",
        step_num=4,
        resume_step_num=5,
    )

    checkpoint_dir = tmp_path / "run" / "checkpoints" / "step_000004_end"
    checkpoint_file = (
        checkpoint_dir
        / "save"
        / manifest["game_record_name"]
        / manifest["game_record_name"]
    )
    assert checkpoint_file.read_text(encoding="utf-8") == "live state"
    assert not (saves_root / manifest["game_record_name"]).exists()
    assert manifest["bundled_game_record_path"] == (
        f"save/{manifest['game_record_name']}"
    )
    assert manifest["source_game_record_name"] == "StarDojo_123"
    assert manifest["requested_source_game_record_name"] == "StarDojo_123_Port_6000"


def test_resolve_checkpoint_by_id(tmp_path):
    run_id = "20260624_173626_open_complete_spring_task_bundle"
    checkpoint_id = f"SDCheckpoint_{run_id}_step000004_end"
    ckpt_dir = tmp_path / run_id / "checkpoints" / "step_000004_end"
    ckpt_dir.mkdir(parents=True)
    ckpt_file = ckpt_dir / "checkpoint.json"
    ckpt_file.write_text(json.dumps({"game_record_name": checkpoint_id, "resume_step_num": 5}))

    resolved = checkpoints.resolve_checkpoint(checkpoint_id, str(tmp_path))

    assert resolved["game_record_name"] == checkpoint_id
    assert resolved["_checkpoint_path"] == str(ckpt_file)


def test_resolve_checkpoint_rejects_invalid_id(tmp_path):
    try:
        checkpoints.resolve_checkpoint("step_000004_end", str(tmp_path))
    except ValueError as exc:
        assert "SDCheckpoint_" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_materialize_and_remove_bundled_game_record(tmp_path, monkeypatch):
    saves_root = tmp_path / "saves"
    saves_root.mkdir()
    checkpoint_dir = tmp_path / "run" / "checkpoints" / "step_000004_end"
    record_name = "SDCheckpoint_run_step000004_end"
    _save_record(checkpoint_dir / "save", record_name, "checkpoint state")
    manifest = {
        "game_record_name": record_name,
        "bundled_game_record_path": f"save/{record_name}",
        "_checkpoint_path": str(checkpoint_dir / "checkpoint.json"),
    }
    monkeypatch.setattr(checkpoints.load_save, "get_save_path", lambda: str(saves_root))

    materialized_name = checkpoints.materialize_checkpoint_game_record(manifest)

    materialized_file = saves_root / materialized_name / materialized_name
    assert materialized_file.read_text(encoding="utf-8") == "checkpoint state"

    checkpoints.remove_materialized_game_record(materialized_name)

    assert not (saves_root / materialized_name).exists()


def test_materialize_old_checkpoint_uses_existing_global_record(tmp_path, monkeypatch):
    saves_root = tmp_path / "saves"
    saves_root.mkdir()
    _save_record(saves_root, "LegacyCheckpoint", "legacy state")
    monkeypatch.setattr(checkpoints.load_save, "get_save_path", lambda: str(saves_root))

    materialized_name = checkpoints.materialize_checkpoint_game_record({
        "game_record_name": "LegacyCheckpoint",
    })

    assert materialized_name == "LegacyCheckpoint"
    assert checkpoints.remove_materialized_game_record(materialized_name) is False
    assert (saves_root / "LegacyCheckpoint").exists()
