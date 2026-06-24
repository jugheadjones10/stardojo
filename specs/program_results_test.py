"""Tests for program return-value history + completion-mismatch feedback.

Covers the agent-side writer/reader/directive (StalleyAgent) and the env-side recording
helper (StarDojoLLM.step's _record_program_result), both exercised via __new__ so no game
server or LLM is required.
"""

import importlib
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "agent", _ROOT / "env"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from stardojo import constants

stalley_agent = importlib.import_module("stardojo.stardojo_stalley_agent")


def _agent(tmp_path):
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    stalley_agent.config.work_dir = str(tmp_path)
    return agent


# --------------------------------------------------------------------------- agent side

def test_record_and_payload_roundtrip_marks_mismatch(tmp_path):
    agent = _agent(tmp_path)

    agent._record_program_result(0, success=False, reason="blocked", task_completed=False)
    agent._record_program_result(1, success=True, reason="", task_completed=False)

    payload = agent._program_results_payload()

    assert [r["step_num"] for r in payload] == [0, 1]
    assert payload[0] == {
        "step_num": 0, "ts": payload[0]["ts"], "success": False,
        "reason": "blocked", "task_completed": False, "mismatch": False,
    }
    # Claimed success while the checker says not complete -> the actionable mismatch.
    assert payload[1]["success"] is True
    assert payload[1]["mismatch"] is True


def test_record_no_mismatch_when_success_and_completed(tmp_path):
    agent = _agent(tmp_path)
    agent._record_program_result(0, success=True, reason="", task_completed=True)
    assert agent._program_results_payload()[0]["mismatch"] is False


def test_program_results_payload_empty_when_file_missing(tmp_path):
    agent = _agent(tmp_path / "nope")
    assert agent._program_results_payload() == []


def test_task_status_note_directive_on_latest_mismatch(tmp_path):
    agent = _agent(tmp_path)
    agent._record_program_result(0, success=True, reason="", task_completed=False)

    note = agent._task_status_note()

    assert "NOT yet complete" in note
    assert "refine" in note.lower()


def test_task_status_note_empty_without_mismatch(tmp_path):
    agent = _agent(tmp_path)
    agent._record_program_result(0, success=True, reason="", task_completed=True)
    assert agent._task_status_note() == ""


def test_task_status_note_empty_on_failure(tmp_path):
    agent = _agent(tmp_path)
    agent._record_program_result(0, success=False, reason="ran out of energy", task_completed=False)
    assert agent._task_status_note() == ""


def test_task_status_note_empty_when_no_history(tmp_path):
    agent = _agent(tmp_path)
    assert agent._task_status_note() == ""


def test_task_status_note_uses_only_the_latest_result(tmp_path):
    agent = _agent(tmp_path)
    # An earlier mismatch must not keep nagging once a later step resolves cleanly.
    agent._record_program_result(0, success=True, reason="", task_completed=False)
    agent._record_program_result(1, success=False, reason="still working", task_completed=False)
    assert agent._task_status_note() == ""


# ----------------------------------------------------------------------------- env side

from env.llm_env import StarDojoLLM


class _FakeAgent:
    def __init__(self):
        self.calls = []

    def _record_program_result(self, step_num, success, reason, task_completed):
        self.calls.append(
            {"step_num": step_num, "success": success, "reason": reason,
             "task_completed": task_completed}
        )


def _env_with_agent():
    env = StarDojoLLM.__new__(StarDojoLLM)
    env.agent = _FakeAgent()
    return env


def test_env_records_unpacked_tuple():
    env = _env_with_agent()
    exec_info = {constants.LAST_RESULT: (True, ""), constants.ERRORS: False}

    env._record_program_result(3, exec_info, completed=False)

    assert env.agent.calls == [
        {"step_num": 3, "success": True, "reason": "", "task_completed": False}
    ]


def test_env_records_assertion_tuple_as_failed_return():
    env = _env_with_agent()
    exec_info = {
        constants.LAST_RESULT: (False, "assertion_failed: parent invariant failed"),
        constants.ERRORS: False,
    }

    env._record_program_result(7, exec_info, completed=False)

    assert env.agent.calls == [
        {
            "step_num": 7,
            "success": False,
            "reason": "assertion_failed: parent invariant failed",
            "task_completed": False,
        }
    ]


def test_env_records_exception_as_failure():
    env = _env_with_agent()
    exec_info = {constants.ERRORS: True, constants.ERRORS_INFO: "boom traceback"}

    env._record_program_result(4, exec_info, completed=False)

    assert env.agent.calls == [
        {"step_num": 4, "success": False, "reason": "boom traceback", "task_completed": False}
    ]


def test_env_skips_when_no_result():
    env = _env_with_agent()
    env._record_program_result(5, {constants.ERRORS: False}, completed=True)
    assert env.agent.calls == []


def test_env_swallows_malformed_result_without_crashing():
    env = _env_with_agent()
    # A program that ignored the contract and returned a bare string: unpack would raise,
    # but step() must never crash -> nothing recorded, no exception.
    exec_info = {constants.LAST_RESULT: "Incomplete: stuff remains", constants.ERRORS: False}

    env._record_program_result(6, exec_info, completed=False)

    assert env.agent.calls == []
