import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stardojo.utils.json_utils import parse_semi_formatted_text


def test_parse_semi_formatted_text_preserves_program_code_indentation():
    response = """Reasoning:
1. Create and run a reusable movement skill.
Program:
```python
def move_once():
    move(x=1, y=0)
```
Actions:
```python
    choose_item(slot_index=0)
    move_once()
```
"""

    parsed = parse_semi_formatted_text(response)

    assert parsed["program"] == "def move_once():\n    move(x=1, y=0)"
    assert parsed["actions"] == ["choose_item(slot_index=0)", "move_once()"]


def test_parse_semi_formatted_text_keeps_hypothesis_lines_inside_reflection():
    # The one-shot reflection format lists "Hypothesis N:" lines. Those titles end in a colon
    # and would otherwise be mistaken for new top-level sections, splitting the reflection blob
    # into empty hypothesis_1/hypothesis_2 keys and emptying `reflection`.
    response = """Reflection:
Hypothesis 1:
- The trace shows only 3 debris cleared before return.
- Move the success check after the full loop.
Hypothesis 2:
- Multiple no_response timeouts in trace.
Program:
None
Actions:
```python
clear_farm()
```
"""

    parsed = parse_semi_formatted_text(response)

    assert "hypothesis_1" not in parsed
    assert "hypothesis_2" not in parsed
    assert "Hypothesis 1:" in parsed["reflection"]
    assert "Hypothesis 2:" in parsed["reflection"]
    assert "Multiple no_response timeouts in trace." in parsed["reflection"]
    assert parsed["actions"] == ["clear_farm()"]


def test_parse_semi_formatted_text_parses_multiline_action_call_as_one_action():
    response = """Reasoning:
1. Clear a batch of debris.
Actions:
```python
clear_debris_targets(targets=[
    (-7, 5, "Twig"),
    (-6, 3, "Weeds"),
])
```
"""

    parsed = parse_semi_formatted_text(response)

    assert parsed["actions"] == [
        "clear_debris_targets(targets=[(-7, 5, 'Twig'), (-6, 3, 'Weeds')])"
    ]


def test_parse_semi_formatted_text_parses_multiple_actions_with_multiline_call():
    response = """Reasoning:
1. Prepare, clear, and move.
Actions:
```python
choose_item(slot_index=0)
clear_debris_targets(targets=[
    (-7, 5, "Twig"),
    (-6, 3, "Weeds"),
])
move(x=1, y=0)
```
"""

    parsed = parse_semi_formatted_text(response)

    assert parsed["actions"] == [
        "choose_item(slot_index=0)",
        "clear_debris_targets(targets=[(-7, 5, 'Twig'), (-6, 3, 'Weeds')])",
        "move(x=1, y=0)",
    ]


def test_parse_semi_formatted_text_rejects_malformed_actions_block():
    response = """Reasoning:
1. Broken call.
Actions:
```python
clear_debris_targets(targets=[
    (-7, 5, "Twig"),
```
"""

    with pytest.raises(SyntaxError):
        parse_semi_formatted_text(response)


def test_parse_semi_formatted_text_rejects_non_call_action_statement():
    response = """Reasoning:
1. Assignment is not an executable action call.
Actions:
```python
x = 1
```
"""

    with pytest.raises(ValueError, match="top-level function calls"):
        parse_semi_formatted_text(response)
