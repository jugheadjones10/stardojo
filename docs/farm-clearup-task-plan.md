# Plan: "Clear Up the Farm" Task

A new task where the agent roams the farm clearing debris (weeds, twigs/branches,
stones, stumps) and goes to bed when energy runs low. This doc scopes what already
exists, what's missing, and the rough work to implement it.

> TL;DR: ~80% of this is **data, not code** — the `clear` evaluator with
> `object: Debris` already exists. The genuinely new parts are (a) a sensible
> *completion definition* for "the whole farm", and (b) the *"sleep when low
> energy"* behavior, which today is neither a skill nor an evaluator.

---

## 1. What already exists (reuse this)

### 1.1 The `clear` / `Debris` evaluator

`Farming.evaluate` already handles clearing debris:

```14:26:env/tasks/farming.py
        if self.evaluator == "clear":
            if self.object == "Debris":
                self.check_list = ["Weeds", "Stone", "Twig"]
            else:
                self.check_list = [self.object]

            if self.object == "Stone":
                self.quantity_change = count_check(self.check_list, obs["inventory"], self.last_obs["inventory"],
                                                   False, "object_at_inventory")
            else:
                self.quantity_change = surrounding_check(self.check_list, obs["surroundingsdata"],
                                                         self.last_obs["surroundingsdata"], True,
                                                         "object_at_tile")
```

- `Debris` expands to `["Weeds", "Stone", "Twig"]`, which match the `object_at_tile`
  strings the mod emits (confirmed in a live obs: `'Weeds'`, `'Stone'`, `'Twig'`).
- `surrounding_check(..., is_remove=True, "object_at_tile")` counts tiles whose
  object **disappeared** between the previous and current obs — i.e. debris cleared.
- It accumulates `quantity_change` until `current_quantity >= quantity`.

### 1.2 Existing `Debris` tasks to copy

`farming.yaml` already has `clear_N_debris_with_scythe_and_pickaxe_and_axe` entries:

```342:350:env/tasks/task_suite/farming.yaml
clear_20_debris_with_scythe_and_pickaxe_and_axe:
  id: 34
  object: Debris
  quantity: 20
  tool: Scythe, Pickaxe, Axe
  save: save_new
  init_commands: null
  evaluator: clear
  difficulty: medium
```

A "clear up the farm" task is essentially **one of these with a larger quantity and
more turns** — plus the sleep behavior.

### 1.3 Skills available

Current atomic skills (Stalley agent): `move(x, y)`, `use(direction)`,
`interact(direction)`, `choose_item(slot_index)`, `choose_option`, `craft`,
`attach_item`, `unattach_item`, `menu`. Clearing debris = `choose_item` the right
tool, `move` adjacent, `use(direction)` toward the tile. No new skill needed for
the clearing itself.

---

## 2. What's missing / genuinely new

### 2.1 "The whole farm" has no clean completion signal

The evaluator counts **incremental removals up to a fixed `quantity`**, and
`surroundingsdata` is only a **local window** around the player (7×7 by default, or
the viewport). There is **no obs field listing all remaining debris on the farm**.
So we cannot directly assert "the farm is now clear".

Options (pick one):

| Option | How | Tradeoff |
|--------|-----|----------|
| **A. Target count (recommended first)** | Set `quantity` to the number of debris objects in the save (e.g. 40–60). Reuse `clear`/`Debris` as-is. | Simple, zero code. "Done" = cleared N, not "farm empty". Need to know/seed the count. |
| **B. New global evaluator** | Add `evaluator: clearup` that reads a whole-farm debris count and completes when it hits 0. | Requires a data source for all farm tiles (mod change or a farm-wide scan), more work. |
| **C. Survive-the-day** | Complete when the agent sleeps having cleared ≥ N. | Couples to sleep behavior (2.2); softer success metric. |

Recommendation: **start with Option A** (a new YAML entry, no code), then consider B
if you want true "farm empty" semantics.

### 2.2 "Go to bed when energy is low" is not modeled

- **No sleep skill.** Sleeping = walk onto the bed tile; `basic_knowledge` says to
  "go to bed without interacting":

```335:339:env/stardew_env.py
                "2. When you want to go through a door, move in front of it by 1 tile, and interact towards it.",
                "3. Please go to bed at night (after 18:00) even if your task is not yet complete!",
```

- **No energy rule.** `energy` is in the obs (`Player.Stamina` → `energy`) and is a
  core key (always in the prompt, survives obs filtering), but nothing tells the
  agent to act on it, and nothing penalizes passing out.

To implement the behavior, layer on:
1. **Prompt guidance** — add a `basic_knowledge` line, e.g. *"If your energy is
   below ~30, stop clearing, return to the farmhouse, and go to bed by walking onto
   the bed."* (Cheapest, behavioral only.)
2. *(Optional)* a small **composite skill** `go_to_bed()` that paths to the bed tile,
   so the agent has a one-call action instead of multi-step navigation.
3. *(Optional)* make sleeping part of success (Option C) or just rely on the
   existing day-rollover handling (`CallBackData.OnDayStarted`).

### 2.3 Stumps vs. twigs

`Debris = [Weeds, Stone, Twig]`. In Stardew, **large stumps/logs** are resource
clumps, not the `Twig`/`Stone` objects, and likely won't appear as `object_at_tile`
(they need an upgraded axe and may surface differently). If "stumps" specifically
matter, verify what the mod reports for a stump tile and, if needed, extend the
`check_list`. For a first pass, scope to weeds/twigs/stones and note stumps as a
follow-up.

### 2.4 Prompt template caveat

The `*_farm_clearup.prompt` files exist but use the **old skill vocabulary**
(`use_tool`, `select_tool`, `move_right(duration=...)`, `get_out_of_house()`), and
the Stalley agent is hardwired to `action_planning_open`:

```35:36:agent/stardojo/stardojo_stalley_agent.py
        template_path = config.planner_params["prompt_paths"]["templates"]["action_planning_open"]
        self.template = read_resource_file(assemble_project_path(template_path))
```

So **do not** wire up the legacy farm_clearup prompt. The task runs under
`action_planning_open` like every other current task; tailor behavior via
`basic_knowledge` / task description instead.

---

## 3. Recommended implementation (smallest viable first pass)

Scope: reuse `farming` type + `clear`/`Debris`, add the sleep guidance.

### Step 1 — Add a task entry

Append to `env/tasks/task_suite/farming.yaml` (or a `farming_lite.yaml` for quick
runs):

```yaml
clear_up_the_farm:
  id: <next index>
  object: Debris
  quantity: 40            # Option A: ~debris count in the save; tune to the save
  tool: Scythe, Pickaxe, Axe
  save: save_new          # or a dedicated debris-heavy save (Step 4)
  init_commands: null     # tools already present in save_new; else add via commands
  evaluator: clear
  difficulty: hard        # -> max_turn_count 200 (run_stardojo), enough to roam
```

`difficulty` controls the step budget:

```396:401:env/llm_env.py
    if task.difficulty == "easy":
        config.max_turn_count = 30
    elif task.difficulty == "medium":
        config.max_turn_count = 50
    else:
        config.max_turn_count = 200
```

No new task class needed — `farming` already maps in `load_task`. `task_type`
stays `"farming"`, so the obs-filtering profile (core + crops/buildings/farm_* +
`surroundings`) already fits; `surroundings` (what `clear` reads, via raw obs) is
unaffected by filtering.

### Step 2 — Add the "low energy → sleep" guidance

Add one line to `basic_knowledge` in `env/stardew_env.py` (applies to all tasks, so
phrase it conditionally) **or**, cleaner, prepend it to this task's
`llm_description` / a task-specific note so other tasks are unaffected:

> "If your energy drops below ~30, stop clearing, walk back to the farmhouse, and
> go to bed by walking onto the bed (do not interact)."

### Step 3 — (Optional) `go_to_bed()` composite skill

If multi-step navigation to the bed is unreliable, add a composite skill that
paths to the bed tile. Lives alongside the other composite skills; reuses `move`.
Defer unless runs show the agent struggling to sleep.

### Step 4 — (Optional) dedicated save

If `save_new` doesn't have enough debris for a satisfying "clear the farm", create a
debris-heavy save (or seed debris via `init_commands` if such a command exists) and
point `save:` at it. Calibrate `quantity` (Step 1) to that save's debris count.

---

## 4. Open questions (need your call)

1. **Completion semantics** — Option A (target count), B (true farm-empty, needs
   mod/global scan), or C (sleep-with-N-cleared)?
2. **Stumps** — in scope now, or weeds/twigs/stones first and stumps later?
3. **Sleep guidance scope** — global `basic_knowledge` (affects all tasks) or
   task-local note?
4. **Save** — reuse `save_new`, or build a dedicated debris-heavy farm save?
5. **Is "sleep" part of success**, or just encouraged behavior with success defined
   purely by debris cleared?

---

## 5. Effort summary

| Part | Effort | New code? |
|------|--------|-----------|
| Task entry (Option A) | Trivial | No (YAML only) |
| Step budget via difficulty | Trivial | No |
| Low-energy sleep guidance | Small | Prompt/string only |
| `go_to_bed()` skill | Medium | Yes (composite skill) |
| True "farm empty" evaluator (Option B) | Medium–large | Yes (evaluator + data source) |
| Dedicated debris save | Small–medium | No code, save asset |

First pass (Steps 1–2) is essentially YAML + one guidance line and exercises the
whole loop. Everything else is opt-in polish.
