import importlib
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AGENT_ROOT = PROJECT_ROOT / "agent"

for path in (AGENT_ROOT, PROJECT_ROOT):
    path_str = str(path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)


stalley_agent = importlib.import_module("stardojo.stardojo_stalley_agent")


class FakeLLMProvider:
    def __init__(self, response=None):
        self.response = response or """Reasoning:
1. Create a reusable movement skill.
Program:
```python
def move_once():
    move(x=1, y=0)
```
Actions:
```python
    choose_item(slot_index=0)
    move_once()
    move(x=0, y=1)
```
"""

        self.calls = 0

    def assemble_prompt(self, template_str, params):
        return [{"role": "user", "content": template_str}]

    def create_completion(self, message_prompts):
        self.calls += 1
        return self.response, {}


class FakeGameManager:
    def __init__(self, add_skill_ok=True):
        self.added_skills = []
        self.retrieved_skills = []
        self.add_skill_ok = add_skill_ok
        self.paused = 0
        self.unpaused = 0

    def add_new_skill(self, skill_code):
        self.added_skills.append(skill_code)
        if self.add_skill_ok:
            return True, "Skill registered."
        return False, "registration boom"

    def pause_game(self):
        self.paused += 1
        return True

    def unpause_game(self):
        self.unpaused += 1
        return True

    def retrieve_skills(self, query_task, skill_num, screen_type):
        self.retrieved_skills.append((query_task, skill_num, screen_type))
        return ["move_once"]

    def get_skill_information(self, skills, skill_library_with_code):
        return [{"function_expression": f"{skills[0]}()"}]


class FakeSkillRegistry:
    def __init__(self):
        self.skills = {}

    def convert_code_to_skill_info(self, program):
        return ("move_once", {})

    def convert_expression_to_skill(self, expression):
        return (expression.split("(", 1)[0], {})


def _planning_agent(tmp_path, llm_provider):
    """A __new__-built StalleyAgent with just enough wiring for run_planning to run end to
    end without a game server: rolling history, a stub skill registry, and a temp work_dir
    so the per-step sidecars (planning/observations/usage/program_results) write somewhere."""
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    agent.llm_provider = llm_provider
    agent.gm = FakeGameManager()
    agent.skill_registry = FakeSkillRegistry()
    agent.template = "template"
    agent.task_description = "Move once"
    agent.skill_library = []
    agent.prompt_version = "test"
    agent.history_max_steps = 5
    agent.history = deque(maxlen=agent.history_max_steps)
    # Defaults normally set in __init__ (bypassed by __new__): no replay artifact -> plan normally.
    agent._reuse_artifact = None
    agent._reuse_consumed = False
    stalley_agent.config.work_dir = str(tmp_path)
    return agent


def _reuse_artifact():
    return {
        "id": "reuse_xyz",
        "source": {"run_id": "prior", "step_num": 0},
        "program": {"name": "reused_skill", "code": "def reused_skill():\n    move(x=2, y=2)"},
        "actions": ["reused_skill()"],
    }


def test_run_planning_registers_generated_program_before_returning_actions(tmp_path):
    agent = _planning_agent(tmp_path, FakeLLMProvider())

    actions = agent.run_planning({"inventory": []}, step_num=0, image_obs=False)

    assert agent.gm.added_skills == ["def move_once():\n    move(x=1, y=0)"]
    assert actions == ["choose_item(slot_index=0)", "move_once()", "move(x=0, y=1)"]
    assert agent.skill_library == [{"function_expression": "move_once()"}]


def test_record_program_log_writes_and_payload_reads_full_history(tmp_path):
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    stalley_agent.config.work_dir = str(tmp_path)

    agent._record_program_log(0, "first", "info", {})
    agent._record_program_log(1, {"event": "blocked"}, "warn", {"tile": [3, 4]})

    payload = agent._program_log_payload()

    assert [r["message"] for r in payload] == ["first", {"event": "blocked"}]
    assert payload[1]["level"] == "warn"
    assert payload[1]["fields"] == {"tile": [3, 4]}
    # Empty fields are not stored, so the first record has no "fields" key.
    assert "fields" not in payload[0]


def test_record_program_log_coerces_non_serializable_payload(tmp_path):
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    stalley_agent.config.work_dir = str(tmp_path)

    # A set is not JSON-serializable; it must be coerced (to str) rather than raising.
    agent._record_program_log(0, {"weird"}, "info", None)

    payload = agent._program_log_payload()
    assert len(payload) == 1
    assert isinstance(payload[0]["message"], str)


def test_program_log_payload_returns_empty_when_file_missing(tmp_path):
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    stalley_agent.config.work_dir = str(tmp_path / "does_not_exist")

    assert agent._program_log_payload() == []


def _trace_agent(tmp_path):
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    agent._trace_seq = {}
    agent._trace_buffer = {}
    agent._log_buffer = {}
    agent._subfn_return_history = {}
    stalley_agent.config.work_dir = str(tmp_path)
    return agent


def test_record_execution_trace_preserves_order_and_scopes_to_latest_step(tmp_path):
    agent = _trace_agent(tmp_path)

    # Previous step's execution (step 0): three interleaved primitive calls + a log note.
    agent._record_execution_trace(0, {"skill": "observe", "args": [], "kwargs": {}, "result": "<observation>"})
    agent._record_execution_trace(0, {"skill": "move", "args": [], "kwargs": {"x": 1, "y": 0}, "result": [False, "target_impassable:Stone"]})
    agent._record_execution_trace(0, {"skill": "log", "args": ["blocked"], "kwargs": {}, "result": None})
    # Current step has not run yet; but simulate a stray later-step record to prove scoping.
    agent._record_execution_trace(1, {"skill": "observe", "args": [], "kwargs": {}, "result": "<observation>"})

    payload = agent._previous_execution_trace_payload()

    # Only the highest step_num present (1) is returned.
    assert [r["step_num"] for r in payload] == [1]
    assert [r["seq"] for r in payload] == [0]


def test_previous_execution_trace_payload_orders_by_seq(tmp_path):
    agent = _trace_agent(tmp_path)
    for i, skill in enumerate(["observe", "move", "use"]):
        agent._record_execution_trace(2, {"skill": skill, "args": [], "kwargs": {}})

    payload = agent._previous_execution_trace_payload()
    assert [r["skill"] for r in payload] == ["observe", "move", "use"]
    assert [r["seq"] for r in payload] == [0, 1, 2]


def test_previous_execution_trace_payload_caps_runaway_loops(tmp_path):
    agent = _trace_agent(tmp_path)
    for _ in range(300):
        agent._record_execution_trace(0, {"skill": "move", "args": [], "kwargs": {}})

    payload = agent._previous_execution_trace_payload(head=10, tail=10)

    assert len(payload) == 21  # head + elision marker + tail
    assert payload[10] == {"elided": "... 280 trace entries omitted ..."}
    assert payload[0]["seq"] == 0
    assert payload[-1]["seq"] == 299


def test_record_execution_trace_coerces_non_serializable_entry(tmp_path):
    agent = _trace_agent(tmp_path)
    # A set is not JSON-serializable; the result field must be coerced, not raise.
    agent._record_execution_trace(0, {"skill": "observe", "result": {"weird"}})

    payload = agent._previous_execution_trace_payload()
    assert len(payload) == 1
    assert isinstance(payload[0]["result"], str)


def test_previous_execution_trace_payload_empty_when_file_missing(tmp_path):
    agent = _trace_agent(tmp_path)
    assert agent._previous_execution_trace_payload() == []


def test_previous_return_value_payload_returns_latest_result(tmp_path):
    agent = _trace_agent(tmp_path)
    agent._record_program_result(0, success=False, reason="still debris", task_completed=False)
    agent._record_program_result(1, success=True, reason="", task_completed=False)

    payload = agent._previous_return_value_payload()

    assert payload == {"success": True, "reason": "", "task_completed": False}


def test_previous_return_value_payload_empty_when_nothing_ran(tmp_path):
    agent = _trace_agent(tmp_path)
    assert agent._previous_return_value_payload() == ""


def test_run_planning_skips_registration_when_program_is_none(tmp_path):
    response = """Reasoning:
1. Reuse the skill created earlier.
Program:
None
Actions:
```python
    move_once()
```
"""
    agent = _planning_agent(tmp_path, FakeLLMProvider(response=response))

    actions = agent.run_planning({"inventory": []}, step_num=1, image_obs=False)

    assert agent.gm.added_skills == []
    assert agent.gm.retrieved_skills == []
    assert actions == ["move_once()"]


def test_reuse_injects_program_on_step0_without_calling_llm(tmp_path):
    provider = FakeLLMProvider()
    agent = _planning_agent(tmp_path, provider)
    agent._reuse_artifact = _reuse_artifact()

    actions = agent.run_planning({"inventory": []}, step_num=0, image_obs=False)

    # The saved program is registered and its actions returned, with NO LLM call.
    assert provider.calls == 0
    assert agent.gm.added_skills == ["def reused_skill():\n    move(x=2, y=2)"]
    assert actions == ["reused_skill()"]
    assert agent.skill_library == [{"function_expression": "move_once()"}]  # refreshed
    assert agent._reuse_consumed is True


def test_reuse_ignored_on_later_step_uses_llm(tmp_path):
    provider = FakeLLMProvider()
    agent = _planning_agent(tmp_path, provider)
    agent._reuse_artifact = _reuse_artifact()

    # step_num != 0: the artifact must be ignored and the LLM used.
    actions = agent.run_planning({"inventory": []}, step_num=1, image_obs=False)

    assert provider.calls == 1
    assert actions == ["choose_item(slot_index=0)", "move_once()", "move(x=0, y=1)"]
    assert agent.gm.added_skills == ["def move_once():\n    move(x=1, y=0)"]


def test_reuse_falls_back_to_llm_when_registration_fails(tmp_path):
    provider = FakeLLMProvider()
    agent = _planning_agent(tmp_path, provider)
    agent.gm = FakeGameManager(add_skill_ok=False)
    agent._reuse_artifact = _reuse_artifact()

    actions = agent.run_planning({"inventory": []}, step_num=0, image_obs=False)

    # Injection attempted (reuse program tried first), failed registration -> fell back to the LLM.
    assert provider.calls == 1
    assert agent._reuse_consumed is True
    assert agent.gm.added_skills[0] == "def reused_skill():\n    move(x=2, y=2)"  # reuse attempt
    assert actions == ["choose_item(slot_index=0)", "move_once()", "move(x=0, y=1)"]  # LLM result


def test_subfunction_cursor_scopes_trace_and_log_buffers(tmp_path):
    agent = _trace_agent(tmp_path)

    agent._record_execution_trace(3, {"skill": "move", "args": [], "kwargs": {"x": 1}})
    agent._record_program_log(3, "before", "info", None)
    cursor = agent._subfn_cursor(3)
    agent._record_execution_trace(3, {"skill": "use", "args": ["down"], "kwargs": {}})
    agent._record_program_log(3, "inside", "warn", {"tile": [1, 2]})

    assert [r["skill"] for r in agent._subfunction_trace_payload(3, cursor)] == ["use"]
    log_payload = agent._subfunction_log_payload(3, cursor)
    assert [r["message"] for r in log_payload] == ["inside"]
    assert log_payload[0]["fields"] == {"tile": [1, 2]}


def test_record_subfunction_return_keeps_attempt_history(tmp_path):
    agent = _trace_agent(tmp_path)

    first = agent._record_subfunction_return(4, "sleep", 0, (False, "not at bed"))
    second = agent._record_subfunction_return(4, "sleep", 1, (True, ""))

    assert first is second
    assert second == [
        {"attempt": 0, "success": False, "reason": "not at bed"},
        {"attempt": 1, "success": True, "reason": ""},
    ]


def test_refine_subfunction_pauses_registers_and_returns_refined_callable(tmp_path, monkeypatch):
    agent = _trace_agent(tmp_path)
    agent.task_description = "Sleep before passing out"
    agent.skill_library = [{"function_expression": "observe()"}]
    agent.llm_provider = object()
    agent.gm = FakeGameManager()
    agent._subfunction_template = "focused template"
    agent._refresh_skill_library = lambda: None
    agent._log_usage = lambda step_num, usage: None

    def refined_sleep():
        return (True, "")

    agent.skill_registry = FakeSkillRegistry()
    agent.skill_registry.skills = {
        "go_to_sleep": SimpleNamespace(
            skill_code=(
                "def go_to_sleep():\n"
                '    """Go to bed."""\n'
                "    return (False, 'not at bed')\n"
            ),
            skill_function=lambda: (False, "not at bed"),
        ),
        "complete_day": SimpleNamespace(
            skill_code=(
                "def complete_day():\n"
                '    """Finish the day."""\n'
                "    return go_to_sleep()\n"
            ),
        ),
    }

    def fake_plan_once(*, params, template_str, llm_provider):
        assert template_str == "focused template"
        assert params["subfunction_name"] == "go_to_sleep"
        assert params["call_stack"] == [
            {"skill_name": "complete_day", "args": [], "kwargs": {}, "failed": False},
            {"skill_name": "go_to_sleep", "args": [], "kwargs": {}, "failed": True},
        ]
        assert [c["skill_name"] for c in params["candidate_functions"]] == [
            "complete_day",
            "go_to_sleep",
        ]
        assert params["parent_function_name"] == "complete_day"
        assert "return go_to_sleep()" in params["parent_function_code"]
        assert params["failure_reason"] == "not at bed"
        assert params["subfunction_execution_trace"] == []
        return SimpleNamespace(
            program={"code": "def go_to_sleep():\n    return (True, '')"},
            usage={"total_tokens": 10},
            reasoning="Use the bed tile.",
            error=None,
            raw_response=(
                "Reflection:\nUse the bed tile.\n"
                "Target:\ngo_to_sleep\n"
                "Program:\n```python\n"
                "def go_to_sleep():\n    return (True, '')\n"
                "```\n"
            ),
        )

    monkeypatch.setattr(stalley_agent, "plan_once", fake_plan_once)

    def add_new_skill(skill_code):
        agent.skill_registry.skills["go_to_sleep"].skill_code = skill_code
        agent.skill_registry.skills["go_to_sleep"].skill_function = refined_sleep
        return True, "registered"

    agent.gm.add_new_skill = add_new_skill

    result = agent.refine_subfunction(
        step_num=5,
        skill_name="go_to_sleep",
        args=[],
        kwargs={},
        last_result=(False, "not at bed"),
        attempt=0,
        observation={"location": "FarmHouse"},
        trace_cursor=agent._subfn_cursor(5),
        entry_skill="complete_day",
        call_stack=[
            {"skill_name": "complete_day", "args": [], "kwargs": {}},
            {"skill_name": "go_to_sleep", "args": [], "kwargs": {}, "failed": True},
        ],
    )

    assert result == {"skill_name": "go_to_sleep", "skill_function": refined_sleep}
    assert agent.gm.paused == 1
    assert agent.gm.unpaused == 1
    records = agent._read_jsonl("subfunction_refinements.jsonl")
    assert records[0]["skill_name"] == "go_to_sleep"
    assert records[0]["failed_skill_name"] == "go_to_sleep"
    assert records[0]["selected_skill_name"] == "go_to_sleep"
    assert records[0]["refined"] is True
    assert records[0]["trigger_reason"] == "not at bed"


def test_refine_subfunction_stops_when_attempt_budget_exhausted(tmp_path, monkeypatch):
    agent = _trace_agent(tmp_path)
    agent.skill_registry = FakeSkillRegistry()
    agent.skill_registry.skills = {"helper": SimpleNamespace(skill_code="def helper(): pass")}
    monkeypatch.setattr(stalley_agent.config, "subfunction_refine_max_attempts", 1)

    result = agent.refine_subfunction(
        step_num=6,
        skill_name="helper",
        args=[],
        kwargs={},
        last_result=(False, "blocked"),
        attempt=1,
        observation={},
        trace_cursor=None,
    )

    assert result is None
    records = agent._read_jsonl("subfunction_refinements.jsonl")
    assert records[0]["refined"] is False
    assert records[0]["note"] == "attempt budget exhausted"


def test_refine_subfunction_can_select_parent_target(tmp_path, monkeypatch):
    agent = _trace_agent(tmp_path)
    agent.task_description = "Avoid blocked movement"
    agent.skill_library = [{"function_expression": "move(x, y)"}]
    agent.llm_provider = object()
    agent.gm = FakeGameManager()
    agent._subfunction_template = "focused template"
    agent._refresh_skill_library = lambda: None
    agent._log_usage = lambda step_num, usage: None

    def refined_parent():
        return (True, "")

    agent.skill_registry = FakeSkillRegistry()
    agent.skill_registry.skills = {
        "move_abs": SimpleNamespace(
            skill_code=(
                "def move_abs(x, y):\n"
                '    """Move to an absolute tile."""\n'
                "    return move(x, y)\n"
            ),
            skill_function=lambda: (False, "target_impassable:Stone"),
        ),
        "caller": SimpleNamespace(
            skill_code=(
                "def caller():\n"
                '    """Choose a tile and move."""\n'
                "    return move_abs(1, 2)\n"
            ),
            skill_function=lambda: (False, "target_impassable:Stone"),
        ),
    }

    def fake_plan_once(*, params, template_str, llm_provider):
        assert [c["skill_name"] for c in params["candidate_functions"]] == [
            "caller",
            "move_abs",
        ]
        return SimpleNamespace(
            program={"name": "caller", "code": "def caller():\n    return (True, '')"},
            usage={},
            reasoning="The caller chose an impassable tile.",
            error=None,
            raw_response=(
                "Reflection:\nThe caller chose an impassable tile.\n"
                "Target:\ncaller\n"
                "Program:\n```python\n"
                "def caller():\n    return (True, '')\n"
                "```\n"
            ),
        )

    monkeypatch.setattr(stalley_agent, "plan_once", fake_plan_once)

    def add_new_skill(skill_code):
        agent.skill_registry.skills["caller"].skill_code = skill_code
        agent.skill_registry.skills["caller"].skill_function = refined_parent
        return True, "registered"

    agent.gm.add_new_skill = add_new_skill

    result = agent.refine_subfunction(
        step_num=7,
        skill_name="move_abs",
        args=[1, 2],
        kwargs={},
        last_result=(False, "target_impassable:Stone"),
        attempt=0,
        observation={"location": "Farm"},
        trace_cursor=None,
        entry_skill="caller",
        call_stack=[
            {"skill_name": "caller", "args": [], "kwargs": {}},
            {"skill_name": "move_abs", "args": [1, 2], "kwargs": {}, "failed": True},
        ],
    )

    assert result == {"skill_name": "caller", "skill_function": refined_parent}
    records = agent._read_jsonl("subfunction_refinements.jsonl")
    assert records[0]["skill_name"] == "caller"
    assert records[0]["failed_skill_name"] == "move_abs"
    assert records[0]["selected_skill_name"] == "caller"
    assert records[0]["refined"] is True
