import importlib.util
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# env/actions.py uses only stdlib + deps at import (it does not require STARDEW_APP_PATH), so load
# it by path and monkeypatch the module-level _PERF_LOG to exercise the gating contract.
_spec = importlib.util.spec_from_file_location("env_actions", PROJECT_ROOT / "env" / "actions.py")
env_actions = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(env_actions)


def test_perf_record_writes_one_json_line_per_call_when_enabled(tmp_path, monkeypatch):
    log = tmp_path / "perf.jsonl"
    monkeypatch.setattr(env_actions, "_PERF_LOG", str(log))

    env_actions._perf_record({"action": "move", "ts": 1.0, "connect_ms": 2.0, "total_ms": 5.0})
    env_actions._perf_record({"action": "observe_v2", "ts": 2.0, "connect_ms": None, "total_ms": 9.0})

    rows = [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
    assert [r["action"] for r in rows] == ["move", "observe_v2"]
    assert rows[0]["total_ms"] == 5.0
    assert rows[1]["connect_ms"] is None


def test_perf_record_is_noop_when_disabled(tmp_path, monkeypatch):
    log = tmp_path / "perf.jsonl"
    monkeypatch.setattr(env_actions, "_PERF_LOG", None)

    env_actions._perf_record({"action": "move", "total_ms": 5.0})

    assert not log.exists()


def test_set_perf_log_path_defaults_when_env_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("STARDOJO_PERF_LOG", raising=False)
    monkeypatch.setattr(env_actions, "_PERF_LOG", None)

    default = str(tmp_path / "perf.jsonl")
    env_actions.set_perf_log_path(default)

    assert env_actions._PERF_LOG == default


def test_set_perf_log_path_does_not_override_explicit_env(tmp_path, monkeypatch):
    explicit = str(tmp_path / "explicit.jsonl")
    monkeypatch.setenv("STARDOJO_PERF_LOG", explicit)
    monkeypatch.setattr(env_actions, "_PERF_LOG", explicit)

    env_actions.set_perf_log_path(str(tmp_path / "default.jsonl"))

    # The explicit env var wins; the per-run default is ignored.
    assert env_actions._PERF_LOG == explicit
