# Fix: Agent can't find the exit door when inside a building

## TL;DR

When the player is inside a building (e.g. `FarmHouse`), `observe()` returns **no information at all about the exit door**. The agent is not failing to *act* on door coordinates — it never *receives* them. As a result, the one-shot program degenerates into brute-forcing `interact("down")` along the bottom wall, never leaves, and the run stalls with `could_not_exit_house`.

There are two independent surfacing bugs and one misleading hint:

1. The global `exits` list is hard-coded to `[]` in the env, even though the mod sends full warp coordinates.
2. The per-tile `exit_info` in `surroundings` never covers the exit, because the surroundings scan excludes the bottom-boundary row where interior exit warps live.
3. `basic_knowledge` tells the agent to `interact` toward a door, but interior exits are **warps you step onto**, not objects you interact with — this actively steers the agent to the wrong primitive.

The primary fix is #1 (+ #3). #2 is an optional consistency improvement.

---

## Background: how exits are supposed to reach the agent

There are two channels in the observation that could carry door/exit info:

- **Per-tile, inside `surroundings`.** Each tile can carry an `exit_info` string (the target map name). The mod populates it by matching the tile against `Game1.currentLocation.warps`:

```2970:2975:StardojoMod/actions/Actions.cs
            foreach(Warp warp in Game1.currentLocation.warps.ToList())
            {
                if (warp.X == xI && warp.Y == yI){
                    exit_info = warp.TargetName;
                }
            }
```

  The Python side renames this to a human-readable key when it's non-empty:

```219:220:env/llm_env.py
            if tile['exit_info'] != '':
                new_tile['exit to other scene (go to this tile and you will move to other scene)'] = tile['exit_info']
```

- **Globally, as a top-level `exits` list.** The mod builds this from the *same* warps collection, but iterates the whole list with **no spatial clamp**, so it always contains every warp on the current map — including ones off-window or on the map boundary:

```2373:2381:StardojoMod/actions/Actions.cs
            List<ExitInfo> exits = new List<ExitInfo>();
            foreach(Warp warp in Game1.currentLocation.warps.ToList())
            {
                exits.Add(new ExitInfo
                {
                    target = warp.TargetName,
                    position = new Vector2(warp.X, warp.Y)
                });
            }
```

  Each `ExitInfo` serializes to `{ "target": <map name>, "position": { "X": <int>, "Y": <int> } }`.

Navigation is warp-aware: `move(x, y)` auto-paths to a tile, and stepping onto a warp tile triggers the scene transition. So **if** the agent knew the exit tile's coordinates, it could simply `move` onto it. The whole problem reduces to surfacing those coordinates.

---

## The symptom (evidence from a failing run)

Run: `agent/runs/20260610_141910_farming_clear_all_debris_in_farm`.

- `program_results.jsonl` shows steps 1+ stuck in `FarmHouse` returning `could_not_exit_house`.
- The observation the agent received inside the house (`observations.jsonl`, step 1) had:
  - `location = "FarmHouse"`, `map_size = [12, 12]`, player at `[9, 9]`.
  - `surroundings` containing **all 144 tiles** (the full 12×12 interior, absolute coords `0..11` on both axes) — so the visibility window was *not* the limiting factor here; the entire room was returned.
  - **Zero** tiles carrying the `"exit to other scene ..."` key (grep across the whole file: 0 matches).
  - `"exits": []` and `"buildings": []`.
- `execution_trace.jsonl` then shows the predictable behavior of a blind agent: it sweeps the bottom wall alternating `move(0,1)` (→ `target_impassable:unknown`, i.e. the wall) and `interact("down")` (→ `true`, but a no-op for a warp), hundreds of times, never warping out.

So the door is genuinely invisible to the agent. This is a data-surfacing bug, not a planning bug.

---

## Root cause analysis

### Cause 1 — global `exits` is discarded by the env

The mod sends a fully-populated `Exits` array (see Background), but `obs_preprocess` throws it away and emits an empty list. The filtering loop that would have copied it through is commented out:

```336:342:env/stardew_env.py
        original_exits = obs["Exits"]
        exits = []
        # for exit in original_exits:
        #     exit_x = exit["position"]["X"]
        #     exit_y = exit["position"]["Y"]
        #     if exit_x >= 0 and exit_y >= 0:
        #         exits.append(exit)
```

```387:387:env/stardew_env.py
            "exits": exits,
```

This is the single most important cause: even when the door warp is off-window or on a boundary tile, the global list is exactly the channel that would still carry it. It's disabled, so the agent has no global door reference ever.

### Cause 2 — per-tile `exit_info` never covers an interior exit

The surroundings grid scan clamps its rows to `mapHeight - 1`:

```3021:3028:StardojoMod/actions/Actions.cs
            else
            {
                var playPoint = Game1.player.TilePoint;
                minX = Math.Max(0, playPoint.X - size);
                maxX = Math.Min(mapWidth - 1, playPoint.X + size);
                minY = Math.Max(0, playPoint.Y - size);
                maxY = Math.Min(mapHeight - 1, playPoint.Y + size);
            }
```

For building interiors, Stardew registers the exit warp on the **bottom-edge tile** of the room (the doormat at the bottom wall — you walk *down through* the door to leave). With `map_size = [12, 12]`, the scan visits rows `0..11`, but the exit warp sits on the boundary row the clamp excludes, so `GetTileInfo` is never called on it and `exit_info` stays empty for every returned tile.

We confirmed the exit is a `warp` (not a building `door`): inside the `FarmHouse`, `Buildings` came back empty, and `Buildings` is the only consumer of `Game1.currentLocation.doors`:

```2289:2300:StardojoMod/actions/Actions.cs
            foreach(var door in Game1.currentLocation.doors.ToList()[0].ToList())
            {
                BuildingInfo buildingInfo = new BuildingInfo()
                {
                    name = door.Value,
                    doorPosition = new Vector2() {
                        X = door.Key.X,
                        Y = door.Key.Y
                    }
                };
                buildingsData.Add(buildingInfo);
            }
```

So the door is neither in `doors` nor surfaced per-tile — it only exists in the (discarded) `warps`-derived `Exits` list.

### Cause 3 (secondary) — misleading `basic_knowledge`

Even if the agent saw the door, the standing advice tells it to `interact` toward it:

```347:352:env/stardew_env.py
            'basic_knowledge': [
                "1. Hoe is used to till the soil, Watering Can is used to water the soil, Pickaxe is used to break rocks, Axe is used to chop trees, Scythe is used to harvest crops.",
                "2. When you want to go through a door, move in front of it by 1 tile, and interact towards it.",
                "3. Please go to bed at night (after 18:00) even if your task is not yet complete!",
                "4. Call interact(direction) with a box, a shipping bin or anything else. Call use(direction) to use an item or tool in your inventory.",
                #"5. You have to wait multiple days for harvest before you plant crops."
            ],
```

Interior exits are warps: the player leaves by **moving onto** the warp tile, not by interacting with it. The trace is full of useless `interact("down")` calls that follow this exact (wrong) instruction.

---

## The fix

### Change 1 (primary) — re-enable and normalize the global `exits` list

**Context & rationale.** The mod already provides the door coordinates in `obs["Exits"]`; this is the only channel that reliably carries an interior exit regardless of where it sits relative to the player or the map bounds. Re-enabling it gives the agent a stable, global door reference every step. We normalize the shape to a flat `[x, y]` position (matching how the rest of the observation expresses tile coordinates) and keep the `target` map name so the agent can pick the right exit when there are several. We drop the `>= 0` filter from the old commented code — it was the wrong guard (it would discard legitimately-placed boundary warps); if filtering is ever needed it should be against `map_size`, not zero.

One serialization gotcha: the mod's `ExitInfo.position` is an XNA `Vector2`, and Newtonsoft serializes it via its type converter to a **string** like `"64, 14"` (not a `{ "X": .., "Y": .. }` object — the same is true for `buildings[].doorPosition`). So we parse the `"x, y"` string into integer tile coords rather than indexing `["X"]`/`["Y"]`.

**Code change** in `env/stardew_env.py` (replacing lines 336–342):

```python
        # Surface every warp the mod reports as a top-level exit. The mod builds this from
        # Game1.currentLocation.warps with no spatial clamp, so it includes interior exit
        # doors that sit on the map's bottom-boundary row (which the surroundings scan misses).
        # The mod serializes Vector2 positions as a "x, y" string (Newtonsoft type converter),
        # so parse it into absolute integer tile coords - consistent with top-level
        # "position"/"map_size". The agent steps onto the tile (move) to trigger the transition.
        def _parse_vec2(s):
            x, y = s.split(",")
            return [int(float(x)), int(float(y))]

        exits = [
            {
                "target": exit["target"],
                "position": _parse_vec2(exit["position"]),
            }
            for exit in obs["Exits"]
        ]
```

This flows straight into the existing `"exits": exits` field, so no other wiring is required.

### Change 2 (secondary, optional) — surface the exit per-tile too

**Context & rationale.** `surroundings` is the agent's primary local-reasoning structure, and it's natural for the agent to look there first. Making the exit show up as a tile (with the `"exit to other scene ..."` key) keeps the two channels consistent and gives the agent a *relative* coordinate when the door is within view. The current scan can't see boundary-row warps, so rather than just widening the clamp (which would emit phantom out-of-bounds tiles for every location), we drive exit tiles directly from the warp list and append any that the normal scan didn't already cover.

**Code change** in `StardojoMod/actions/Actions.cs`, at the end of `GetSurroundings` before `return tileInfoList;` (currently line 3084):

```csharp
            // Interior exit warps frequently sit on the bottom-boundary row (y == mapHeight),
            // which the clamped scan above never visits. Ensure every warp tile is represented
            // so the agent can see the exit in `surroundings`, not just in the global exits list.
            var scanned = new HashSet<(int, int)>(
                tileInfoList.Select(t => (t.position[0], t.position[1])));
            foreach (Warp warp in Game1.currentLocation.warps.ToList())
            {
                if (scanned.Contains((warp.X, warp.Y)))
                    continue;
                tileInfoList.Add(GetTileInfo(warp.X.ToString(), warp.Y.ToString()));
            }
```

Note: this path requires a mod rebuild (`cd StardojoMod && dotnet build -c Release`). Because Change 1 already solves the agent-blindness problem on its own, treat Change 2 as a consistency nicety, not a prerequisite.

### Change 3 — correct the door-traversal hint

**Context & rationale.** The `interact`-toward-a-door advice is wrong for warps and demonstrably caused hundreds of wasted no-op actions. Replacing it with "move onto the exit tile" aligns the guidance with how warps actually work and with the newly-surfaced `exits` data.

**Code change** in `env/stardew_env.py`, replacing item 2 of `basic_knowledge` (line 349):

```python
                "2. To leave a building or change scene, read the top-level \"exits\" list (each entry has a target map and tile position) and move onto that tile - exits are warps you step onto, not objects you interact with.",
```

---

## Verification

1. **Repro without rebuild:** apply Changes 1 and 3, start a run that begins inside the `FarmHouse`, and confirm the observation now contains a non-empty `"exits"` entry whose `target` is the outdoor map (e.g. `"Farm"`). Confirm the agent's program issues a `move` onto that tile and the `location` flips to `Farm` (instead of `could_not_exit_house`).
2. **Per-tile (after mod rebuild):** with Change 2, confirm a tile in `surroundings` carries the `"exit to other scene ..."` key while inside the house.
3. **Regression:** confirm outdoor locations (e.g. `Farm`) still report their warps in `exits` and that nothing downstream assumed `exits` was always empty.

## Risks / notes

- `exits` was always `[]`, so re-enabling it is additive; the main risk is prompt-token growth on maps with many warps (e.g. `Town`). If that becomes an issue, filter to warps within some radius of the player *and* always keep the nearest exit.
- Coordinates in `exits` are **absolute**, matching top-level `position`/`map_size`, whereas `surroundings` positions are **relative**. The updated `basic_knowledge` and the per-tile channel (Change 2) mitigate confusion, but it's worth keeping in mind if the agent miscomputes the move delta.

---

## Follow-up Change 4 — bounds guard for off-map navigation (regression fix)

**The regression.** After Changes 1–3 shipped, the agent was observed moving *off the map* inside the FarmHouse and wedging itself in a corner it couldn't escape (run `agent/runs/20260610_145611_...`, stuck at `[10, 11]` looping `sleep_retry` forever).

**Root cause.** Stardew registers exit warps *one tile outside* the playable map — that's by design, you walk toward the boundary to trigger them. Concretely, with `map_size = [12, 12]` (valid `0..11`) the FarmHouse exit is at `[3, 12]`; the Farm's exits include `[80, 15]`, `[40, 65]`, and even negative `[40, -1]`. Changes 1 and 2 now surface these out-of-bounds coordinates to the agent (in `exits` and as a tile in `surroundings`), and Change 3 tells the agent to "move onto" them. The move pipeline (`move_relative` → `StartAutoPathing` → `PathFindController`) performed **no bounds validation**, so the agent could path itself toward an off-map tile and end up shoved against a boundary/corner, where the in-bounds-clamped `surroundings` couldn't describe an escape.

**Why a guard rather than removing the off-map coords.** Exiting genuinely *requires* moving toward the off-map warp tile — that's how `PathFindController` fires the warp (the legacy `navigate()` / door logic relies on the same thing). So we keep surfacing the warp coordinates, but stop the pipeline from honoring *non-warp* off-map targets.

**Code change** in `StardojoMod/actions/Actions.cs`, at the top of `StartAutoPathing` (the single chokepoint both `move` and `move_relative` funnel through):

```csharp
            // Reject off-map targets. Exit warps are intentionally registered one tile OUTSIDE
            // the playable map (e.g. a FarmHouse door at y == mapHeight), and walking to such a
            // warp tile is how the player leaves - so we allow off-map targets ONLY when they are
            // a registered warp. Any other out-of-bounds target (a stray waypoint, an off-map tile
            // surfaced in surroundings) would let PathFindController shove the player against the
            // boundary and wedge it in a corner, so we fail fast with a clear reason instead.
            var backLayer = player.currentLocation.Map?.GetLayer("Back");
            if (backLayer != null)
            {
                int tx = (int)targetTile.X;
                int ty = (int)targetTile.Y;
                bool inBounds = tx >= 0 && ty >= 0 && tx < backLayer.LayerWidth && ty < backLayer.LayerHeight;
                bool isWarp = player.currentLocation.warps.ToList().Any(w => w.X == tx && w.Y == ty);
                if (!inBounds && !isWarp)
                {
                    LogToFile($"Rejecting off-map target {targetTile} (not a warp).", mod);
                    onComplete(new MoveResult(false, "out_of_bounds"));
                    return;
                }
            }
```

A `move` to a real exit warp (e.g. `[3, 12]`) is still allowed and still warps the player out; a `move` to any other off-map tile now fails fast with `out_of_bounds` instead of wedging the player. Requires a mod rebuild (`cd StardojoMod && dotnet build -c Release`).

**Verification.** Inside the FarmHouse, confirm `move` onto the exit tile still flips `location` to `Farm`; confirm a `move` to a fabricated off-map tile (e.g. one column past the wall) returns `(False, "out_of_bounds")` rather than displacing the player.
