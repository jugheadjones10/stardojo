# Plan: Logging and Parsing Changes for `stalley_one_shot_v2` Plan Section

`stalley_one_shot_v2.md` now emits a distinct `Plan:` top-level section before `Reflection:`.
This doc tracks every downstream change needed so the section is correctly parsed, stored,
and eventually fed back into the prompt.

---

## 1. Parser — `parse_semi_formatted_text` (`agent/stardojo/utils/json_utils.py`)

**Context.** The parser already handles `Plan:` for free: any line ending in `:` whose text
contains no punctuation becomes a new key. `plan` will be collected as a prose blob, just like
`reflection`. The value will be either the numbered list (planning mode) or the string `"None"`
(refining mode). No code change needed here.

**One risk to verify.** Numbered list lines start with digits and a dot (e.g. `1. Buy seeds`).
`is_numbered_bullet_list_item` returns the index *after* the number prefix, and
`_is_line_key_candidate` only treats a line as a new section key when `contains_punctuation`
is False on the candidate label. A line like `1. Buy seeds` ends without `:`, so it is never
mistaken for a section key — the list items stay inside the `plan` blob. **No change needed.**

**Test to add** in `[specs/json_utils_test.py](../specs/json_utils_test.py)`:

```python
def test_parse_semi_formatted_text_extracts_plan_section():
    response = """Plan:
1. Buy seeds — acquire the four required crops.
2. Donate — open the Pantry bundle and donate each item.

Reflection:
Hypothesis 1: seeds may not be in stock.
- Pierre's shop opens at 9am.
- Stardew mechanics confirm this.
- Add a wait_until_time(900) call.
- Ensures the shop is open before attempting to buy.

Program:
None

Actions:
```python
observe()
```

"""
    parsed = parse_semi_formatted_text(response)
    assert "1. Buy seeds" in parsed["plan"]
    assert "2. Donate" in parsed["plan"]
    assert "Hypothesis 1" in parsed["reflection"]
    assert "plan" in parsed

```

---

## 2. `PlanResult` — `plan_once.py` (`agent/stardojo/planner/plan_once.py`)

**Context.** `PlanResult` is the dataclass returned by `plan_once`. It currently has `reasoning`
(mapped from `reflection` or `reasoning` in the parsed response) but nothing for `plan`.
Without adding `plan` here, the agent and logging layer can't access it cleanly.

**Change.** Add a `plan` field and populate it from the parsed response.

In `[agent/stardojo/planner/plan_once.py](../agent/stardojo/planner/plan_once.py)`:

```python
# Before:
@dataclass
class PlanResult:
    messages: List[Dict[str, Any]]
    render_hash: str
    raw_response: Optional[str]
    reasoning: str
    program: Optional[Dict[str, Optional[str]]]
    actions: List[str]
    usage: Dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    error: Optional[str] = None

# After:
@dataclass
class PlanResult:
    messages: List[Dict[str, Any]]
    render_hash: str
    raw_response: Optional[str]
    reasoning: str
    plan: str                                   # <-- new
    program: Optional[Dict[str, Optional[str]]]
    actions: List[str]
    usage: Dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    error: Optional[str] = None
```

At the two `return PlanResult(...)` call sites (the error paths and the normal path), add
`plan=""` for the error paths, and for the normal path:

```python
plan = processed.get("plan", "")
if plan.strip().lower() == "none":
    plan = ""

return PlanResult(
    ...,
    reasoning=reasoning,
    plan=plan,          # <-- new
    program=program,
    ...
)
```

**Test to add** in `[specs/plan_once_test.py](../specs/plan_once_test.py)`:

```python
def test_plan_once_surfaces_plan_section():
    response = """Plan:
1. Step one — do this.
2. Step two — do that.

Reflection:
Hypothesis 1: risk A.
- trace shows nothing.
- Stardew confirms.
- add a wait.
- ensures readiness.

Program:
None

Actions:
```python
observe()
```

"""
    result = plan_once(
        params={"task_description": "Complete bundle"},
        template_str=TEMPLATE,
        llm_provider=FakeLLMProvider(response),
    )
    assert "Step one" in result.plan
    assert "Step two" in result.plan

def test_plan_once_plan_is_empty_string_when_none():
    response = """Plan:
None

Reflection:
Hypothesis 1: the loop is infinite.

- trace has 200 move calls.
- Stardew confirms debris respawn does not happen mid-day.
- add a step counter.
- breaks the loop.

Program:
None

Actions:

```python
observe()
```

"""
    result = plan_once(
        params={"task_description": "Refine"},
        template_str=TEMPLATE,
        llm_provider=FakeLLMProvider(response),
    )
    assert result.plan == ""

```

---

## 3. Persist `plan` to `planning.jsonl` (`agent/stardojo/stardojo_stalley_agent.py`)

**Context.** `_log_planning` writes one JSON line per step. It currently writes `reasoning`
(the reflection text). We need to also persist `plan` so we can display it in the viewer and
potentially feed it back in future steps.

**Change.** Add `plan` to the record in `_log_planning`, and pass `result.plan` through at the
two call sites in `run_planning` and `_maybe_inject_reused_plan`.

In `[agent/stardojo/stardojo_stalley_agent.py](../agent/stardojo/stardojo_stalley_agent.py)`:

```python
# _log_planning signature — add plan parameter:
def _log_planning(self, step_num, obs, raw_response, reasoning, plan, program, actions, error=None):
    images = self._persist_step_images(step_num, obs.get("image_paths", []))
    record = {
        "step_num": step_num,
        "ts": time.time(),
        "image_paths": images,
        "raw_response": raw_response,
        "reasoning": reasoning,
        "plan": plan,           # <-- new
        "program": program or None,
        "actions": actions,
        "error": error,
    }
    self._append_jsonl("planning.jsonl", record, step_num)
```

Update the two call sites:

```python
# run_planning:
self._log_planning(step_num, obs, response,
                   action_planning_reasoning, result.plan, program, skill_steps,
                   error=result.error)

# _maybe_inject_reused_plan (reuse path):
self._log_planning(step_num, obs, None, reasoning, "", program, skill_steps, error=None)
```

---

## 4. Viewer — `parser.py` and `LlmOutput.tsx` (optional, low priority)

**Context.** `planning.jsonl` now has a `plan` field. The viewer's `RunParser` reads
`planning.jsonl` and passes `reasoning` through to the frontend. `LlmOutput.tsx` renders
`step.reasoning` in the Output panel.

There is no urgent need to display the plan separately — the raw response already contains it,
and the viewer shows that in full. However, a dedicated plan panel would make it easy to track
sub-task progress across steps.

**Deferred.** Add a `plan` field to the per-step manifest when the viewer panel is ready:

In `[viewer/backend/parser.py](../viewer/backend/parser.py)`, inside `build_step`:

```python
"plan": p.get("plan", ""),
```

In `[viewer/frontend/src/components/LlmOutput.tsx](../viewer/frontend/src/components/LlmOutput.tsx)`,
add a collapsible plan block below reasoning:

```tsx
{step.plan && (
  <div>
    <p className="font-semibold text-sm">Plan</p>
    <p className="whitespace-pre-wrap text-sm">{step.plan}</p>
  </div>
)}
```

---

## 5. Feed plan back into the prompt (future)

**Context.** Right now the model re-outputs its plan every time it enters planning mode. When
refining, the plan is empty. There is no mechanism to remind the model of its own plan on
subsequent refining steps, which means it has to reconstruct intent from the execution trace
alone.

**Future change.** Add a `<$current_plan$>` placeholder to the prompt template and a
`_current_plan_payload()` reader that returns the most recent non-empty `plan` from
`planning.jsonl`. The agent passes this as `"current_plan"` in `template_params`. This closes
the loop and lets the model track which sub-task it is currently on.

This is left for a follow-up once the above storage changes are confirmed working.

---

## Summary of changes


| File                                           | Change                                                                                    |
| ---------------------------------------------- | ----------------------------------------------------------------------------------------- |
| `specs/json_utils_test.py`                     | Add test for `plan` key extraction                                                        |
| `agent/stardojo/planner/plan_once.py`          | Add `plan: str` to `PlanResult`; populate from parsed response; normalise `"None"` → `""` |
| `specs/plan_once_test.py`                      | Add tests for `result.plan` populated and empty                                           |
| `agent/stardojo/stardojo_stalley_agent.py`     | Add `plan` param to `_log_planning`; pass `result.plan` from `run_planning`               |
| `viewer/backend/parser.py`                     | *(deferred)* surface `plan` in per-step manifest                                          |
| `viewer/frontend/src/components/LlmOutput.tsx` | *(deferred)* render plan panel                                                            |
| `stalley_one_shot_v2.md`                       | *(done)* `Plan:` section added                                                            |


