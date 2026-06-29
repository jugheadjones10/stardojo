import json
import os
import re
import shutil
import time
from collections import deque

from env.tasks.utils import load_save

_MATERIALIZED_GAME_RECORDS = set()

def _copy_game_record_dir(
    src: str,
    source_record_name: str,
    dest: str,
    dest_record_name: str,
) -> str:
    # Example (writing a checkpoint):
    #   src                = ".../Saves/StarDojo_123"
    #   source_record_name = "StarDojo_123"
    #   dest               = ".../checkpoints/step_000004_end/save/SDCheckpoint_run_step000004_end"
    #   dest_record_name   = "SDCheckpoint_run_step000004_end"
    if not os.path.isdir(src):
        raise FileNotFoundError(f"source save record not found: {source_record_name}")
    if os.path.exists(dest):
        shutil.rmtree(dest)
    shutil.copytree(src, dest)

    # Stardew names the main world file identically to its folder, so the copy still
    # carries the source's inner name. Rename it to match dest's folder name.
    #   src_main  = ".../SDCheckpoint_run_step000004_end/StarDojo_123"
    #   dest_main = ".../SDCheckpoint_run_step000004_end/SDCheckpoint_run_step000004_end"
    src_main = os.path.join(dest, source_record_name)
    dest_main = os.path.join(dest, dest_record_name)
    if os.path.exists(src_main):
        os.rename(src_main, dest_main)
    return dest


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

    saves_root = load_save.get_save_path()
    _copy_game_record_dir(
        source,
        record_name,
        os.path.join(saves_root, record_name),
        record_name,
    )
    _MATERIALIZED_GAME_RECORDS.add(record_name)
    return record_name


def remove_materialized_game_record(record_name: str) -> bool:
    if record_name not in _MATERIALIZED_GAME_RECORDS:
        return False

    save_dir = os.path.join(load_save.get_save_path(), record_name)
    if os.path.isdir(save_dir):
        shutil.rmtree(save_dir)
    _MATERIALIZED_GAME_RECORDS.discard(record_name)
    return True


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
    refresh = getattr(agent, "_refresh_skill_library", None)
    if refresh is not None:
        refresh()


def snapshot_agent_history(agent) -> list[dict]:
    return list(getattr(agent, "history", []) or [])


def restore_agent_history(agent, history: list[dict]) -> None:
    max_steps = getattr(agent, "history_max_steps", 20)
    agent.history = deque(history or [], maxlen=max_steps)


def write_checkpoint(
    *,
    proxy,
    agent,
    work_dir: str,
    current_game_record_name: str,
    task_name: str,
    task_id: int,
    phase: str,
    step_num: int,
    resume_step_num: int,
    abort_stage: str | None = None,
    error: BaseException | None = None,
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
        "task_name": task_name,
        "task_id": task_id,
        "created_at": time.time(),
        "phase": phase,
        "step_num": int(step_num),
        "resume_step_num": int(resume_step_num),
        "game_record_name": record_name,
        "bundled_game_record_path": bundled_game_record_path,
        "source_game_record_name": actual_game_record_name,
        "generated_skills": snapshot_generated_skills(agent),
        "agent_history": snapshot_agent_history(agent),
    }
    if actual_game_record_name != current_game_record_name:
        manifest["requested_source_game_record_name"] = current_game_record_name
    if abort_stage is not None:
        manifest["abort_stage"] = abort_stage
    if error is not None:
        manifest["error"] = {
            "type": type(error).__name__,
            "message": str(error),
        }

    with open(os.path.join(ckpt_dir, "checkpoint.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.flush()
    return manifest


_CHECKPOINT_ID_RE = re.compile(r"^SDCheckpoint_(.+)_step(\d{6})_(end|abort)$")

def resolve_checkpoint(checkpoint_id: str, runs_root: str) -> dict:
    match = _CHECKPOINT_ID_RE.match(checkpoint_id)
    if not match:
        raise ValueError(
            "checkpoint id must look like SDCheckpoint_<run_id>_step000004_end, "
            f"got: {checkpoint_id!r}"
        )

    run_id, step_num, phase = match.groups()
    path = os.path.join(
        runs_root,
        run_id,
        "checkpoints",
        f"step_{step_num}_{phase}",
        "checkpoint.json",
    )

    with open(path, encoding="utf-8") as f:
        manifest = json.load(f)

    if manifest.get("game_record_name") != checkpoint_id:
        raise ValueError(
            f"checkpoint {checkpoint_id!r} manifest game_record_name mismatch: "
            f"{manifest.get('game_record_name')!r}"
        )

    manifest["_checkpoint_path"] = path
    return manifest
