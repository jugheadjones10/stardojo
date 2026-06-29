"""Resolve a planning-prompt *template* by its filename (the template name == its file).

A prompt is identified by the template's filename **stem** (no ``.md``), e.g.
``action_planning_open_one_shot``. The name resolves directly to
``res/stardew/prompts/templates/<name>.md`` under the agent root — there is no name->file
registry. Reproducibility for a recorded run/trial is carried by the stored ``render_hash``
(hash of the rendered text) plus the viewer's ``render_drift`` check, not by the name.

Import-light (stdlib only) so the viewer backend can use it without pulling in the agent's
config/provider stack.
"""

from __future__ import annotations

from pathlib import Path

# planner/ -> stardojo/ -> agent/
_AGENT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = _AGENT_ROOT / "res/stardew/prompts/templates"

# Stem of the default open-world planning template.
DEFAULT_TEMPLATE = "action_planning_open"

# Only open-world planning templates are selectable as prompt versions (e.g. not
# success_detection / task_inference / cultivation templates that live in the same dir).
# Multiple families are allowed: the legacy `action_planning_open*` prompts and the
# `stalley_*` one-shot prompts. A name's *identity* is still just its stem, so adding a
# pattern here is the only thing needed to make a new family selectable.
_TEMPLATE_GLOBS = ("action_planning_open*.md", "stalley_*.md")


def _safe_name(name: str) -> str:
    """Normalize a template identifier to a bare stem and reject anything path-unsafe.

    The name flows in from stored JSON (observations/fixtures/trials) and is turned into a
    filesystem path, so we forbid path separators and parent refs to prevent traversal.
    """
    if not name or not isinstance(name, str):
        raise ValueError(f"Invalid template name: {name!r}")
    stem = name[:-3] if name.endswith(".md") else name
    if stem != Path(stem).name or stem in ("", ".", ".."):
        raise ValueError(f"Unsafe template name: {name!r}")
    return stem


def template_path(name: str) -> Path:
    """Absolute path to ``<TEMPLATES_DIR>/<name>.md`` (name validated)."""
    return TEMPLATES_DIR / f"{_safe_name(name)}.md"


def template_relpath(name: str) -> str:
    """Path to the template relative to the agent root, e.g.
    ``res/stardew/prompts/templates/action_planning_open.md``."""
    return str(template_path(name).relative_to(_AGENT_ROOT))


def load_template(name: str) -> str:
    return template_path(name).read_text(encoding="utf-8")


def name_from_path(path: str | Path) -> str:
    """Template name (stem) for a configured template path, e.g.
    ``.../action_planning_open_clear_farm.md`` -> ``action_planning_open_clear_farm``."""
    return Path(path).stem


def list_templates() -> list[str]:
    """Stems of the selectable planning templates available on disk, sorted and de-duped
    across the configured globs (a template can only match one family, but glob unions are
    de-duped defensively)."""
    if not TEMPLATES_DIR.is_dir():
        return []
    stems = {p.stem for glob in _TEMPLATE_GLOBS for p in TEMPLATES_DIR.glob(glob)}
    return sorted(stems)
