# Propagating `move` failure causes from the mod to the Python action proxy

## Goal

Today a `move` call returns a bare success/failure boolean. When it fails, the agent
(and we) have no idea *why* — was the target tile blocked by an object, was it
reachable-in-theory but enclosed, was an NPC standing on it, or did the request time
out? This document specifies how to thread a **failure reason** from the C# mod back
to Python, and expose it as a **second return value** from `move` so generated agent
programs can branch on it (e.g. `ok, reason = move(x, y); if not ok and reason ==
"target_impassable:Stone": ...`). The reason is also documented in the `move` skill
docstring so it appears in the LLM action set.

This is a cross-language change (C# SMAPI mod + Python env). It requires recompiling
and redeploying the mod DLL, not just a Python edit.

### Code map (implementation)

Click a link in Cursor/VS Code to jump to that location. Paths are relative to this
`docs/` folder.

| Area | What | Link |
|------|------|------|
| **Python proxy** | `_parse_move_response` | [`env/actions.py`](../env/actions.py) |
| | `ActionProxy.move` (tuple return + retry loop) | [`env/actions.py`](../env/actions.py) |
| **LLM skill** | `move` docstring + `return actionproxy.move(...)` | [`basic_skills.py`](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py) |
| **Mod — core** | `MoveResult` struct | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| | `DescribeBlocker` / `SanitizeBlocker` | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| | `StartAutoPathing` (pathing + reasons) | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| | No-path branch (`unreachable` / `target_impassable`) | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| | NPC-blocked branch | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| | `GetAdjacentAvailablePoint` (NPC redirect helper) | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| | `Actions.move(direction)` → `move_step` | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| **Mod — API** | `move_relative` → `false%reason` wire string | [`ActionsAPI.cs`](../StardojoMod/actions/ActionsAPI.cs) |
| | Absolute `move` (still `bool`; callback updated) | [`ActionsAPI.cs`](../StardojoMod/actions/ActionsAPI.cs) |
| | `move_step` | [`ActionsAPI.cs`](../StardojoMod/actions/ActionsAPI.cs) |
| **Mod — dispatch** | TCP receive + `<EOF>` response | [`ModEntry.cs`](../StardojoMod/ModEntry.cs) |
| | Reflection dispatch (`move_relative` lookup) | [`ModEntry.cs`](../StardojoMod/ModEntry.cs) |
| **Related (unchanged)** | `GetTileInfo` (no `resourceClumps`) | [`Actions.cs`](../StardojoMod/actions/Actions.cs) |
| | `ResourceClump` constants reference | [`InitTaskAPI.cs`](../StardojoMod/tasks/InitTaskAPI.cs) |
| | `get_from_skill_library` (ships docstring to LLM) | [`skill_registry.py`](../agent/stardojo/environment/skill_registry.py) |
| | Debris label parity | [`count_farm_debris.py`](../cli/count_farm_debris.py) |

> **Not** the same method: [`ModEntry.StartAutoPathing`](../StardojoMod/ModEntry.cs) is a
> separate private helper with no `onComplete` callback.

---

## Background: how a `move` flows today

1. **Python** [`ActionProxy.move`](../env/actions.py) sends a `%`-delimited command string over a TCP
   socket and reads back a string terminated by `<EOF>` (via [`_post_message`](../env/actions.py)):

   ```python
   # env/actions.py
   def move(self, x: int, y: int) -> bool:
       message = f"move_relative%{x}%{y}"
       success = self._post_message(message)
       if success is None:
           return False
       success = (success.lower() == "true")
       if not success:
           # 5 retries against nudged neighbor tiles (y+1, x-1, y-1, x+1, y+2)
           ...
       return success
   ```

2. **Mod dispatch** ([`ModEntry.HandleMessageInMain`](../StardojoMod/ModEntry.cs)) parses the command by `%`, looks up
   a method of the same name on `ActionsAPI` (then `InitTaskAPI`) by reflection, invokes
   it, and awaits the returned `Task<T>`.

3. **Mod handler** [`ActionsAPI.move_relative`](../StardojoMod/actions/ActionsAPI.cs) converts the relative offset to
   an absolute target tile and calls [`Actions.StartAutoPathing`](../StardojoMod/actions/Actions.cs),
   awaiting a `TaskCompletionSource<MoveResult>`.

4. **Pathing** [`Actions.StartAutoPathing`](../StardojoMod/actions/Actions.cs) builds a `PathFindController`. The outcome is
   reported through `Action<MoveResult> onComplete`:
   - path found and player reaches target → `onComplete(true)` (via `endBehaviorFunction`)
   - warp / menu change mid-move → `onComplete(true)` (treated as success)
   - NPC sits on the target and no adjacent free tile exists → `onComplete(false)`
   - `pathToEndPoint` null/empty → `onComplete(false)` (`"No valid path to {target}"`)

5. **Mod response serialization** ([`ModEntry.HandleClientAsync`](../StardojoMod/ModEntry.cs)): the awaited value is
   stringified and `<EOF>`-appended:

   ```csharp
   string? returnValueS = returnValue?.ToString();   // bool -> "True"/"False"
   byte[] msg = Encoding.ASCII.GetBytes((returnValueS ?? "Message received") + "<EOF>");
   await stream.WriteAsync(msg, 0, msg.Length);
   ```

**Key insight:** the transport is a *free-form ASCII string*. The boolean is only a
convention. Returning a richer string (or JSON) from `move_relative` flows back to
Python unchanged — no transport changes are needed.

---

## The failure taxonomy we want to expose

`PathFindController` itself only answers "is there a path or not" — it does **not**
distinguish "the target tile is occupied" from "the target is open but unreachable".
We compute that distinction ourselves at the failure point. Proposed reason codes:

| Reason code | Set in code | Agent-useful meaning |
|-------------|-------------|----------------------|
| `ok` | [`StartAutoPathing` success paths](../StardojoMod/actions/Actions.cs) | Reached target, or warp/menu interrupted the move |
| `target_impassable[:<blocker>]` | [`StartAutoPathing` no-path + `DescribeBlocker`](../StardojoMod/actions/Actions.cs) | `IsTileBlockedBy(tile)` is true — tile is map-impassable or occupied; `<blocker>` e.g. `Stone`, `Tree`, `LargeStump` |
| `unreachable` | [`StartAutoPathing` no-path](../StardojoMod/actions/Actions.cs) | Tile itself is clear (`IsTileBlockedBy` false) but no walkable route exists |
| `npc_blocked` | [`StartAutoPathing` NPC branch](../StardojoMod/actions/Actions.cs) | NPC on target, no free adjacent approach tile |
| `menu_open` | [`ActionsAPI.move` early return](../StardojoMod/actions/ActionsAPI.cs) *(not wired yet)* | Menu open; movement not started |
| `no_response` | [`_parse_move_response`](../env/actions.py) | Mod/socket returned nothing |
| `timeout` | *(not implemented)* | Path started but never finished — see [caveat](#caveats-and-edge-cases) |

### Blocker enrichment (part of this plan)

When `target_impassable`, we additionally **name the blocker** by inspecting the tile,
producing reasons like `target_impassable:Stone`, `target_impassable:Tree`, or
`target_impassable:LargeStump`. This is cheap (we only run it on the failure path) and
high-value for the farm-clearup task: the agent can map the blocker straight to the
right tool (Stone→Pickaxe, Twig/Tree→Axe, Weeds→Scythe) and use it toward the tile
instead of blindly retrying neighbors.

The blocker name is appended after a `:` so it is a *sub-field* of the reason; consumers
that only care about the category can ignore everything after the `:` (see the Python
parser). The implementation lives in a [`DescribeBlocker`](../StardojoMod/actions/Actions.cs) helper (Change 1 below) and
deliberately also checks `resourceClumps`, which the existing [`GetTileInfo`](../StardojoMod/actions/Actions.cs) does **not**
cover — large stumps/logs/boulders are stored there, not in `objects`/`terrainFeatures`,
and they are exactly the obstacles the clearup agent must recognize.

---

## Wire format

Use a compact `%`-delimited form to match the existing command style and keep parsing
trivial on both ends:

```
true
false%unreachable
false%npc_blocked
false%target_impassable           # blocker could not be identified
false%target_impassable:Stone     # enriched: object on the tile
false%target_impassable:Tree      # enriched: terrain feature on the tile
false%target_impassable:LargeStump  # enriched: resource clump on the tile
```

First field is the legacy boolean string (`true`/`false`) so existing equality checks
still work if we want partial rollout; the second field is the reason code, which may
itself carry a `:`-separated blocker sub-field.

> Alternative: JSON `{"success": false, "reason": "unreachable"}`. JSON is cleaner if we
> expect to add fields later, but it requires JSON-escaping and is heavier. The
> `%`-delimited form is recommended for parity with the rest of the protocol. Pick one
> and keep it consistent.

---

## Changes by file

### 1. [`StardojoMod/actions/Actions.cs`](../StardojoMod/actions/Actions.cs) — report a reason from pathing

[`StartAutoPathing`](../StardojoMod/actions/Actions.cs) is shared by **three** call sites, so changing its callback signature touches all of them (the compiler will flag them):
- [`ActionsAPI.move`](../StardojoMod/actions/ActionsAPI.cs) — absolute move
- [`ActionsAPI.move_relative`](../StardojoMod/actions/ActionsAPI.cs) — relative move
- [`Actions.move(direction)`](../StardojoMod/actions/Actions.cs) — directional single-step move, used by [`move_step`](../StardojoMod/actions/ActionsAPI.cs)
- plus the [recursive self-call](../StardojoMod/actions/Actions.cs) inside `StartAutoPathing` (NPC-redirect branch), which forwards the same `onComplete`.

> Not to be confused with [`ModEntry.StartAutoPathing`](../StardojoMod/ModEntry.cs) — a separate private namesake with no callback param; **not** affected.

Widen the callback to carry a reason. Implemented as [`MoveResult`](../StardojoMod/actions/Actions.cs):

```csharp
public readonly struct MoveResult
{
    public readonly bool Success;
    public readonly string Reason;   // "ok", "target_impassable", "unreachable", "npc_blocked", ...
    public MoveResult(bool success, string reason) { Success = success; Reason = reason; }
}
```

Update [`StartAutoPathing`](../StardojoMod/actions/Actions.cs):

- **No-path branch** ([`Actions.cs`](../StardojoMod/actions/Actions.cs)): distinguish
  impassable vs unreachable, and name the blocker when impassable.

  We classify with [`IsTileBlockedBy`](https://stardewvalleywiki.com/Modding:Migrate_to_Stardew_Valley_1.6#Collision_changes),
  **not** `isTilePassable`. `isTilePassable` only reads map-layer geometry (the `Back`/`Buildings`
  `Passable` tile properties), so a Stone/Tree/clump sitting on otherwise-walkable dirt would be
  misclassified as `unreachable`. `IsTileBlockedBy` is defined as `isTilePassable == false ||
  IsTileOccupiedBy`, so it also catches objects, terrain features, resource clumps, and buildings
  on the tile — exactly the debris the farm-clearup agent needs to recognize.

  ```csharp
  else
  {
      // targetTile.ToPoint() was used to build the pathfinder.
      bool blocked = Game1.currentLocation.IsTileBlockedBy(targetTile);
      string reason = blocked
          ? $"target_impassable:{DescribeBlocker(targetTile)}"
          : "unreachable";
      onComplete(new MoveResult(false, reason));
      ...
  }
  ```

- **NPC-blocked branch** ([`Actions.cs`](../StardojoMod/actions/Actions.cs); uses [`GetAdjacentAvailablePoint`](../StardojoMod/actions/Actions.cs)): `onComplete(new MoveResult(false, "npc_blocked"))`.

- **Success paths** ([`OnWarped`](../StardojoMod/actions/Actions.cs), [`OnMenuChanged`](../StardojoMod/actions/Actions.cs), [`endBehaviorFunction`](../StardojoMod/actions/Actions.cs)): `onComplete(new MoveResult(true, "ok"))`.

#### `DescribeBlocker` helper — [`Actions.cs`](../StardojoMod/actions/Actions.cs)

Reuses tile-inspection patterns from [`GetTileInfo`](../StardojoMod/actions/Actions.cs)
(`objects[key].BaseName`, `terrainFeatures[key].GetType()`) and clump constants from
[`InitTaskAPI.world_clear`](../StardojoMod/tasks/InitTaskAPI.cs)
(`ResourceClump.stumpIndex`, etc.). Adds the `resourceClumps` check that `GetTileInfo` lacks.

```csharp
// Returns a short, ASCII label for whatever is blocking `tile`, or "unknown".
// Only called on the failure path, so the cost is irrelevant.
public static string DescribeBlocker(Vector2 tile)
{
    var loc = Game1.currentLocation;

    // 1. Placed/world objects: Stone, Twig, Weeds, fences, machines, etc.
    if (loc.objects.TryGetValue(tile, out var obj))
        return Sanitize(obj.BaseName ?? obj.Name);

    // 2. Resource clumps (2x2): large stumps, hollow logs, boulders, meteorites.
    //    These are NOT in `objects` or `terrainFeatures`.
    foreach (var clump in loc.resourceClumps)
    {
        // ResourceClump occupies clump.width x clump.height tiles from clump.Tile.
        if (tile.X >= clump.Tile.X && tile.X < clump.Tile.X + clump.width.Value &&
            tile.Y >= clump.Tile.Y && tile.Y < clump.Tile.Y + clump.height.Value)
        {
            int idx = clump.parentSheetIndex.Value;
            if (idx == ResourceClump.stumpIndex)     return "LargeStump";
            if (idx == ResourceClump.hollowLogIndex) return "LargeLog";
            if (idx == ResourceClump.boulderIndex)   return "Boulder";
            if (idx == ResourceClump.meteoriteIndex) return "Meteorite";
            return "ResourceClump";
        }
    }

    // 3. Terrain features: Tree, FruitTree, Bush, Grass, HoeDirt, Flooring.
    if (loc.terrainFeatures.TryGetValue(tile, out var feat))
        return Sanitize(feat.GetType().Name);   // e.g. "Tree", not the full namespace

    // 4. Buildings (occupy a bounding box in pixels).
    if (loc.buildings is not null)
    {
        foreach (var b in loc.buildings)
        {
            if (b.GetBoundingBox().Contains(new Point((int)tile.X * Game1.tileSize,
                                                       (int)tile.Y * Game1.tileSize)))
                return Sanitize(b.buildingType.Value);
        }
    }

    // 5. Water / cliff with no specific feature — fall back to a generic label.
    return "unknown";
}

// Keep labels ASCII and free of the protocol delimiters '%' and ':'.
private static string Sanitize(string s)
    => string.IsNullOrEmpty(s) ? "unknown" : s.Replace("%", "").Replace(":", "").Replace(" ", "");
```

Notes:
- `clump.Tile`, `clump.width`/`clump.height`, and `clump.parentSheetIndex` are the SDV
  1.6 `ResourceClump` members; if the project targets a version exposing
  `clump.occupiesTile(int x, int y)`, prefer that over the manual bounding check.
- `Sanitize` strips `%` and `:` so a blocker name can never corrupt the wire format, and
  removes spaces to keep tokens single-word (e.g. building types).
- Labels intentionally mirror [`cli/count_farm_debris.py`](../cli/count_farm_debris.py)
  (`LargeStump`/`LargeLog`/`Boulder`) so debris tooling and runtime reasons stay consistent.

### 2. [`StardojoMod/actions/ActionsAPI.cs`](../StardojoMod/actions/ActionsAPI.cs) — return the reason string

Both `move` and `move_relative` currently use `TaskCompletionSource<bool>` and
`Action<bool> onComplete`, and return `bool`. Change them to surface the reason:

- Switch to `TaskCompletionSource<MoveResult>` (or `<string>`).
- The `OnWarped` handlers that call `SetResult(true)` become
  `TrySetResult(new MoveResult(true, "ok"))`.
- Return a formatted string instead of a bool:

  ```csharp
  public static async Task<string> move_relative(string x, string y, Mod mod)
  {
      var tcs = new TaskCompletionSource<MoveResult>();
      ...
      Action<MoveResult> onComplete = (r) => { ...; tcs.TrySetResult(r); };
      Actions.StartAutoPathing(new Vector2(xI, yI), onComplete, mod);
      var result = await tcs.Task;
      return result.Success ? "true" : $"false%{result.Reason}";
  }
  ```

- For the absolute `move`, the early `Game1.activeClickableMenu is not null` return
  becomes `return "false%menu_open";`.

- **Don't forget [`Actions.move(direction)`](../StardojoMod/actions/Actions.cs)** (behind [`move_step`](../StardojoMod/actions/ActionsAPI.cs)). Callback updated at [`Actions.cs`](../StardojoMod/actions/Actions.cs); still returns `bool` (pre-existing quirk: ignores pathing result after await).

> Note: reflection dispatch in [`ModEntry.HandleMessageInMain`](../StardojoMod/ModEntry.cs) awaits any `Task<T>`; returning `Task<string>` from `move_relative` needs no dispatcher change — [`HandleClientAsync`](../StardojoMod/ModEntry.cs) stringifies via `.ToString()`.

### 3. [`env/actions.py`](../env/actions.py) — parse the reason, return `(success, reason)`

Change the return type from `bool` to **`tuple[bool, str | None]`**:

- On success: `(True, None)`
- On failure: `(False, reason)` where `reason` is the wire string (e.g.
  `"target_impassable:Stone"`, `"unreachable"`, `"npc_blocked"`)

```python
def move(self, x: int, y: int) -> tuple[bool, str | None]:
    message = f"move_relative%{x}%{y}"
    ok, reason = self._parse_move_response(self._post_message(message))
    if ok:
        return True, None
    # Retry loop: only update ok; keep reason from the *original* target attempt
    # (recommended) so the agent sees why the requested tile failed, not a neighbor.
    original_reason = reason
    for r in range(5):
        ...
        ok, _ = self._parse_move_response(self._post_message(nudged_message))
        if ok:
            return True, None
    return False, original_reason

def _parse_move_response(self, raw: str | None) -> tuple[bool, str | None]:
    """Parse mod response. Returns (success, reason_or_none)."""
    if raw is None:
        return False, "no_response"
    head, _, reason = raw.partition("%")
    if head.strip().lower() == "true":
        return True, None
    return False, (reason.strip() or "unknown")
```

#### Backward compatibility

Repo call sites today **do not** assign `move()`'s return value ([`basic_skills.move`](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py) now returns it; RL `EnvActionEncoder` ignores it). Those keep working unchanged.

**Important:** do **not** write `if not move(x, y):` after this change. A failure returns
`(False, "reason")`, and a non-empty tuple is **truthy** in Python, so that `if` would never
fire. Generated and updated code should use explicit unpacking:

```python
ok, reason = move(x, y)
if not ok:
    if reason and reason.startswith("target_impassable:"):
        blocker = reason.split(":", 1)[-1]  # "Stone", "Tree", ...
        ...
```

Callers that only need the boolean can use `ok, _ = move(x, y)` or `move(x, y)[0]`.

We do **not** need separate `last_move_failure_reason` / `last_move_blocker` instance
attributes unless something outside `move` wants to read the last attempt without changing
signatures — the tuple return is the canonical API for agent-generated code.

**Retry-loop nuance:** return the reason from the **first** (requested) tile's attempt, not
from whichever nudged neighbor was tried last. Retries are a fallback for actually reaching
*a* tile; the agent cares why the *intended* coordinate failed.

> Behavior change to note: the current code `return False` *immediately* if any retry's
> `_post_message` yields `None` (lines 228–230). The version above instead treats `None` as
> `(False, "no_response")` and keeps trying the remaining neighbors. That's arguably better
> (one dropped response no longer aborts the whole move), but it is a deliberate change —
> if you want to preserve today's early-abort, special-case `raw is None` inside the loop.

### 4. [`basic_skills.py`](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py) — return the tuple and document reasons for the LLM

The registered skill [`move`](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py)
is what the agent calls and what appears in the action set. Before this change it discarded the proxy return value:

```python
actionproxy.move(x, y)   # return value thrown away
```

Update it to **return** the tuple and expand the docstring. [`get_from_skill_library`](../agent/stardojo/environment/skill_registry.py) passes the **entire docstring** as `"description"` in the prompt, so a `Returns:` section is how the LLM learns the contract.

```python
@register_skill("move")
def move(x, y):
    """
    Move to the tile at relative offset (x, y) from the current player position.
    Call template: move(x = ..., y = ...)

    Parameters:
     - x: Relative X offset (tiles) from the current position.
     - y: Relative Y offset (tiles) from the current position.

    Returns:
     - A pair (success, reason). success is True if movement succeeded; reason is None.
       On failure, reason is a short code describing why. Use in generated programs, e.g.
       ok, reason = move(x, y); if not ok: ...

       Reason codes:
       - unreachable: target tile is passable but no walkable path exists.
       - npc_blocked: an NPC is on the target and no free adjacent approach tile exists.
       - target_impassable: target tile is blocked (no path); check reason for blocker suffix.
       - target_impassable:<blocker>: blocked by a specific thing, e.g. Stone, Twig, Weeds,
         Tree, LargeStump, LargeLog, Boulder, Building, unknown.
       - menu_open: a menu was open (movement not started).
       - no_response: mod did not respond (timeout / connection).
       - timeout: path started but player never arrived (if implemented in mod).
       - unknown: failure with no classified reason.

       On target_impassable with a blocker, use the matching tool toward the tile instead of
       retrying move (Stone→Pickaxe, Twig/Tree→Axe, Weeds→Scythe).
    """
    return actionproxy.move(x, y)
```

No change to `skill_registry.get_from_skill_library` is required — it already ships the full
docstring. If we later add automatic `Returns` parsing (like `Parameters`), that can be a
follow-up; prose in the docstring is enough for v1.

### 5. (Optional) surface the reason in action history / logs

For runs where the agent does not yet use `ok, reason = move(...)` in its generated program,
we can still log `(success, reason)` in `exec_info` or step logs when the executor runs
`move`. Lower priority once the tuple return and docstring are in place.

---

## Caveats and edge cases

- **Recompile + redeploy required.** Rebuild [`StardojoMod`](../StardojoMod/) and deploy the DLL to the game's `Mods/` folder. Python [`_parse_move_response`](../env/actions.py) accepts bare `true`/`false` for partial rollout.
- **ASCII only.** [`ModEntry.HandleClientAsync`](../StardojoMod/ModEntry.cs) uses `Encoding.ASCII` — keep reason codes ASCII.
- **The hang/timeout case has no reason today.** If a path is found but the player never arrives, [`move_relative`'s `TaskCompletionSource`](../StardojoMod/actions/ActionsAPI.cs) never completes → Python 30s timeout → [`no_response`](../env/actions.py). Add a timeout in [`StartAutoPathing`](../StardojoMod/actions/Actions.cs) to emit `false%timeout`.
- **`PathFindController` is binary.** It only tells us *path exists / no path*; reachability comes solely from its A* result, never from a collision API. On the no-path branch we re-classify with a single-tile `IsTileBlockedBy` check ([`Actions.cs`](../StardojoMod/actions/Actions.cs)) to split `target_impassable` (tile occupied/impassable) from `unreachable` (tile clear, no route).
- **Three call sites share the pathing.** See [code map](#code-map-implementation): [`ActionsAPI.move`](../StardojoMod/actions/ActionsAPI.cs), [`move_relative`](../StardojoMod/actions/ActionsAPI.cs), [`Actions.move(direction)`](../StardojoMod/actions/Actions.cs). `move_step` → `Actions.move(direction)`, **not** absolute `ActionsAPI.move`.

---

## Suggested rollout order

1. Python: `_parse_move_response` + change `ActionProxy.move` to return `(bool, str | None)`
   (still accepts legacy `true`/`false` from mod until step 2).
2. `basic_skills.move`: `return actionproxy.move(...)` + docstring `Returns` / reason codes
   (LLM-visible immediately after step 1).
3. Mod: `MoveResult` + `DescribeBlocker`, thread reasons through `StartAutoPathing`, return
   `false%reason[:blocker]` from `move` / `move_relative`. Rebuild + deploy.
4. (Optional) `timeout` in mod; (optional) log `(success, reason)` in exec_info.

## Testing

- Unit-test `_parse_move_response` and `move()` return pairs: `(True, None)` for `"true"`;
  `(False, "unreachable")`, `(False, "target_impassable:Stone")`, `(False, "no_response")`
  for `None`; retry loop returns original reason on final failure.
- Confirm `get_from_skill_library("move")` description includes the new `Returns` text when
  the skill registry is loaded.
- In-game manual checks, asserting the blocker name where relevant:
  - move onto a **Stone** tile → `target_impassable:Stone`
  - move onto a **Tree** tile → `target_impassable:Tree`
  - move onto a **large stump** (resource clump) → `target_impassable:LargeStump`
    (verifies the `resourceClumps` path that `GetTileInfo` doesn't cover)
  - move into a fenced enclosure of open tiles → `unreachable`
  - move toward an NPC boxed in by objects → `npc_blocked`
  - (if implemented) a deliberately stalled path → `timeout`
