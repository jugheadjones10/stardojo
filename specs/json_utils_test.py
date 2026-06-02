import sys
from pathlib import Path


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
