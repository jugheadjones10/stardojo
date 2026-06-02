"""Cost and context-window math for the viewer.

`model_pricing.json` is a seed the user maintains (real prices/limits per model). Because each
step sends a *fresh* prompt (no chat-history accumulation), a step's `prompt_tokens` is also its
context usage, so there is no cross-step bookkeeping here.
"""

import json
import os
from typing import Optional

_PRICING_PATH = os.path.join(os.path.dirname(__file__), "model_pricing.json")


def load_pricing(path: str = _PRICING_PATH) -> dict:
    """Load the {model: {input_per_1m, output_per_1m, context_window}} table.

    Missing/invalid file -> empty table (cost just falls back to native usage.cost).
    """
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def step_cost(usage: Optional[dict], pricing: dict) -> Optional[float]:
    """USD cost for one step. Prefer the provider's native cost (OpenRouter, 1c); otherwise
    derive it from the pricing table. Returns None when neither is available."""
    if not usage:
        return None
    if usage.get("cost") is not None:  # native cost from the provider
        return usage["cost"]
    p = pricing.get(usage.get("model"))
    if not p:
        return None
    pt, ct = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if pt is None or ct is None:
        return None
    return pt / 1_000_000 * p["input_per_1m"] + ct / 1_000_000 * p["output_per_1m"]


def context_frac(usage: Optional[dict], pricing: dict) -> Optional[float]:
    """Fraction of the model's context window the step's prompt consumed (0..1), or None when the
    model/window is unknown."""
    if not usage:
        return None
    p = pricing.get(usage.get("model"))
    cw = p.get("context_window") if p else None
    pt = usage.get("prompt_tokens")
    return (pt / cw) if (cw and pt is not None) else None
