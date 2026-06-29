# Plan: Task-Type Observation Filtering

Reduce the size of the game-state JSON sent to the LLM on every step by sending
only the subset of observation fields relevant to the current task's **type**.
Today every step dumps the full observation (NPCs across the whole valley, farm
animals, shop counters, exits, etc.) even when the task has nothing to do with
them.

This is the **manual, fixed-subset** first pass — no embeddings, no dynamic
relevance scoring. We hand-author one observation profile per task type.

---

## 1. Locked design decisions

| Decision | Choice |
|----------|--------|
| **Granularity** | Per **task type** (`farming`, `exploration`, `social`, `crafting`, `combat`, `open`) — one profile each |
| **Filter point** | Env side, on the **prompt-facing processed obs only** (`StarDojoLLM`). Raw obs used by evaluators/memory is left untouched |
| **Semantics** | **Whitelist**: a core set always included + extra keys allowed per type; everything else dropped |
| **Config location** | A hardcoded Python dict/constant in the repo (version-controlled) |

---

## 2. How the data flows today (why this is cheap)

### 2.1 The prompt assembler already drops empty sections

When an obs value is `None`, `""`, or `[]`, the assembler skips the **entire**
labeled paragraph (label + placeholder):

```382:384:agent/stardojo/provider/llm/gemini.py
                paragraph_input = params.get(placeholder_name, None)
                if paragraph_input is None or paragraph_input == "" or paragraph_input == []:
                    continue
```

**Implication:** to remove `NPCs on current map:` from the prompt we just need to
drop the `npcs` key (or set it empty) in the obs dict. **No template edits, no
per-type `.prompt` files.** Dropping the key is even cleaner than emptying it.

### 2.2 The whole obs dict is spread into the prompt params

```240:242:agent/stardojo/stardojo_stalley_agent.py
            **processed_params,
            **obs,
        }
```

So the prompt-facing surface is exactly the keys present in the obs dict at
`run_planning` time. Trim the dict → trim the prompt.

### 2.3 Processed obs vs raw obs are already separate

`step()` builds a **processed** obs for planning, then later refreshes a **raw**
obs for evaluation:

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

- `_get_processed_obs()` → `_process_obs()` → prompt (this is what we filter).
- `_get_obs()` (raw) → `self.obs` → `task.evaluate(...)` (we do **not** touch this).

Evaluators read raw keys like `obs["surroundingsdata"]`, which only exist on the
raw obs. Filtering the processed obs therefore cannot break evaluation.

### 2.4 Two keys are read directly and MUST survive filtering

```215:217:agent/stardojo/stardojo_stalley_agent.py
                IMAGE_PATH_TAG_NAME: "../" + image_path for image_path in obs["image_paths"]
            }]},
                "toolbar_information": obs['inventory'],
```

`obs["image_paths"]` and `obs['inventory']` are dereferenced directly in
`run_planning`. If a profile drops them, the agent raises `KeyError`. They are
**mandatory core keys** (see §4).

---

## 3. Where the task type comes from

`run_stardojo` already knows the task name and constructs the concrete `Task`
subclass:

```389:389:env/llm_env.py
    task = load_task.load_task(task_name, task_id)
```

The env receives the `task` object but not the CLI `task_name` string. **Use an
explicit `task_type` class attribute** on each `TaskBase` subclass
(`Farming.task_type = "farming"`, etc.) plus a default on `TaskBase`. That
normalizes `*_lite` / `combating_lite` filename variants without duplicating
profile keys.

In `StarDojoLLM.__init__`, read it with direct access (not `getattr`):

```python
self.task_type = task.task_type if task is not None else None
```

The `task is not None` guard matches the existing optional `task` parameter; in
`run_stardojo` the task is always loaded. We do **not** key profiles off
`task_name` (needs extra plumbing, many-to-one names) or the class name (rename
coupling).

Canonical types:
`farming`, `exploration`, `social`, `crafting`, `combat`, `open`.

---

## 4. The profile registry (starting point — tune freely)

New module `env/obs_profiles.py`.

**Core (always included)** — navigation, interaction, agent state, and the two
mandatory keys from §2.4:

```
basic_knowledge, location, position, facing_direction,
time, day, season, health, energy, money,
inventory, chosen_item, current_menu,
surroundings, image_paths, action
```

**Per-type extras** (added on top of core):

| Task type | Extra keys | Rationale |
|-----------|-----------|-----------|
| `farming` | `crops`, `buildings`, `furniture`, `farm_animals`, `farm_pets`, `farm_buildings`, `exits` | Crop/animal/building state on the farm |
| `exploration` | `exits`, `buildings`, `npcs` | Moving between maps, finding places/people |
| `social` | `npcs`, `exits`, `buildings` | NPC locations & friendship are the task |
| `crafting` | `buildings`, `furniture`, `shop_counters`, `exits` | Crafting stations, shops, interiors |
| `combat` | `exits`, `npcs` | Navigation; monsters surface via `surroundings` (already core) |
| `open` | *(no filtering — full obs)* | Open-ended tasks may need anything |

Notes:
- `open` is an explicit **pass-through** (return obs unchanged) so open-ended
  runs never lose data.
- These tables are the deliverable to iterate on; the mechanism is fixed, the
  membership is cheap to edit.

Suggested shape:

```python
CORE_KEYS = { ... }                       # frozenset
TYPE_EXTRA_KEYS = { "farming": {...}, ... }
PASS_THROUGH_TYPES = {"open"}             # no filtering

def filter_obs_for_task(obs: dict, task_type: str | None, enabled: bool) -> dict:
    if not enabled or task_type is None or task_type in PASS_THROUGH_TYPES:
        return obs
    extra = TYPE_EXTRA_KEYS.get(task_type)
    if extra is None:
        # Unknown type -> fail open (full obs) + warn, never silently starve the agent
        return obs
    allowed = CORE_KEYS | extra
    return {k: v for k, v in obs.items() if k in allowed}
```

Failure mode is deliberately **fail-open**: unknown/missing → full obs.

---

## 5. Insertion point

Filter at the end of the processed-obs path in `StarDojoLLM` only:

```263:266:env/llm_env.py
    def _get_processed_obs(self):
        obs = super()._get_obs()
        obs['action'] = self.last_action
        return self._process_obs(obs)
```

Change to filter **after** `_process_obs` (so the `surroundings` string is
already built and `surroundingsdata` already popped):

```python
    def _get_processed_obs(self):
        obs = super()._get_obs()
        obs['action'] = self.last_action
        obs = self._process_obs(obs)
        return filter_obs_for_task(obs, self.task_type, config.obs_filtering_enabled)
```

Set `self.task_type = task.task_type if task is not None else None` in
`StarDojoLLM.__init__`.

Nothing else in `step()` changes; `self.obs`/evaluation stay on the raw path.

---

## 6. Config toggle

Add `config.obs_filtering_enabled` (default **off** until validated, then flip
on). Lets us A/B prompt size and quality, and provides an instant kill switch if
a profile turns out too aggressive.

Optionally surface as a `run_stardojo` arg / CLI flag mirroring `surroundings_size`.

---

## 7. Implementation steps

1. **`env/obs_profiles.py`** — `CORE_KEYS`, `TYPE_EXTRA_KEYS`, `PASS_THROUGH_TYPES`,
   `filter_obs_for_task(...)`. Pure function, no env deps → easy to unit test.
2. **`env/tasks/*.py`** — add `task_type` class attribute to `Farming`,
   `Exploration`, `Social`, `Crafting`, `Combat`, `Open`.
3. **`agent/stardojo/config/config.py`** — add `obs_filtering_enabled` (default
   `False`).
4. **`env/llm_env.py`** — set `self.task_type` in `__init__`; call
   `filter_obs_for_task` in `_get_processed_obs`.
5. *(Optional)* thread a `--obs_filtering` flag through `run_stardojo`.
6. *(Follow-up)* mirror the same call in the multi-task envs
   (`llm_env_multi_tasks.py`, `llm_env_multi_tasks_parallel.py`) which have their
   own `_process_obs`. Out of scope for the first pass.

---

## 8. Validation & measurement

- **Size metric:** log `len(json.dumps(obs))` (or token estimate) before/after the
  filter at debug level to quantify savings per task type.
- **Crash safety:** assert `inventory` and `image_paths` are always present
  post-filter (covered by CORE_KEYS); add a unit test that every profile ⊇ the
  mandatory keys.
- **Behavior parity:** run one task per type with the flag off vs on; confirm the
  dropped sections are exactly the intended ones and task success is unaffected.
- **Unit tests:** `filter_obs_for_task` for each type, plus unknown-type and
  `open` pass-through, plus disabled flag.

---

## 9. Risks & tradeoffs

| Risk | Mitigation |
|------|------------|
| A profile is too aggressive and removes a field the agent needed | Fail-open defaults, config kill switch, core set covers navigation/interaction, easy to add a key |
| Direct `obs[...]` access elsewhere KeyErrors | Audited: only `inventory` + `image_paths` (both core). Add a test guarding this invariant |
| Self-reflection / other templates expect a dropped key | They read the same processed obs; sections vanish consistently (desired). Verify reflection prompt during parity run |
| Multi-task envs not covered initially | Documented as follow-up; single-task `run_stardojo` path first |
| Profiles drift from reality as obs evolves | Keep registry + key inventory in one module; test asserts no unknown core keys |

---

## 10. Out-of-scope findings (noted, not fixed here)

While tracing the prompt, a few pre-existing mismatches surfaced. They don't
block this work and are intentionally **not** changed:

- `action_planning_open.prompt` has `<buildings>` (missing `$...$`), so the
  buildings section never substitutes today regardless of obs.
- Template uses `<$current_position$>`, `<$facing_position$>`,
  `<$CurrentMenuData$>`, `<$history_summary$>`, which don't match processed obs
  keys (`position`, `current_menu`, ...). Those placeholders are already
  dropped/empty independent of this feature.

Filtering operates on the obs dict keys; it neither fixes nor worsens these.

---

## 11. Future extensions (explicitly later)

- **Per-task override**: optional finer control keyed by `task_name + task_id`,
  layered on top of the type default.
- **Task-attribute profiles**: declare the profile in the `task_suite` YAML.
- **Dynamic relevance**: embeddings / learned selection — the original idea this
  manual pass intentionally defers.
