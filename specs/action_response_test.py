"""Tests for the upstream-style action response contract.

Movement keeps a private boolean result in ActionProxy so asynchronous pathing can finish
before the call returns. Other actions are void. The LLM-facing primitive wrappers discard
all proxy results, so generated programs never receive action success or failure statuses.
"""

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "agent", _ROOT / "env"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from env.actions import ActionProxy


def _proxy(reply):
    proxy = ActionProxy(port=0)
    proxy._post_message = lambda *a, **k: reply
    return proxy


def test_move_returns_private_boolean_without_retrying_another_target():
    proxy = ActionProxy(port=0)
    calls = []
    proxy._post_message = lambda message, *a, **k: calls.append(message) or "false"

    assert proxy.move(1, 0) is False
    assert calls == ["move_relative%1%0"]


def test_move_collapses_transport_responses_to_private_boolean():
    assert _proxy("true").move(1, 0) is True
    assert _proxy("false").move(1, 0) is False
    assert _proxy("false%target_impassable:Stone").move(1, 0) is False
    assert _proxy("busy:fading").move(1, 0) is False
    assert _proxy(None).move(1, 0) is False


def test_move_absolute_posts_absolute_command_and_returns_private_boolean():
    proxy = ActionProxy(port=0)
    calls = []
    proxy._post_message = lambda message, *a, **k: calls.append(message) or "true"

    assert proxy.move_absolute(64, 15) is True
    assert calls == ["move_absolute%64%15"]
    assert _proxy("false").move_absolute(64, 15) is False
    assert _proxy(None).move_absolute(64, 15) is False


def test_non_movement_actions_ignore_transport_responses():
    assert _proxy("busy:fading").choose_item(0) is None
    assert _proxy("false%invalid_option").choose_option(1) is None
    assert _proxy(None).attach_item(0) is None
    assert _proxy("true").unattach_item() is None


def test_use_and_interact_return_none_after_turning():
    proxy = _proxy("busy:passing_out")

    assert proxy.use(0) is None
    assert proxy.interact(1) is None


def test_turn_invalid_direction_does_not_post_and_returns_none():
    proxy = ActionProxy(port=0)
    calls = []
    proxy._post_message = lambda *a, **k: calls.append(a)

    assert proxy.turn(9) is None
    assert calls == []


def test_choose_item_and_craft_return_none():
    assert _proxy("Message received").choose_item(0) is None
    # craft maps item_id -> recipe key; index 0 is valid for the non-empty recipe set.
    assert _proxy("Message received").craft(0) is None


def test_stardew_basic_skill_config_exposes_move_absolute():
    config_path = _ROOT / "agent" / "conf" / "env_config_stardew.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))

    assert "move_absolute" in config["skill_configs"]["skill_names_basic"]


def test_mod_movement_contract_uses_bool_callbacks_without_move_results():
    actions_api = (_ROOT / "StardojoMod" / "actions" / "ActionsAPI.cs").read_text(
        encoding="utf-8"
    )
    actions = (_ROOT / "StardojoMod" / "actions" / "Actions.cs").read_text(
        encoding="utf-8"
    )

    assert "MoveResult" not in actions_api
    assert "MoveResult" not in actions
    assert "Action<bool> onComplete" in actions


def test_relative_and_absolute_moves_share_core_movement_logic():
    actions_api = (_ROOT / "StardojoMod" / "actions" / "ActionsAPI.cs").read_text(
        encoding="utf-8"
    )

    assert "private static async Task<bool> MoveToTile(" in actions_api
    assert actions_api.count("return await MoveToTile(") == 2
