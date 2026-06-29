"""Tests for the unified observation representation.

The canonical observation dict must be (1) structured (surroundings/inventory as lists of
dicts), (2) JSON-serializable (no numpy screenshot), and (3) identical to what observe()
returns vs. what is rendered into the prompt as <$observation$>.

These exercise the pure obs-transform methods on StarDojoLLM via __new__ (no game server)
and the shared prompt renderer.
"""

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "agent", _ROOT / "env"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from env.llm_env import StarDojoLLM, OBSERVATION_TRANSPORT_KEYS
from stardojo.planner.prompt_render import _substitute


def _new_env():
    # Bypass __init__ (which would connect to the game). We only call pure transforms.
    return StarDojoLLM.__new__(StarDojoLLM)


def _raw_obs():
    return {
        "player": {"position": [10, 20]},
        "surroundingsdata": [
            {
                "position": [10, 21],
                "building_info": "",
                "crop_at_tile": None,
                "debris_at_tile": "Stone",
                "object_at_tile": "",
                "terrain_at_tile": "",
                "furniture_at_tile": "",
                "exit_info": "",
                "npc_info": "",
                "tile_properties": "",
            },
            {
                "position": [9, 20],
                "building_info": "",
                "crop_at_tile": None,
                "debris_at_tile": "",
                "object_at_tile": "",
                "terrain_at_tile": "",
                "furniture_at_tile": "",
                "exit_info": "Town",
                "npc_info": "",
                "tile_properties": "Diggable",
            },
        ],
        "inventory": [
            {"name": "Axe", "quantity": 1, "waterleft": None, "watercapacity": None},
            {"name": "Watering Can", "quantity": 1, "waterleft": 23, "watercapacity": 40},
            {"name": None, "quantity": None, "waterleft": None, "watercapacity": None},
        ],
        "time": "0600",
        "screenshot": object(),  # stand-in for the non-serializable numpy array
    }


def test_process_obs_produces_structured_serializable_obs():
    env = _new_env()

    obs = env._process_obs(_raw_obs())

    # surroundings: list of dicts, relative coords, mapped object names, compact keys
    assert obs["surroundings"] == [
        {"position": [0, 1], "object": ["Stone"]},
        {
            "position": [-1, 0],
            "exit to other scene (go to this tile and you will move to other scene)": "Town",
            "tile_properties": "Diggable",
        },
    ]
    # inventory: list of slot dicts (empty slot -> name/quantity None)
    assert obs["inventory"] == [
        {"slot_index": 0, "name": "Axe", "quantity": 1},
        {
            "slot_index": 1,
            "name": "Watering Can",
            "quantity": 1,
            "water_left": 23,
            "water_capacity": 40,
        },
        {"slot_index": 2, "name": None, "quantity": None},
    ]
    # time stays human-readable
    assert obs["time"] == "6:00 AM"
    # screenshot (numpy) is dropped, surroundingsdata consumed
    assert "screenshot" not in obs
    assert "surroundingsdata" not in obs
    # whole thing is JSON-serializable
    json.dumps(obs)


def _raw_state_obs():
    # Shape that _get_state_obs returns (post obs_preprocess): structured fields plus the
    # transport-only image_paths, and no screenshot.
    return {
        "player": {"position": [0, 0]},
        "surroundingsdata": [],
        "inventory": [],
        "time": "0600",
        "energy": "100",
        "image_paths": ["a.jpeg"],
    }


def test_get_observation_strips_transport_keys():
    env = _new_env()
    env.task_type = None          # filter_obs_for_task passes through
    env.last_action = None
    # observe() / _get_llm_observation() sources from the lightweight state path.
    env._get_state_obs = lambda: _raw_state_obs()

    observation = env._get_llm_observation()

    assert "image_paths" not in observation     # transport key stripped
    assert "screenshot" not in observation       # never present on the light path
    assert observation["energy"] == "100"
    assert observation["time"] == "6:00 AM"      # processing still applied
    assert observation["surroundings"] == []


def test_prompt_observation_matches_observe_return():
    """Parity: what observe() returns round-trips through the prompt renderer as JSON and
    carries no transport keys (run_planning strips the same OBSERVATION_TRANSPORT_KEYS)."""
    env = _new_env()
    env.task_type = None
    env.last_action = None
    env._get_state_obs = lambda: _raw_state_obs()

    observe_return = env._get_llm_observation()
    assert all(k not in observe_return for k in OBSERVATION_TRANSPORT_KEYS)

    rendered = _substitute("Current observation (JSON):\n<$observation$>",
                           {"observation": observe_return})
    dumped_json = rendered.split("\n", 1)[1]
    assert json.loads(dumped_json) == observe_return


def test_transport_keys_is_image_paths_only():
    # Guard the shared contract: run_planning hardcodes ("image_paths",) to match this.
    assert OBSERVATION_TRANSPORT_KEYS == ("image_paths",)


# --- lightweight, screenshot-less state fetch (observe_v2_light) -----------------------

from collections import deque

from stardew_env import StarDojo


class _FakeProxy:
    """Stub ActionProxy.observe_light returning an observe_v2-shaped JSON with ScreenShot null."""

    def __init__(self, payload_json):
        self._payload = payload_json
        self.last_message_size = None

    def observe_light(self, surroundings_size):
        self.last_message_size = surroundings_size
        return self._payload


def _raw_light_payload():
    # Mirrors the mod's observe_v2_light response: same shape as observe_v2, ScreenShot null.
    return json.dumps({
        "Player": {
            "Position": {"X": 10, "Y": 20},
            "Health": 100, "Stamina": 270, "Money": 500, "Exhausted": False,
            "Location": "Farm", "FacingDirection": 0,
            "Inventory": [{"name": "Axe", "quantity": 1}],
            "CurrentInventory": {"currentitem": "Axe"},
        },
        "GameState": {"Time": 600, "DayOfMonth": 2, "Season": "spring"},
        "Farm": {"Animals": [], "Pets": [], "Buildings": []},
        "SurroundingsData": [
            {"position": [10, 21], "debris_at_tile": "Stone"},
        ],
        "Crops": [], "Exits": [], "Buildings": [], "Furnitures": [],
        "NPCs": [], "ShopCounters": [], "CurrentMenuData": {"type": "No Menu"},
        "CommunityCenterScrolls": [
            {
                "areaId": 0,
                "areaName": "Pantry",
                "noteTile": "14, 5",
                "interactionTile": "14, 6",
                "directionToFace": "up",
                "areaComplete": False,
            },
        ],
        "MetaData": {"ViewportSize": [1280, 720], "LocationName": "Farm", "MapSize": [80, 65]},
        "ScreenShot": None,
    })


def _new_state_env(image_save_path=None):
    env = StarDojo.__new__(StarDojo)
    env.surroundings_size = 3
    env.image_paths = deque(maxlen=2)
    env.image_save_path = image_save_path
    env.output_video = False
    env.action_proxy = _FakeProxy(_raw_light_payload())
    return env


def test_get_state_obs_is_serializable_without_screenshot():
    env = _new_state_env()

    obs = env._get_state_obs()

    # No numpy screenshot array; the field is just None and the dict is JSON-serializable.
    assert obs.get("screenshot") is None
    json.dumps(obs)
    # State fields are present and the request used the configured surroundings size.
    assert obs["location"] == "Farm"
    # map_size is plumbed from MetaData.MapSize so the planner can bound waypoint grids.
    assert obs["map_size"] == [80, 65]
    assert obs["community_center_scrolls"] == [
        {
            "area_id": 0,
            "area_name": "Pantry",
            "note_tile": [14, 5],
            "interaction_tile": [14, 6],
            "direction_to_face": "up",
            "area_complete": False,
        },
    ]
    assert env.action_proxy.last_message_size == 3
    assert isinstance(obs["inventory"], list)


def test_state_fetch_skips_media_even_with_image_save_path(tmp_path):
    # process_media=False must skip the screenshot save entirely, writing no files.
    env = _new_state_env(image_save_path=str(tmp_path))

    env._get_state_obs()

    assert list(tmp_path.glob("*.jpeg")) == []


# --- event_state surfacing (blocking-event flags) --------------------------------------

def _raw_event_payload(**game_state_overrides):
    payload = json.loads(_raw_light_payload())
    payload["GameState"].update(
        {
            "PassingOut": True,
            "FadeToBlack": False,
            "EventUp": False,
            "UsingTool": True,
            **game_state_overrides,
        }
    )
    payload["CurrentMenuData"] = {"type": "LevelUpMenu"}
    return json.dumps(payload)


def test_obs_preprocess_surfaces_event_state_and_named_menu():
    env = _new_state_env()
    env.action_proxy = _FakeProxy(_raw_event_payload())

    obs = env._get_state_obs()

    # keys are lowercased by obs_preprocess
    assert obs["event_state"] == {
        "passing_out": True,
        "fade_to_black": False,
        "event_up": False,
        "using_tool": True,
    }
    # named menu flows through unchanged
    assert obs["current_menu"]["type"] == "LevelUpMenu"


def test_obs_preprocess_event_state_defaults_when_flags_absent():
    # Older payloads without the new GameState flags must not crash; flags default False.
    env = _new_state_env()  # _raw_light_payload has no event flags

    obs = env._get_state_obs()

    assert obs["event_state"] == {
        "passing_out": False,
        "fade_to_black": False,
        "event_up": False,
        "using_tool": False,
    }


def test_event_state_survives_task_filtering():
    from obs_profiles import filter_obs_for_task, CORE_KEYS

    assert "event_state" in CORE_KEYS
    assert "community_center_scrolls" in CORE_KEYS
    filtered = filter_obs_for_task(
        {
            "event_state": {"passing_out": True},
            "community_center_scrolls": [{"area_name": "Pantry"}],
            "npcs": [],
        },
        task_type="farming",
        enabled=True,
    )
    assert filtered["event_state"] == {"passing_out": True}
    assert filtered["community_center_scrolls"] == [{"area_name": "Pantry"}]
