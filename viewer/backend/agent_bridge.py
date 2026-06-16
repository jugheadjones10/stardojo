"""Bridge to the agent's shared prompt renderer.

The viewer renders prompts **lazily** from the stored structured observation rather than reading
a pre-rendered prompt. The single source of truth for that transform lives in the agent package
(``stardojo.planner``), so we put ``<repo>/agent`` on ``sys.path`` and import it here.

Those planner modules are import-light (stdlib only at import time), so this does not drag the
agent's config/provider stack into the viewer process.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# viewer/backend/agent_bridge.py -> parents: [0]=backend, [1]=viewer, [2]=repo root
_AGENT_ROOT = Path(__file__).resolve().parents[2] / "agent"
if str(_AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(_AGENT_ROOT))

from stardojo.planner import prompt_templates  # noqa: E402
from stardojo.planner.prompt_render import (  # noqa: E402
    assemble_tripartite_messages,
    render_hash,
)


def render_text_messages(
    params: Dict[str, Any], version: Optional[str]
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Render text-only prompt messages from a stored observation's ``params``.

    Returns ``(messages, recomputed_render_hash)``. ``embed_images=False`` keeps the screenshot
    *labels* but omits base64 (the viewer serves screenshots from disk separately). The
    recomputed hash can be compared against the stored one to flag renderer drift. An unknown or
    missing version yields ``([], None)`` so callers can show "prompt not reconstructable".
    """
    if not version:
        return [], None
    try:
        template = prompt_templates.load_template(version)
    except (ValueError, OSError):
        # Unknown/unsafe name or missing file -> "prompt not reconstructable".
        return [], None
    messages = assemble_tripartite_messages(template, params or {}, embed_images=False)
    return messages, render_hash(messages)
