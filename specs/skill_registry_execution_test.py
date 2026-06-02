import sys
from pathlib import Path

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stardojo.environment.skill import Skill
from stardojo.environment.skill_registry import SkillRegistry


class FakeExecuter:
    def __init__(self):
        self.moves = []

    def move(self, **kwargs):
        self.moves.append(kwargs)


def test_execute_skill_can_run_registered_generated_skill():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {
        "move_once": Skill(
            "move_once",
            lambda: None,
            np.array([]),
            "def move_once():\n    move(x=1, y=0)",
            "",
        )
    }
    executer = FakeExecuter()

    registry.execute_skill(
        executer=executer,
        skill_name="move_once",
        skill_params={"other_params": []},
    )

    assert executer.moves == [{"x": 1, "y": 0}]


def _make_registry_for_registration():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {}
    registry.recent_skills = []
    registry.skill_names_allow = []
    registry.skill_names_deny = []
    registry.skill_names_basic = []
    # Avoid touching a real embedding provider during registration.
    registry.get_embedding = lambda name, doc: np.array([])
    return registry


DOCUMENTED_SKILL = (
    "def clear_nearby_weeds(direction):\n"
    '    """\n'
    "    Clear a weed next to the player by using the scythe in a direction.\n"
    "\n"
    "    Parameters:\n"
    "    - direction: The direction to swing the scythe, such as up or down.\n"
    '    """\n'
    "    use(direction)"
)


def test_register_skill_rejects_skill_without_docstring():
    registry = _make_registry_for_registration()

    ok, info = registry.register_skill_from_code(
        "def clear_nearby_weeds(direction):\n    use(direction)"
    )

    assert ok is False
    assert "docstring" in info.lower()
    assert "clear_nearby_weeds" not in registry.skills


def test_register_skill_rejects_undocumented_parameter():
    registry = _make_registry_for_registration()

    ok, info = registry.register_skill_from_code(
        "def clear_nearby_weeds(direction):\n"
        '    """\n'
        "    Clear a weed next to the player.\n"
        '    """\n'
        "    use(direction)"
    )

    assert ok is False
    assert "direction" in info
    assert "clear_nearby_weeds" not in registry.skills


def test_register_skill_accepts_well_documented_skill_and_is_visible_in_library():
    registry = _make_registry_for_registration()

    ok, info = registry.register_skill_from_code(DOCUMENTED_SKILL)

    assert ok is True
    assert "clear_nearby_weeds" in registry.skills

    entry = registry.get_from_skill_library("clear_nearby_weeds")
    assert entry is not None
    assert entry["function_expression"] == "clear_nearby_weeds(direction)"
    assert "direction" in entry["parameters"]
