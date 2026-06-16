"""Env-independent planning core: render -> call -> parse.

This is the production planning path with the env/skill-registration stripped out, so the live
agent (``run_planning``) and the offline fixture-eval harness share exactly the same prompt
rendering, model call, and response parsing.

Returns everything needed to log a step or write a trial, but performs **no** skill registration
and **no** game interaction.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from stardojo.utils.json_utils import parse_semi_formatted_text
from stardojo.planner.prompt_render import assemble_tripartite_messages, render_hash

_DEF_RE = re.compile(r"def\s+([A-Za-z_]\w*)\s*\(")


@dataclass
class PlanResult:
    messages: List[Dict[str, Any]]              # the rendered prompt (used for the call; not persisted)
    render_hash: str
    raw_response: Optional[str]
    reasoning: str
    program: Optional[Dict[str, Optional[str]]]  # {name, code} or None
    actions: List[str]
    usage: Dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    error: Optional[str] = None


def normalize_program(program: Optional[str]) -> str:
    program = (program or "").strip()
    if program.lower() in {"none", "null"}:
        return ""
    return program


def _program_obj(code: str) -> Optional[Dict[str, Optional[str]]]:
    if not code:
        return None
    m = _DEF_RE.search(code)
    return {"name": m.group(1) if m else None, "code": code}


def plan_once(
    *,
    params: Dict[str, Any],
    template_str: str,
    llm_provider: Any,
    model: Optional[str] = None,
    temperature: Optional[float] = None,
) -> PlanResult:
    """Render the prompt from ``params`` + ``template_str``, call the model, and parse the result."""
    messages = assemble_tripartite_messages(template_str, params, embed_images=True)
    rhash = render_hash(messages)

    kwargs: Dict[str, Any] = {}
    if model is not None:
        kwargs["model"] = model
    if temperature is not None:
        kwargs["temperature"] = temperature

    t0 = time.time()
    try:
        response, info = llm_provider.create_completion(messages, **kwargs)
    except Exception as e:  # surface a failed call as a trial-level error rather than crashing a sweep
        return PlanResult(
            messages=messages, render_hash=rhash, raw_response=None, reasoning="",
            program=None, actions=[], usage={}, latency_ms=int((time.time() - t0) * 1000),
            error=f"{type(e).__name__}: {e}",
        )
    latency_ms = int((time.time() - t0) * 1000)

    # Parsing can fail on a malformed response (e.g. an unterminated string literal in the
    # Actions block makes ast.parse raise). Treat that like a failed call: preserve the (often
    # expensive) raw response so it can be logged/inspected, and degrade to no action rather
    # than crashing the whole planning step.
    try:
        processed = parse_semi_formatted_text(response or "")
    except Exception as e:
        return PlanResult(
            messages=messages, render_hash=rhash, raw_response=response, reasoning="",
            program=None, actions=[], usage=info or {}, latency_ms=latency_ms,
            error=f"{type(e).__name__}: {e}",
        )
    program = _program_obj(normalize_program(processed.get("program", "")))
    actions = [a for a in (processed.get("actions", []) or []) if a]
    # Templates head the rationale section either "Reasoning:" (legacy) or "Reflection:" (the
    # one-shot prompts). The parser keys it by the literal heading, so accept either and map
    # both onto the single `reasoning` slot the rest of the pipeline/viewer expects.
    reasoning = processed.get("reasoning") or processed.get("reflection") or ""

    return PlanResult(
        messages=messages,
        render_hash=rhash,
        raw_response=response,
        reasoning=reasoning,
        program=program,
        actions=actions,
        usage=info or {},
        latency_ms=latency_ms,
    )
