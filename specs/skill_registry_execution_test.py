import sys
from pathlib import Path

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stardojo.environment.skill import Skill
from stardojo.environment.skill_registry import SkillRegistry


def _is_contract_failure(result):
    return SkillRegistry._is_contract_failure(SkillRegistry.__new__(SkillRegistry), result)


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


def test_extract_function_info_handles_nested_literal_keyword_arguments():
    registry = SkillRegistry.__new__(SkillRegistry)

    name, params = registry.extract_function_info(
        "clear_debris_targets(targets=[(-15, -5, 'Twig'), (-15, -4, 'Weeds')])"
    )

    assert name == "clear_debris_targets"
    assert params == {
        "targets": [(-15, -5, "Twig"), (-15, -4, "Weeds")],
        "other_params": [],
    }


def _make_registry_for_registration():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {}
    registry.skill_registered = {}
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


def test_register_skill_refines_existing_generated_skill_in_place():
    registry = _make_registry_for_registration()
    v1 = (
        "def clear_weeds(direction):\n"
        '    """\n'
        "    Clear a weed next to the player.\n"
        "\n"
        "    Parameters:\n"
        "    - direction: The direction to swing the scythe.\n"
        '    """\n'
        "    use(direction)"
    )
    v2 = (
        "def clear_weeds(direction):\n"
        '    """\n'
        "    Clear a weed next to the player, then step forward.\n"
        "\n"
        "    Parameters:\n"
        "    - direction: The direction to swing the scythe.\n"
        '    """\n'
        "    use(direction)\n"
        "    move(x=0, y=1)"
    )

    ok1, _ = registry.register_skill_from_code(v1, overwrite=True)
    ok2, info2 = registry.register_skill_from_code(v2, overwrite=True)

    assert ok1 is True
    assert ok2 is True, info2
    # Refined in place under the same name; no "_generated" sibling is created.
    assert "clear_weeds" in registry.skills
    assert "clear_weeds_generated" not in registry.skills
    # The stored source is the refined v2 (which adds the move call).
    assert "move(x=0, y=1)" in registry.skills["clear_weeds"].skill_code


def test_register_skill_does_not_overwrite_a_primitive_name():
    registry = _make_registry_for_registration()
    # Pretend "use" is a built-in primitive (primitives are tracked in skill_registered).
    registry.skill_registered = {"use": object()}

    code = (
        "def use(direction):\n"
        '    """\n'
        "    A generated skill that happens to collide with the primitive name.\n"
        "\n"
        "    Parameters:\n"
        "    - direction: A direction.\n"
        '    """\n'
        "    move(x=0, y=0)"
    )

    ok, info = registry.register_skill_from_code(code, overwrite=True)

    assert ok is True, info
    # The primitive name is protected: the generated skill is renamed rather than
    # overwriting the primitive in place.
    assert "use_generated" in registry.skills
    assert "use" not in registry.skills


def test_register_program_from_code_registers_each_top_level_function():
    registry = _make_registry_for_registration()
    program = (
        "def helper():\n"
        '    """\n'
        "    Prepare a reusable helper.\n"
        '    """\n'
        "    return (True, '')\n"
        "\n"
        "def entry():\n"
        '    """\n'
        "    Complete the current sub-task.\n"
        '    """\n'
        "    return helper()\n"
    )

    ok, info = registry.register_program_from_code(program, overwrite=True)

    assert ok is True, info
    assert set(registry.skills) == {"helper", "entry"}
    assert registry.skills["helper"].skill_code.strip().startswith("def helper")
    assert "def entry" not in registry.skills["helper"].skill_code
    assert registry.skills["entry"].skill_code.strip().startswith("def entry")
    assert "def helper" not in registry.skills["entry"].skill_code


def test_register_program_from_code_accepts_subtask_decorator():
    registry = _make_registry_for_registration()
    program = (
        "@subtask\n"
        "def helper():\n"
        '    """\n'
        "    Prepare a reusable helper.\n"
        '    """\n'
        "    return (True, '')\n"
    )

    ok, info = registry.register_program_from_code(program, overwrite=True)

    assert ok is True, info
    assert registry._is_subtask_skill("helper") is True
    entry = registry.get_from_skill_library("helper")
    assert entry is not None
    assert entry["function_expression"] == "helper()"


def test_register_skill_rejects_subtask_replacement_without_decorator():
    registry = _make_registry_for_registration()
    original = (
        "@subtask\n"
        "def helper():\n"
        '    """\n'
        "    Prepare a reusable helper.\n"
        '    """\n'
        "    return (False, 'not done')\n"
    )
    replacement = (
        "def helper():\n"
        '    """\n'
        "    Prepare a reusable helper.\n"
        '    """\n'
        "    return (True, '')\n"
    )
    ok, info = registry.register_skill_from_code(original, overwrite=True)
    assert ok is True, info

    ok, info = registry.register_skill_from_code(replacement, overwrite=True)

    assert ok is False
    assert "@subtask" in info
    assert registry._is_subtask_skill("helper") is True


def test_undecorated_generated_callee_contract_failure_does_not_refine():
    registry = _make_registry_for_registration()
    program = (
        "def predicate_helper(seed):\n"
        '    """\n'
        "    Check a condition without owning a subtask.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker forwarded from the entry skill.\n"
        '    """\n'
        "    return (False, 'condition is false')\n"
        "\n"
        "def entry_skill(seed):\n"
        '    """\n'
        "    Run the entry skill.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker to pass through.\n"
        '    """\n'
        "    return predicate_helper(seed)\n"
    )
    ok, info = registry.register_program_from_code(program, overwrite=True)
    assert ok is True, info

    calls = []

    class RefineExecuter:
        def __init__(self):
            self._refiner = lambda *args: calls.append(args)
            self._trace_cursor = lambda: ("trace", "log")

    result = registry.execute_skill(
        executer=RefineExecuter(),
        skill_name="entry_skill",
        skill_params={"other_params": ["ok"]},
    )

    assert result == (False, "condition is false")
    assert calls == []


def test_refinable_generated_callee_is_retried_after_re_registration():
    registry = _make_registry_for_registration()
    program = (
        "@subtask\n"
        "def flaky_helper(seed):\n"
        '    """\n'
        "    Help the entry skill succeed.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker forwarded from the entry skill.\n"
        '    """\n'
        "    return (False, 'not fixed yet')\n"
        "\n"
        "def entry_skill(seed):\n"
        '    """\n'
        "    Run the entry skill.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker to pass through.\n"
        '    """\n'
        "    return flaky_helper(seed)\n"
    )
    ok, info = registry.register_program_from_code(program, overwrite=True)
    assert ok is True, info

    calls = []

    class RefineExecuter:
        def __init__(self):
            self._refiner = self.refine
            self._trace_cursor = lambda: ("trace", "log")

        def refine(self, name, args, kwargs, result, attempt, cursor, entry_skill, call_stack):
            calls.append((name, args, kwargs, result, attempt, cursor, entry_skill, call_stack))
            replacement = (
                "@subtask\n"
                "def flaky_helper(seed):\n"
                '    """\n'
                "    Help the entry skill succeed.\n"
                "\n"
                "    Parameters:\n"
                "    - seed: A marker forwarded from the entry skill.\n"
                '    """\n'
                "    return (True, seed)\n"
            )
            ok, info = registry.register_skill_from_code(replacement, overwrite=True)
            assert ok is True, info
            return {"skill_name": name, "skill_function": registry.skills[name].skill_function}

    result = registry.execute_skill(
        executer=RefineExecuter(),
        skill_name="entry_skill",
        skill_params={"other_params": ["ok"]},
    )

    assert result == (True, "ok")
    assert calls == [
        (
            "flaky_helper",
            ["ok"],
            {},
            (False, "not fixed yet"),
            0,
            ("trace", "log"),
            "entry_skill",
            [
                {
                    "skill_name": "entry_skill",
                    "args": ["ok"],
                    "kwargs": {},
                },
                {
                    "skill_name": "flaky_helper",
                    "args": ["ok"],
                    "kwargs": {},
                    "failed": True,
                },
            ],
        )
    ]


def test_refinable_generated_callee_assertion_is_retried_after_re_registration():
    registry = _make_registry_for_registration()
    program = (
        "def assertive_helper(seed):\n"
        '    """\n'
        "    Help the entry skill succeed.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker forwarded from the entry skill.\n"
        '    """\n'
        "    assert False, 'expected tile did not change'\n"
        "    return (True, seed)\n"
        "\n"
        "def entry_skill(seed):\n"
        '    """\n'
        "    Run the entry skill.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker to pass through.\n"
        '    """\n'
        "    return assertive_helper(seed)\n"
    )
    ok, info = registry.register_program_from_code(program, overwrite=True)
    assert ok is True, info

    calls = []

    class RefineExecuter:
        def __init__(self):
            self._refiner = self.refine
            self._trace_cursor = lambda: ("trace", "log")

        def refine(self, name, args, kwargs, result, attempt, cursor, entry_skill, call_stack):
            calls.append((name, args, kwargs, result, attempt, cursor, entry_skill, call_stack))
            replacement = (
                "def assertive_helper(seed):\n"
                '    """\n'
                "    Help the entry skill succeed.\n"
                "\n"
                "    Parameters:\n"
                "    - seed: A marker forwarded from the entry skill.\n"
                '    """\n'
                "    return (True, seed)\n"
            )
            ok, info = registry.register_skill_from_code(replacement, overwrite=True)
            assert ok is True, info
            return {"skill_name": name, "skill_function": registry.skills[name].skill_function}

    result = registry.execute_skill(
        executer=RefineExecuter(),
        skill_name="entry_skill",
        skill_params={"other_params": ["ok"]},
    )

    assert result == (True, "ok")
    assert calls == [
        (
            "assertive_helper",
            ["ok"],
            {},
            (False, "assertion_failed: expected tile did not change"),
            0,
            ("trace", "log"),
            "entry_skill",
            [
                {
                    "skill_name": "entry_skill",
                    "args": ["ok"],
                    "kwargs": {},
                },
                {
                    "skill_name": "assertive_helper",
                    "args": ["ok"],
                    "kwargs": {},
                    "failed": True,
                },
            ],
        )
    ]


def test_refinable_generated_callee_can_select_parent_for_retry():
    registry = _make_registry_for_registration()
    program = (
        "@subtask\n"
        "def leaf(target):\n"
        '    """\n'
        "    Move to a chosen target.\n"
        "\n"
        "    Parameters:\n"
        "    - target: A target tile marker.\n"
        '    """\n'
        "    return (False, 'target_impassable:Stone')\n"
        "\n"
        "def parent(seed):\n"
        '    """\n'
        "    Choose a target and call the leaf.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker to preserve.\n"
        '    """\n'
        "    return leaf('bad')\n"
        "\n"
        "def entry_skill(seed):\n"
        '    """\n'
        "    Run the entry skill.\n"
        "\n"
        "    Parameters:\n"
        "    - seed: A marker to pass through.\n"
        '    """\n'
        "    return parent(seed)\n"
    )
    ok, info = registry.register_program_from_code(program, overwrite=True)
    assert ok is True, info

    calls = []

    class RefineExecuter:
        def __init__(self):
            self._refiner = self.refine
            self._trace_cursor = lambda: ("trace", "log")

        def refine(self, name, args, kwargs, result, attempt, cursor, entry_skill, call_stack):
            calls.append((name, result, [frame["skill_name"] for frame in call_stack]))
            replacement = (
                "def parent(seed):\n"
                '    """\n'
                "    Choose a safe target and call the leaf.\n"
                "\n"
                "    Parameters:\n"
                "    - seed: A marker to preserve.\n"
                '    """\n'
                "    return (True, seed)\n"
            )
            ok, info = registry.register_skill_from_code(replacement, overwrite=True)
            assert ok is True, info
            return {
                "skill_name": "parent",
                "skill_function": registry.skills["parent"].skill_function,
            }

    result = registry.execute_skill(
        executer=RefineExecuter(),
        skill_name="entry_skill",
        skill_params={"other_params": ["ok"]},
    )

    assert result == (True, "ok")
    assert calls == [
        (
            "leaf",
            (False, "target_impassable:Stone"),
            ["entry_skill", "parent", "leaf"],
        )
    ]


def test_refinable_generated_callee_assertion_returns_failure_when_refine_unavailable():
    registry = _make_registry_for_registration()
    program = (
        "def assertive_helper():\n"
        '    """\n'
        "    Help the entry skill succeed.\n"
        '    """\n'
        "    assert False\n"
        "    return (True, '')\n"
        "\n"
        "def entry_skill():\n"
        '    """\n'
        "    Run the entry skill.\n"
        '    """\n'
        "    return assertive_helper()\n"
    )
    ok, info = registry.register_program_from_code(program, overwrite=True)
    assert ok is True, info

    class RefineExecuter:
        def __init__(self):
            self._refiner = lambda *args: None
            self._trace_cursor = lambda: None

    result = registry.execute_skill(
        executer=RefineExecuter(),
        skill_name="entry_skill",
        skill_params={"other_params": []},
    )

    assert result == (False, "assertion_failed: Assertion failed")


def test_top_level_generated_assertion_returns_contract_failure():
    registry = _make_registry_for_registration()
    code = (
        "def entry_skill():\n"
        '    """\n'
        "    Run the entry skill.\n"
        '    """\n'
        "    assert False, 'parent invariant failed'\n"
        "    return (True, '')\n"
    )
    ok, info = registry.register_skill_from_code(code, overwrite=True)
    assert ok is True, info

    result = registry.execute_skill(
        executer=FakeExecuter(),
        skill_name="entry_skill",
        skill_params={"other_params": []},
    )

    assert result == (False, "assertion_failed: parent invariant failed")


def test_contract_failure_only_matches_false_first_item_tuples():
    assert _is_contract_failure((False, "blocked")) is True
    assert _is_contract_failure((0, "blocked")) is True
    assert _is_contract_failure((True, "")) is False
    assert _is_contract_failure([]) is False
    assert _is_contract_failure([False, "blocked"]) is False
    assert _is_contract_failure(None) is False


def _observe_primitive_stub():
    """
    Get the full observation dict describing the current game state. Call template: observe()

    Returns:
     - A dict with the current observation.
    """
    return {}


def test_observe_primitive_renders_with_no_parameters_in_library():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {
        "observe": Skill("observe", _observe_primitive_stub, np.array([]), "code", "")
    }
    # Primitives live in skill_registered (so their source is not leaked); membership
    # here only controls code attachment, not the assertions below.
    registry.skill_registered = {"observe": registry.skills["observe"]}

    entry = registry.get_from_skill_library("observe")

    assert entry is not None
    assert entry["function_expression"] == "observe()"
    assert entry["parameters"] == {}


class ObserveExecuter:
    """Mimics SkillExecutor: exposes a public `observe` (backed by an injected provider)
    and stores the raw provider under a leading underscore so it stays out of namespaces."""

    def __init__(self, frames):
        self._frames = list(frames)
        self._i = 0
        self._obs_provider = lambda: {}  # underscore: must NOT leak into the exec namespace

    def observe(self):
        frame = self._frames[min(self._i, len(self._frames) - 1)]
        self._i += 1
        return frame


def test_generated_program_can_loop_over_observe_results():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {
        "sum_energy": Skill(
            "sum_energy",
            lambda: None,
            np.array([]),
            "def sum_energy():\n"
            "    total = 0\n"
            "    for _ in range(3):\n"
            "        obs = observe()\n"
            "        total += obs['energy']\n"
            "    return total",
            "",
        )
    }
    executer = ObserveExecuter([{"energy": 1}, {"energy": 2}, {"energy": 3}])

    result = registry.execute_skill(
        executer=executer,
        skill_name="sum_energy",
        skill_params={"other_params": []},
    )

    assert result == 6


def test_build_execution_namespace_exposes_observe_but_not_raw_provider():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {}
    executer = ObserveExecuter([{"energy": 1}])

    namespace = registry._build_execution_namespace(executer)

    assert "observe" in namespace
    assert "_obs_provider" not in namespace


def _log_primitive_stub(message, level="info", **fields):
    """
    Record a structured note about the current execution. Call template: log(message=...)

    Parameters:
     - message: The note to record. A string or JSON-serializable object.
     - level: A short severity or category string.
     - fields: Any additional keyword arguments stored as JSON fields.
    """
    return (message, level, fields)


def test_log_primitive_renders_with_parameters_in_library():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {
        "log": Skill("log", _log_primitive_stub, np.array([]), "code", "")
    }
    registry.skill_registered = {"log": registry.skills["log"]}

    entry = registry.get_from_skill_library("log")

    assert entry is not None
    # Cosmetic quirk: **fields renders as a bare `fields` in the expression.
    assert entry["function_expression"] == "log(message, level, fields)"
    assert set(entry["parameters"]) == {"message", "level", "fields"}


class LogExecuter:
    """Mimics SkillExecutor: exposes a public `log` and stores the raw sink under a leading
    underscore so it stays out of the generated-program namespace."""

    def __init__(self):
        self.records = []
        self._log_sink = None  # underscore: must NOT leak into the exec namespace

    def log(self, message, level="info", **fields):
        self.records.append((message, level, fields))


def test_generated_program_can_call_log():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {
        "note_progress": Skill(
            "note_progress",
            lambda: None,
            np.array([]),
            "def note_progress():\n"
            "    log('halfway', level='info', count=2)\n"
            "    return 'done'",
            "",
        )
    }
    executer = LogExecuter()

    result = registry.execute_skill(
        executer=executer,
        skill_name="note_progress",
        skill_params={"other_params": []},
    )

    assert result == "done"
    assert executer.records == [("halfway", "info", {"count": 2})]


def test_build_execution_namespace_exposes_log_but_not_raw_sink():
    registry = SkillRegistry.__new__(SkillRegistry)
    registry.skills = {}
    executer = LogExecuter()

    namespace = registry._build_execution_namespace(executer)

    assert "log" in namespace
    assert "_log_sink" not in namespace


def test_register_skill_uses_outer_function_when_generated_skill_has_nested_helper():
    registry = _make_registry_for_registration()

    ok, info = registry.register_skill_from_code(
        "def clear_visible_debris(targets=None):\n"
        '    """\n'
        "    Clear visible debris by moving near each target.\n"
        "\n"
        "    Parameters:\n"
        "    - targets: Optional list of target coordinates.\n"
        '    """\n'
        "    def distance(ax, ay, bx, by):\n"
        "        return abs(ax - bx) + abs(ay - by)\n"
        "    return distance(0, 0, 1, 1)\n"
    )

    assert ok is True, info
    assert "clear_visible_debris" in registry.skills
    assert "distance" not in registry.skills
