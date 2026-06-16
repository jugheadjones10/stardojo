"""Tests for non-move action primitives surfacing (success, reason).

The mod's bounded waitForReady replies "busy:<reason>" when the game is in a blocking,
non-interactive state (pass-out, end-of-day save, level-up, fade, tool animation). A None
reply means the socket produced nothing usable (timeout / mod down). ActionProxy parses
these into a (success, reason) pair mirroring move()'s contract, so the execution trace
shows what happened instead of a bare None.
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "env"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from env.actions import ActionProxy


def _proxy(reply):
    proxy = ActionProxy(port=0)
    proxy._post_message = lambda *a, **k: reply
    return proxy


def test_parse_action_response_none_is_no_response():
    proxy = ActionProxy(port=0)
    assert proxy._parse_action_response(None) == (False, "no_response")


def test_parse_action_response_busy_passthrough():
    proxy = ActionProxy(port=0)
    assert proxy._parse_action_response("busy:passing_out") == (False, "busy:passing_out")
    assert proxy._parse_action_response("busy:menu:LevelUpMenu") == (
        False,
        "busy:menu:LevelUpMenu",
    )


def test_parse_action_response_ack_is_success():
    proxy = ActionProxy(port=0)
    assert proxy._parse_action_response("Message received") == (True, None)


def test_parse_action_response_trims_whitespace():
    proxy = ActionProxy(port=0)
    assert proxy._parse_action_response("  busy:fading  ") == (False, "busy:fading")


def test_use_surfaces_busy_from_final_subcall():
    # use() issues turn then use; both go through _post_message which returns the reply.
    proxy = _proxy("busy:passing_out")
    assert proxy.use(0) == (False, "busy:passing_out")


def test_interact_surfaces_no_response_on_timeout():
    proxy = _proxy(None)
    assert proxy.interact(1) == (False, "no_response")


def test_turn_invalid_direction_does_not_post():
    proxy = ActionProxy(port=0)
    calls = []
    proxy._post_message = lambda *a, **k: calls.append(a) or "Message received"
    assert proxy.turn(9) == (False, "invalid_direction")
    assert calls == []  # never reached the socket


def test_choose_item_and_craft_success():
    assert _proxy("Message received").choose_item(0) == (True, None)
    # craft maps item_id -> recipe key; index 0 is always valid for a non-empty recipe set.
    assert _proxy("Message received").craft(0) == (True, None)


def test_parse_move_response_true_and_false():
    proxy = ActionProxy(port=0)
    assert proxy._parse_move_response("true") == (True, None)
    assert proxy._parse_move_response("false%unreachable") == (False, "unreachable")
    assert proxy._parse_move_response("false%target_impassable:Stone") == (
        False,
        "target_impassable:Stone",
    )


def test_parse_move_response_none_is_no_response():
    proxy = ActionProxy(port=0)
    assert proxy._parse_move_response(None) == (False, "no_response")


def test_parse_move_response_busy_passthrough():
    # Regression: waitForReady gates moves too, so a move can return "busy:<reason>"
    # (e.g. the end-of-day SaveGameMenu after sleeping). This must surface as a failure
    # reason, not raise ValueError and crash the running program.
    proxy = ActionProxy(port=0)
    assert proxy._parse_move_response("busy:menu:SaveGameMenu") == (
        False,
        "busy:menu:SaveGameMenu",
    )
    assert proxy._parse_move_response("  busy:passing_out  ") == (
        False,
        "busy:passing_out",
    )


def test_move_surfaces_busy_instead_of_raising():
    assert _proxy("busy:menu:SaveGameMenu").move(1, 0) == (
        False,
        "busy:menu:SaveGameMenu",
    )


def test_confirm_level_up_success():
    assert _proxy("true").confirm_level_up() == (True, None)


def test_confirm_level_up_failure_reasons():
    assert _proxy("false%no_level_up_menu").confirm_level_up() == (
        False,
        "no_level_up_menu",
    )
    assert _proxy("false%level_up_not_ready").confirm_level_up() == (
        False,
        "level_up_not_ready",
    )


def test_confirm_level_up_none_is_no_response():
    assert _proxy(None).confirm_level_up() == (False, "no_response")


def test_confirm_level_up_busy_passthrough():
    assert _proxy("busy:fading").confirm_level_up() == (False, "busy:fading")


def test_confirm_level_up_no_choice_sends_zero():
    # Omitting profession_choice defaults the wire value to 0 (mod treats it as "no choice").
    proxy = ActionProxy(port=0)
    sent = []
    proxy._post_message = lambda msg, *a, **k: sent.append(msg) or "true"
    assert proxy.confirm_level_up() == (True, None)
    assert sent == ["confirm_level_up%0"]


def test_confirm_level_up_passes_profession_choice():
    # A profession level: the agent's 1-based choice is forwarded on the wire.
    proxy = ActionProxy(port=0)
    sent = []
    proxy._post_message = lambda msg, *a, **k: sent.append(msg) or "true"
    assert proxy.confirm_level_up(profession_choice=2) == (True, None)
    assert sent == ["confirm_level_up%2"]
