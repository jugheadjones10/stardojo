import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AGENT_ROOT = PROJECT_ROOT / "agent"

for path in (AGENT_ROOT, PROJECT_ROOT):
    path_str = str(path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)

from stardojo.planner.plan_once import plan_once


TEMPLATE = "You are a helpful assistant.\n\nTask:\n<$task_description$>\n"


class FakeLLMProvider:
    def __init__(self, response):
        self.response = response

    def create_completion(self, messages, **kwargs):
        return self.response, {"total_tokens": 7}


def test_plan_once_returns_actions_for_well_formed_response():
    response = """Program:
None
Actions:
```python
move(x=1, y=0)
```
Reasoning:
1. Step east.
"""
    result = plan_once(
        params={"task_description": "Move east"},
        template_str=TEMPLATE,
        llm_provider=FakeLLMProvider(response),
    )

    assert result.error is None
    assert result.actions == ["move(x=1, y=0)"]
    assert result.raw_response == response


def test_plan_once_maps_reflection_heading_onto_reasoning():
    # The one-shot prompts head the rationale section "Reflection:" instead of "Reasoning:".
    # plan_once must still surface it in the `reasoning` slot the pipeline/viewer expect.
    response = """Reflection:
- The previous program looped without clearing debris.
Program:
None
Actions:
```python
move(x=1, y=0)
```
"""
    result = plan_once(
        params={"task_description": "Refine"},
        template_str=TEMPLATE,
        llm_provider=FakeLLMProvider(response),
    )

    assert result.error is None
    assert result.reasoning == "- The previous program looped without clearing debris."
    assert result.actions == ["move(x=1, y=0)"]


def test_plan_once_preserves_raw_response_when_actions_block_is_malformed():
    # An unterminated string literal in the Actions block makes ast.parse raise SyntaxError.
    response = """Program:
None
Actions:
```python
log(note="oops
```
Reasoning:
1. Broken action.
"""
    result = plan_once(
        params={"task_description": "Anything"},
        template_str=TEMPLATE,
        llm_provider=FakeLLMProvider(response),
    )

    # A single malformed response must degrade gracefully, not crash the step.
    assert result.error is not None
    assert "SyntaxError" in result.error
    # The (expensive) raw response must be preserved so it can be logged/inspected.
    assert result.raw_response == response
    assert result.actions == []
    assert result.program is None
