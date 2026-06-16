# Plan: unify the observation representation (prompt JSON == `observe()` return)

## Goal

Establish a **single canonical observation dict** that is:

1. **JSON-serializable** (no numpy `ScreenShot`, no transport-only fields),
2. **semantically enriched** (object IDs → names, tile coords → player-relative),
3. **structured, not bespoke-stringified** (surroundings/inventory become lists of dicts
   instead of hand-formatted strings),

and use that one dict in **both** places:

- rendered into the open one-shot prompt as a single `<$observation$>` JSON block, and
- returned verbatim by the `observe()` primitive.

This gives the LLM exact knowledge of what `observe()` returns (it is literally what it
already saw in the prompt), removes the need to document every field in the `observe()`
docstring, and deletes the bespoke string-formatting code paths.

This supersedes the "Namespace hygiene" / docstring approach in
`docs/observe-primitive-action-plan.md` only for the *representation* of the obs; the
injection mechanism (`obs_provider`) from that doc stays exactly as implemented.

## Background: what happens today

`_get_processed_obs()` is the tip of a chain (see
`docs/observe-primitive-action-plan.md` for the full map). The relevant transforms:

```266:273:env/llm_env.py
    def _process_obs(self, obs : dict):
        obs = self._tile_info_preprocess(obs)
        obs = self._process_index(obs)
        obs = self._process_time(obs)
        # XX Date XX time
        return obs
```

- `_tile_info_preprocess` converts each tile to **player-relative** `[dx, dy]`, maps
  object/crop/debris IDs to names, then **flattens the whole thing into a string** via
  `__tile_postprocess`.
- `_process_index` flattens inventory into strings like `"slot_index 0: Axe (quantity: 1)"`.
- `_process_time` turns `"0600"` into `"6:00 AM"`.

The prompt does **not** dump the obs as one blob. `run_planning` spreads `**obs` into
`template_params` and the template pulls named placeholders (`<$surroundings$>`,
`<$inventory$>`, …). The renderer already `json.dumps`'s list/dict values:

```51:52:agent/stardojo/planner/prompt_render.py
    if isinstance(value, (list, dict)):
        return paragraph.replace(placeholder, json.dumps(value))
```

So the only reason surroundings/inventory aren't already clean JSON in the prompt is that
`_process_obs` pre-stringifies them.

## Design decisions

### Keep (semantic — removing these would degrade the agent)

- **Player-relative tile coordinates** (`_tile_info_preprocess`). The `move()` primitive and
  the prompt both operate in relative coords; raw absolute coords would break this.
- **ID → name mapping** (`_object_id_map` in `obs_preprocess`, and `get_last_part` in
  `_tile_info_preprocess`). E.g. `"(O)450"` → `"Stone"`, `seed_id` → `seed_name`. Drives
  tool selection (`Stone→Pickaxe`, `Twig/Tree→Axe`, `Weeds→Scythe`).
- **`_process_time`** readable time string — harmless and helpful; keep.

### Simplify (cosmetic — replace bespoke strings with structured JSON)

- **`surroundings`**: stop flattening to a string. Emit a list of tile dicts:
  ```json
  [{"position": [dx, dy], "object": ["Stone"], "tile_properties": "...",
    "exit": "...", "npc": "..."}]
  ```
  i.e. keep the `new_surroundings` list that `_tile_info_preprocess` already builds and skip
  `__tile_postprocess`.
- **`inventory`**: emit a list of dicts instead of strings:
  ```json
  [{"slot_index": 0, "name": "Axe", "quantity": 1},
   {"slot_index": 2, "name": null, "quantity": null}]
  ```

### Drop (transport/rendering-only — exclude from the canonical observation)

- **`screenshot`**: the decoded numpy array (set in `StarDojo._get_obs`). Not
  serializable; images already reach the model via `image_paths` → `image_introduction`.
  Must be removed from the canonical dict (fixes a latent bug: today `observe()` would
  return a numpy array for `"open"`/unfiltered task types).
- **`image_paths`**: local filesystem paths are noise to the LLM. Excluded from the
  `<$observation$>` JSON and from `observe()`'s return. `run_planning` still reads them to
  attach screenshots (see below).

## The canonical observation contract

A new method on `StarDojoLLM` produces the single LLM-facing dict. It returns the processed
obs minus transport keys:

```python
# env/llm_env.py
# Keys that are transport/rendering artifacts, not game state. Excluded from the
# canonical observation shown to the LLM and returned by observe().
_NON_OBSERVATION_KEYS = ("screenshot", "image_paths")

class StarDojoLLM(StarDojo):
    def _get_observation(self) -> dict:
        """The single canonical, JSON-serializable observation dict.

        This is exactly what is rendered into the prompt as <$observation$> AND what the
        observe() primitive returns, guaranteeing parity.
        """
        obs = self._get_processed_obs()
        return {k: v for k, v in obs.items() if k not in _NON_OBSERVATION_KEYS}
```

`obs_provider` is rewired from `self._get_processed_obs` to `self._get_observation`:

```python
        self.skill_executer = SkillExecutor(
            actionproxy=self.action_proxy,
            obs_provider=self._get_observation,
        )
```

> Note: `_get_processed_obs()` keeps returning the full processed obs (with `image_paths`)
> because `step()` passes it to `run_planning`, which still needs `image_paths` for image
> attachment. Only the *LLM-facing* view strips the transport keys.

## Code changes

### 1. `env/llm_env.py` — structured surroundings + inventory, drop screenshot, add `_get_observation`

- **`_tile_info_preprocess`**: replace the final stringification with the structured list.
  ```python
      # was: obs['surroundings'] = self.__tile_postprocess(new_surroundings)
      obs['surroundings'] = new_surroundings
      obs.pop('surroundingsdata')
      return obs
  ```
  Also rename the per-tile keys to compact, stable names (`exit`, `npc` instead of the long
  human-sentence keys) so the JSON is clean. `__tile_postprocess` and `__generate_tile_info`
  become dead code and are removed.
- **`_process_index`**: emit dicts.
  ```python
      new_inventory.append({"slot_index": i, "name": name, "quantity": quantity})
  ```
- **Drop `screenshot`** from the processed obs (or guarantee `_get_observation` strips it —
  it does, via `_NON_OBSERVATION_KEYS`). Prefer also dropping it in `_get_obs`/`_process_obs`
  if nothing downstream needs the array on the obs dict (verify: video/image saving happens
  inside `obs_preprocess` via side effects, not by reading `obs['screenshot']` later).
- **Add `_get_observation`** and the `_NON_OBSERVATION_KEYS` constant as above.
- **Rewire `obs_provider`** to `self._get_observation`.

### 2. `agent/stardojo/stardojo_stalley_agent.py` — render one `observation` param

In `run_planning`, stop relying on `**obs` placeholders for the one-shot template and pass a
single structured `observation`. Image attachment still reads `image_paths` from the raw obs.

```python
    def run_planning(self, obs, step_num, image_obs=True):
        # Strip transport keys for the LLM-facing observation (parity with observe()).
        observation = {k: v for k, v in obs.items()
                       if k not in ("screenshot", "image_paths")}
        processed_params = {"observation": observation}
        if image_obs:
            processed_params["image_introduction"] = {IMAGES_INPUT_TAG_NAME: [{
                IMAGE_PATH_TAG_NAME: "../" + p for p in obs.get("image_paths", [])
            }]}
        template_params = {
            "task_description": self.task_description,
            "skill_library": self.skill_library,
            "action_history": self._action_history_payload(),
            "exec_info": {"errors": False, "errors_info": ""},
            "action_planning_reasoning": "",
            "self_reflection_reasoning": "",
            "summarization": "",
            "subtask_description": "",
            "subtask_reasoning": "",
            **processed_params,
        }
```

> Keep `toolbar_information` if the template still references it; it can be derived from
> `observation["inventory"]`. Decide per template (see §4).

To keep parity airtight, prefer building `observation` from the env's `_get_observation()`
rather than re-deriving it in the agent. Options:
- (preferred) have `step()` pass the canonical observation alongside the full obs, or
- compute it in one place (a helper in `prompt_render`/agent) used by both. The plan's
  inline strip is fine as long as the key list matches `_NON_OBSERVATION_KEYS`.

### 3. `agent/res/stardew/prompts/templates/action_planning_open_one_shot.prompt`

Replace the ~30 individual field placeholders (`Location:`/`<$location$>`,
`Surroundings:`/`<$surroundings$>`, `Inventory:`/`<$inventory$>`, …) with a single block:

```
Current observation (JSON). This is the exact dict that the observe() primitive returns:
<$observation$>
```

Keep the non-obs sections (task description, skill library, action history, image
introduction, reasoning scaffolding). Update the `observe()` reference in the `Program`
section to point at this block.

### 4. `agent/stardojo/environment/stardew/atomic_skills/basic_skills.py` — shrink docstring

Now that the prompt shows the exact structure, trim the field enumeration:

```python
@register_skill("observe")
def observe():
    """
    Return the current observation dict — the exact same structure shown to you under
    "Current observation (JSON)" in the prompt. Call template: observe()

    Use it inside a program to read live game state and drive loops/conditionals; re-call
    it after actions that change the world. Observe deliberately between actions rather
    than in a tight busy loop.
    """
    return obs_provider()
```

### 5. `env/obs_profiles.py` — unchanged logic, verify keys

`filter_obs_for_task` keys off field names (`surroundings`, `inventory`, `crops`, …), which
are unchanged. `screenshot`/`image_paths` handling is independent. No change required, but
re-confirm `CORE_KEYS` still lists everything the structured prompt/`run_planning` needs.

## Scope & compatibility (important)

`_get_processed_obs()` / `_process_obs()` is shared by **other agents and templates**:

- The ReAct agent and the `__check_list__` templates (`action_planning`,
  `information_gathering`, `success_detection`, `self_reflection`, `task_inference`,
  `information_toolbar_gathering`) consume `<$surroundings$>` and `<$inventory$>` in the
  **current string form**.
- `action_planning_preprocess_provider.toolbar_information` in `env_config_stardew.json` is a
  separate hardcoded string and is unaffected.

Changing the shape of `surroundings`/`inventory` will change what those legacy templates
render (they will now show structured JSON via the renderer's `json.dumps`). This does **not
crash** anything (the renderer handles lists/dicts), but it is a behavioral change to the
legacy prompts. Decision:

- **Recommended:** make the structured dict the global canonical shape and accept that
  legacy templates now show JSON (arguably an improvement; re-verify those flows after the
  change). Remove the dead string-formatting helpers.
- **Conservative alternative (if legacy prompts must be byte-stable):** keep `_process_obs`
  producing the current strings, and instead build the structured `observation` in a new,
  separate method used only by the one-shot path + `observe()`. This duplicates a little
  logic but isolates risk. Choose this only if regressions in the ReAct path are a concern.

This plan assumes the **recommended** global path; call out in review if the ReAct path is
still in active use and needs the conservative variant.

## Parity guarantee

The single rule to preserve: **the dict dumped into `<$observation$>` must be the same dict
`observe()` returns.** Enforce by deriving both from one place (`_get_observation` /
`_NON_OBSERVATION_KEYS`). A regression test renders the prompt and asserts the parsed
`<$observation$>` JSON equals `observe()`'s return for a fixture obs.

## Test plan

1. **Serialization:** `_get_observation()` output is JSON-serializable (`json.dumps` succeeds)
   and contains no `screenshot`/`image_paths` keys, including for `"open"`/unfiltered tasks.
2. **Structure:** `surroundings` is a `list[dict]` with relative `position` and `object`
   names; `inventory` is a `list[dict]` with `slot_index`/`name`/`quantity`; IDs are mapped to
   names (no raw `"(O)..."`/`seed_id`).
3. **Parity:** render the one-shot prompt for a fixture obs; parse the `<$observation$>` JSON;
   assert it equals `_get_observation()` for the same obs.
4. **`observe()` end-to-end (unit):** with a stub `obs_provider` returning the canonical dict,
   a generated program can `observe()` in a loop and read `obs["surroundings"][i]["position"]`,
   `obs["inventory"][s]["name"]`, etc.
5. **Legacy templates (if global path):** smoke-render the ReAct `__check_list__` templates
   with the new shapes; confirm they render without error and read sensibly.
6. **Fixture-eval harness:** re-run an existing fixture to confirm the rendered prompt and
   parsing still work end-to-end (`cli/run_fixture_eval.py`).

## Files touched

- `env/llm_env.py` — structured `surroundings`/`inventory`, drop `screenshot`, add
  `_get_observation` + `_NON_OBSERVATION_KEYS`, rewire `obs_provider`; remove dead
  `__tile_postprocess`/`__generate_tile_info`.
- `agent/stardojo/stardojo_stalley_agent.py` — pass single `observation` param; keep image
  attachment via `image_paths`.
- `agent/res/stardew/prompts/templates/action_planning_open_one_shot.prompt` — replace field
  placeholders with `<$observation$>`.
- `agent/stardojo/environment/stardew/atomic_skills/basic_skills.py` — shrink `observe()`
  docstring.
- `specs/` — parity + serialization + structure tests.
- (verify) ReAct `__check_list__` templates and `env/obs_profiles.py`.
