# Implementation: Task-Type Observation Filtering

This is the step-by-step implementation guide for
[`task-observation-filtering-plan.md`](./task-observation-filtering-plan.md).
Read the plan first for the *why*; this doc is the *how*, one change at a time.

> TL;DR: add a pure `filter_obs_for_task()` helper + a per-type whitelist in a new
> `env/obs_profiles.py`, tag each task class with a `task_type`, gate it behind a
> `config.obs_filtering_enabled` flag, and call the filter once at the end of
> `StarDojoLLM._get_processed_obs`. Raw obs (evaluators/memory) is never touched.

There are **5 changes** (plus 1 optional). Each is independently small; after each
you should still have a runnable system (filtering is off until the final wiring +
flag flip).

| # | File | Change | Required? |
|---|------|--------|-----------|
| 1 | `env/obs_profiles.py` (new) | Whitelist registry + `filter_obs_for_task()` | Yes |
| 2 | `env/tasks/*.py` | Add `task_type` class attribute to each task | Yes |
| 3 | `agent/stardojo/config/config.py` | Add `obs_filtering_enabled` flag | Yes |
| 4 | `env/llm_env.py` | Read `task_type`; call filter in `_get_processed_obs` | Yes |
| 5 | Validation | Logging + tests | Yes |
| 6 | `run_stardojo` / CLI | Expose `--obs_filtering` | Optional |

---

## Pre-flight: the keys are lowercase

`obs_preprocess` lowercases every key before the dict leaves the env:

```364:375:env/stardew_env.py
        def lowercase_keys(d):
            new = {}
            for k, v in d.items():
                new_key = k.lower() if isinstance(k, str) else k
                if isinstance(v, dict):
                    new[new_key] = lowercase_keys(v)
                else:
                    new[new_key] = v
            return new

        return lowercase_keys(return_dict)
```

So the profile whitelist must use **lowercase** top-level names: `npcs`,
`farm_animals`, `current_menu`, `image_paths`, etc. (not `NPCs`, `CurrentMenuData`).
By the time we filter, `surroundingsdata` is already gone and replaced by
`surroundings`, and `action` has been added — so those are the names to whitelist.

---

## Change 1 — `env/obs_profiles.py` (new module)

A self-contained, dependency-free module: a core whitelist, per-type extras, the
pass-through set, and one pure function. Pure = trivially unit-testable.

```python
"""Task-type -> observation subset profiles.

Manual, fixed-subset filtering of the *prompt-facing* observation dict so the LLM
only receives fields relevant to the current task type. See
docs/task-observation-filtering-plan.md.

All key names are lowercase to match StarDojo.obs_preprocess (which lowercases
every key). Filtering is whitelist-based and fails OPEN: unknown/missing type or a
pass-through type returns the obs unchanged.
"""

# Always included, regardless of task type.
# NOTE: `inventory` and `image_paths` are dereferenced directly in the agent's
# run_planning(); dropping them would raise KeyError. They are mandatory.
CORE_KEYS = frozenset({
    "basic_knowledge",
    "location", "position", "facing_direction",
    "time", "day", "season",
    "health", "energy", "money",
    "inventory", "chosen_item", "current_menu",
    "surroundings",
    "image_paths",   # mandatory: read directly in run_planning
    "action",
})

# Extra keys layered on top of CORE_KEYS per task type.
TYPE_EXTRA_KEYS = {
    "farming": frozenset({
        "crops", "buildings", "furniture",
        "farm_animals", "farm_pets", "farm_buildings", "exits",
    }),
    "exploration": frozenset({"exits", "buildings", "npcs"}),
    "social": frozenset({"npcs", "exits", "buildings"}),
    "crafting": frozenset({"buildings", "furniture", "shop_counters", "exits"}),
    "combat": frozenset({"exits", "npcs"}),
}

# Types that opt out of filtering entirely (full obs passes through).
PASS_THROUGH_TYPES = frozenset({"open"})


def filter_obs_for_task(obs: dict, task_type: str | None, enabled: bool) -> dict:
    """Return a copy of obs trimmed to the whitelist for task_type.

    Fails open (returns obs unchanged) when disabled, when task_type is None /
    unknown, or when task_type is a pass-through type.
    """
    if not enabled or task_type is None or task_type in PASS_THROUGH_TYPES:
        return obs
    extra = TYPE_EXTRA_KEYS.get(task_type)
    if extra is None:
        # Unknown type: do not silently starve the agent.
        return obs
    allowed = CORE_KEYS | extra
    return {k: v for k, v in obs.items() if k in allowed}
```

**Why a copy, not in-place:** the obs we filter is the processed dict only, but a
shallow dict-comprehension copy is cheap and avoids surprising the caller. We keep
the same value objects (no deep copy needed).

---

## Change 2 — tag each task with `task_type`

The env gets the `task` object but not the YAML `task_name` string (`farming_lite`,
`combating_lite`, etc.). Add an explicit **`task_type` class attribute** on each
`TaskBase` subclass so the profile key is stable and independent of filename
quirks. Do **not** derive the type from the class name (`type(task).__name__`) or
from `task_name` — those require extra plumbing or duplicate registry keys.

**`env/tasks/base.py`** — default on the base class so every subclass has the
attribute (subclasses override with their canonical string):

```python
class TaskBase(ABC):
    # Canonical task type for observation filtering (env/obs_profiles.py).
    task_type: str = None
```

**Per subclass** — one line each:

`env/tasks/farming.py`:

```5:5:env/tasks/farming.py
class Farming(TaskBase):
```

becomes:

```python
class Farming(TaskBase):
    task_type = "farming"
```

Repeat for each file (one line each):

| File | Class | Add |
|------|-------|-----|
| `env/tasks/farming.py` | `Farming` | `task_type = "farming"` |
| `env/tasks/exploration.py` | `Exploration` | `task_type = "exploration"` |
| `env/tasks/social.py` | `Social` | `task_type = "social"` |
| `env/tasks/crafting.py` | `Crafting` | `task_type = "crafting"` |
| `env/tasks/combat.py` | `Combat` | `task_type = "combat"` |
| `env/tasks/open.py` | `Open` | `task_type = "open"` |

These map 1:1 to the canonical types `load_task` already collapses to (both
`farming` and `farming_lite` construct `Farming` with `task_type = "farming"`):

```35:46:env/tasks/utils/load_task.py
    if type == "farming" or type == "farming_lite":
        task = farming.Farming(llm_description, object, quantity, tool, save, init_commands, evaluator, difficulty)
    elif type == "exploration" or type == "exploration_lite":
        task = exploration.Exploration(llm_description, object, quantity, tool, save, init_commands, evaluator, difficulty)
    elif type == "social" or type == "social_lite":
        task = social.Social(llm_description, object, quantity, tool, save, init_commands, evaluator, difficulty)
    elif type == "crafting" or type == "crafting_lite":
        task = crafting.Crafting(llm_description, object, quantity, tool, save, init_commands, evaluator, difficulty)
    elif type == "combat" or type == "combating_lite":
        task = combat.Combat(llm_description, object, quantity, tool, save, init_commands, evaluator, difficulty)
    elif type == "open":
        task = open_tasks.Open(llm_description, object, quantity, tool, save, init_commands, evaluator, difficulty)
```

---

## Change 3 — config flag

Add an instance flag next to the other run params in `Config.__init__`:

```81:83:agent/stardojo/config/config.py
        # Max steps for each task
        self.max_turn_count = 20
        self.checkpoint_interval = 1
```

becomes:

```python
        # Max steps for each task
        self.max_turn_count = 20
        self.checkpoint_interval = 1

        # Trim the prompt-facing observation to a per-task-type whitelist.
        # Default OFF until validated; acts as a kill switch. See
        # docs/task-observation-filtering-plan.md.
        self.obs_filtering_enabled = False
```

Default `False` so this whole change is a no-op until we deliberately enable it.

---

## Change 4 — wire it into `StarDojoLLM`

### 4a. Import + read the task type in `__init__`

Add the import near the top of `env/llm_env.py` (alongside the other env
imports):

```python
from env.obs_profiles import filter_obs_for_task
```

`StarDojoLLM.__init__` already stores the task. After `self.task = task`, read
the type with **direct attribute access** and a **`None` guard on `task` only**:

```python
        self.task = task
        # Canonical task type for the observation whitelist (see env/obs_profiles.py).
        self.task_type = task.task_type if task is not None else None
        self.needs_pausing = needs_pausing
```

**Do not use `getattr(task, "task_type", None)` here.** Once every task class
defines `task_type` (Change 2), a missing attribute is a bug and should surface as
`AttributeError`, not silently become `None` and fail-open to full obs. The only
case that needs handling is `task is None`.

**Why keep `if task is not None`?** The constructor still allows `task: TaskBase =
None` (optional parameter; same pattern as the existing `if task is not None:`
block that skips `init_task`). `run_stardojo` always passes a loaded task, so in
normal runs `self.task_type` is always e.g. `"farming"`. The guard is for
half-constructed envs and invalid `load_task` input, not for the happy path.

**Why not `self.task_type = task.task_type` unconditionally?** That would
`AttributeError` on `None.task_type` at init. You could instead make `task`
required (`task: TaskBase` with no default) if you want to drop the guard entirely
for `env/llm_env.py` only — we keep the optional param for API compatibility.

### 4b. Filter at the end of `_get_processed_obs`

This is the single insertion point. Filter **after** `_process_obs` so the
`surroundings` string is already built and `surroundingsdata` already popped:

```263:266:env/llm_env.py
    def _get_processed_obs(self):
        obs = super()._get_obs()
        obs['action'] = self.last_action
        return self._process_obs(obs)
```

becomes:

```python
    def _get_processed_obs(self):
        obs = super()._get_obs()
        obs['action'] = self.last_action
        obs = self._process_obs(obs)
        return filter_obs_for_task(obs, self.task_type, config.obs_filtering_enabled)
```

`config` is already imported and used throughout `llm_env.py`, so no new config
import is needed.

### Why this is safe (no other call sites change)

`step()` uses the processed obs only for planning, then independently refreshes a
**raw** obs for evaluation/memory:

```284:285:env/llm_env.py
    def step(self, autoAction=None):
        obs = self._get_processed_obs()
```

```340:345:env/llm_env.py
        obs = self._get_obs()
        self.obs = obs
        # observation, reward (not yet), terminated (not yet), truncated (not yet), info
        self.step_count += 1
        
        return self.obs, 0, self.task.evaluate(self.obs, self.task_proxy)['completed'], False, info
```

`task.evaluate(...)` reads `self.obs` (raw, unfiltered), which still has
`surroundingsdata`, full `farm`, etc. Filtering only the processed obs cannot
break evaluators.

---

## Change 5 — validation & tests

### 5a. Size logging (temporary, debug level)

In `_get_processed_obs`, around the filter, to quantify savings:

```python
        full = self._process_obs(obs)
        trimmed = filter_obs_for_task(full, self.task_type, config.obs_filtering_enabled)
        logging.debug(
            "obs_filter type=%s enabled=%s full=%dB trimmed=%dB",
            self.task_type, config.obs_filtering_enabled,
            len(json.dumps(full, default=str)), len(json.dumps(trimmed, default=str)),
        )
        return trimmed
```

(`json` and `logging` are already imported in `llm_env.py`.) Remove or keep at
debug once validated.

### 5b. Unit tests (pure function — no env needed)

`tests/test_obs_profiles.py`:

- **Mandatory keys survive:** for every type in `TYPE_EXTRA_KEYS`, assert
  `inventory` and `image_paths` are in `CORE_KEYS` (guards the KeyError invariant
  from the plan §2.4).
- **Per-type filtering:** build a dummy obs with all known keys; assert
  `farming` keeps `crops`/`farm_animals` and drops `npcs`; `social` keeps `npcs`
  and drops `crops`; etc.
- **Pass-through:** `filter_obs_for_task(obs, "open", True) is obs`.
- **Unknown type fails open:** `filter_obs_for_task(obs, "fishing", True) == obs`.
- **Disabled flag:** `filter_obs_for_task(obs, "farming", False) is obs`.

### 5c. Behavior parity run

Run one task per type with `obs_filtering_enabled = False` then `True`. Confirm:
- the dropped prompt sections are exactly the intended ones (diff the assembled
  prompt), and
- task success/eval is unchanged (eval reads raw obs).

---

## Change 6 (optional) — expose a CLI flag

Mirror `surroundings_size` so runs can toggle filtering without editing config.

In `run_stardojo(...)` set the config flag from a new parameter:

```python
def run_stardojo(..., obs_filtering: bool = False):
    ...
    config.obs_filtering_enabled = obs_filtering
```

And in the `__main__` argparse block:

```python
    parser.add_argument("--obs_filtering", action="store_true",
                        help="Trim prompt observation to the task type's whitelist")
    ...
    run_stardojo(..., obs_filtering=args.obs_filtering)
```

---

## Suggested commit order

1. `env/obs_profiles.py` + `tests/test_obs_profiles.py` (Change 1 + 5b) — pure, testable, no behavior change.
2. `task_type` attributes (Change 2) — inert metadata.
3. `config.obs_filtering_enabled` (Change 3) — inert flag.
4. Wire into `llm_env.py` (Change 4) — still a no-op while flag is `False`.
5. *(Optional)* CLI flag (Change 6).
6. Flip the flag / pass `--obs_filtering` after the parity run (Change 5c).

Each commit leaves the system runnable, and real behavior only changes at the last
step.

---

## Follow-up (not in this pass)

`llm_env_multi_tasks.py` and `llm_env_multi_tasks_parallel.py` have their own
`_process_obs` paths. To cover them:

- Call `filter_obs_for_task` in their processed-obs builders the same way.
- Set `self.task_type` when the task is actually loaded (e.g. after
  `load_task` in `reset()`), using the same pattern:
  `self.task_type = task.task_type if task is not None else None`.

The shared `env/obs_profiles.py` helper is reused as-is.
