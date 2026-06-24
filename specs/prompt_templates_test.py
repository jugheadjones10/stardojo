"""Tests for the prompt-template resolver (templates identified by filename, no registry).

Covers: name normalization/traversal hardening, resolution to the on-disk template,
default/listing, and the path-relative helper used for trial provenance.
"""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
for p in (_ROOT, _ROOT / "agent"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from stardojo.planner import prompt_templates as pt


def test_default_template_resolves_and_loads():
    assert pt.DEFAULT_TEMPLATE == "action_planning_open"
    path = pt.template_path(pt.DEFAULT_TEMPLATE)
    assert path.is_file()
    assert path.name == "action_planning_open.md"
    assert pt.load_template(pt.DEFAULT_TEMPLATE)  # non-empty


def test_name_accepts_stem_or_explicit_md_extension():
    assert pt.template_path("action_planning_open") == pt.template_path("action_planning_open.md")


def test_relpath_is_under_templates_dir():
    rel = pt.template_relpath(pt.DEFAULT_TEMPLATE)
    assert rel == "res/stardew/prompts/templates/action_planning_open.md"


def test_list_templates_includes_known_open_prompts():
    names = pt.list_templates()
    assert "action_planning_open" in names
    assert "action_planning_open_clear_farm" in names
    assert "action_planning_open_one_shot" in names
    # The stalley_* one-shot family is also selectable (discovery spans both globs).
    assert "stalley_one_shot_v1" in names
    # Only the planning families are selectable; non-planning templates in the same dir
    # (success_detection, task_inference, cultivation, ...) must not appear.
    assert all(n.startswith("action_planning_open") or n.startswith("stalley_") for n in names)


def test_list_templates_has_no_duplicates():
    names = pt.list_templates()
    assert len(names) == len(set(names))


@pytest.mark.parametrize("bad", ["../secret", "a/b", "..", "", "sub/../x", "/abs"])
def test_unsafe_names_are_rejected(bad):
    with pytest.raises(ValueError):
        pt.template_path(bad)


def test_missing_template_raises_oserror():
    # A safe-but-nonexistent name resolves to a path, then fails on read (caught by callers).
    with pytest.raises(OSError):
        pt.load_template("action_planning_open_does_not_exist")


@pytest.mark.parametrize(
    "name",
    ["stalley_one_shot_v1", "stalley_one_shot_v2", "stalley_subfunction_refine"],
)
def test_stalley_prompts_describe_void_action_primitives(name):
    prompt = pt.load_template(name)

    assert "Action primitives are fire-and-forget and return `None`" in prompt
    assert "Action primitives return a `(success, reason)` pair" not in prompt
    # Generated programs/subtasks retain their independent completion contract.
    assert "`(success, reason)`" in prompt
