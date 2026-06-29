import sys
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "env"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


from env.tasks.maximization import Maximization
from env.tasks.utils.load_task import load_task
from env.obs_profiles import filter_obs_for_task


def _obs(day, inventory):
    return {
        "day": str(day),
        "inventory": inventory,
    }


def test_eggmaxxing_counts_all_positive_egg_variant_gains():
    task = Maximization("eggmaxxing", "Egg", None, None, "save_new", None, "eggmaxxing", "hard", max_days=14)

    assert task.evaluate(_obs(1, []), None) == {
        "completed": False,
        "quantity": 0,
        "score": 0,
    }

    result = task.evaluate(_obs(2, [
        {"name": "Egg", "quantity": 1},
        {"name": "Brown Egg", "quantity": 2},
        {"name": "Large Egg", "quantity": 1},
        {"name": "Large Brown Egg", "quantity": 1},
    ]), None)

    assert result == {
        "completed": False,
        "quantity": 5,
        "score": 5,
    }


def test_eggmaxxing_keeps_score_when_eggs_leave_inventory():
    task = Maximization("eggmaxxing", "Egg", None, None, "save_new", None, "eggmaxxing", "hard", max_days=14)

    task.evaluate(_obs(1, []), None)
    task.evaluate(_obs(2, [{"name": "Egg", "quantity": 3}]), None)
    result = task.evaluate(_obs(3, []), None)

    assert result == {
        "completed": False,
        "quantity": 3,
        "score": 3,
    }


def test_eggmaxxing_completes_after_fourteen_day_horizon():
    task = Maximization("eggmaxxing", "Egg", None, None, "save_new", None, "eggmaxxing", "hard", max_days=14)

    task.evaluate(_obs(1, []), None)
    day_14 = task.evaluate(_obs(14, [{"name": "Egg", "quantity": 4}]), None)
    day_15 = task.evaluate(_obs(15, [{"name": "Egg", "quantity": 4}]), None)

    assert day_14["completed"] is False
    assert day_15 == {
        "completed": True,
        "quantity": 4,
        "score": 4,
    }


def test_loads_eggmaxxing_task_suite():
    task = load_task("maximization", 0)

    assert task.llm_description == "eggmaxxing"
    assert task.evaluator == "eggmaxxing"
    assert task.quantity is None
    assert task.max_days == 14
    assert task.task_type == "maximization"
    assert 'add_item_by_name("Hay", 40)' in task.init_commands


def test_maximization_observation_profile_keeps_farm_context():
    obs = {
        "inventory": [],
        "image_paths": [],
        "farm_animals": [],
        "farm_buildings": [],
        "npcs": [],
    }

    filtered = filter_obs_for_task(obs, "maximization", enabled=True)

    assert "farm_animals" in filtered
    assert "farm_buildings" in filtered
    assert "npcs" not in filtered
