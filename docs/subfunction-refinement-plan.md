# Plan: Inline Sub-Function Refinement ("refine-on-failure")

## Problem

In a recent run, three independent failures (too-short pacing to advance time, hardcoded
untillable tiles, bed-finding/sleep) were each a *tiny* part of a much larger sub-task program.
The current refinement loop is **step-level**: the whole step's program returns `(False, reason)`,
the planner re-plans the *entire* function, and the long sub-task must be re-played from the top
to re-reach the broken line. That round trip is slow and expensive when the actual bug lives in a
small, reusable sub-function (e.g. `go_to_sleep()`) called deep inside the program.

## Goal

Debug a failing **sub-function** *in place*, without unwinding the surrounding program:

1. Sub-functions follow a fixed contract: they return a tuple whose **first item is a bool**
  (`(success, reason)`), exactly like the top-level program already does.
2. A wrapper around each generated sub-function inspects that bool. On `False`, it **pauses the
  surrounding program**, makes a **focused LLM call that targets only that sub-function**,
   re-registers the refined version, and **retries with the same arguments** until it returns
   `True` (or a max-attempts budget is exhausted).
3. Once the sub-function succeeds, control returns to the surrounding program, which continues
  from where it was.

This is a cheap, local stand-in for true recursive hierarchical planning.

---

## Design decisions (and why)

### Decomposition model (Option A): sibling top-level functions, all registered

For a sub-function like `go_to_sleep` to be refinable in place, the refiner needs two things that
only exist for a **registered** skill: its **isolated source** (to build a focused prompt) and a
**re-registration path** (to swap in the fix). A function the model *nests inside* its sub-task
program has neither — code `exec`'d from a string has no retrievable source
(`inspect.getsource` raises `OSError`), and a nested def never enters `self.skills`.

So Option A changes the shape of a generated program. Instead of one monolithic function with
helpers nested inside it, the model emits the **entry function plus its helper functions as
sibling top-level `def`s in the same Program block**:

```python
def go_to_sleep():
    """..."""
    ...
    return (success, reason)

def till_and_plant(tiles):
    """..."""
    ...
    return (success, reason)

def grow_spring_crops():      # entry function: the one the Actions block calls
    """..."""
    ok, reason = till_and_plant(...)
    if not ok:
        return (False, reason)
    ok, reason = go_to_sleep()
    ...
    return (success, reason)
```

Registration then splits the Program block into its top-level functions and **registers each one
as its own skill** with its **own isolated source** (Section 1). The **entry function** is simply
the one the Actions block invokes; its now-registered siblings (`go_to_sleep`, `till_and_plant`)
become wrappable callees. This is the change that makes the rest of the plan apply to the
sleep-inside-spring-crops case from the run.

There is no nesting and no top-level invocation: the entry program calls its siblings by name,
and they resolve against the shared execution namespace (below).

### Where the wrapper is applied: auto-wrap generated skills in the execution namespace

After registration, the sub-functions are **separately-registered generated skills** that the
entry program calls by name. Generated programs run inside the namespace built by
`_build_execution_namespace`, which `exec`s every registered skill into one shared dict so they
can call each other:

```383:398:agent/stardojo/environment/skill_registry.py
    def _build_execution_namespace(self, executer) -> Dict[str, Any]:
        namespace = {"__builtins__": __builtins__}

        for attr_name in dir(executer):
            if attr_name.startswith("_"):
                continue

            attr = getattr(executer, attr_name)
            if callable(attr):
                namespace[attr_name] = attr

        for skill_name, skill in self.skills.items():
            if skill_name not in namespace:
                exec(skill.skill_code, namespace)

        return namespace
```

Because *every* generated sub-skill resolves its callees against this one namespace dict, the
correct place to install the refine-on-failure wrapper is **here**: replace each generated
skill's namespace entry with a wrapped version. That way a call to `go_to_sleep()` from *any*
depth (top-level program, or another sub-skill) goes through the wrapper.

This mirrors the existing tracing wrapper pattern (`SkillExecutor._traced`), so it is consistent
with how the codebase already decorates primitive calls:

```100:114:env/llm_env.py
    def _traced(self, name: str, func: Callable) -> Callable:
        """Wrap a skill so every call appends one ordered execution-trace entry (call + result,
        or call + error on a raised primitive) before propagating normally."""
        def wrapper(*args, **kwargs):
            entry = {"skill": name, "args": list(args), "kwargs": dict(kwargs)}
            try:
                result = func(*args, **kwargs)
            except Exception as e:
                entry["error"] = f"{type(e).__name__}: {e}"
                self._emit_trace(entry)
                raise
            entry["result"] = result
            self._emit_trace(entry)
            return result
        return wrapper
```

**Why not an explicit `@refinable` decorator emitted by the LLM?** It would honor the "decorator"
framing literally and let the model mark which functions are refinable, but it has two real
problems: (a) functions defined inline (nested) inside an `exec`'d program have **no retrievable
source** (`inspect.getsource` raises `OSError` for code `exec`'d from a string), so we could not
build the focused prompt or re-register them; and (b) it forces a prompt-compliance burden on the
model. Auto-wrapping **registered** generated skills sidesteps both: their source lives in
`registry.skills[name].skill_code`, and re-registration already exists
(`add_new_skill(..., overwrite=True)`). The cost is that the model must *factor sub-tasks into
sibling top-level sub-functions* rather than nest them — that is exactly the Option A
decomposition above, enforced by the registration change (Section 1) and the prompt change
(Section 9).

### Which skills get wrapped

Only **generated** skills (LLM-authored, following the `(success, reason)` contract) — never the
built-in primitives. The registry already distinguishes them: primitives live in
`skill_registered`, generated skills do not.

```326:333:agent/stardojo/environment/skill_registry.py
        # Only reveal source for LLM-generated programs, not the built-in primitives.
        # Primitives (registered via @register_skill) live in skill_registered; their
        # bodies call the module global `actionproxy`, which is NOT in the generated-
        # skill exec namespace. Showing that source led the LLM to mimic
        # `actionproxy.<x>(...)` in new programs, which then failed with
        # "name 'actionproxy' is not defined". Generated programs are only in self.skills,
        # so absence from skill_registered marks a skill as generated.
        is_generated = skill_name not in self.skill_registered
```

### The entry-point program is excluded

`execute_skill` invokes the step's entry program via `namespace[skill_name](...)`, where
`skill_name` is the function named in the **Actions block** (which, under Option A, is one of the
several functions registered from the Program block). That entry function's `(False, reason)` is
*already* handled by the step-level planner loop, so wrapping it here would duplicate (and fight)
that loop. We pass the entry skill name into the namespace builder and skip wrapping it. Only its
sibling **callees** are wrapped.

### Reuse the existing render -> call -> parse core for the focused call

`plan_once` already renders a template, calls the model, and parses out a `program`. The refiner
reuses it with a *focused* template and focused params — no new model-call plumbing.

```52:62:agent/stardojo/planner/plan_once.py
def plan_once(
    *,
    params: Dict[str, Any],
    template_str: str,
    llm_provider: Any,
    model: Optional[str] = None,
    temperature: Optional[float] = None,
) -> PlanResult:
    """Render the prompt from ``params`` + ``template_str``, call the model, and parse the result."""
```

---

## The contract

A refinable sub-function returns `result` where `bool(result[0])` is the success flag. The
wrapper treats a call as **failed** only when the return value is a non-empty sequence whose first
element is falsy. Anything else (a bare value, an empty tuple, `None`) is passed through
untouched — we never want to "refine" a function that simply isn't playing the contract, because
that would risk an infinite/expensive loop on a function we can't reason about.

```python
def _is_contract_failure(result) -> bool:
    # (success, reason) contract: a sequence whose first item is falsy means "failed".
    return (
        isinstance(result, tuple)
        and len(result) >= 1
        and not result[0]
    )
```

---

## 1. Registry: register every top-level function in a Program block (Option A)

**Context.** Today a Program block is registered as a *single* skill. `add_new_skill` →
`register_skill_from_code` registers one function — the first top-level `def` — and stores the
**entire** block as that skill's `skill_code`:

```490:520:agent/stardojo/environment/skill_registry.py
        if skill_name in self.skills:
            info = f"Skill '{skill_name}' already exists."
            logger.write(info)
            return True, info

        try:
            exec(skill_code)
            skill = eval(skill_name)
        except:
            info = "The skill code is invalid."
            logger.error(info)
            return False, info
```

So a sibling helper in the same block is *defined* (the whole block is `exec`'d at execution time)
but is **not** a registered skill: it is absent from `self.skills`, has no isolated source, and
cannot be wrapped or refined. Option A fixes this by splitting the block into its top-level
functions and registering **each** as its own skill with its **own** source segment.

The entry function is not special at registration time — it is registered just like its siblings.
It is singled out only later, at execution, by being the name the Actions block calls (and thus
the `entry_skill` excluded from wrapping in Section 2).

**Change** in `[agent/stardojo/gameio/game_manager.py](../agent/stardojo/gameio/game_manager.py)`:
register the whole block by splitting it, returning the list of registered names so the agent can
log/abstract them.

```python
def add_new_skill(self, skill_code, overwrite=True):
    # Option A: a Program block may define the entry function plus sibling helper functions.
    # Register each top-level def as its own skill (own isolated source) so helpers are
    # individually wrappable + refinable. Falls back to single-skill behavior for a lone def.
    return self.skill_registry.register_program_from_code(skill_code, overwrite=overwrite)
```

**Change** in `[agent/stardojo/environment/skill_registry.py](../agent/stardojo/environment/skill_registry.py)`:
add the splitter + multi-register wrapper around the existing single-skill registrar.

```python
def _split_top_level_functions(self, code: str) -> list[tuple[str, str]]:
    """Return [(name, source), ...] for each TOP-LEVEL function def in `code`.

    Uses ast.get_source_segment so each registered skill carries ONLY its own function body as
    its source (what the focused refiner prompt shows and rewrites). Imports/other top-level
    statements are intentionally ignored: generated programs resolve names (primitives, sibling
    skills) against the shared execution namespace at call time, not at def time."""
    import ast
    tree = ast.parse(code)
    out = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            segment = ast.get_source_segment(code, node)
            if segment:
                out.append((node.name, segment))
    return out


def register_program_from_code(self, skill_code: str, overwrite=True) -> Tuple[bool, str]:
    """Register every top-level function in a Program block as its own skill.

    Returns (ok, info). `ok` is True iff *every* function registered cleanly; the first failure's
    info is returned so the agent can surface it (and the step still runs whatever did register).
    A block with a single def behaves exactly as before."""
    funcs = self._split_top_level_functions(skill_code)
    if len(funcs) <= 1:
        # Lone function (or unparseable as multiple) -> original path, unchanged.
        return self.register_skill_from_code(skill_code, overwrite=overwrite)

    all_ok, first_info = True, ""
    for _name, source in funcs:
        ok, info = self.register_skill_from_code(source, overwrite=overwrite)
        if not ok and all_ok:
            all_ok, first_info = False, info
    return all_ok, (first_info or f"registered {len(funcs)} functions")
```

**Why each helper needs its own docstring.** `register_skill_from_code` rejects a function with no
docstring / missing per-parameter lines (so the action set can render it). Each sibling
sub-function is now a registered skill, so each must carry a docstring — enforced by the prompt
change in Section 9.

**Why splitting is safe for cross-calls.** `exec("def go_to_sleep(): ...")` succeeds even though
the body references `move`/`till_and_plant` that are not yet defined: Python resolves those names
only when the function is *called*, and by then `_build_execution_namespace` has `exec`'d every
registered skill into the shared dict. So registering each function from its own isolated source
does not break the calls between them.

**Entry-name note.** The agent currently derives `created_skill` (the action-history hint for
"which skill did this step create") from the *first* top-level def via
`convert_code_to_skill_info`. Under Option A a block has several sibling defs, so "first def" may
now be a helper rather than the entry function.

Function-definition order is functionally irrelevant — every sibling is `exec`'d into the shared
namespace before the entry is called, so cross-calls resolve regardless of order — which means
neither "first def" nor "last def" reliably identifies the entry. The **authoritative** source is
the Actions block: the entry is, by construction, the function it invokes. So derive the hint
from `skill_steps[0]` instead of from def order:

```python
# run_planning, replacing `convert_code_to_skill_info(program)`:
created_skill, _ = self.skill_registry.convert_expression_to_skill(skill_steps[0])
```

`convert_expression_to_skill` (exposed on the game manager too) turns the action expression
`"grow_spring_crops()"` into the name `grow_spring_crops`. This is cosmetic — it only feeds the
history hint; execution already keys off the Actions block — but it keeps the hint accurate under
Option A. If a code-only fallback is ever needed (empty/malformed Actions), the *last* top-level
def is a marginally better guess than the first (helpers-then-orchestrator is the more common
style), but it is still only a heuristic; prefer the Actions-derived name.

---

## 2. Registry: wrap generated callees in the namespace

**Context.** This is the single chokepoint where generated skills become callable and where their
cross-calls resolve. We add an optional `refiner` (a callable carried on the executer) and an
`entry_skill` exclusion.

**Change** in `[agent/stardojo/environment/skill_registry.py](../agent/stardojo/environment/skill_registry.py)`:

```python
def execute_skill(self, executer, skill_name="open_map", skill_params=None):
    try:
        positional = skill_params["other_params"]
        skill_params.pop("other_params")
        if skill_name not in self.skills:
            raise ValueError(f"Function '{skill_name}' not found in the skill library.")

        if hasattr(executer, skill_name):
            skill_response = getattr(executer, skill_name)(*positional, **skill_params)
        else:
            # Pass the entry skill name so the namespace builder wraps its *callees* for
            # refine-on-failure but never the entry program itself (the step loop owns that).
            namespace = self._build_execution_namespace(executer, entry_skill=skill_name)
            skill_response = namespace[skill_name](*positional, **skill_params)
    except Exception as e:
        logger.error(f"Error executing skill {skill_name}: {e}")
        raise e
    return skill_response


def _build_execution_namespace(self, executer, entry_skill=None) -> Dict[str, Any]:
    namespace = {"__builtins__": __builtins__}

    for attr_name in dir(executer):
        if attr_name.startswith("_"):
            continue
        attr = getattr(executer, attr_name)
        if callable(attr):
            namespace[attr_name] = attr

    for skill_name, skill in self.skills.items():
        if skill_name not in namespace:
            exec(skill.skill_code, namespace)

    # Refine-on-failure: wrap every *generated* callee (not primitives, not the entry program)
    # so a (False, reason) return triggers a focused refinement loop. `refiner` is carried on
    # the executer (None in the offline harness / tests -> no wrapping, behavior unchanged).
    # `cursor_fn` (also on the executer) returns the current (trace_len, log_len) so the wrapper
    # can mark where THIS sub-function's footprint begins; None just disables scoping.
    refiner = getattr(executer, "_refiner", None)
    cursor_fn = getattr(executer, "_trace_cursor", None)
    if refiner is not None:
        for skill_name in list(self.skills.keys()):
            if skill_name == entry_skill:
                continue
            if skill_name in self.skill_registered:   # primitive -> never wrap
                continue
            if skill_name not in namespace:
                continue
            namespace[skill_name] = self._wrap_refinable(
                skill_name, namespace, refiner, cursor_fn,
            )
    return namespace


def _wrap_refinable(self, name, namespace, refiner, cursor_fn):
    """Wrap a generated skill so a contract failure triggers refinement + retry, with future
    calls in this same execution picking up the refined version via `namespace[name]`."""
    func = namespace[name]

    def wrapper(*args, **kwargs):
        # Mark the trace/log position at sub-function ENTRY (before the first attempt). The
        # cursor is captured once and reused for every refinement of this call, so each focused
        # prompt sees the sub-function's whole footprint across all of its attempts - and NOT
        # the surrounding program's primitives that ran before this call.
        cursor = cursor_fn() if cursor_fn is not None else None
        current = func
        result = current(*args, **kwargs)
        attempt = 0
        while _is_contract_failure(result):
            # refiner returns the refined callable (already re-registered) or None when it
            # gives up (no usable program, parse failure, or the attempt budget is spent).
            refined = refiner(name, list(args), dict(kwargs), result, attempt, cursor)
            if refined is None:
                break
            # Re-bind in the shared namespace so any later callee uses the improved version,
            # and wrap it again so it too can be refined on a subsequent failure.
            namespace[name] = self._wrap_refinable(name, namespace, refiner, cursor_fn)
            current = refined
            result = current(*args, **kwargs)
            attempt += 1
        return result

    return wrapper
```

`_is_contract_failure` lives at module scope in the same file.

---

## 3. SkillExecutor: carry the refiner

**Context.** `SkillExecutor` already injects the `obs_provider` / `log_sink` / `trace_sink`
closures and stores them under leading underscores so `_build_execution_namespace` never exposes
them as callable globals. The refiner and the trace cursor follow the same pattern; the registry
reads them via `getattr(executer, "_refiner", None)` and `getattr(executer, "_trace_cursor", None)`
(Section 2).

**Change** in `[env/llm_env.py](../env/llm_env.py)`:

```python
class SkillExecutor:
    def __init__(
        self,
        actionproxy,
        obs_provider=None,
        log_sink=None,
        trace_sink=None,
        refine_sink=None,    # <-- new: callable(name, args, kwargs, result, attempt, cursor) -> refined fn | None
        trace_cursor=None,   # <-- new: callable() -> (trace_len, log_len) at the moment of call
        module_name="stardojo.environment.stardew.atomic_skills.basic_skills",
    ):
        self.actionproxy = actionproxy
        self._obs_provider = obs_provider
        self._log_sink = log_sink
        self._trace_sink = trace_sink
        self._refiner = refine_sink      # underscore: stays out of the generated-program namespace
        self._trace_cursor = trace_cursor
        self.module_name = module_name
        self._load_skills()
```

---

## 4. Wire the refiner in StarDojoLLM

**Context.** The live `SkillExecutor` is constructed in `StarDojoLLM.__init__` with closures that
already read `self.step_num` at call time (for attribution) and reach the agent. The refiner is
another such closure: it forwards to a new agent method and supplies the live observation.

**Change** in `[env/llm_env.py](../env/llm_env.py)`, `StarDojoLLM.__init__`:

```python
self.skill_executer = SkillExecutor(
    actionproxy=self.action_proxy,
    obs_provider=self._get_llm_observation,
    log_sink=lambda message, level, fields: self.agent._record_program_log(
        self.step_num, message, level, fields
    ),
    trace_sink=lambda entry: self.agent._record_execution_trace(
        self.step_num, entry
    ),
    # Refine-on-failure: a contract failure inside a running program calls back here. We pass
    # the live observation so the focused prompt sees current state, the cursor so the agent can
    # scope the trace/logs to this sub-function, and read step_num at call time so refinements
    # are attributed to the executing step.
    refine_sink=lambda name, args, kwargs, result, attempt, cursor: self.agent.refine_subfunction(
        step_num=self.step_num,
        skill_name=name,
        args=args,
        kwargs=kwargs,
        last_result=result,
        attempt=attempt,
        observation=self._get_llm_observation(),
        trace_cursor=cursor,
    ),
    # Trace cursor: the wrapper captures (trace_len, log_len) at sub-function entry so the agent
    # can slice out exactly that sub-function's execution trace + log notes (across its attempts).
    trace_cursor=lambda: self.agent._subfn_cursor(self.step_num),
)
```

---

## 5. Agent: the focused refinement method

**Context.** The agent owns `self.llm_provider`, `self.skill_registry`, and `self.gm`
(re-registration + game pause/unpause). `refine_subfunction` reads the current source of the
failing skill, builds a focused prompt, reuses `plan_once`, re-registers the refined code, and
returns the new function object for the wrapper to retry. The game is **paused around the LLM
call** so the world does not drift while the model thinks (the call takes seconds; energy/time
would otherwise advance mid-program).

**Change** in `[agent/stardojo/stardojo_stalley_agent.py](../agent/stardojo/stardojo_stalley_agent.py)`:

```python
def refine_subfunction(self, *, step_num, skill_name, args, kwargs, last_result,
                       attempt, observation, trace_cursor=None):
    """Focused, in-place refinement of a single failing sub-function.

    Returns the refined skill's function object (already re-registered under the same name) so
    the namespace wrapper can retry it, or None to stop refining (budget spent / no usable
    program). Never raises into the running program.
    """
    max_attempts = config.subfunction_refine_max_attempts
    if attempt >= max_attempts:
        self._record_subfunction_refinement(
            step_num, skill_name, attempt, last_result, refined=False,
            note="attempt budget exhausted",
        )
        return None

    skill = self.skill_registry.skills.get(skill_name)
    if skill is None:
        return None  # vanished from the registry; nothing to refine

    failure_reason = ""
    if isinstance(last_result, (tuple, list)) and len(last_result) >= 2:
        failure_reason = str(last_result[1])

    # Accumulate this sub-function's return values across attempts (this step), so the focused
    # prompt can see the *history* of how it has been failing - the analogue of the top-level
    # previous_execution_return_value, but per attempt.
    return_history = self._record_subfunction_return(step_num, skill_name, attempt, last_result)

    # Slice out exactly this sub-function's execution trace + log notes, using the cursor the
    # wrapper captured at entry. This is the analogue of previous_execution_trace / program_log,
    # but scoped to the sub-function (across its attempts) rather than the whole step.
    sub_trace = self._subfunction_trace_payload(step_num, trace_cursor)
    sub_log = self._subfunction_log_payload(step_num, trace_cursor)

    # Freeze the world while we think, then restore it before the retry executes.
    self.gm.pause_game()
    try:
        focused_params = {
            "task_description": self.task_description,
            "subfunction_name": skill_name,
            "subfunction_code": skill.skill_code,
            "call_args": {"args": args, "kwargs": kwargs},
            "failure_reason": failure_reason,
            "attempt": attempt + 1,
            "observation": observation,
            "skill_library": self.skill_library,
            # New: per-sub-function history, mirroring the top-level feedback channels.
            "subfunction_execution_trace": sub_trace,
            "subfunction_log": sub_log,
            "subfunction_return_history": return_history,
        }
        result = plan_once(
            params=focused_params,
            template_str=self._subfunction_template,
            llm_provider=self.llm_provider,
        )
        self._log_usage(step_num, result.usage)
    finally:
        self.gm.unpause_game()

    refined_code = result.program["code"] if result.program else ""
    if not refined_code:
        self._record_subfunction_refinement(
            step_num, skill_name, attempt, last_result, refined=False,
            note=result.error or "model returned no program",
        )
        return None

    register_success, register_info = self.gm.add_new_skill(skill_code=refined_code)
    if not register_success:
        self._record_subfunction_refinement(
            step_num, skill_name, attempt, last_result, refined=False, note=register_info,
        )
        return None
    self._refresh_skill_library()

    self._record_subfunction_refinement(
        step_num, skill_name, attempt, last_result, refined=True,
        note=result.reasoning, code=refined_code,
    )
    # Hand back the freshly-registered function object for the wrapper to retry.
    return self.skill_registry.skills[skill_name].skill_function
```

Load the focused template once in `__init__`, next to the main template:

```python
sub_path = config.planner_params["prompt_paths"]["templates"]["subfunction_refine"]
self._subfunction_template = read_resource_file(assemble_project_path(sub_path))
```

And a small structured logger (mirrors `_record_program_result`):

```python
def _record_subfunction_refinement(self, step_num, skill_name, attempt, last_result,
                                    refined, note="", code=None):
    """Persist one sub-function refinement attempt to runs/<run_id>/subfunction_refinements.jsonl.

    Each record is one focused LLM attempt at a failing sub-function: which skill, the attempt
    index, the (success, reason) that triggered it, whether we produced a usable refinement, and
    why. Best-effort; must never crash a run."""
    reason = last_result[1] if isinstance(last_result, (tuple, list)) and len(last_result) >= 2 else ""
    record = {
        "step_num": step_num,
        "ts": time.time(),
        "skill_name": skill_name,
        "attempt": attempt,
        "trigger_reason": str(reason),
        "refined": bool(refined),
        "note": note,
    }
    if code is not None:
        record["code"] = code
    self._append_jsonl("subfunction_refinements.jsonl", record, step_num)
```

### 5b. Per-sub-function history: buffers, cursor, and scoped payloads

**Context.** The trace and log files (`execution_trace.jsonl`, `program_log.jsonl`) are keyed by
*step*, and within one step the surrounding program's primitives are interleaved with the
sub-function's. To feed the focused prompt only the sub-function's footprint, the agent keeps an
in-memory, per-step buffer of the same records it already writes to those files, and the wrapper
captures a cursor (the buffer lengths at sub-function entry) so the agent can slice
`buffer[cursor:]`. This mirrors the existing per-step `self._trace_seq` state.

Add the buffers in `__init__` (next to `self._trace_seq = {}`):

```python
# Per-step in-memory mirror of execution-trace / program-log records, plus the per-attempt
# return-value history, all used to build the *sub-function-scoped* refinement prompt. Keyed by
# step so no reset hook is needed (a new step just writes under a new key).
self._trace_buffer = {}            # step_num -> list[trace record]
self._log_buffer = {}              # step_num -> list[log record]
self._subfn_return_history = {}    # (step_num, skill_name) -> list[{attempt, success, reason}]
```

Append to the buffers from the two existing recorders (one line each, right where they
`_append_jsonl`):

```python
# in _record_execution_trace, after building `record`:
self._trace_buffer.setdefault(step_num, []).append(record)

# in _record_program_log, after building `record`:
self._log_buffer.setdefault(step_num, []).append(record)
```

The cursor getter and the scoped payload builders:

```python
def _subfn_cursor(self, step_num):
    """(trace_len, log_len) for the current step - the marker the wrapper captures at
    sub-function entry so refinements can slice out only that sub-function's footprint."""
    return (len(self._trace_buffer.get(step_num, [])),
            len(self._log_buffer.get(step_num, [])))

def _record_subfunction_return(self, step_num, skill_name, attempt, last_result):
    """Append this attempt's (success, reason) to the per-sub-function history and return the
    full list (oldest first) for the focused prompt."""
    success = bool(last_result[0]) if isinstance(last_result, (tuple, list)) and last_result else False
    reason = last_result[1] if isinstance(last_result, (tuple, list)) and len(last_result) >= 2 else ""
    history = self._subfn_return_history.setdefault((step_num, skill_name), [])
    history.append({"attempt": attempt, "success": success, "reason": str(reason)})
    return history

def _subfunction_trace_payload(self, step_num, cursor, head=40, tail=40):
    """The sub-function's execution trace = the step's trace buffer from the cursor's trace
    index onward (i.e. everything traced since the sub-function was entered, across its
    attempts). Head+tail elision bounds a runaway loop, like _previous_execution_trace_payload."""
    if cursor is None:
        return []
    trace = self._trace_buffer.get(step_num, [])[cursor[0]:]
    if len(trace) <= head + tail:
        return trace
    omitted = len(trace) - head - tail
    return trace[:head] + [{"elided": f"... {omitted} trace entries omitted ..."}] + trace[-tail:]

def _subfunction_log_payload(self, step_num, cursor):
    """The log() notes the sub-function emitted since it was entered (across its attempts)."""
    if cursor is None:
        return []
    return self._log_buffer.get(step_num, [])[cursor[1]:]
```

> Why the cursor is captured *once* at entry (not advanced per attempt): the buffers keep growing
> as each retry runs, and the cursor stays pinned at the sub-function's first entry, so each
> refinement sees the cumulative trace/logs of *all* prior attempts — the "execution history" the
> prompt wants. The per-attempt `subfunction_return_history` then delineates which return value
> ended each attempt.

> Note on `add_new_skill`: under Option A it now registers **every** top-level function in the
> block (Section 1), but a single-function refinement still goes through the same
> `register_skill_from_code` with `overwrite=True`, keeping the same name for an existing
> *generated* skill (primitive-name collisions get a `_generated` suffix, which does not apply
> here since we only refine generated skills). So the refined source replaces the old one in
> place. See `[agent/stardojo/gameio/game_manager.py](../agent/stardojo/gameio/game_manager.py)`
> (`add_new_skill`) and the overwrite branch in `register_skill_from_code`.

> `created_skill` note: because Option A registers several functions per block, the agent's
> existing single `created_skill` (derived from the *first* top-level def in `run_planning`) is
> now ambiguous. Derive it from the Actions call instead — `convert_expression_to_skill(skill_steps[0])`
> — so the history hint names the entry function the step actually runs. See the Entry-name note
> in Section 1.

---

## 6. New focused prompt template

**Context.** The renderer treats the **first paragraph** as the system message and drops any
paragraph whose placeholder resolves to empty (so an empty trace / log / return-history simply
omits that paragraph — e.g. on the very first failure there is no prior-attempt history yet). The
template is deliberately narrow: it shows only the failing function, how it was called, why it
failed, the **trace / logs / return-value history of this sub-function's own attempts**, the
current observation, and the valid action set — and asks for *only the rewritten function*. The
three history placeholders mirror the top-level prompt's `previous_execution_trace`,
`program_log`, and `previous_execution_return_value`, but scoped to this sub-function.

**New file** `agent/res/stardew/prompts/templates/stalley_subfunction_refine.md`:

```text
You are refining a single Stardew Valley sub-function that just failed. Rewrite ONLY this one function so it succeeds. Do not write any other code.

The overall task is:
<$task_description$>

You are refining the sub-function named `<$subfunction_name$>`. Here is its current source:
<$subfunction_code$>

It was just called with these arguments and returned a failure:
<$call_args$>

Failure reason (the second item of the returned tuple):
<$failure_reason$>

This is refinement attempt number <$attempt$> for this sub-function during the current execution.

Return values from this sub-function's previous attempts this step (each is the (success, reason) it returned, oldest first):
<$subfunction_return_history$>

Execution trace of this sub-function's attempts (the ordered primitive calls it made, across all attempts so far; observe() calls are omitted):
<$subfunction_execution_trace$>

Notes this sub-function logged via log() during its attempts:
<$subfunction_log$>

Current observation (JSON). This is the live game state at the moment the sub-function failed; it is exactly what observe() returns inside the function:
<$observation$>

Valid action set in Python format. Only use functions/skills from this set inside the rewritten function:
<$skill_library$>

Reflection:
Using the failure reason, the return-value history, the execution trace, the logged notes, and the observation, state a hypothesis for why `<$subfunction_name$>` failed and how to fix it. Prefer evidence from the trace/logs over guessing. Keep it short.

Program:
Rewrite the single function `<$subfunction_name$>` with the SAME name and signature. It MUST end by returning `(success, reason)`: return `(True, "")` only when the sub-task this function is responsible for is fully complete, else `(False, "<what still remains>")`. Keep the function idempotent and avoid infinite loops. Output ONLY the function definition.

Actions:
None

You should only respond in the format described below.
Reflection:
...

Program:
```python
    def <$subfunction_name$>(...):
        ...
        return (success, reason)
```

Actions:
None

```

(`Actions: None` keeps the parser happy; the refiner only consumes `result.program`.)

Register the path in `[agent/stardojo/config/config.py](../agent/stardojo/config/config.py)` under
`planner_params["prompt_paths"]["templates"]` as `"subfunction_refine"`.

---

## 7. Config knobs

**Context.** Sub-refinement spends tokens mid-program; it needs a hard budget and a kill switch.

**Change** in `[agent/stardojo/config/config.py](../agent/stardojo/config/config.py)`:

```python
# Refine-on-failure: max focused LLM attempts to fix one failing sub-function before giving up
# and letting its (False, reason) propagate to the surrounding program (and ultimately the
# step-level loop). 0 disables the feature entirely.
self.subfunction_refine_max_attempts = 3
```

When `subfunction_refine_max_attempts == 0`, `StarDojoLLM` should pass `refine_sink=None` so the
namespace builder skips wrapping and behavior is identical to today.

---

## 8. Edge cases

- **Offline harness / tests.** They construct `SkillExecutor` (or the registry) without a
refiner, so `getattr(executer, "_refiner", None)` is `None` and wrapping is skipped — existing
behavior is byte-for-byte unchanged.
- **Recursion / nested refinement.** A refined sub-function may itself call another refinable
sub-skill; the namespace wrapper applies at every level. The per-call `attempt` budget bounds
each function independently. (If desired, add a global per-step refinement counter to bound
total cost; left out initially to keep it simple.)
- **Non-contract returns.** `_is_contract_failure` only fires on a sequence with a falsy first
element, so helpers that return other shapes are never refined.
- **Idempotency.** The wrapper retries with the **same args**; this relies on the existing
idempotency guideline already in the program prompt ("re-running the program should not change
the outcome"). Sub-functions inherit the same contract.
- **Game drift.** The LLM call is bracketed by `gm.pause_game()` / `gm.unpause_game()` so the
world is frozen while the model thinks; the retry then runs against live state.
- **Runaway propagation.** When the budget is exhausted, the last `(False, reason)` propagates
up unchanged, so the surrounding program still ends and the step-level loop still gets its
verdict — we never silently turn a failure into a success.
- **Trace scoping fidelity.** The cursor is captured at sub-function *entry*, so a sub-function
that itself calls other (wrapped) sub-skills will include those nested calls in its trace slice —
which is correct (it is that sub-function's full footprint). When the cursor closure is absent
(offline harness / `trace_cursor=None`), the scoped payloads are empty and the focused prompt
simply omits those paragraphs; refinement still works off the source + failure reason.
- **Buffer growth.** The in-memory `_trace_buffer` / `_log_buffer` grow per step and are never
pruned within a run; this matches the on-disk `*.jsonl` files and the existing per-step
`_trace_seq`. If memory ever matters for very long runs, drop a step's buffers once its program
finishes executing.

---

## 9. Prompt change: require sibling top-level sub-functions (Option A)

**Context.** Auto-wrapping + refinement only reach functions that get **registered**, and Section 1
registers exactly the **top-level** defs in a Program block. So the prompt must steer the model to
emit helpers as *siblings* (top-level), not nested inside the entry function. This also relaxes
the current "ONLY the function definition" rule, which forbids the multi-def block we now want.

The current Program guideline forbids extra top-level code:

```55:55:agent/res/stardew/prompts/templates/stalley_one_shot_v2.md
- The Program block must contain ONLY the function definition (plus any imports it needs). Do NOT call or invoke the function, and do NOT add any other top-level code in the Program block - the single invocation of the program goes in the Actions block, not here.
```

**Change** in
`[agent/res/stardew/prompts/templates/stalley_one_shot_v2.md](../agent/res/stardew/prompts/templates/stalley_one_shot_v2.md)`.
Replace that line with one that permits **multiple sibling top-level functions** and still forbids
nesting / invocation:

```text
- The Program block must contain ONLY function definitions (plus any imports they need): the entry function for the current sub-task, and optionally sibling top-level helper functions it calls. Do NOT nest helpers inside the entry function, do NOT invoke any function, and do NOT add other top-level code - the single invocation of the entry function goes in the Actions block.
```

And add a decomposition guideline so reusable steps become their own sibling sub-functions:

```text
- When a sub-task contains a self-contained, reusable step (e.g. going to sleep, buying an item, walking to a known building), write it as its OWN sibling top-level function that returns (success, reason), give it a docstring (with a line "- param: ..." for each parameter), and call it from the entry function. Self-contained sub-functions are registered individually, so they can be debugged and refined in isolation when they fail - without re-running the whole program.
```

The Actions block guidance is unchanged: it still calls exactly one function (the entry
function). Because the entry function is identified by the Actions call, it does not matter
which order the sibling defs appear in the Program block.

---

## Summary of changes


| File                                                                | Change                                                                                                                                                                                                                                                                                                                |
| ------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `agent/stardojo/environment/skill_registry.py`                      | **(Option A)** `_split_top_level_functions` + `register_program_from_code` (register each top-level def as its own skill with isolated source); `_is_contract_failure`; wrap generated callees in `_build_execution_namespace` (new `entry_skill` arg + `_wrap_refinable`); thread `entry_skill` from `execute_skill` |
| `agent/stardojo/gameio/game_manager.py`                             | `add_new_skill` delegates to `register_program_from_code`                                                                                                                                                                                                                                                             |
| `env/llm_env.py`                                                    | `SkillExecutor` gains `refine_sink` (`_refiner`) + `trace_cursor` (`_trace_cursor`); `StarDojoLLM` wires both closures (skipped when feature disabled)                                                                                                                                                               |
| `agent/stardojo/stardojo_stalley_agent.py`                          | `refine_subfunction` (focused `plan_once` + pause/unpause + re-register, now fed sub-function-scoped trace/log/return history); `_record_subfunction_refinement`; per-step `_trace_buffer`/`_log_buffer`/`_subfn_return_history` + `_subfn_cursor` + scoped payload helpers; load `_subfunction_template` in `__init__`; derive `created_skill` from the Actions call |
| `agent/res/stardew/prompts/templates/stalley_subfunction_refine.md` | *(new)* focused single-function refinement prompt, with sub-function-scoped trace / log / return-value history placeholders                                                                                                                                                                                            |
| `agent/stardojo/config/config.py`                                   | `subfunction_refine_max_attempts`; register `subfunction_refine` template path                                                                                                                                                                                                                                        |
| `agent/res/stardew/prompts/templates/stalley_one_shot_v2.md`        | **(Option A)** allow multiple sibling top-level functions in the Program block (no nesting/invocation); require each sub-function to follow the `(success, reason)` contract with a docstring                                                                                                                         |
|                                                                     |                                                                                                                                                                                                                                                                                                                       |


