# Plan: add a `log()` primitive action

## Goal

Add a new primitive skill `log()` to the initial primitive set (alongside `observe()`,
`move()`, `use()`, …). When called, `log()` records a **structured, JSON-serializable
note** about the current execution — an anomaly, an unknown-unknown, a decision the
program took, a value it observed. These notes are persisted to a per-run sidecar
(`program_log.jsonl`) and the **full run history** is fed back into the planner prompt on
subsequent steps, so the model can see what its own programs reported at runtime and
refine accordingly.

This is the write-side mirror of `observe()`. `observe()` lets a generated program *read*
live game state; `log()` lets it *emit* a record that survives the program's execution and
re-enters the planning loop. Together they close the loop the prompt already assumes
exists ("`log` those anomalies … this text will be fed back to you to help you refine the
program").

## Why this is non-trivial (same shape as `observe`)

Primitive skills in `basic_skills.py` are plain module-level functions that reach the
outside world only through a module global that `SkillExecutor` injects at load time.
`move()` reaches the game via `actionproxy`; `observe()` reaches the env via `obs_provider`:

```18:28:agent/stardojo/environment/stardew/atomic_skills/basic_skills.py
@register_skill("observe")
def observe():
    """..."""
    return obs_provider()
```

```69:70:env/llm_env.py
        setattr(skill_module, 'actionproxy', self.actionproxy)
        setattr(skill_module, 'obs_provider', self._obs_provider)
```

A `log()` function has no business owning a file path, a `step_num`, or `config.work_dir`.
Those live on the agent/env. So `log()` must reach a **sink** the same way `observe()`
reaches a provider: through an injected module global. This keeps the primitive pure and
swappable (real run → jsonl writer; tests → in-memory list; non-LLM paths → unset).

## Design

Introduce a third module global in `basic_skills.py` — `log_sink` — that `SkillExecutor`
injects, exactly parallel to `obs_provider`. `log_sink` is a callable
`(message, level, fields_dict) -> None`. The env wires it to a writer that knows the live
`step_num` and the run's work dir.

```
StarDojoLLM.__init__
   └── SkillExecutor(actionproxy=..., obs_provider=..., log_sink=<closure>)
          └── _load_skills(): setattr(skill_module, 'log_sink', self._log_sink)

basic_skills.log(message, level, **fields)
   -> log_sink(message, level, fields)
   -> StalleyAgent._record_program_log(step_num, message, level, fields)
   -> _append_jsonl("program_log.jsonl", record, step_num)
```

Why route the sink through the **agent** (`StalleyAgent`) rather than writing in the env:
the durable per-step sidecars already live there and share one best-effort writer:

```187:196:agent/stardojo/stardojo_stalley_agent.py
    def _append_jsonl(self, filename, record, step_num):
        """Append one JSON record to runs/<run_id>/<filename>. Best-effort: logging must never
        crash a run, so failures are swallowed with a warning."""
        try:
            path = os.path.join(config.work_dir, filename)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                f.flush()
        except Exception as e:
            logger.warn(f"{filename} logging failed for step {step_num}: {e}")
```

`program_log.jsonl` then sits next to `planning.jsonl`, `observations.jsonl`,
`usage.jsonl` — same directory, same conventions, viewable by the same tooling.

### Decisions (per review)

1. **Flexible structured payload, not just a string + level.** `log()` takes a `message`
   (any JSON-serializable value: string, dict, list, number), a `level` string, and
   **arbitrary extra keyword fields** that are stored verbatim. So all of these are valid:

   ```python
   log("could not reach the stone")
   log("blocked", level="warn", tile=[3, 4], blocker="Boulder")
   log({"event": "harvested", "crop": "parsnip", "count": 3}, level="info")
   ```

   The stored record keeps reserved keys at the top level and nests caller-supplied extras
   under `fields` so they can never clobber `step_num`/`ts`/`level`/`message`:

   ```json
   {"step_num": 7, "ts": 1733635200.12, "level": "warn",
    "message": "blocked", "fields": {"tile": [3, 4], "blocker": "Boulder"}}
   ```

2. **Full log history is fed back.** The prompt receives **every** `log()` record from the
   current run (not just the previous step's), rendered as a JSON list under a new
   `<$program_log$>` paragraph. (See the prompt-growth note in *Edge cases*.)

3. **No shutdown markdown render.** `program_log.jsonl` is the only artifact. We do **not**
   extend `pipeline_shutdown`'s `process_log_messages` md generation for program logs.

### Why grouping by `step_num` is correct

A generated program for step *N* runs **after** `run_planning(N)` returns, and may call
`log()` many times (loops, branches). Every one of those calls belongs to step *N*. The
sink captures `step_num` live from the env at call time, so each record is correctly
attributed to the planning step whose program emitted it — which is exactly what makes the
fed-back history legible ("on step 7 my program reported X, then I did Y").

## Code changes

### 1. `agent/stardojo/environment/stardew/atomic_skills/basic_skills.py`

Add a `log_sink` global next to `obs_provider`, register the skill, export it.

```python
actionproxy = None
obs_provider = None  # zero-arg callable injected by SkillExecutor; returns processed obs dict
log_sink = None      # callable(message, level, fields) injected by SkillExecutor; persists a note


@register_skill("log")
def log(message, level="info", **fields):
    """
    Record a structured note about the current execution so it is fed back to you on later
    steps. Use it for anomalies, unknown-unknowns, unexpected branches, or any value worth
    remembering. Call template: log(message=..., level=..., <extra keyed fields>)
    For example:
        - log("could not reach the target stone")
        - log("blocked by obstacle", level="warn", tile=[3, 4], blocker="Boulder")
        - log({"event": "harvested", "crop": "parsnip", "count": 3})

    Parameters:
     - message: The note to record. A string, or any JSON-serializable object (e.g. a dict).
     - level: A short severity/category string such as "info", "warn", or "anomaly".
     - fields: Any additional keyword arguments; each is stored verbatim as a JSON field.
    """
    return log_sink(message, level, fields)
```

Export it:

```python
__all__ = [
    "move",
    "observe",
    "log",
    "craft",
    ...
]
```

Notes / gotchas:
- `log()` **has parameters**, so `SkillRegistry.get_from_skill_library` will introspect its
  signature and require a `- name: …` docstring line for **every** parameter — including
  `fields` (the `**fields` var-keyword). The regex has no guard and calls `.group(1)`:

  ```300:316:agent/stardojo/environment/skill_registry.py
          if len(params) > 0:
              param_descriptions = {}
              for param in params.values():
                  name = param.name
                  param_description = re.search(rf"- {name}: (.+).", docstring).group(1)
                  param_descriptions[name] = param_description
              res =  {
                  "function_expression": f"{skill_name}({', '.join(params.keys())})",
                  ...
  ```

  The docstring above includes `- message:`, `- level:`, and `- fields:` lines, so this
  will not crash. **Each line must end with a period** (the regex's trailing `.`).
- Cosmetic quirk: `function_expression` will render as `log(message, level, fields)` rather
  than `log(message, level, **fields)`. Acceptable; the docstring explains that extra
  keyword fields are allowed. If we want it exact, a one-line tweak in
  `get_from_skill_library` could prefix `**` for `VAR_KEYWORD` params — out of scope here.
- This is a built-in registered via `@register_skill`, so it is **not** subject to
  `register_skill_from_code`'s `check_docstring` (that path is for *generated* skills).

### 2. `env/llm_env.py` — inject `log_sink` through `SkillExecutor`

Mirror the `obs_provider` plumbing. Store under a leading underscore so
`_build_execution_namespace` does not expose the raw sink to generated programs (only the
`log` skill should be reachable there):

```python
class SkillExecutor:
    def __init__(
        self,
        actionproxy: Any,
        obs_provider: Optional[Callable[[], dict]] = None,
        log_sink: Optional[Callable[..., None]] = None,
        module_name: str = "stardojo.environment.stardew.atomic_skills.basic_skills",
    ) -> None:
        self.actionproxy = actionproxy
        self._obs_provider = obs_provider
        self._log_sink = log_sink
        self.module_name = module_name
        self._load_skills()

    def _load_skills(self):
        ...
        setattr(skill_module, 'actionproxy', self.actionproxy)
        setattr(skill_module, 'obs_provider', self._obs_provider)
        setattr(skill_module, 'log_sink', self._log_sink)
        ...
```

Wire the sink in `StarDojoLLM.__init__`. The closure reads `self.step_num` **at call
time** (so each record is attributed to the step whose program is running) and delegates
to the agent's writer:

```104:107:env/llm_env.py
        self.skill_executer = SkillExecutor(
            actionproxy=self.action_proxy,
            obs_provider=self._get_llm_observation,
        )
```

becomes:

```python
        self.skill_executer = SkillExecutor(
            actionproxy=self.action_proxy,
            obs_provider=self._get_llm_observation,
            log_sink=lambda message, level, fields: self.agent._record_program_log(
                self.step_num, message, level, fields
            ),
        )
```

`self.agent` is already held by `StarDojoLLM` and `self.step_num` is maintained on the env
and incremented each step, so both are valid at construction and at call time.

### 3. `agent/stardojo/stardojo_stalley_agent.py` — the writer + the feedback read

**Writer.** Add a method next to the other `_log_*` helpers. It sanitizes the payload
(so a non-serializable object can never poison the line) and reuses `_append_jsonl`'s
best-effort write:

```python
    def _record_program_log(self, step_num, message, level="info", fields=None):
        """Persist one program-emitted note to runs/<run_id>/program_log.jsonl.

        Called from inside a running program via the injected log() primitive. Must never
        raise into the program, so the payload is coerced to JSON-safe values and the write
        is best-effort (delegated to _append_jsonl, which swallows failures)."""
        def _safe(v):
            try:
                return json.loads(json.dumps(v))          # round-trip JSON-able values as-is
            except (TypeError, ValueError):
                return str(v)                              # fall back to repr for the rest
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "level": str(level),
            "message": _safe(message),
        }
        if fields:
            record["fields"] = _safe(fields)
        self._append_jsonl("program_log.jsonl", record, step_num)
```

**Feedback read.** Read the *entire* run's log each step and hand it to the renderer. A
dedicated reader keeps it best-effort and bounded only by the run length (decision #2 —
full history):

```python
    def _program_log_payload(self):
        """Return all program_log.jsonl records for this run as a list[dict] for the prompt.
        Best-effort: a missing/half-written file yields an empty list (the assembler then
        drops the whole <$program_log$> paragraph)."""
        path = os.path.join(config.work_dir, "program_log.jsonl")
        out = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        out.append(json.loads(line))
        except FileNotFoundError:
            return []
        except Exception as e:
            logger.warn(f"reading program_log failed: {e}")
        return out
```

Reading from the file (rather than an in-memory buffer) is deliberate: the sink fires from
the **env** side (`SkillExecutor`) while the prompt is built on the **agent** side, and the
two already coordinate exclusively through `config.work_dir` (as `usage.jsonl` etc. do).
The file is the natural shared channel and survives the env/agent boundary with no extra
wiring.

Add the payload to the planner inputs in `run_planning`:

```229:243:agent/stardojo/stardojo_stalley_agent.py
        template_params = {
            "task_description": self.task_description,
            "skill_library": self.skill_library,
            "action_history": self._action_history_payload(),
            "exec_info": {
                "errors": False,
                "errors_info": ""
            },
            ...
        }
```

becomes (add one key):

```python
            "action_history": self._action_history_payload(),
            "program_log": self._program_log_payload(),
```

Note: the static `exec_info` stub above never carries real execution signal back today;
`program_log` is the channel that actually does, so we leave `exec_info` as-is.

### 4. `agent/res/stardew/prompts/templates/action_planning_open*.md` — render the log

The renderer drops any paragraph whose placeholder resolves to `None`/`""`/`[]`:

```45:46:agent/stardojo/planner/prompt_render.py
    if value is None or value == "" or value == []:
        return None
```

So adding a `<$program_log$>` paragraph costs nothing when there are no logs. Place it near
the existing history paragraph:

```88:89:agent/res/stardew/prompts/templates/action_planning_open.md
History of recent steps (oldest first) - the actions you took and any skills you created:
<$action_history$>
```

Add below it:

```
Notes your programs logged via log() during this run (oldest first):
<$program_log$>
```

Apply the same two lines to the other live planning templates in that dir
(`action_planning_open_one_shot.md`, `action_planning_open_clear_farm.md`) so the prompt
behaves consistently whichever template a run selects. A list value is JSON-dumped by
`_substitute`, so it renders as a JSON tree exactly like `action_history`.

Optionally, add one line to the `Program` guidance pointing the model at it:

> You may call `log(message, level=..., <extra fields>)` inside a program to record
> anomalies, decisions, or values. Everything you log this run is shown back to you above
> under "Notes your programs logged", so prefer logging a structured note over silently
> giving up.

### 5. `agent/conf/env_config_stardew.json` — add to the initial primitive set

Add `"log"` to `skill_configs.skill_names_basic` so the Basic-mode filter keeps it and it
always appears in `<$skill_library$>` (same reasoning as `observe`):

```17:29:agent/conf/env_config_stardew.json
        "skill_names_basic": [
            "move",
            "observe",
            "use",
            ...
        ],
```

→ add `"log"` to that list.

> Caching caveat (same as `observe`): skill libraries are persisted to a JSON file and
> reloaded. If a stale cached library is loaded without `log`, delete/regenerate that
> cached skill file so the new primitive registers.

## Behavioral / edge cases to keep in mind

- **The sink must never raise into a program.** A `log()` that threw would abort the whole
  program (and the step). `_record_program_log` coerces payloads to JSON-safe values and
  `_append_jsonl` swallows IO errors — so a bad payload or a full disk degrades to a lost
  line, never a crashed step.
- **`log_sink` may be `None` on non-LLM paths.** If some env constructs `SkillExecutor`
  without a sink, `log()` raises `TypeError` (calling `None`). That is an acceptable, loud
  failure, identical to `observe()` when `obs_provider` is unset; only the LLM env wires it.
- **Namespace hygiene.** `log` enters the generated-program namespace as a single public
  callable (via `_build_execution_namespace`'s `dir(executer)` loop); the raw `_log_sink`
  is `_`-prefixed and skipped, so programs can call `log(...)` but cannot reach the writer
  directly — exactly the `observe`/`obs_provider` split.
- **Prompt growth (full history, decision #2).** Over a long run the log can grow without
  bound and inflate the prompt. We accept this for now. If it becomes a problem the
  cheapest mitigations, in order: (a) cap `_program_log_payload` to the last *K* records,
  (b) drop `level == "info"` from the fed-back view while keeping all of them on disk,
  (c) summarize older entries. None require schema changes — `program_log.jsonl` stays the
  full source of truth regardless.
- **Direct `log()` in an `Actions` block.** If the model emits `log(...)` as a top-level
  action (not inside a program), `execute_skill` calls it via `getattr(executer, "log")`,
  whose `__globals__` still point at the module instance where `log_sink` was injected — so
  it works on both execution paths, like every other primitive.
- **Determinism / hashes.** `program_log` is planner *input*, so it participates in
  `render_hash`. That is correct: two steps with different logged history are genuinely
  different prompts. (It does mean re-rendering a historical step for the viewer requires
  the same `program_log` value, which `observations.jsonl` already snapshots via the stored
  `params`.)

## Test plan

1. **Unit (registration/exposure):** in `specs/skill_registry_execution_test.py`, assert
   `log` is registered, survives the Basic-mode filter, and that
   `get_from_skill_library("log")` returns a `function_expression` of
   `log(message, level, fields)` with non-empty `parameters` (no crash from the docstring
   regex — guards the period-terminated `- fields:` line).
2. **Unit (injection + routing):** construct a `SkillExecutor` with a stub `log_sink` that
   appends to a list; assert `executer.log("x", level="warn", a=1)` routes
   `("x", "warn", {"a": 1})` to the stub, and that a tiny generated program executed via
   `_build_execution_namespace` can call `log(...)` and reach the same stub.
3. **Unit (writer):** call `StalleyAgent._record_program_log(3, {"k": 1}, "info", {"t": [1,2]})`
   against a temp `work_dir`; assert one JSON line with the expected reserved keys and
   nested `fields`; then feed a non-serializable object (e.g. a set) and assert it is
   coerced to a string rather than raising.
4. **Unit (feedback read):** write a few records, assert `_program_log_payload()` returns
   them all in order, and that a missing file yields `[]` (so the paragraph is dropped).
5. **Integration (manual):** run a task; have the planner emit a program that hits an
   obstacle and `log()`s it; confirm `program_log.jsonl` is written and the next step's
   rendered prompt contains the note under "Notes your programs logged".

## Files touched

- `agent/stardojo/environment/stardew/atomic_skills/basic_skills.py` — new `log` skill + `log_sink` global + `__all__`.
- `env/llm_env.py` — `SkillExecutor` accepts/injects `log_sink`; `StarDojoLLM` wires a closure over `self.step_num` + `self.agent`.
- `agent/stardojo/stardojo_stalley_agent.py` — `_record_program_log` writer, `_program_log_payload` reader, `program_log` added to `template_params`.
- `agent/res/stardew/prompts/templates/action_planning_open*.md` — new `<$program_log$>` paragraph (+ optional `Program` guidance line).
- `agent/conf/env_config_stardew.json` — add `"log"` to `skill_names_basic`.
- `specs/skill_registry_execution_test.py` — registration/injection/writer/feedback tests.

## Open questions for you

- Sink boundary signature: keep `log_sink(message, level, fields)` (recommended — explicit,
  no kwarg ambiguity at the boundary), or pass `**fields` straight through?
- Reserved-key collision: nest caller extras under `fields` (recommended), or merge them at
  the top level and let reserved keys win?
- Should `level` be a free string (recommended, maximally flexible) or constrained to a
  small enum the docstring advertises?
- Do you want the optional one-line `Program` guidance added now, or keep the template
  change to just the `<$program_log$>` paragraph?
