# Run analysis: navigation refinements on `20260618_153823_open_complete_spring_task_bundle`

Deep dive into sub-function refinement failures during the **complete_spring_task_bundle** open task. The run bought seeds (step 0), planted all four bundle crops (step 1), then spent most of its time and LLM budget refining **navigation helpers** — not farming logic.

**Run directory:** `agent/runs/20260618_153823_open_complete_spring_task_bundle/`

---

## Executive summary

| What worked | What failed |
|-------------|-------------|
| Buying seeds at Pierre's (after refinements) | Reliable travel between maps/buildings |
| Planting Parsnip, Green Bean, Cauliflower, Potato | Entering farmhouse consistently |
| Sub-function refinement *did* patch obvious bugs | Sleeping to advance days |

**15 sub-function refinements**, ~82k characters of regenerated helper code, **~$4.94** LLM cost (mostly step 1). The dominant failure mode is the model **re-implementing a navigation engine** inside generated skills, fighting observation shape and primitive semantics — not missing crop knowledge.

---

## Run timeline

### Step 0 — `buy_spring_bundle_seeds()`

- **Planning:** one LLM call → 11,471-char program with routing helpers (`travel_one_exit`, `wait_until_time`, `travel_to_seed_shop`, …).
- **Execution:** ~326s wall time; 3 refinements (`wait_until_time`, `travel_one_exit` ×2).
- **Outcome:** `(True, "")` but task not complete (`mismatch: true` in `program_results.jsonl` — expected; only seeds bought).

### Step 1 — `complete_spring_crops_bundle()`

- **Planning:** one LLM call → 23,084-char program (grow, harvest, donate, sleep loop).
- **Execution:** planted all four crops, then stuck in **farmhouse entry → bed → sleep** chain.
- **Refinements:** 12+ on `travel_one_exit`, `spring_move_abs`, `spring_sleep_until_next_day`, `spring_grow_required_crops`.
- **Status when analyzed:** still refining sleep; step not finished in `steps.jsonl`.

### Refinement scorecard

| Skill | Step | Attempts | Trigger themes |
|-------|------|----------|----------------|
| `wait_until_time` | 0 | 1 | Action limit; time not advancing |
| `travel_one_exit` | 0 | 2 | SeedShop not in `exits`; assertion after partial success |
| `travel_one_exit` | 1 | 2 | `FarmHouse` vs `Farmhouse`; building doors on Farm |
| `spring_move_abs` | 1 | 5 | `out_of_bounds`, `warped:Farm`, bed `target_impassable`, BFS still stuck |
| `spring_sleep_until_next_day` | 1 | 4 | Sleep prompt never opens; impassable bed tiles |
| `spring_grow_required_crops` | 1 | 1 | Failed because sleep helper still broken |

---

## Problem 1: `travel_one_exit` — buildings are not exits

### What the LLM generated (step 0, initial)

The first version only scans `exits` and assumes every destination is a **warp tile you step onto**:

```python
def travel_one_exit(target_location):
    """
    Move onto the observed exit tile leading to target_location.
    Parameters:
    - target_location: Name of the map to warp to.
    """
    obs = observe()
    if obs.get("location") == target_location or obs.get("metadata", {}).get("locationname") == target_location:
        return (True, "")
    player_pos = obs.get("position") or obs.get("player", {}).get("position")
    exits = obs.get("exits", [])
    for ex in exits:
        if ex.get("target") == target_location:
            ex_pos = ex.get("position")
            dx = ex_pos[0] - player_pos[0]
            dy = ex_pos[1] - player_pos[1]
            ok, reason = move(dx, dy)
            if ok or (reason and reason.startswith("warped:")):
                obs2 = observe()
                assert obs2.get("location") == target_location or obs2.get("metadata", {}).get("locationname") == target_location
                return (True, "")
            return (False, "failed moving to exit %s: %s" % (target_location, reason))
    log("target exit not found", level="warn", current_location=obs.get("location"), target_location=target_location, exits=exits)
    return (False, "no observed exit to %s" % target_location)
```

### What the observation actually contained

From `program_log.jsonl` when trying to reach SeedShop from Town:

```json
{
  "message": "target exit not found",
  "fields": {
    "current_location": "Town",
    "target_location": "SeedShop",
    "exits": [
      {"target": "BusStop", "position": [-1, 53]},
      {"target": "Mountain", "position": [79, -1]},
      {"target": "Forest", "position": [-1, 89]},
      {"target": "Beach", "position": [53, 110]}
      // ... no SeedShop
    ]
  }
}
```

Pierre's shop is a **building door** (`buildings[].doorPosition`), not a top-level exit warp. The program logged the failure correctly but had no code path for doors.

### How refinement tried to fix it

**Attempt 0 (step 0):** Refiner note:

> `travel_one_exit` failed because `SeedShop` is not listed in Town's top-level `exits`; it appears in the observation under `buildings` with door positions `[43,56]` and `[44,56]`. … Fix by … move to the tile just south of the target building door and interact upward.

The refined function added `buildings` scanning, `interact("up")`, and more assertions.

**Attempt 1 (step 0):** Trigger: `assertion_failed: Assertion failed`

The trace showed the player **did reach SeedShop**, but an assertion fired before return — classic “success in the game, failure in the contract.” The next refinement softened assertions and added hardcoded Town→SeedShop door coordinates.

**Result:** Step 0 eventually opened the shop (`program_log`: `"opened Pierre shop"` with `ShopMenu` and seed prices). Refinement **helped** for SeedShop, but the fix was **brittle** (hardcoded tiles, assertion tuning).

### Same bug on step 1 — Farmhouse

Step 1 called `travel_one_exit("FarmHouse")` from `spring_enter_farmhouse`:

```python
def spring_enter_farmhouse():
    if spring_location() == "FarmHouse":
        return (True, "")
    ok, reason = spring_travel_to_farm()
    if not ok:
        return (False, reason)
    ok, reason = travel_one_exit("FarmHouse")
    if ok and spring_location() == "FarmHouse":
        return (True, "")
    # Manual fallback for the standard farmhouse door.
    for stand in ([64, 16], [64, 15], [65, 16], [63, 16]):
        ok, reason = spring_move_abs(stand[0], stand[1])
        ...
```

Observation at failure (`program_log.jsonl`):

```json
{
  "current_location": "Farm",
  "target_location": "FarmHouse",
  "buildings": [
    {"name": "Farmhouse", "doorPosition": "64, 14"},
  ],
  "last_reason": null
}
```

Two separate mismatches:

1. **Name:** building `Farmhouse` vs target string `FarmHouse`.
2. **Mechanism:** door at `[64,14]` requires stand + interact; not in `exits`.

Refinements added `_canon()` name normalization and more door candidates — but logs still show `"target exit or building door not reached"` with `last_reason: null`, meaning the function exhausted candidates without a clear primitive failure to report.

**Why refinement didn't fully solve it:** Each refine pass patches one location pair (Town→SeedShop, Farm→Farmhouse) with more branches and hardcoded coordinates. The **underlying API** (exits-only mental model) stays wrong; complexity grows without a single authoritative `enter_location(name)` primitive.

---

## Problem 2: `wait_until_time` — expensive waiting

### The task: advance the in-game clock

Step 0 of the spring bundle requires buying seeds at Pierre's, but the agent spawns before the shop opens at 9:00 AM. So the plan needs a `wait_until_time(900)` helper that advances the in-game clock without progressing toward any goal.

The catch is *how* time passes in this harness. The mod **pauses the game during planning** and only **resumes it during action execution** (`needs_pausing` in `env/llm_env.py:427-440`). The in-game clock then ticks at Stardew's fixed real-time rate (≈10 in-game minutes per ~7 real seconds) — it advances *only while an action is running*, and walking does **not** make the clock tick faster. This is the subtlety the model never gets told and has to rediscover by trial and error:

- A `move(dx, dy)` to a far tile keeps the game unpaused while the avatar walks the whole path, so one action call burns many in-game minutes.
- A `move(1, 0)` to an adjacent tile resolves almost instantly, burning almost nothing, and then control returns to Python where the next round-trip costs real time but no *useful* continuous play.

So the efficient strategy is "issue a few long-distance moves," and the inefficient one is "spam single-tile steps" — but nothing in the primitive contract communicates this.

### Initial generated code (step 0)

The model produced the naive single-tile-loop version (full body, docstring trimmed):

```python
def wait_until_time(target_time):
    directions = [(1, 0), (-1, 0), (0, 1), (0, -1)]
    attempts = 0
    last_time = None
    stagnant = 0
    while attempts < 120:
        obs = observe()
        now = game_time_int(obs)
        if now >= target_time:
            return (True, "")
        if now == last_time:
            stagnant += 1
        else:
            stagnant = 0
            last_time = now
        ok, reason = close_any_menu_if_needed()
        if not ok:
            return (False, reason)
        moved = False
        for dx, dy in directions:
            ok, reason = move(dx, dy)
            if ok or (reason and reason.startswith("warped:")):
                moved = True
                break
        attempts += 1
        if not moved:
            return (False, "could not wait by moving")
        if stagnant > 40:
            return (False, "time did not advance while waiting")
    return (False, "wait_until_time exceeded action limit")
```

It tries each of the four cardinal directions in a fixed order, takes the first one that succeeds (or warps), and loops up to 120 times. Because it always tries `(1, 0)` first, in Town it repeatedly walks the avatar east into the same obstacle, gets a `target_impassable` reason, falls through to `(-1, 0)`, steps back west — and oscillates between two tiles forever.

**Failure:** `wait_until_time exceeded action limit`. The step-0 execution trace confirms how bad it was:

- **171 `move` calls** in this step, spanning **~312 seconds (>5 min) of wall-clock**.
- **47 of them (≈27%) returned `target_impassable:unknown`** — the avatar pinned against an obstacle, burning real round-trips but barely any in-game time.
- After all that, the clock had only crawled to **~6:50**, far short of the 9:00 target.

The combination — tiny per-action time gain plus a quarter of all moves wasted on a wall — is exactly the worst case for a real-time-gated clock.

### Refinement

The refiner's note diagnoses the symptom correctly:

> The trace shows `wait_until_time` spent 120+ actions doing single-tile right/left movements, repeatedly hitting an impassable tile, and only reached 6:50 instead of 9:00. The fix is to wait using longer pathfinding moves between known safe town patrol points, which burns much more in-game time per action and avoids oscillating against an obstacle.

The fix grew the helper from ~25 lines to **~140 lines (5.9 KB)**. The key idea is hardcoded **patrol waypoints** per location plus picking the *farthest* one each iteration (to maximize tiles walked per action):

```python
town_patrol_points = [[43, 57], [28, 54], [45, 71], [36, 57]]
seedshop_patrol_points = [[4, 19], [10, 19], [10, 15], [4, 19]]
...
patrol_points = seedshop_patrol_points if loc == "SeedShop" else town_patrol_points
if pos:
    # pick the farthest waypoint so the move covers the most tiles (most time)
    best_target, best_dist = None, -1
    for target in patrol_points:
        if target != pos:
            dist = abs(target[0] - pos[0]) + abs(target[1] - pos[1])
            if dist > best_dist:
                best_dist, best_target = dist, target
    ...
    dx, dy = best_target[0] - pos[0], best_target[1] - pos[1]
    ok, reason = move(dx, dy)
```

It also added per-location routing (`travel_one_exit("Town")` when stranded at the BusStop, `travel_one_exit("BusStop")` when on the Farm), a `passing_out` guard, post-move assertions that location *or* position actually changed, and a fallback to single-tile steps if every waypoint move fails. That extra machinery is what kept it from oscillating: by aiming at a far waypoint it both walks many tiles per action (more in-game time) and avoids re-hitting the same adjacent wall. Step 0 then reached 9:00 and completed the seed purchase.

### Why refinement was costly and fragile

This refinement "worked," but it is a textbook case of the model paying to re-derive a **platform concern**:

1. **It cost a full refine LLM call (~$0.27)** to produce 140 lines of waiting logic — for a mechanic (advance the clock to time T) that the engine could expose as a single primitive.
2. **The fix is location-specific and hardcoded.** The waypoints `[[43, 57], [28, 54], ...]` only exist for Town and SeedShop. Any other map (a mine, the beach, the player's farmhouse) would fall back to the same single-tile oscillation that failed in the first place — the bug is patched per-location, not solved.
3. **It never identifies the real lever.** The note says long moves "burn much more in-game time per action," which is true but for the *wrong reason* — time advances because the game stays unpaused while walking, not because distance itself matters. Since the model's mental model is off, its solution is a coincidental fit rather than a principled one.

### Proposed solution

Waiting should be a harness capability, not generated movement code.

Add a default builtin such as:

```python
def wait_until_time(target_time):
    """Advance game time until target_time without requiring navigation code."""
```

Implementation options:

- Mod-level fast-forward to the requested clock time.
- Or a harness-level action that leaves the game unpaused until `gamestate.time >= target_time`.
- If physical movement is still required, keep the patrol graph in the default skill library where it can be tested once, not regenerated per run.

Also document the pause contract in `stalley_one_shot_v2.md`:

```text
Planning pauses the game. Time advances only while an action is executing.
Short adjacent moves do not meaningfully advance time; use wait_until_time().
```

Refinement guardrail: if a refined waiting helper grows into route logic or patrol waypoints, reject it and force the builtin. This prevents future runs from spending a refine call turning "wait until 9:00" into a location-specific pathfinding problem.

---

## Problem 3: `spring_move_abs` — coordinate systems, warps, and furniture

### Initial generated code (step 1)

A single relative `move(dx, dy)` to absolute coordinates — no map awareness:

```python
def spring_move_abs(target_x, target_y):
    ok, reason = spring_close_menu()
    ...
    dx = target_x - pos[0]
    dy = target_y - pos[1]
    ok, reason = move(dx, dy)
    ...
    if reason and reason.startswith("warped:"):
        return (True, "")
    return (False, "move to [%s,%s] failed: %s" % (target_x, target_y, reason))
```

This version already treats `warped:*` as success — but later refinements **regressed** when wrapping `_move_delta` inconsistently.

### Refinement round 1: outdoor coords inside `FarmHouse`

**Trigger:** `move to [64,17] failed: out_of_bounds`

Player at `[3,11]` in FarmHouse (12×12 map). Caller asked for Farm tile `[64,17]` without leaving the house first. The primitive correctly rejects the target; the program did not understand **per-map coordinate spaces**.

The first refine added an indoor/outdoor map-size check:

```python
if loc == "FarmHouse" and size and (
    target[0] < 0 or target[1] < 0
    or target[0] >= int(size[0]) or target[1] >= int(size[1])
):
    farm_exit = None
    for ex in obs.get("exits", []):
        if ex.get("target") == "Farm":
            farm_exit = ex.get("position")
            break
    if farm_exit is None:
        farm_exit = [3, 12]
    ok, reason = move(farm_exit[0] - pos[0], farm_exit[1] - pos[1])
    if not ok:
        return (False, "could not leave FarmHouse toward Farm before moving to %s: %s" % (target, reason))
```

This fixed the coordinate-space diagnosis but exposed the next problem. The exit move did not return `ok=True`; it returned `warped:Farm`.

### Refinement round 2: warp reported as failure

**Trigger:** `could not leave FarmHouse toward Farm before moving to [64, 17]: warped:Farm`

After stepping on the exit tile, `move` returned `(False, "warped:Farm")` while observation showed the player **on the Farm at [64,15]**. Early refined code treated non-`ok` as failure before checking observation.

**Refinement attempt 1:** `_move_delta` helper — treat location/position change as success even when `ok` is False:

```python
def _move_delta(dx, dy):
    before = observe()
    before_loc = _loc(before)
    before_pos = _pos(before)
    ok, reason = move(int(dx), int(dy))
    after = observe()
    after_loc = _loc(after)
    after_pos = _pos(after)
    changed = (after_loc != before_loc) or (after_pos != before_pos)
    if ok:
        return (True, "")
    if changed:
        return (True, "")   # accepts warped:Farm
    return (False, reason)
```

This is the correct **workaround** for primitive semantics, and it is exactly why this should not live in generated helper code. Every navigation helper now has to rediscover the same rule: an action can report failure while the world state has progressed.

### Refinement round 3: bed tiles are impassable

Sleep logic targets bed tiles directly:

```python
def spring_sleep_until_next_day():
    ...
    candidates = [[9, 8], [10, 8], [9, 7], [10, 7], [8, 8], [11, 8], [9, 9], [10, 9]]
    for tile in candidates:
        ok, reason = spring_move_abs(tile[0], tile[1])
```

**Triggers:**

- `move to [9, 8] failed; … target_impassable:unknown`
- `move to [11, 8] failed; … target_impassable:unknown`
- `could not reach target [11, 8] or an adjacent stand tile; … no known path to [11, 7] from [10, 7]`

Observation exposes bed as `furniture` with `boundingBox` roughly `[9,11) × [8,11)`. Tiles **inside** the box are impassable; valid stand tiles are **adjacent** (e.g. `[10,7]` above the bed).

The next refine changed `spring_move_abs` from "move to the requested tile" into "maybe move to an adjacent stand tile if the requested tile belongs to furniture." In outline:

```python
def _furniture_box_for_target(obs, target):
    for item in obs.get("furniture", []):
        box = item.get("boundingBox")
        if box and box[0] <= target[0] < box[0] + box[2] and box[1] <= target[1] < box[1] + box[3]:
            return box
    return None

box = _furniture_box_for_target(obs, target)
if box:
    stand_targets = [
        [target[0], box[1] - 1],
        [target[0], box[1] + box[3]],
        [box[0] - 1, target[1]],
        [box[0] + box[2], target[1]],
    ]
    for stand in stand_targets:
        ok, reason = spring_move_abs(stand[0], stand[1])
        if ok:
            return (True, "")
```

That moved the failure forward, but not to success. The stand-tile search was still local and did not know how to route around the bed.

### Refinement round 4: generated BFS

Each `spring_move_abs` refine added more machinery:

| Attempt | Code size | What was added |
|---------|-----------|----------------|
| 0 | ~3.9k chars | FarmHouse exit before outdoor targets |
| 1 | ~4.8k chars | `_move_delta` warp-as-progress |
| 2 | ~8.2k chars | Furniture bounding boxes, adjacent stand tiles |
| 3 | ~11.4k chars | BFS `_plan_path` over adjacent tiles |
| 4 | ~11.6k chars | “Near furniture” box detection, more stand candidates |

Excerpt from refined BFS (attempt 3):

```python
def _plan_path(obs, start, goal, extra_blocked):
    start = [int(start[0]), int(start[1])]
    goal = [int(goal[0]), int(goal[1])]
    ...
    while head < len(q) and len(parent) < 2000:
        cur = q[head]
        for nb in _adjacent_tiles(cur):
            if not _allowed_tile(obs, nb, extra_blocked):
                continue
            ...
```

The generated pathfinder got the avatar near the bed, but the parent task still failed. Movement was no longer the only problem: sleep needs a specific game interaction contract. The pathfinder can reach `[9,7]` or `[10,7]`; it cannot know whether to step into the bed, interact with it, wait for a prompt, or choose the correct confirmation option.

### Proposed solution

Navigation should be centralized in tested builtins:

| Primitive | Responsibility |
|-----------|----------------|
| `move_to_absolute_tile(x, y)` | Per-map coordinates, pathfinding, warp-as-success, furniture-aware adjacent stands |
| `enter_location(name)` | Canonical name matching, `buildings[].doorPosition`, stand tile + door interaction |
| `leave_location()` / `travel_to(name)` | Multi-hop routing through exits and enterables |

The generated program should call these primitives:

```python
ok, reason = move_to_absolute_tile(64, 17)
ok, reason = enter_location("FarmHouse")
```

It should not emit `_plan_path`, BFS queues, or building-door heuristics. A refinement guardrail can reject refined code containing pathfinder patterns (`_plan_path`, `deque`, `parent`, `visited`) and tell the model to call the builtin instead.

---

## Problem 4: Sleep chain — dependency avalanche

### Grow loop depends on sleep

```python
def spring_grow_required_crops():
    ...
    for _ in range(24):
        counts = spring_counts_by_name()
        if all(counts.get(c, 0) >= 1 for c in required):
            return (True, "")
        ok, reason = spring_water_and_harvest_assigned(assignments)
        ...
        ok, reason = spring_sleep_until_next_day()
        if not ok:
            return (False, reason)
```

Planting already succeeded (`program_log.jsonl`):

```
planted bundle crop: Parsnip at [64,18]
planted bundle crop: Green Bean at [65,18]
planted bundle crop: Cauliflower at [66,18]
planted bundle crop: Potato at [67,18]
```

The daily loop never meaningfully progresses — **blocked on sleep** before watering/harvesting can matter.

### Initial generated sleep helper

The first version mixed three uncertain behaviors: move onto bed-ish coordinates, interact in every direction, then choose option 1:

```python
candidates = [[9, 8], [10, 8], [9, 7], [10, 7], [8, 8], [11, 8], [9, 9], [10, 9]]
opened_prompt = False
for tile in candidates:
    ok, reason = spring_move_abs(tile[0], tile[1])
    obs = observe()
    mt = obs.get("current_menu", {}).get("type") or obs.get("currentmenudata", {}).get("type")
    if mt and mt != "No Menu":
        opened_prompt = True
        break
    for direction in ["up", "left", "right", "down"]:
        ok2, reason2 = interact(direction)
        ...
if not opened_prompt:
    return (False, "could not open sleep prompt")
ok, reason = choose_option(1, 0)
```

That failed for two different reasons:

1. Several target tiles were inside the bed and therefore impassable.
2. Even when adjacent tiles were reached, the helper had no confirmed "open sleep prompt" protocol.

### Refinement rounds

| Attempt | Failure | What changed |
|---------|---------|--------------|
| 0 | `could not open sleep prompt` | Use bed `boundingBox`, more stand positions, step/interact attempts |
| 1 | `location=FarmHouse position=[9,7] ... target_impassable:unknown` | Route around bed to foot/side tiles like `[10,11]` and `[9,11]` |
| 2 | `location=FarmHouse position=[8,10] ... target_impassable:unknown` | Try `choose_option(0, 0)` before option 1; add more step-into-bed candidates |
| 3 | `location=FarmHouse position=[10,7] ... no sleep prompt from interactions` | Attempt budget exhausted |

Attempt 2 is illustrative. It had grown to a full state machine:

```python
def _confirm_sleep(start_obs):
    for _ in range(60):
        obs = observe()
        if _advanced(start_obs, obs):
            return (True, "")
        mt = _menu_type(obs)
        if mt and mt != "No Menu":
            ok, reason = choose_option(0, 0)
            for _poll in range(20):
                if _advanced(start_obs, observe()):
                    return (True, "")
            if _menu_type(observe()) and _menu_type(observe()) != "No Menu":
                ok1, reason1 = choose_option(1, 0)
                ...
            return (False, "sleep prompt closed or did not advance day: %s" % last_reason)
```

And it paired that with manual routing around the bed:

```python
attempts = [
    ([8, 10], ["right", "up", "down"], [1, 0]),
    ([8, 9], ["right", "down", "up"], [1, 0]),
    ([9, 11], ["up", "right", "left"], [0, -1]),
    ([10, 11], ["up", "left", "right"], [0, -1]),
    ([9, 7], ["down", "right", "left"], [0, 1]),
    ([10, 7], ["down", "left", "right"], [0, 1]),
]
```

This is not a sleep helper anymore; it is an untested bed-navigation controller generated inside one task. It still ended at `[10,7]` with no menu.

### Parent refinement made the avalanche worse

After sleep exhausted its attempt budget, refinement moved up to `spring_grow_required_crops`. That parent could not fix the underlying bed primitive, so it copied a new manual sleep routine into the grow helper and added fallback crop assignments:

```python
seed_specs = [
    ("Parsnip Seeds", "Parsnip", [64, 18]),
    ("Bean Starter", "Green Bean", [65, 18]),
    ("Cauliflower Seeds", "Cauliflower", [66, 18]),
    ("Potato Seeds", "Potato", [67, 18]),
]
...
if counts.get(seed_name, 0) >= 1:
    ok, result = spring_prepare_and_plant(seed_name, crop_name, used_positions)
    assignments[crop_name] = result
else:
    assignments[crop_name] = fallback_pos
    used_positions.append(fallback_pos)
...
ok, reason = _manual_sleep_until_next_day()
```

The fallback assignment is reasonable recovery from partial progress: seeds were gone because they were already planted at `[64,18]` through `[67,18]`. But embedding `_manual_sleep_until_next_day()` in the parent duplicated the failed child logic and made the generated code larger without creating a new capability.

### Proposed solution

Sleep needs a single builtin:

```python
def sleep_until_next_day():
    """Enter/locate farmhouse bed, open the sleep prompt, confirm, and wait for day advance."""
```

That builtin should own:

- Bed detection from furniture bounding boxes.
- Valid stand/entry tiles for the bed.
- Whether sleep opens by stepping, interacting, or both.
- Confirmation option index.
- Fade/save/morning menu polling until day/season/year advances.

Observation can make this much easier by exposing a sleep affordance:

```json
{
  "sleep_spots": [
    {
      "furniture": "Bed",
      "stand_tiles": [[9, 7], [10, 7], [8, 10]],
      "entry_tiles": [[9, 8], [10, 8]],
      "confirm_option": 0
    }
  ]
}
```

Refinement guardrails:

- Cap attempts per skill at 2 for platform gaps like sleep.
- When a child skill is exhausted, do not let the parent inline a larger copy of that child. Fail with a reason like `missing_builtin:sleep_until_next_day`.
- Include caller context in the refine prompt, so `target_impassable` inside sleep is diagnosed as "sleep affordance missing," not just "movement failed."

---

## Problem 5: Primitive and observation gaps (cross-cutting)

These appear in every refined helper:

### Gap A: `move` can fail and still change the world

`move()` uses `_parse_move_response`; warps can return `(False, "warped:Farm")`. Generated code must special-case this; refinements repeatedly re-discover the pattern.

The initial and refined helpers had to carry checks like:

```python
ok, reason = move(dx, dy)
if ok or (reason and reason.startswith("warped:")):
    obs2 = observe()
    assert obs2.get("location") == target_location
    return (True, "")
```

Later, the safer pattern compared observations before and after:

```python
before = observe()
ok, reason = move(dx, dy)
after = observe()
changed = _loc(after) != _loc(before) or _pos(after) != _pos(before)
if ok or changed:
    return (True, "")
return (False, reason)
```

This should be platform behavior. Generated skills should not need to know that a warp may be encoded as a failure reason.

`use()` / `interact()` use `_parse_action_response` — **anything except `busy:` is success**, even when the game only shows a HUD warning.

### Gap B: action success is not task success

Planting handled this well by checking inventory consumption:

```python
before_seed = spring_counts_by_name().get(seed_name, 0)
ok, reason = spring_use_named_item(seed_name, stand_x, stand_y, "down")
after_seed = spring_counts_by_name().get(seed_name, 0)
if ok and after_seed < before_seed:
    ...
```

Watering did not get the same verification. The generated code treats a successful `use("down")` as enough, but the observation already has crop fields like `crops[].iswatered`. The next failure after sleep would likely be false-positive watering or harvesting.

### Gap C: observation shape forces model-side joins

| Need | Available | Gap |
|------|-----------|-----|
| Enter Pierre's | `buildings[].doorPosition` | Not in `exits`; name ≠ map name |
| Enter farmhouse | `buildings`: `Farmhouse` door `64,14` | Target string `FarmHouse` |
| Stand near bed | `furniture[].boundingBox` | No “sleep interact tile” hint |
| Verify watering | `crops[].iswatered` | Not checked in generated code |
| Shop hours | `time` / `gamestate` | Model waits by walking |

Each helper had to reverse-engineer what kind of affordance it was looking at. For example, `travel_one_exit("FarmHouse")` got:

```json
{
  "current_location": "Farm",
  "target_location": "FarmHouse",
  "buildings": [
    {"name": "Farmhouse", "doorPosition": "64, 14"}
  ],
  "last_reason": null
}
```

The data is there, but not in a planner-friendly shape. The generated code had to normalize `FarmHouse` vs `Farmhouse`, parse `"64, 14"`, derive a stand tile, choose an interaction direction, and then infer whether the interaction succeeded.

### Gap D: assertions convert recoverable state into refinement churn

Early `travel_one_exit` used:

```python
assert obs2.get("location") == target_location
```

Assertion failures triggered refinement with trigger `assertion_failed: Assertion failed` — expensive LLM round-trip for a check that should be `(False, "still in Town")`.

The same pattern appears throughout the generated code:

```python
assert _menu_type(obs) == "No Menu"
assert _loc(obs_after) == "FarmHouse"
assert _advanced(before_sleep, observe())
```

Assertions are useful during harness development, but in generated task skills they are too blunt: they erase context and bypass local fallback logic.

### Gap E: simple helper registration

`register_skill_from_code` skips defs with `skill_code.count('(') < 2` ("no functionality"). That can drop valid tiny helpers like:

```python
def spring_required_crop_names():
    return ["Parsnip", "Green Bean", "Cauliflower", "Potato"]
```

This was not the main blocker in this run, but it is the same pattern: generated code shape is being constrained by an implementation heuristic rather than by Python validity.

### Proposed solution

Fix the platform contracts first:

1. Return structured action results:

```python
{
    "ok": True,
    "reason": "",
    "moved": True,
    "warped_to": "Farm",
    "location_before": "FarmHouse",
    "location_after": "Farm",
    "position_after": [64, 15],
}
```

2. Add navigation affordances to observation:

```json
{
  "enterables": [
    {
      "canonical_name": "FarmHouse",
      "display_name": "Farmhouse",
      "door_tile": [64, 14],
      "stand_tile": [64, 15],
      "interaction": "up",
      "map_name": "FarmHouse"
    }
  ]
}
```

3. Normalize names at the observation boundary (`Farmhouse` -> `FarmHouse`) instead of requiring every generated helper to implement `_canon()`.

4. Replace generated assertions with return-style checks in the refinement prompt:

```python
if _loc(obs_after) != target_location:
    return (False, "expected %s but reached %s at %s" % (target_location, _loc(obs_after), _pos(obs_after)))
```

5. Register syntactically valid `def` bodies regardless of paren count. If a helper has no external action calls, it can still be a useful constant or pure function.

6. Add verification helpers for farming:

```python
def water_crop_at(tile):
    before = observe_crop(tile)
    ok, reason = use_tool_at("Watering Can", tile)
    after = observe_crop(tile)
    if not after or not after.get("iswatered"):
        return (False, "watering not verified at %s: %s" % (tile, reason))
    return (True, "")
```

7. Log refinement cost per skill in `subfunction_refinements.jsonl`, and auto-skip refinement when a trigger matches a known platform gap (`no observed exit` but target is in `buildings`, sleep prompt missing, `warped:*` reported as failure).

---

## Refinement economics

From `usage.jsonl` (13 LLM calls):

| | Cost |
|--|------|
| Step 0 (planning + 3 refines) | ~$1.30 |
| Step 1 (planning + 9+ refines) | ~$3.64 |
| **Total** | **~$4.94** |

Refined code in `subfunction_refinements.jsonl`: **~82,042 characters** across 15 entries — mostly navigation.

**Pattern:** One planning call produces a 23k-char program; refinements **inflate helpers** (`spring_move_abs` from ~30 lines → full BFS) instead of replacing them with builtins.

---

## What sub-function refinement did well

1. **Localized failures** — step 0 didn't re-plan the entire buy program; only `travel_one_exit` / `wait_until_time` were refined.
2. **Correct diagnoses in refine notes** — building doors, name casing, warp semantics, bed bounding boxes were accurately identified in `note` fields.
3. **Step 0 completion** — after refinements, seeds were bought and shop opened.
4. **Planting** — step 1 entry logic worked without refinement on plant helpers.

Refinement **works as a debugger** when the fix is a small logic patch. It **scales poorly** when the missing capability is “navigate the game world.”

---

## Related files

| File | Role |
|------|------|
| `agent/runs/20260618_153823_open_complete_spring_task_bundle/planning.jsonl` | Full generated programs |
| `agent/runs/20260618_153823_open_complete_spring_task_bundle/subfunction_refinements.jsonl` | Refined helper source + notes |
| `agent/runs/20260618_153823_open_complete_spring_task_bundle/program_log.jsonl` | Runtime `log()` from programs |
| `agent/runs/20260618_153823_open_complete_spring_task_bundle/usage.jsonl` | LLM cost per call |
| `agent/stardojo/environment/skill_registry.py` | Registration, `_wrap_refinable`, execution namespace |
| `env/actions.py` | Primitive `(ok, reason)` parsing |
| `docs/subfunction-refinement-plan.md` | Refinement architecture (Option A) |
