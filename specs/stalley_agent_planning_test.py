import importlib
import sys
from collections import deque
from pathlib import Path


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

    def add_new_skill(self, skill_code):
        self.added_skills.append(skill_code)
        if self.add_skill_ok:
            return True, "Skill registered."
        return False, "registration boom"

    def retrieve_skills(self, query_task, skill_num, screen_type):
        self.retrieved_skills.append((query_task, skill_num, screen_type))
        return ["move_once"]

    def get_skill_information(self, skills, skill_library_with_code):
        return [{"function_expression": f"{skills[0]}()"}]


class FakeSkillRegistry:
    def convert_code_to_skill_info(self, program):
        return ("move_once", {})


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
