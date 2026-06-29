"""Tests for execution-trace capture in SkillExecutor.

Every primitive call a generated program makes must append exactly one ordered trace entry
(call + result, or call + error on a raised primitive). observe() must be summarized to a
marker rather than dumping the full game-state dict, and tracing must never break a program.
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "agent", _ROOT / "env"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest

from env.llm_env import SkillExecutor


def _executor(trace_sink, *, obs=None, actionproxy=None):
    return SkillExecutor(
        actionproxy=actionproxy,
        obs_provider=lambda: (obs if obs is not None else {"energy": 5}),
        log_sink=lambda message, level, fields: None,
        trace_sink=trace_sink,
    )


def test_observe_calls_are_not_traced():
    entries = []
    ex = _executor(entries.append, obs={"energy": 7, "surroundings": [1, 2, 3]})

    # observe() still returns the real observation to the program...
    assert ex.observe() == {"energy": 7, "surroundings": [1, 2, 3]}
    assert ex.observe() == {"energy": 7, "surroundings": [1, 2, 3]}
    # ...but observe() is excluded from the trace entirely (too frequent / no signal); log()
    # is the intended proxy for any observed state worth recording.
    assert entries == []


def test_log_call_is_traced_in_line_with_its_args():
    entries = []
    ex = _executor(entries.append)

    ex.log("blocked by stone", level="warn", tile=[3, 4])

    assert len(entries) == 1
    assert entries[0]["skill"] == "log"
    assert entries[0]["args"] == ["blocked by stone"]
    assert entries[0]["kwargs"] == {"level": "warn", "tile": [3, 4]}


def test_atomic_move_discards_private_boolean_and_traces_none():
    class StubProxy:
        def move(self, x, y):
            return False

    entries = []
    ex = _executor(entries.append, actionproxy=StubProxy())

    assert ex.move(x=1, y=0) is None
    assert entries == [{
        "skill": "move",
        "args": [],
        "kwargs": {"x": 1, "y": 0},
        "result": None,
    }]


def test_raised_primitive_records_error_entry_and_reraises():
    entries = []
    # actionproxy is None, so move() -> None.move(...) raises AttributeError inside the skill.
    ex = _executor(entries.append, actionproxy=None)

    with pytest.raises(AttributeError):
        ex.move(x=1, y=0)

    assert len(entries) == 1
    assert entries[0]["skill"] == "move"
    assert "error" in entries[0]
    assert "result" not in entries[0]


def test_trace_sink_failure_never_breaks_the_program():
    def boom(_entry):
        raise RuntimeError("sink down")

    ex = _executor(boom)

    # A failing sink must be swallowed; a traced skill (log) still completes normally.
    ex.log("note")  # must not raise


def test_no_trace_sink_disables_tracing():
    # With trace_sink=None the skills are bound unwrapped and simply work.
    ex = SkillExecutor(
        actionproxy=None,
        obs_provider=lambda: {"energy": 2},
        log_sink=lambda *a: None,
        trace_sink=None,
    )

    assert ex.observe() == {"energy": 2}


def test_executor_carries_refiner_and_trace_cursor_out_of_public_namespace():
    refiner = lambda *args: None
    cursor = lambda: (1, 2)

    ex = SkillExecutor(
        actionproxy=None,
        obs_provider=lambda: {"energy": 2},
        log_sink=lambda *a: None,
        trace_sink=None,
        refine_sink=refiner,
        trace_cursor=cursor,
    )

    assert ex._refiner is refiner
    assert ex._trace_cursor is cursor
    assert not hasattr(ex, "refine_sink")
    assert not hasattr(ex, "trace_cursor")
