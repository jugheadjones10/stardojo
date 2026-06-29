# Sub-function refinement walkthrough: `20260618_224123_open_complete_spring_task_bundle`

Run directory: `agent/runs/20260618_224123_open_complete_spring_task_bundle/`

This run is a useful stress test for refine-on-failure. The top-level plan made real progress:

- Step 0 bought the four Spring Crops bundle seeds.
- Step 1 planted and watered the crops.
- Step 2 watered the planted crops again.
- Step 3 tried to grow, harvest, and donate them, but spent most of the run refining helper functions.

The run recorded **21 sub-function refinements**:

| Step | Refinements | Outcome |
|---:|---:|---|
| 0 | 2 | Effective; step returned success. |
| 1 | 1 | Effective; step returned success. |
| 2 | 0 | No sub-function refinement. |
| 3 | 18 | Partly effective locally, but the run never completed and ended with an observation error: `the JSON object must be str, bytes or bytearray, not NoneType`. |

Total model usage for the run was about **1.64M tokens** and **$11.79**. Most of that was spent after step 3 started refining navigation and crop-growth helpers repeatedly.

---

## Step 0: Buy required Spring bundle seeds

Entry action: `buy_required_spring_bundle_seeds()`

Step result: success. The refinements fixed two real defects in the generated helper layer.

### Refinement 0.1: `wait_until_time_at_least`

Trigger: `time did not reach target`

The original function paced one tile at a time and stopped after 80 iterations:

```python
for step in range(80):
    obs = observe()
    t = int(obs.get("gamestate", {}).get("time", 0))
    if t >= target_time:
        return (True, "")
    ok, reason = move(1, 0)
    if not ok:
        ok2, reason2 = move(-1, 0)
        ...
return (False, "time did not reach target")
```

The refinement changed the wait strategy from short local oscillation to long, bounded pacing between anchors near Pierre's door:

```python
# Build two pacing anchors. In Town, use the current tile and the tile below
# Pierre's door; this both passes time and leaves us near the shop afterward.
anchor_a = [int(pos[0]), int(pos[1])]
anchor_b = None
if loc == "Town":
    for b in obs.get("buildings", []):
        if b.get("name") == "SeedShop":
            parts = b.get("doorPosition", "").split(",")
            ...
            anchor_b = [door_x, door_y + 1]
```

Why it changed: the trace showed that 80 single-tile moves advanced the clock only from 6:20 to 6:50. The helper needed to keep the game unpaused longer per action and also end near the shop.

Effectiveness: effective. Step 0 continued past the wait and later bought the seeds. It was still a harness smell: generated code had to infer the time-passing mechanics from failure.

Harness prevention: expose a primitive like `wait_until_time(target_time, location_hint=None)` or document the timing contract directly in the action set. The agent should not synthesize pacing loops to advance the clock.

### Refinement 0.2: `enter_building_by_name`

Trigger: `building not found: SeedShop`

The original helper only searched the current map's `buildings` list, so after a door interaction succeeded and the player was already inside `SeedShop`, it looked for an exterior `SeedShop` building from inside the shop and failed:

```python
buildings = obs.get("buildings", [])
building = None
for b in buildings:
    if b.get("name") == building_name:
        building = b
        break
if building is None:
    return (False, "building not found: " + building_name)
```

The refinement made entry idempotent:

```python
# Critical idempotence fix: if the previous interaction already placed us
# inside the requested building/location, this sub-task is complete.
if loc_before == building_name:
    for fade_wait in range(12):
        obs_fade = observe()
        loc_fade = _loc(obs_fade)
        assert loc_fade == building_name
        if not _is_fading(obs_fade):
            return (True, "")
```

Why it changed: the previous attempt likely succeeded in the game but failed in code because success verification was not idempotent.

Effectiveness: effective for `SeedShop`; the step completed. The refinement also introduced a useful pattern: after any warp/interior transition, first check whether the target state is already true.

Harness prevention: normalize building entry behind a primitive such as `enter_building("SeedShop")` that handles exterior door lookup, fade wait, current-location idempotence, and canonical names. Generated plans should not reimplement door semantics.

---

## Step 1: Plant and water Spring bundle seeds

Entry action: `plant_and_water_spring_bundle_seeds()`

Step result: success. One refinement fixed a trellis/crop-tile navigation assumption.

### Refinement 1.1: `spring_bundle_go_to_absolute_tile`

Trigger: `target_impassable:HoeDirt`

The original helper assumed the requested absolute tile was always a valid standing tile:

```python
dx = int(x) - int(pos[0])
dy = int(y) - int(pos[1])
ok, reason = move(dx, dy)
if not ok:
    return (False, str(reason))
...
assert pos_after and int(pos_after[0]) == int(x) and int(pos_after[1]) == int(y)
```

The refinement added crop/HoeDirt detection and accepted an adjacent position when the target tile was already occupied:

```python
target_is_crop_tile = _target_has_crop_or_hoedirt(obs_fail, target_x, target_y) or ("HoeDirt" in str(last_reason))
# [62,18] is already a Bean Starter/HoeDirt tile. It is impossible and unnecessary to stand on
# a trellis crop; if we are adjacent, we are positioned as close as the game allows.
if target_is_crop_tile and _adjacent_to_target(pos_fail):
    log("absolute target occupied by crop/HoeDirt; staying adjacent", ...)
    assert _adjacent_to_target(pos_fail)
    return (True, "")
```

Why it changed: the Bean Starter was planted at `[62,18]`, and trellis crop tiles cannot be walked onto. The caller did not actually need to occupy the crop tile; it needed a usable interaction position.

Effectiveness: effective for step 1. Planting/watering completed. However, this fix later caused ambiguity because some callers expected "go to exact stand tile", while this helper sometimes returned success from an adjacent proxy tile.

Harness prevention: split movement primitives by intent:

- `move_to_stand_tile(x, y)` must end exactly on the target.
- `move_adjacent_to_interactable(x, y)` may choose a proxy adjacent tile and should return the actual stand tile and direction.

Returning only `(True, "")` loses the distinction and creates downstream assertion failures.

---

## Step 2: Water all Spring bundle crops today

Entry action: `water_all_spring_bundle_crops_today()`

No sub-function refinements were recorded. The step returned success but still had `mismatch: true`, meaning task completion was not expected yet because crops still needed more growth days and donation.

Harness prevention: none specific for this step. The relevant prevention is broader: crop watering should use a harness-level crop interaction API that selects reachable stand tiles and verifies crop state after use.

---

## Step 3: Grow, harvest, and donate

Entry action: `complete_spring_crops_bundle_from_current_state()`

Step 3 is where the run drifted from task execution into helper debugging. It had 18 refinements across 7 helpers.

### Refinement 3.1: `spring_bundle_have_all_produce`

Trigger: `Parsnip, Green Bean, Cauliflower, Potato`

The original helper was only an inventory gate:

```python
counts = spring_bundle_required_produce_counts()
missing = [name for name, count in counts.items() if count < 1]
return (len(missing) == 0, ", ".join(missing))
```

The refinement changed it into an active grow/harvest/sleep loop:

```python
# Try harvesting first, because mature crops may no longer need water and should be
# collected before sleeping another day.
ok, reason = spring_bundle_harvest_available_crops()
if not ok:
    return (False, "harvest attempt failed: " + str(reason))
...
ok, reason = spring_bundle_sleep_until_next_morning()
if not ok:
    return (False, "could not sleep safely while waiting for crops: " + str(reason))
```

Why it changed: the function name read like a predicate, but the parent used it as a progress gate before donation. The refiner tried to make it complete the missing work instead of simply returning false.

Effectiveness: mixed. It moved the run forward into growth-day behavior, but it overloaded a predicate with side effects. Later logs show misleading "harvested" results even when inventory counts remained zero.

Harness prevention: enforce function roles in the prompt/schema. A `have_*` helper should remain a pure predicate. The planner should generate an explicit `grow_until_have_all_produce()` action instead of letting the refiner mutate predicate semantics.

### Refinement 3.2: `spring_bundle_try_harvest_crop`

Trigger: `not harvested yet: Parsnip Seeds /`

The original helper treated an immature crop as a failed harvest:

```python
for direction, stand_x, stand_y in attempts:
    ok, reason = spring_bundle_go_to_absolute_tile(stand_x, stand_y)
    ...
return (False, "not harvested yet: " + str(seed_name) + " / " + str(last_reason))
```

The refinement added crop phase checks and made immature crops a non-failure:

```python
current_phase = fresh_crop.get("current_phase")
needed_phase = mature_phase_min.get(seed_name)
if current_phase is not None and needed_phase is not None and int(current_phase) < needed_phase:
    log("spring bundle crop not mature; harvest skipped without failure", ...)
    # This is not a failed harvest action; the growth loop will water/sleep and try again later.
    return (True, "")
```

Why it changed: crops at phase 0 were planted and watered, not harvestable. A failed harvest should mean "I tried and could not harvest a mature crop", not "the crop is still growing".

Effectiveness: locally useful but semantically leaky. It prevented premature failures, but because the caller recorded `ok=True` as `"harvested"`, logs later claimed immature crops were harvested while produce counts remained zero.

Harness prevention: use richer return values or typed statuses. For crop operations, return `{"status": "immature" | "harvested" | "missing" | "failed"}` instead of bool-only success. The bool contract collapses "nothing to do yet" and "done" into the same value.

### Refinement 3.3: `enter_building_by_name`

Trigger: `too late to enter building safely`

The existing safety check rejected all building entry after 18:00, including entering the farmhouse to sleep:

```python
if time_now >= 1800:
    return (False, "too late to enter building safely")
```

The refinement special-cased the farmhouse:

```python
# The previous implementation failed here at 20:30 for Farmhouse. That is exactly
# when entering the Farmhouse is necessary and safe so the sleep helper can continue.
if time_now >= 1800 and building_name != "Farmhouse":
    return (False, "too late to enter non-home building safely")
```

Why it changed: late-day safety should prevent risky errands, not block the required path to bed.

Effectiveness: partly effective. It removed the bad refusal, but later refinements still had to fix `Farmhouse`/`FarmHouse` name mismatches and door entry handling.

Harness prevention: provide a task-independent `go_home_and_sleep()` primitive, or at least mark home/farmhouse as an allowed late-night destination in the action contract. Safety rules should be centralized, not rediscovered in every generated helper.

### Refinement 3.4: `spring_bundle_go_to_absolute_tile`

Trigger: `assertion_failed: Assertion failed`

The movement helper had treated farmhouse exterior tiles like normal walk targets and asserted that it remained in the same map. The refinement added a farmhouse-footprint special case:

```python
if target_is_farmhouse_tile:
    stand_x = door_x
    stand_y = door_y + 1
    log("target is Farmhouse footprint/door tile; entering Farmhouse instead", ...)
    ok_stand, stand_reason = _move_stepwise_to(stand_x, stand_y, 40)
    ...
    ok_interact, interact_reason = interact("up")
    # Even if interact reports no_response, the warp may still happen, so verify.
    for _ in range(12):
        obs_after = observe()
        after_loc = _obs_loc(obs_after)
        if after_loc == "Farmhouse":
            assert current_location_name() == "Farmhouse"
            return (True, "")
```

Why it changed: the intended effect of moving to/near the farmhouse door is a location transition, not occupying the door tile.

Effectiveness: ineffective at first because it still used the wrong canonical location string. The game reports `FarmHouse`, while the code checked `Farmhouse`.

Harness prevention: canonicalize locations at the environment boundary. The observation layer should expose stable IDs such as `farm_house`, with display labels separate from IDs. Prompting the model to normalize strings after failures is too late.

### Refinement 3.5: `spring_bundle_go_to_absolute_tile`

Trigger: `Farmhouse interaction did not enter`

The prior refinement actually entered the house, but failed verification because of the location spelling. The next refinement normalized location names:

```python
def _norm_loc(loc):
    if loc is None:
        return ""
    return str(loc).replace(" ", "").lower()
```

It also documented the intended success state:

```python
"""
If the requested Farm tile is part of the Farmhouse footprint/door, enter the
FarmHouse instead and treat being inside it as success.
"""
```

Why it changed: the environment uses both `Farmhouse` in building metadata and `FarmHouse` for the map location.

Effectiveness: locally effective. Logs show the player did reach `FarmHouse` and later woke up after sleeping. But normalizing inside one movement helper did not fix every other helper that compared raw names.

Harness prevention: same as above, but stronger: all observations and helper APIs should use canonical IDs. Also add a `same_location(a, b)` utility to the generated namespace if raw game names must remain visible.

### Refinement 3.6: `enter_building_by_name`

Trigger: `could not enter Farmhouse: did not reach intended stand tile`

The function was still failing after a successful door interaction because it did not treat `Farmhouse` and `FarmHouse` as equivalent. The refinement added normalization and idempotence:

```python
def _norm(value):
    if value is None:
        return ""
    return str(value).replace(" ", "").replace("_", "").lower()
...
assert _location_is_target(_obs_loc(observe()), target_norm)
return (True, "")
```

Why it changed: the failure was not that the game did not enter the house. The failure was postcondition checking against a non-canonical name.

Effectiveness: partly effective. It fixed this class of false negative, but the run kept hitting the same canonicalization issue in other functions.

Harness prevention: make postcondition helpers available as primitives: `is_current_location("Farmhouse")` should perform canonical matching. The harness can also reject generated code that directly compares known unstable location aliases.

### Refinement 3.7: `spring_bundle_sleep_until_next_morning`

Trigger: `assertion_failed: Assertion failed`

The sleep helper had already advanced to morning, but it continued to reason from stale expectations. The refinement made morning idempotent:

```python
# If the previous attempt already completed the overnight transition, do not sleep
# another day. This is exactly the live failed state: FarmHouse, bed tile, 7:50 AM.
if _already_safe_morning(start_obs):
    log("already in farmhouse on early morning after prior sleep; treating sleep complete", ...)
    return (True, "")
```

Why it changed: a previous partial attempt successfully slept. Retrying the helper should detect the achieved state rather than trying to sleep again or navigate using yesterday's assumptions.

Effectiveness: effective for recovery. Later logs show `woke up after sleeping` and day advancement.

Harness prevention: snapshots for refinement retries should include the parent goal state and detected side effects from the failed attempt. The refiner prompt should explicitly ask "did the failed function already accomplish its goal before failing?"

### Refinement 3.8: `spring_bundle_go_to_absolute_tile`

Trigger: `blocked before target: menu_open`

The movement helper treated any menu as a navigation failure. In the farmhouse, stepping into bed opened the sleep prompt before reaching the exact target tile.

The refinement recognized that the open sleep prompt satisfied the movement intent:

```python
if _is_sleep_prompt(start):
    if start_pos == target or _bed_related_target(start, target[0], target[1]) or _bed_related_target(start, start_pos[0], start_pos[1]):
        log("movement satisfied by opened sleep prompt", ...)
        return (True, "")
```

Why it changed: the desired effect was to trigger the sleep prompt. Reaching an exact coordinate was only a means to that effect.

Effectiveness: effective for sleep navigation. The log later contains `movement satisfied by opened sleep prompt` followed by `woke up after sleeping`.

Harness prevention: action helpers should be goal-effect driven. For bed interaction, expose `open_sleep_prompt()` and `confirm_sleep()`, not coordinate navigation into furniture.

### Refinement 3.9: `spring_bundle_navigate_to_farm`

Trigger: `unexpected location while navigating to farm: FarmHouse`

The navigation helper recognized `Farmhouse` but not the observed `FarmHouse`. The refinement added normalization and explicit support for leaving the house:

```python
def spring_bundle_navigate_to_farm():
    """
    Navigate from common Spring Crops bundle locations to the Farm, including leaving the FarmHouse.
    Parameters:
    - None: This function takes no parameters.
    """
    def _norm(name):
        if name is None:
            return ""
        return str(name).replace(" ", "").replace("_", "").lower()
```

Why it changed: after sleeping, the player wakes in `FarmHouse` and must leave to continue watering/harvesting.

Effectiveness: effective locally. Logs show `spring_bundle_navigate_to_farm reached Farm`.

Harness prevention: do not make generated code implement map graph traversal from raw observations. Provide `go_to_location("Farm")` with canonicalization, exits, doors, fades, and location aliases handled centrally.

### Refinement 3.10: `spring_bundle_go_to_absolute_tile`

Trigger: `could not reach target within step limit`

The helper again tried to walk onto the Bean Starter tile. This refinement stopped immediately on explicit impassability:

```python
# If the engine explicitly reports the target as impassable, stop immediately
# so higher-level callers can try a different adjacent stand tile.
if "target_impassable" in last_reason:
    return (False, "blocked before target: " + last_reason)
```

Why it changed: continuing to path around after an explicit `target_impassable:HoeDirt` wastes actions and usually causes oscillation.

Effectiveness: limited. It failed faster, but still forced another refinement because the caller wanted a usable adjacent tile rather than a hard failure.

Harness prevention: primitive failure reasons should be machine-readable. Instead of a string like `target_impassable:HoeDirt`, return structured data: target tile, blocking object, whether adjacent interaction is possible, and suggested reachable stand tiles.

### Refinement 3.11: `spring_bundle_go_to_absolute_tile`

Trigger: `target occupied by planted crop: Bean Starter`

The refinement made planted crop targets first-class interaction targets:

```python
target_crop = crops.get(target_key)
# If the target is a planted crop, it is not a valid standing tile. For this task,
# crop tiles are often useful interaction targets, so route to an adjacent tile.
if target_crop is not None:
    candidate_goals = [
        [target_x, target_y + 1],
        [target_x, target_y - 1],
        [target_x - 1, target_y],
        [target_x + 1, target_y],
    ]
    ...
    if abs(start_pos[0] - target_x) + abs(start_pos[1] - target_y) == 1:
        return (True, "")
```

Why it changed: crop tiles are invalid stand tiles but valid target tiles for watering/harvesting.

Effectiveness: partly effective. It enabled progress around the Bean Starter, but because the return value did not include the chosen stand tile/direction, callers could still assume the wrong geometry.

Harness prevention: make interaction planning return `(stand_x, stand_y, direction)` explicitly. A generic movement function should not hide proxy-target behavior behind a boolean.

### Refinement 3.12: `spring_bundle_water_crop_at`

Trigger: `assertion_failed: Assertion failed`

The watering helper called the movement helper for a candidate stand tile. But because movement could now return success from an adjacent proxy, the watering helper's exact-position assertion failed.

The refinement verified the actual stand tile before using the watering can:

```python
# Critical fix: movement to a planted crop tile can return True while routing adjacent.
# That is useful for other actions, but watering requires knowing the exact direction
# from the actual standing tile. If not exactly at the intended stand tile, skip it.
if int(pos[0]) != int(stand_x) or int(pos[1]) != int(stand_y):
    last_reason = "stand tile not reached exactly; actual=" + str(pos) + " intended=" + str([stand_x, stand_y])
    log("skipping watering attempt from unexpected stand tile", ...)
```

Why it changed: watering direction depends on the actual player tile, not the helper's intended tile.

Effectiveness: effective. Later logs show `verified spring bundle crop watered` for multiple crops.

Harness prevention: the harness should make "actual outcome" part of every movement result. A boolean success is not enough for any caller that needs spatial follow-up.

### Refinement 3.13: `spring_bundle_navigate_to_farm`

Trigger: `busy while navigating to farm`

The helper returned failure when the watering-can animation was still active, even though the player was already on the Farm. The refinement checked goal completion before treating `using_tool` as blocking:

```python
def _hard_busy(obs):
    # Tool animation is intentionally excluded here. If we are already on Farm,
    # navigation is complete even while the watering-can animation is finishing.
    event_state = obs.get("event_state", {}) or {}
    game_state = obs.get("gamestate", {}) or {}
    return bool(
        event_state.get("passing_out") or game_state.get("passingout") or
        event_state.get("fade_to_black") or game_state.get("fadetoblack") or
        event_state.get("event_up") or game_state.get("eventup")
    )
```

Why it changed: `using_tool` blocks issuing another action, but it does not invalidate a completed navigation goal.

Effectiveness: effective locally. Logs show `spring_bundle_navigate_to_farm already on Farm` even with `using_tool: True`.

Harness prevention: distinguish "hard busy" states that prevent observing/goal checking from "action busy" states that only delay the next action. Generated code currently has to guess which busy states matter.

### Refinement 3.14: `spring_bundle_go_to_absolute_tile`

Trigger: `stuck while moving to target`

The helper oscillated horizontally when the target differed only in Y. The refinement made movement candidate ordering include vertical moves toward the target:

```python
# Build candidate cardinal steps. The prior failure oscillated horizontally
# even though only Y differed, so explicitly include vertical movement toward
# the target whenever dy != 0.
candidates = []
if dy < 0:
    candidates.append((0, -1))
elif dy > 0:
    candidates.append((0, 1))
if dx < 0:
    candidates.append((-1, 0))
elif dx > 0:
    candidates.append((1, 0))
```

Why it changed: greedy movement was choosing detours that did not reduce the remaining distance along the needed axis.

Effectiveness: partial. It fixed one obvious bug, but later pathfinding still failed around crop rows and debris.

Harness prevention: use a real pathfinding service over the observed local map. The agent should not hand-roll greedy movement in generated code.

### Refinement 3.15: `spring_bundle_sleep_until_next_morning`

Trigger: `assertion_failed: Assertion failed`

The helper asserted immediately after selecting "Yes" on the sleep prompt. The refinement treated sleep as asynchronous and waited through fade/save/menu states:

```python
def _choose_sleep_yes_and_wait(before_day, before_season, before_year):
    """
    Confirm the open sleep prompt, then poll through Stardew's asynchronous
    fade/save/end-of-day processing. The previous helper failed because it
    asserted the day changed immediately after choose_option.
    """
    saw_sleep_prompt = False
    for attempt in range(8):
        obs = observe()
        if _advanced_to_morning(obs, before_day, before_season, before_year):
            assert _advanced_to_morning(obs, before_day, before_season, before_year)
            return (True, "")
```

Why it changed: `choose_option` starts an asynchronous sequence; the next observation may still be a sleep/save/transition menu.

Effectiveness: effective when the game responded normally. Later logs show the helper successfully woke the player the next morning.

Harness prevention: provide blocking primitives for multi-frame game transitions, such as `confirm_sleep_and_wait_for_morning()`. Assertions immediately after asynchronous actions are a recurring false-failure source.

### Refinement 3.16: `spring_bundle_go_to_absolute_tile`

Trigger: `could not reach target within step limit`

The helper was now failing around blocked farm tiles. The refinement added bounded BFS over a local rectangle:

```python
# Basic BFS is adequate on the bounded local rectangle and avoids the greedy
# oscillation seen in the failure trace.
queue = [(sx, sy)]
came_from = {(sx, sy): None}
directions = [(0, -1), (1, 0), (0, 1), (-1, 0)]
...
path = _find_path((cur[0], cur[1]), (target_x, target_y), blocked, bounds)
if path is None or len(path) == 0:
    log("spring_bundle_go_to_absolute_tile no path", ...)
```

Why it changed: greedy one-step movement could not route around debris, crop rows, and temporary blocked tiles.

Effectiveness: mixed. BFS was the right direction, but the inferred blocked set marked some valid stand tiles as blocked. The final recorded failure before abort was still `no path to target`.

Harness prevention: the environment should expose passability/pathfinding directly. Generated code cannot reliably infer collision maps from sparse `surroundings` plus object names.

### Refinement 3.17: `spring_bundle_go_to_absolute_tile`

Trigger: `could not reach target within step limit: oscillation detected; marked intended tile blocked`

The helper had repeatedly tried to walk into `[62,18]`, the Bean Starter tile. The refinement accepted an already-adjacent position for impassable crop targets:

```python
# be stood on. If we are already adjacent, this is the closest valid reachable state.
if _target_is_impassable_crop(start_obs, target_x, target_y) and _manhattan(start_pos, [target_x, target_y]) == 1:
    log("spring_bundle_go_to_absolute_tile accepted adjacent to impassable crop target", ...)
    assert _manhattan(_pos(observe()), [target_x, target_y]) == 1
    return (True, "")
```

Why it changed: the run was wasting many moves trying to enter a known impossible tile.

Effectiveness: locally effective but still too implicit. The next harvest helper skipped a direction because the actual tile was not the intended stand tile.

Harness prevention: again, separate "stand exactly here" from "be adjacent to this target" and return the selected geometry. Repeated refinements show that the single helper name was carrying incompatible contracts.

### Refinement 3.18: `spring_bundle_try_harvest_crop`

Trigger: `mature crop not harvested: Parsnip Seeds / could not stand at intended tile [62, 18]`

The helper treated Parsnip phase 3 as mature, tried to harvest, and got stuck because a requested stand tile was the trellis crop tile. The refinement raised the maturity threshold and skipped safely when not truly harvestable:

```python
mature_phase_min = {
    "Parsnip Seeds": 4,
    "Bean Starter": 4,
    "Cauliflower Seeds": 4,
    "Potato Seeds": 4,
}
needed_phase = mature_phase_min.get(seed_name)
if current_phase is not None and needed_phase is not None and int(current_phase) < needed_phase:
    log("spring bundle crop not mature; harvest skipped safely", ...)
```

Why it changed: the helper had used an optimistic maturity assumption for Parsnip. The trace showed no produce was added and the crop remained present.

Effectiveness: probably correct for avoiding premature harvest attempts, but the run ended before this could complete the bundle. It also hints that the crop phase semantics are not reliably documented in the agent context.

Harness prevention: expose `is_harvestable` or `days_until_harvest` in crop observations. The agent should not infer maturity thresholds per crop from numeric phases.

---

## Cross-step failure patterns

### 1. Boolean sub-function contracts are too lossy

Several helpers returned `(True, "")` for states that were not "done" in the same way:

- immature crop skipped
- crop tile adjacency accepted
- already at current location
- sleep prompt opened before reaching exact tile

Those are all useful states, but callers need different follow-up behavior. The bool contract hid those distinctions.

Harness change: keep `(success, reason)` for top-level compatibility, but let refinable helpers optionally return structured metadata:

```python
return (True, "", {"status": "adjacent_to_target", "position": [61, 18], "target": [62, 18], "direction": "right"})
```

### 2. Navigation is being reimplemented in generated code

The run repeatedly refined `spring_bundle_go_to_absolute_tile`, `enter_building_by_name`, and `spring_bundle_navigate_to_farm`. These are harness concerns: canonical names, passability, exits, doors, fades, and pathfinding.

Harness change: provide stable primitives:

- `go_to_location(location_id)`
- `enter_building(building_id)`
- `move_to_tile_exact(x, y)`
- `move_adjacent_to_tile(x, y, allowed_sides=None)`
- `pathfind_to_tile(x, y, mode="exact|adjacent")`

### 3. Observations use unstable names and incomplete semantics

The run hit `Farmhouse` vs `FarmHouse` repeatedly, and crop maturity had to be guessed from `current_phase`.

Harness change: add canonical fields while preserving raw game names:

```json
{
  "location": {"id": "farm_house", "raw": "FarmHouse", "display": "Farmhouse"},
  "crops": [{"id": "bean_starter", "is_harvestable": false, "blocks_movement": true}]
}
```

### 4. Asynchronous actions create false assertion failures

Door entry, fading, tool use, and sleep all caused assertions to fire after the intended game effect either was still in progress or had already happened.

Harness change: action primitives that trigger transitions should either block until stable or return a structured pending state with a `wait_until_stable()` primitive.

### 5. Refiner prompts encourage local patches over API repair

The sub-function refiner did its job: it patched the failing function. But many patches were compensating for missing primitives or ambiguous contracts, so the same problem resurfaced in sibling helpers.

Harness change: after N refinements of the same failure class in one run, stop local refinement and escalate to a harness-level diagnosis. For this run, repeated failures on `spring_bundle_go_to_absolute_tile` should have triggered "movement contract ambiguous" rather than another regenerated movement helper.

---

## Recommended harness changes, prioritized

1. Add canonical IDs for locations, buildings, crops, and objects in `observe()`.
2. Add pathfinding/movement primitives that distinguish exact tile, adjacent tile, and interactable target modes.
3. Add crop-specific semantics: `blocks_movement`, `is_harvestable`, `needs_water`, and reachable interaction sides.
4. Add blocking transition helpers for sleep, door entry, fade, menus, and tool animations.
5. Extend sub-function return contracts with optional metadata or typed statuses.
6. Add a refinement governor that groups repeated failures by class and escalates from sub-function patching to harness/API diagnosis.

The main lesson from this run is that refine-on-failure works when the defect is a small local assumption, as in steps 0 and 1. It becomes expensive when generated helpers are forced to reconstruct missing environment APIs. The harness should own navigation, canonicalization, crop state semantics, and asynchronous transition handling.
