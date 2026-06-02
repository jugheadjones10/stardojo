import importlib
import sys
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

    def assemble_prompt(self, template_str, params):
        return [{"role": "user", "content": template_str}]

    def create_completion(self, message_prompts):
        return self.response, {}


class FakeGameManager:
    def __init__(self):
        self.added_skills = []
        self.retrieved_skills = []

    def add_new_skill(self, skill_code):
        self.added_skills.append(skill_code)
        return True, "Skill registered."

    def retrieve_skills(self, query_task, skill_num, screen_type):
        self.retrieved_skills.append((query_task, skill_num, screen_type))
        return ["move_once"]

    def get_skill_information(self, skills, skill_library_with_code):
        return [{"function_expression": f"{skills[0]}()"}]


def test_run_planning_registers_generated_program_before_returning_actions():
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    agent.llm_provider = FakeLLMProvider()
    agent.gm = FakeGameManager()
    agent.template = "template"
    agent.task_description = "Move once"
    agent.skill_library = []

    actions = agent.run_planning({"inventory": []}, step_num=0, image_obs=False)

    assert agent.gm.added_skills == ["def move_once():\n    move(x=1, y=0)"]
    assert actions == ["choose_item(slot_index=0)", "move_once()", "move(x=0, y=1)"]
    assert agent.skill_library == [{"function_expression": "move_once()"}]


def test_run_planning_skips_registration_when_program_is_none():
    response = """Reasoning:
1. Reuse the skill created earlier.
Program:
None
Actions:
```python
    move_once()
```
"""
    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    agent.llm_provider = FakeLLMProvider(response=response)
    agent.gm = FakeGameManager()
    agent.template = "template"
    agent.task_description = "Move once"
    agent.skill_library = []

    actions = agent.run_planning({"inventory": []}, step_num=1, image_obs=False)

    assert agent.gm.added_skills == []
    assert agent.gm.retrieved_skills == []
    assert actions == ["move_once()"]
