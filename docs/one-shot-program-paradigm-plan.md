# Plan: one-shot program paradigm (`stalley_one_shot_v1`)

## Goal

Make the system behave the way `agent/res/stardew/prompts/templates/stalley_one_shot_v1.md`
describes. That prompt is a paradigm shift away from the current
`action_planning_open*` family:

| | Current (`action_planning_open.md`) | New (`stalley_one_shot_v1.md`) |
|---|---|---|
| Unit of work | propose a **sub-task** each step | one **whole-task** program |
| Program intent | a small **reusable skill** for a library | one **idempotent** program, **refined in place** |
| Control flow | short call sequence + `observe()` allowed | `observe()` **inside loops** is the norm |
| Feedback in prompt | **aggregated** `action_history` + `program_log` + `program_results` over the whole run | only the **previous execution's** trace + return value |
| Output headings | `Reasoning:` / `Program:` / `Actions:` | `Reflection:` / `Program:` / `Actions:` |
| Actions block | optional setup + main skill + optional follow-up | the generated skill, **called exactly once** |

So the work is: (1) select/plumb the new template, (2) produce the two new prompt
inputs `<$previous_execution_trace$>` and `<$previous_execution_return_value$>`, (3) build
the missing capability behind them — a **per-execution trace** of what the program actually
did — and (4) reconcile the output-format and skill-library assumptions the prompt now
makes.

## What the new prompt requires (placeholder inventory)

From `stalley_one_shot_v1.md`, the template references:

- `<$task_description$>` — already provided.
- `<$task_status_note$>` — already provided (`_task_status_note`); still relevant (the
  completion-mismatch directive).
- `<$observation$>` — already provided; it is exactly what `observe()` returns
  (`StarDojoLLM._get_llm_observation`), so the shape claim in the prompt holds today.
- `<$image_introduction$>` — already provided.
- `<$skill_library$>` — already provided (and, because `skill_library_with_code = True`
  and generated skills carry their `code`, this is *also* how the model currently sees the
  program it wrote last step — see Open Questions).
- `<$previous_execution_trace$>` — **NOT produced today.** New.
- `<$previous_execution_return_value$>` — **NOT produced today.** New.

The new prompt drops `action_history`, `program_log`, `program_results` (aggregated),
`action_planning_reasoning`, `self_reflection_reasoning`, `history_summary`. The renderer
silently ignores `params` keys a template doesn't reference, so leaving those in
`template_params` is harmless; the real work is adding the two new ones.

---

## Design

### 1. Template selection, naming, and discovery

The agent loads whatever `config.planner_params["prompt_paths"]["templates"]["action_planning_open"]`
points at, and records its filename stem as `prompt_version`:

```41:43:agent/stardojo/stardojo_stalley_agent.py
        template_path = config.planner_params["prompt_paths"]["templates"]["action_planning_open"]
        self.template = read_resource_file(assemble_project_path(template_path))
        self.prompt_version = prompt_templates.name_from_path(template_path)
```

Today it points at `action_planning_open_clear_farm.md`:

```58:58:agent/conf/env_config_stardew.json
                "action_planning_open": "./res/stardew/prompts/templates/action_planning_open_clear_farm.md",
```

**Change:** point this at the new template.

**Naming decision.** The viewer/prompt-version system discovers selectable templates with a
single glob:

```26:26:agent/stardojo/planner/prompt_templates.py
_TEMPLATE_GLOB = "action_planning_open*.md"
```

`stalley_one_shot_v1.md` will **not** be listed by `list_templates()` (and so won't be
selectable as a prompt version in the viewer). Two options:

- **(A, recommended) Broaden discovery** to a small list of patterns, e.g.
  `("action_planning_open*.md", "stalley_*.md")`, and update `list_templates()` to union
  them. Keeps the author's chosen name; makes the new family first-class. Provenance
  (`prompt_version`) is just the stem, so nothing else cares about the name.
- **(B) Rename** `stalley_one_shot_v1.md` → `action_planning_open_one_shot_v1.md` so the
  existing glob picks it up with zero code change. Loses the `stalley_` branding.

Either way, the run's reproducibility rests on the stored `render_hash`, not the name.

### 2. Output heading: `Reflection:` vs the parser's `reasoning`

The parser keys sections by their heading text, lower-cased
(`parse_semi_formatted_text`): `Reflection:` → `reflection`, `Program:` → `program`,
`Actions:` → `actions`. But `plan_once` reads the reasoning under the key `reasoning`:

```92:94:agent/stardojo/planner/plan_once.py
    program = _program_obj(normalize_program(processed.get("program", "")))
    actions = [a for a in (processed.get("actions", []) or []) if a]
    reasoning = processed.get("reasoning", "")
```

With the new heading, `reasoning` would always be `""` — the reflection text would be
parsed but dropped from logs/viewer.

**Change:** make `plan_once` accept either heading:

```python
reasoning = processed.get("reasoning") or processed.get("reflection") or ""
```

This keeps `planning.jsonl`'s `reasoning` field and the viewer's reasoning panel populated
with no viewer change. (Rationale: the section is genuinely a *reflection*; we map it onto
the existing `reasoning` slot rather than renaming everything downstream.)

### 3. The two new prompt inputs

Both are **scoped to the single previous execution**, unlike the existing aggregated
payloads. Add to `run_planning`'s `template_params` next to `task_status_note`:

```python
            "previous_execution_trace": self._previous_execution_trace_payload(),
            "previous_execution_return_value": self._previous_return_value_payload(),
```

#### 3a. `previous_execution_return_value`

This is the `(success, reason)` the program returned on the **last** step. It already
lives in `program_results.jsonl` (written by `_record_program_result`). Add a reader that
returns just the latest, shaped for the prompt:

```python
def _previous_return_value_payload(self):
    """The most recent program's reported outcome, for <$previous_execution_return_value$>.
    Returns "" (paragraph dropped) when no program has run yet."""
    results = self._program_results_payload()
    if not results:
        return ""
    last = results[-1]
    return {
        "success": last.get("success"),
        "reason": last.get("reason"),
        "task_completed": last.get("task_completed"),  # the ground-truth checker verdict
    }
```

(The `task_status_note` directive still fires independently when `mismatch` is set, so the
model both *sees* the raw return and *gets told* when it over-claimed completion.)

#### 3b. `previous_execution_trace`

This is the chronological record of **what the previous program actually did** while it ran
— the heart of the new paradigm, because the program now loops internally and the model
otherwise has no window into intermediate behavior. Two levels of ambition:

- **MVP (no new capture):** trace = the `log()` notes the previous step emitted. We already
  persist these per `step_num` in `program_log.jsonl`. A reader that filters to the latest
  `step_num` group gives a usable (if thin) trace immediately.
- **Full (recommended):** trace = an ordered timeline of **every primitive call** the
  program made (`move`, `use`, `interact`, `observe`, `choose_item`, …) with args and
  returned `(success, reason)`, **interleaved** with `log()` notes. This is what actually
  lets the model debug a long loop ("it called `move(2,0)` → `target_impassable:Stone`,
  then `use(...)` 5×, then looped forever"). See §4 for the capture mechanism.

Reader (full version), reading a new `execution_trace.jsonl`:

```python
def _previous_execution_trace_payload(self):
    """Ordered trace of the previous execution (primitive calls + log notes) for
    <$previous_execution_trace$>. Returns the records for the highest step_num present
    (the previous step, since the current step's program has not run at planning time).
    Best-effort: missing/half-written file -> []."""
    records = self._read_jsonl("execution_trace.jsonl")
    if not records:
        return []
    last_step = max(r["step_num"] for r in records)
    return [r for r in records if r["step_num"] == last_step]
```

(Cap the returned list, e.g. keep first N + last M with an elision marker, since a runaway
loop can emit thousands of entries — see Behavioral notes.)

### 4. Execution-trace capture (the new capability)

Today only `log()` is captured. `log()` and `observe()` reach the program through the
`SkillExecutor`, which binds the basic skills as attributes and injects the sinks:

```108:116:env/llm_env.py
        self.skill_executer = SkillExecutor(
            actionproxy=self.action_proxy,
            obs_provider=self._get_llm_observation,
            log_sink=lambda message, level, fields: self.agent._record_program_log(
                self.step_num, message, level, fields
            ),
        )
```

```77:82:env/llm_env.py
        for func_name in dir(skill_module):
            func = getattr(skill_module, func_name)
            if callable(func) and not func_name.startswith("__"):
                setattr(self, func_name, func)
```

Generated programs call those primitives via the exec namespace, which copies the
executer's public callables:

```383:398:agent/stardojo/environment/skill_registry.py
    def _build_execution_namespace(self, executer) -> Dict[str, Any]:
        namespace = {"__builtins__": __builtins__}

        for attr_name in dir(executer):
            if attr_name.startswith("_"):
                continue

            attr = getattr(executer, attr_name)
            if callable(attr):
                namespace[attr_name] = attr
        ...
```

**Interception point: wrap each bound primitive in `SkillExecutor`.** When binding skills,
wrap the callable so every invocation appends a trace entry, then delegates to the real
skill. This captures *all* primitive calls made from inside any program (including nested
calls), with no per-skill edits and no change to `_build_execution_namespace` (it just
copies the already-wrapped attributes).

```python
# SkillExecutor.__init__ gets a new optional trace_sink, mirroring log_sink:
#   trace_sink: Optional[Callable[[dict], None]]
# In _load_skills, replace the bare setattr with a wrapped bind:

def _traced(self, name, func):
    def wrapper(*args, **kwargs):
        entry = {"skill": name, "args": list(args), "kwargs": dict(kwargs)}
        try:
            result = func(*args, **kwargs)
        except Exception as e:
            entry["error"] = f"{type(e).__name__}: {e}"
            if self._trace_sink: self._trace_sink(entry)
            raise
        entry["result"] = self._summarize_result(name, result)
        if self._trace_sink: self._trace_sink(entry)
        return result
    return wrapper
```

`trace_sink` is wired in `StarDojoLLM` exactly like `log_sink`, attributing each entry to
`self.step_num`:

```python
trace_sink=lambda entry: self.agent._record_execution_trace(self.step_num, entry),
```

And the agent writer mirrors `_record_program_log`, appending to `execution_trace.jsonl`
with a per-step monotonic `seq` so ordering survives:

```python
def _record_execution_trace(self, step_num, entry):
    record = {"step_num": step_num, "seq": self._next_trace_seq(step_num),
              "ts": time.time(), **self._safe(entry)}
    self._append_jsonl("execution_trace.jsonl", record, step_num)
```

**`observe()` result handling — we do NOT record observations; the model logs what it
needs.** `observe()` returns the full observation dict (inventory, every surrounding tile,
position, time, NPCs…). Recording that on every loop iteration would dump dozens of full
game states into the trace — enormous and mostly redundant. **Decision (chosen):** the
trace does **not** store observe()'s return at all. `_summarize_result` reduces an
`observe()` call to a bare marker (e.g. `"<observation>"`), and the burden of surfacing
intermediate state is placed on the **program author (the model)** via `log()`. This is now
an explicit prompt instruction:

```42:42:agent/res/stardew/prompts/templates/stalley_one_shot_v1.md
- In your program, use `log()` to log subsets of the game state that might help you refine the program in future steps. It is too expensive to log the full game state on every tick, so you should only log the parts of the game state that are relevant to the current step.
```

So the idiom is: the model reads state with `observe()`, then logs only the salient slice
it cares about —

```python
obs = observe()
remaining = count_debris(obs)
log("debris remaining", count=remaining)   # this is what appears in the trace
```

`move`/`use`/`interact` return small `(success, reason)` pairs — store those verbatim.
`log` flows through the same wrapper, so log notes land in the trace **in order** relative
to actions (its `args` carry the message); this is what unifies actions + logs into one
timeline.

**Accepted tradeoff.** This is cheap and needs no per-task observation schema, but it is
only as good as the model's logging discipline: if a program loops without logging, the
trace shows `observe()`/`move()` markers with no insight into *why* it stalled. We accept
that for now and lean on the prompt instruction above to elicit useful logs; auto-capturing
a compact `observe()` summary (or just the final observation) remains a fallback if traces
turn out too thin in practice (see Open Questions).

**Unify or keep `program_log`?** Because `log()` now also appears in the execution trace,
the separate `program_log` feedback channel is redundant *for the prompt*. Recommended:
keep writing `program_log.jsonl` (so the viewer's existing program-log panel and any
fixtures keep working) but feed the prompt from `execution_trace.jsonl`. Revisit fully
retiring `program_log` as a follow-up (Open Questions).

### 5. Keep `program_results` writing; it already works

`program_results.jsonl` and the `mismatch` flag are written by the existing
`step()` → `_record_program_result` path and remain correct under the new prompt (the
program's return value is still the step verdict, last-action-wins). No change needed there;
we only add the *reader* in §3a.

### 6. Skill-library behavior under "refine in place"

The new prompt assumes a single program refined across steps. `register_skill_from_code`
with `overwrite=True` already refines a generated skill **in place** when the model reuses
the function name (the overwrite path deletes and re-registers under the same name). Two
things to verify/decide:

- If the model picks a **new** function name each step, old generated skills accumulate and
  may resurface via `retrieve_skills` embeddings, cluttering `<$skill_library$>`. For the
  one-shot paradigm we want the library to be **primitives + (optionally) the current
  program**, not a graveyard of past attempts. Mitigation options: (a) instruct the prompt
  to keep a stable function name; (b) when a new generated skill registers, evict prior
  generated skills for this run. (a) is lowest-risk; start there.
- The previous program's **code** currently reaches the model only implicitly, inside
  `<$skill_library$>` (generated skills include `code` because
  `skill_library_with_code = True`). The new prompt's "refine the program" instruction
  depends on this. Consider an explicit `<$previous_program$>` placeholder for clarity (Open
  Questions).

### 7. Cosmetic: the `Current image:` label

In the new template the image placeholder is glued to its label with no blank line:

```19:20:agent/res/stardew/prompts/templates/stalley_one_shot_v1.md
Current image:
<$image_introduction$>
```

The renderer treats a blank-line-delimited block as a paragraph and routes the
image-tag paragraph specially, dropping its surrounding text — so the `Current image:`
label won't render (the image still attaches). Harmless; add a blank line between them if
the label is wanted, to match `action_planning_open.md`'s standalone image paragraph.

---

## Files touched

- `agent/conf/env_config_stardew.json` — point `templates.action_planning_open` at the new
  template.
- `agent/stardojo/planner/prompt_templates.py` — broaden template discovery (Option A) **or**
  rely on a rename (Option B).
- `agent/stardojo/planner/plan_once.py` — accept `Reflection:` as the reasoning section
  (`processed.get("reasoning") or processed.get("reflection")`).
- `env/llm_env.py` — add `trace_sink` to `SkillExecutor`; wrap bound skills with the tracing
  wrapper + `_summarize_result`; wire `trace_sink` in `StarDojoLLM` like `log_sink`.
- `agent/stardojo/stardojo_stalley_agent.py` — `_record_execution_trace` +
  `_previous_execution_trace_payload` + `_previous_return_value_payload`; add the two new keys
  to `template_params`. (Optionally a shared `_read_jsonl` helper used by the existing
  payload readers too.)
- `agent/res/stardew/prompts/templates/stalley_one_shot_v1.md` — (optional) blank line before
  the image placeholder; (optional) a `<$previous_program$>` block.

## Test plan

1. **Parser/plan_once mapping (unit, extend `specs/plan_once_test.py`):** a response with a
   `Reflection:` heading yields a non-empty `reasoning` in the `PlanResult`.
2. **Template discovery (unit, `specs/prompt_templates_test.py`):** the new template stem is
   returned by `list_templates()` (Option A) and `template_path`/`name_from_path` round-trip.
3. **Trace capture (unit):** drive a fake program through a `SkillExecutor` configured with a
   recording `trace_sink`; assert each primitive call appends one ordered entry with
   `skill`/`args`/`result`, that a raised primitive records an `error` entry and re-raises,
   and that `observe()` is summarized (not stored whole).
4. **Trace readers (unit, extend `specs/stalley_agent_planning_test.py`):**
   `_record_execution_trace` writes ordered lines; `_previous_execution_trace_payload`
   returns only the latest `step_num` group; missing file → `[]`.
   `_previous_return_value_payload` returns the last `program_results` entry's
   `success`/`reason`/`task_completed`; empty → `""`.
5. **run_planning wiring (unit):** `template_params` contains `previous_execution_trace` and
   `previous_execution_return_value`; rendering the new template includes them when present
   and drops their paragraphs when empty.
6. **Integration (manual):** run `farming_clear_all_debris_in_farm` with the new template;
   confirm step ≥1's prompt shows the previous execution's interleaved action/log trace and
   the previous `(success, reason)`, and that the model refines the *same* program rather
   than proposing a new sub-task.

## Open questions for you

- **Template naming:** broaden the discovery glob to keep `stalley_one_shot_v1.md` (Option A),
  or rename into the `action_planning_open*` family (Option B)?
- **Trace ambition:** ship the MVP trace (previous step's `log()` notes only) first, or go
  straight to full primitive-call capture? The paradigm really needs the full trace to be
  useful, but the MVP is near-zero code.
- **`observe()` in the trace:** *Decided* — omit observe() results entirely (bare call
  marker) and rely on the model's `log()` calls for intermediate state (prompt §42). Revisit
  only if real traces prove too thin (fallback: auto-capture a compact or final-only
  observation summary).
- **Trace size cap:** what bound for a runaway loop — keep first N + last M with an elision
  marker? what N/M?
- **Retire `program_log` feedback?** Keep `program_log.jsonl` for the viewer but feed the
  prompt only from the unified trace (recommended), or fully migrate the viewer/fixtures off
  `program_log` now?
- **Previous program visibility:** rely on the program showing up inside `<$skill_library$>`
  (current behavior), or add an explicit `<$previous_program$>` placeholder?
- **Stable program name:** instruct the model to keep one function name across refinements
  (so `overwrite=True` refines in place), and/or evict prior generated skills each step so
  the library doesn't accumulate dead attempts?
