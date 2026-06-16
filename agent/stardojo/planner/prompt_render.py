"""Shared planning-prompt renderer: structured context (+ template) -> chat messages.

This is the single source of truth for turning the structured planning inputs (``params``)
plus a prompt ``template`` into the message list sent to the model. It is imported by:

  * the agent provider (live runs, ``embed_images=True`` so screenshots are sent), and
  * the viewer backend + fixture harness (lazy rendering for display / re-eval).

It is intentionally dependency-light: only the standard library at import time. The base64
image encoder is imported lazily inside the ``embed_images`` branch so that consumers which
only need the text (the viewer) never touch the heavy image/encoding stack.

Determinism: with ``embed_images`` ignored for hashing (images live on disk separately, and
their base64 is not part of the prompt's *textual* identity), :func:`render_hash` hashes the
text-only messages so it is stable across machines and runs.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List

# Mirror of stardojo.constants (inlined to keep this module import-light for the viewer).
IMAGES_INPUT_TAG_NAME = "image_introduction"
IMAGES_INPUT_TAG = f"<${IMAGES_INPUT_TAG_NAME}$>"

_PARAGRAPH_RE = re.compile(r"(.+?)(?=\n\n|$)", re.DOTALL)
_PLACEHOLDER_RE = re.compile(r"<\$[^\$]+\$>")


def _substitute(paragraph: str, params: Dict[str, Any]) -> str | None:
    """Resolve a single template paragraph against ``params``.

    Returns the substituted text, or ``None`` when the paragraph's placeholder resolves to an
    empty value (the paragraph is then dropped — same behavior as the original assembler).
    """
    placeholder = _PLACEHOLDER_RE.search(paragraph)
    if not placeholder:
        return paragraph
    placeholder = placeholder.group()
    name = placeholder.replace("<$", "").replace("$>", "")
    value = params.get(name, None)
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, str):
        return paragraph.replace(placeholder, value)
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return paragraph.replace(placeholder, str(value))
    if isinstance(value, (list, dict)):
        return paragraph.replace(placeholder, json.dumps(value))
    raise ValueError(f"Unexpected input type for {name!r}: {type(value)}")


def _valid_image_paths(params: Dict[str, Any]) -> List[str]:
    return [p for p in (params.get("image_paths") or []) if p]


def assemble_tripartite_messages(
    template_str: str,
    params: Dict[str, Any],
    *,
    embed_images: bool = True,
) -> List[Dict[str, Any]]:
    """Render a tripartite prompt: ``[system, combined_user]``.

    The combined user message is ``part1 text`` + per-screenshot ``(label text [, image])`` +
    ``part2 text``. When ``embed_images`` is False the screenshot *labels* are kept but the
    base64 image parts are omitted (this is exactly what the viewer used to store as the
    image-stripped prompt).
    """
    paragraphs = [p for p in re.findall(_PARAGRAPH_RE, template_str) if p.strip() != ""]

    system_message = {
        "role": "system",
        "content": [{"type": "text", "text": f"{paragraphs[0]}"}],
    }

    image_idx = None
    for i, paragraph in enumerate(paragraphs):
        if IMAGES_INPUT_TAG in paragraph:
            image_idx = i
            break

    part1_paragraphs = paragraphs[1:image_idx]
    part2_paragraphs = paragraphs[image_idx + 1:] if image_idx is not None else paragraphs[1:]

    combined_user_message: Dict[str, Any] = {"role": "user", "content": []}

    part1 = [s for s in (_substitute(p, params) for p in part1_paragraphs) if s is not None]
    if part1:
        combined_user_message["content"].append(
            {"type": "text", "text": "\n\n".join(part1)}
        )

    # Screenshots: only included when the template has an image paragraph AND the context
    # carries a non-empty image_introduction (matches the original assembler's gate).
    image_intro = params.get(IMAGES_INPUT_TAG_NAME, [])
    if image_idx is not None and image_intro not in (None, "", []):
        paths = _valid_image_paths(params)
        encoded: List[str] = []
        if embed_images:
            from stardojo.utils.encoding_utils import encode_data_to_base64_path

            for path in paths:
                out = encode_data_to_base64_path(path)
                encoded.append(out[0] if isinstance(out, list) else out)
        # Most-recent screenshot first, matching the original assembler's labeling.
        ordered = list(reversed(encoded))

        for i in range(len(paths)):
            label = (
                "This is a screenshot of the current step of the game."
                if i == 0
                else f"This is the game screenshot from {i} steps ago"
            )
            combined_user_message["content"].append({"type": "text", "text": label})
            if embed_images:
                combined_user_message["content"].append(
                    {"type": "image_url", "image_url": {"url": f"{ordered[i]}"}}
                )

    part2 = [s for s in (_substitute(p, params) for p in part2_paragraphs) if s is not None]
    combined_user_message["content"].append(
        {"type": "text", "text": "\n\n".join(part2)}
    )

    return [system_message, combined_user_message]


def strip_image_parts(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return a copy of ``messages`` with inline image parts removed (text labels kept)."""
    out = []
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            out.append(msg)
            continue
        kept = [
            part
            for part in content
            if not (isinstance(part, dict) and part.get("type") in ("image_url", "image"))
        ]
        out.append({**msg, "content": kept})
    return out


def render_hash(messages: List[Dict[str, Any]]) -> str:
    """Stable ``sha256:`` hash over the *text-only* rendered messages.

    Image base64 is excluded so the hash captures the textual identity of the prompt and is
    reproducible across machines/runs.
    """
    text_only = strip_image_parts(messages)
    blob = json.dumps(text_only, ensure_ascii=False, sort_keys=False)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()
