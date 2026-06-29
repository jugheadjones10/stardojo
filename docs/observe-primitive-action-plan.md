# Plan: add an `observe()` primitive action

## Goal

Add a new primitive skill `observe()` to the initial primitive action set (alongside
`move()`, `use()`, `interact()`, etc.). When called, `observe()` returns the **full
processed observation dict** of the current game state — exactly the object produced by
`StarDojoLLM._get_processed_obs()`.

The intent is to let the LLM author programs that branch and loop over live game state:
the generated program can call `observe()` inside a `while`/`for` loop, inspect tiles,
inventory, position, time, etc., and decide what to do next — all within a single
program execution, without round-tripping back to the planner each step.

## Why this is non-trivial

Primitive skills in `basic_skills.py` are plain module-level functions. They reach the
game only through a module global named `actionproxy`, which `SkillExecutor` injects at
load time:

```17:50:agent/stardojo/environment/stardew/atomic_skills/basic_skills.py
actionproxy = None 


@register_skill("move")
def move(x, y):
    """
    ...
    """
    return actionproxy.move(x, y)
```

```55:65:env/llm_env.py
        # inside SkillExecutor._load_skills
        setattr(skill_module, 'actionproxy', self.actionproxy)

        for func_name in dir(skill_module):
            func = getattr(skill_module, func_name)
            if callable(func) and not func_name.startswith("__"):
                setattr(self, func_name, func)
```

The processed observation, however, is **not** something `actionproxy` produces. It is
built by the env subclass:

```269:273:env/llm_env.py
    def _get_processed_obs(self):
        obs = super()._get_obs()
        obs['action'] = self.last_action
        obs = self._process_obs(obs)
        return filter_obs_for_task(obs, self.task_type, config.obs_filtering_enabled)
```

So a `basic_skills.observe()` function has no direct way to reach `_get_processed_obs()`.

There is also a name that *looks* like what we want but is not: `ActionProxy.observe()`
returns a **raw string** from shared memory, not the processed dict:

```346:349:env/actions.py
    def observe(self, surroundings_size: int = 3) -> str:
        message = f"observe_v2%{surroundings_size}"
        ret_str = self._post_message(message)
        return ret_str
```

We must **not** route the new skill through `actionproxy.observe()`. We want the
Python-side processed/filtered dict.

## Rejected alternative: duplicate the processing into `ActionProxy`

One tempting idea is to make `observe()` fully self-contained inside `ActionProxy` by
duplicating the obs-processing logic there, so `env/actions.py` has no dependency on
agent/`llm_env` code. **We reject this.** Reasons:

1. **There is no dependency to remove.** The recommended design does **not** add any
   import or dependency to `ActionProxy`; `env/actions.py` is untouched. The injection
   happens in `basic_skills.py` (already in the agent package, already imports
   `env.actions`, already receives an injected `actionproxy`) and in `llm_env.py` (already
   coupled to the agent). The dependency arrow points *away* from `ActionProxy`. The
   thing we want to keep clean is already clean.

2. **"The processing logic" is a ~300-line chain across two classes, not a small helper.**
   `_get_processed_obs()` composes:
   - `StarDojo._get_obs()` → `action_proxy.observe()` (raw string) → `json.loads` →
     RGBA screenshot decode/reshape → player-position formatting → `obs_preprocess(...)`
     (image saving, video writing, `_object_id_map` crop/debris remapping, key pruning —
     200+ lines in `env/stardew_env.py`).
   - `_process_obs()` → `_tile_info_preprocess` + `_process_index` + `_process_time`
     (~100 lines in `env/llm_env.py`).
   - `filter_obs_for_task(obs, task_type, config.obs_filtering_enabled)`.

3. **That logic depends on env/agent state `ActionProxy` has no business owning:**
   `surroundings_size`, `last_action`, `task_type`, `config.obs_filtering_enabled`,
   `image_save_path`, `step_count`, `output_video`/`video_writer`/`image_paths`, and the
   module-level `_object_id_map`. To "self-contain" the work, `ActionProxy` would have to
   absorb all of it — which *increases* coupling and inverts responsibilities. That is the
   opposite of keeping `ActionProxy` a thin transport.

4. **It violates the core requirement.** `observe()` must return *exactly* what
   `_get_processed_obs()` returns. Two copies of a 300-line pipeline drift the first time
   either side is edited, silently breaking that invariant.

Conclusion: the callback-injection design below keeps `ActionProxy` dependency-free **and**
preserves a single source of truth. Duplication would trade away the single source of
truth to fix a coupling problem that does not exist.

## Design

**Dependency direction:** `ActionProxy` (`env/actions.py`) is **not** modified and gains
no new dependency. The processed obs is owned by the env, which is the only object that
holds the state required to build it. We simply let the new skill *ask the env* for that
obs through an injected callback — the same inversion already used for `actionproxy`.

Mirror the existing `actionproxy` injection pattern. Introduce a second module global in
`basic_skills.py` — call it `obs_provider` — that `SkillExecutor` injects. `obs_provider`
is a zero-argument callable that returns the processed obs dict. The env wires it to its
own bound method `_get_processed_obs`.

```
StarDojoLLM.__init__
   └── SkillExecutor(actionproxy=..., obs_provider=self._get_processed_obs)
          └── _load_skills(): setattr(skill_module, 'obs_provider', self._obs_provider)

basic_skills.observe()  ->  return obs_provider()   ->  StarDojoLLM._get_processed_obs()
```

This keeps the skill function pure (no new imports, no env coupling inside the skill
module) and is symmetric with how `actionproxy` already works, so it composes with both
execution paths:

- **Direct primitive call** in `Actions`: `execute_skill` does
  `getattr(executer, "observe")()`, calling the copied function whose `__globals__`
  still point at the module instance where `obs_provider` was set.
- **Inside a generated program**: `_build_execution_namespace` copies the executer's
  public callables (including `observe`) into the exec namespace, so a generated program
  can call `observe()` and loop on the result.

### Namespace hygiene: what actually enters the exec namespace

A natural worry is that wiring `obs_provider = self._get_processed_obs` "pulls `llm_env`
into" the namespace where primitive/generated code runs. It does not. There are two
distinct namespaces and they do not mix:

1. **The generated-program exec namespace** (built by `_build_execution_namespace`).
   It contains only `__builtins__`, the executer's **public callables** (the skill
   functions `move`, `use`, `interact`, … plus `observe`), and the exec'd generated
   skills. `obs_provider` never enters here, because:
   - it is stored as `self._obs_provider` (leading underscore → skipped by the
     `dir(executer)` loop), and
   - it is set as a global on the **`basic_skills` module**, not as an attribute of the
     executer.

   The only new entry is `observe` — a single function reference, exactly parallel to
   `move`.

2. **The `basic_skills` module globals** (i.e. `observe.__globals__`). When generated code
   calls `observe()`, Python resolves the name `obs_provider` through the *function's own*
   `__globals__` (the `basic_skills` module dict), not through the exec namespace. This is
   the same mechanism by which `move()` resolves `actionproxy` today.

`obs_provider` is a **bound method** — one object holding `(__self__, __func__)`. Assigning
it creates a single reference; it does not import, copy, or flatten the `llm_env` module
namespace anywhere. When `observe()` later invokes it, `_get_processed_obs` runs with *its
own* `__globals__` (the `llm_env` module dict) and `self`; none of that is injected into
the skill exec namespace. Calling a function defined in `llm_env.py` is not the same as
placing `llm_env`'s namespace into the generated-program namespace — exactly as `move()`
calling `actionproxy.move` does not place `env/actions.py` into the namespace.

Net effect: the exec namespace stays minimal and clean —
`{__builtins__, move, observe, use, interact, choose_item, attach_item, unattach_item,
craft, choose_option, menu, <generated skills>}` — and `observe` is one more function
reference whose body calls back into the env via the same indirection already used for
every existing primitive.

### Live vs. paused state (important behavioral note)

During a step, planning runs while the game is **paused**, then the game is **resumed**
before actions/programs execute:

```291:318:env/llm_env.py
    def step(self, autoAction=None):
        obs = self._get_processed_obs()
        if self.needs_pausing:
            ...
            self.action_proxy.pause_game()
        ...
        if self.needs_pausing:
            ...
            self.action_proxy.resume_game()
        ...
        exec_info = self.agent.gm.execute_actions(action, self.skill_executer)
```

So when a generated program calls `observe()` mid-execution, the game is running and the
returned obs reflects **live** state — which is exactly what we want for loop/condition
logic. `_get_processed_obs()` re-fetches from the mod each call, so repeated calls in a
loop see updated state. (It does perform a synchronous mod round-trip each call, so the
docstring should advise polling deliberately, not in a tight busy loop.)

## Code changes

### 1. `agent/stardojo/environment/stardew/atomic_skills/basic_skills.py`

Add an `obs_provider` module global next to `actionproxy`, register the new skill, and
export it in `__all__`.

```python
actionproxy = None
obs_provider = None  # zero-arg callable injected by SkillExecutor; returns processed obs dict


@register_skill("observe")
def observe():
    """
    Get the full observation dict describing the current game state. Call template: observe()

    Use this inside a program to read live game state and drive control flow (loops,
    conditionals). For example, repeatedly observe() and act until a condition holds.
    Each call returns the latest state, so re-call it after actions that change the world.
    Avoid calling it in a tight busy loop; observe deliberately between actions.

    Returns:
     - A dict with the current observation (the same structure shown to you in the prompt),
       including fields such as position, facing direction, time, season, energy, money,
       inventory, surroundings/tiles, crops, buildings, npcs, exits, and the last action.
    """
    return obs_provider()
```

And update the export list:

```python
__all__ = [
    "move",
    "observe",
    "craft",
    "use",
    "choose_item",
    "interact",
    "choose_option",
    "attach_item",
    "unattach_item",
    "menu",
    #"navigate"
]
```

Notes:
- `observe()` takes no parameters, so `SkillRegistry.get_from_skill_library` renders it as
  `observe()` with an empty `parameters` map — no per-parameter docstring lines required.
- `register_skill_from_code`'s docstring check only applies to *generated* skills; this
  built-in primitive is registered via the `@register_skill` decorator at import time and
  is not subject to that path. The docstring above is still provided for prompt rendering.

### 2. `env/llm_env.py` — inject `obs_provider` through `SkillExecutor`

Extend `SkillExecutor` to accept and inject the provider. Store it under a leading
underscore (`self._obs_provider`) so it is **not** picked up as a callable by
`_build_execution_namespace` (which skips `_`-prefixed names) — we only want `observe`
exposed in the generated-program namespace, not the raw provider.

```python
from typing import Any, Callable, Optional

class SkillExecutor:
    def __init__(
        self,
        actionproxy: Any,
        obs_provider: Optional[Callable[[], dict]] = None,
        module_name: str = "stardojo.environment.stardew.atomic_skills.basic_skills",
    ) -> None:
        self.actionproxy = actionproxy
        self._obs_provider = obs_provider
        self.module_name = module_name
        self._load_skills()

    def _load_skills(self):
        ...
        setattr(skill_module, 'actionproxy', self.actionproxy)
        setattr(skill_module, 'obs_provider', self._obs_provider)
        ...
```

Wire the env's processed-obs method as the provider:

```python
class StarDojoLLM(StarDojo):
    def __init__(self, ...):
        ...
        self.skill_executer = SkillExecutor(
            actionproxy=self.action_proxy,
            obs_provider=self._get_processed_obs,
        )
        ...
```

`self._get_processed_obs` is a bound method by the time `SkillExecutor` is constructed
(it is defined on the class and `self` exists), so passing the bound method is safe.

### 3. `agent/conf/env_config_stardew.json` — add to the initial primitive set

Add `"observe"` to `skill_configs.skill_names_basic` so it is included when
`skill_mode == "Basic"` (the basic-set filter keys off this list):

```json
        "skill_names_basic": [
            "move",
            "observe",
            "use",
            "interact",
            "choose_item",
            "attach_item",
            "unattach_item",
            "craft",
            "choose_option",
            "menu",
            "navigate"
        ],
```

`filter_skills` keeps only skills whose name is in `skill_names_basic`:

```190:203:agent/stardojo/environment/skill_registry.py
    def filter_skills(self, skills) -> Dict[str, Skill]:
        filtered_skills = {}
        if self.skill_mode == constants.SKILL_LIB_MODE_BASIC:
            for skill_name in self.skills:
                if skill_name in self.skill_names_basic:
                    filtered_skills[skill_name] = self.skills[skill_name]
        ...
```

> Caching caveat: skill libraries are persisted/loaded from a JSON file
> (`skill_local_path` + `SKILL_BASIC_LIB_FILE`). On first run after this change the new
> primitive should be picked up via `load_skills_from_scripts`/regeneration, but if a
> stale cached library is loaded and does not include `observe`, delete/regenerate that
> cached skill file so the new primitive is registered.

### 4. (Optional) prompt guidance

`observe()` will appear automatically in the rendered `Valid action set` (`<$skill_library$>`)
because it becomes a basic skill. No template change is strictly required.

Optionally, add one line to `action_planning_open_one_shot.prompt` (in the `Program`
section) clarifying that programs may call `observe()` to read live state inside loops,
e.g.:

> You may call `observe()` inside a program to re-read the current game state (position,
> surroundings, inventory, time, etc.) and use it to drive loops/conditionals. Re-call it
> after actions that change the world.

## Behavioral / edge cases to keep in mind

- **Return type is a dict, not a string.** `execute_actions` only stringifies skill
  responses when `config.is_game is False` (offline/debug); in live runs the dict is used
  as a return value to the calling program and not logged verbatim, so no serialization
  issue. Verify nothing downstream assumes `observe`-like skills return `str`.
- **No conflict with `ActionProxy.observe()`.** The new skill is a separate function in
  `basic_skills` and never calls `actionproxy.observe()`. The names overlap but live in
  different namespaces.
- **`obs_provider` must be set before any skill runs.** It is injected in
  `_load_skills()` during `SkillExecutor.__init__`, which runs in the env constructor —
  i.e. before any `step()`. If `obs_provider` is `None` (e.g. a non-LLM env path that
  constructs `SkillExecutor` without it), `observe()` raises `TypeError`. That is an
  acceptable, loud failure; only the LLM env wires it.
- **Generated-program namespace.** Confirm `observe` shows up via
  `_build_execution_namespace` (it iterates `dir(executer)` for public callables). Since
  `setattr(self, "observe", func)` runs in `_load_skills`, it will.

## Test plan

1. **Unit (registration/exposure):** extend `specs/skill_registry_execution_test.py` to
   assert `observe` is registered, is included in the Basic-mode filtered set, and that
   `get_from_skill_library("observe")` returns `function_expression == "observe()"` with
   empty `parameters`.
2. **Unit (injection):** construct a `SkillExecutor` with a stub `obs_provider` returning
   a sentinel dict; assert `executer.observe()` returns that sentinel, and that a tiny
   generated program calling `observe()` (executed via `_build_execution_namespace`) can
   read fields off the returned dict.
3. **Integration (live, manual):** run a task and have the planner emit a program that
   calls `observe()` in a loop (e.g. "move toward the nearest stone, observing each
   iteration"); confirm the dict reflects updated position across iterations.

## Files touched

- `agent/stardojo/environment/stardew/atomic_skills/basic_skills.py` — new `observe` skill + `obs_provider` global + `__all__`.
- `env/llm_env.py` — `SkillExecutor` accepts/injects `obs_provider`; `StarDojoLLM` passes `self._get_processed_obs`.
- `agent/conf/env_config_stardew.json` — add `"observe"` to `skill_names_basic`.
- `agent/res/stardew/prompts/templates/action_planning_open_one_shot.prompt` — (optional) one-line guidance.
- `specs/skill_registry_execution_test.py` — (optional) tests.
