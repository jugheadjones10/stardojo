# GetTileInfo / GetSurroundings perf plan

## Background

`observe` is the single biggest mod-induced cost on the game's main thread. A `dotnet-trace`
flame graph of a `clear_8_weeds_with_scythe` run showed:

- `ExportGameData_v2` ran 67 times, **avg 134 ms / call** (max 177 ms).
- Essentially all of that is `GetSurroundings` → `GetTileInfo`.

Because the message handler runs synchronously on the render/update thread, each 134 ms observe
freezes the game for ~8 frames (at 60 Hz), which is the "laggy walking / laggy scythe" the agent
runs exhibit but manual play does not (manual play issues no observe RPCs).

### Why it is slow

`GetSurroundings` scans every on-screen tile and calls `GetTileInfo` per tile. `GetTileInfo`, for
**each tile**, re-scans whole-location collections to answer "is X on this tile?":

- `foreach debris → foreach chunk` — the worst one, O(debris × chunks) **per tile**
- `foreach building` (bounding-box contains)
- `foreach furniture` (bounding-box contains, with a fresh `.ToList()` per tile)
- `foreach warp`
- `foreach character` (NPC)

So the real cost is:

```
O(tiles_on_screen × (debris × chunks + buildings + furniture + warps + npcs))
```

On the weed-clearing farm `debris` is huge, so this is effectively quadratic and explains the
~134 ms. The collections are constant for the whole observe, so re-scanning them per tile is pure
waste.

## Goal

Invert the per-tile scans: build by-tile lookup tables **once per observe**, then have
`GetTileInfo` do O(1) dictionary lookups. This turns `O(tiles × debris)` into `O(tiles + debris)`
and should drop `GetSurroundings` from ~134 ms to single-digit ms.

We already have a `PERF_SURROUND` probe (`build_ms` / `scan_ms` / `total_ms`, viewable via
`cli/analyze_perf.py`) so the before/after is measurable: after this change `build_ms` becomes the
(small) precompute cost and `scan_ms` collapses.

All edits are in [`StardojoMod/actions/Actions.cs`](../StardojoMod/actions/Actions.cs).

---

## Change 1 — Add a `SurroundingsLookups` holder and a one-pass builder

### Context

The five offending scans all answer the same shape of question: "given a tile `(x, y)`, what
debris / building / furniture / warp / NPC sits there?" A dictionary keyed by `(int, int)` answers
that in O(1). We build all five tables in a single pass over each collection, so the total build
cost is `O(debris + buildings + furniture + warps + npcs)` regardless of how many tiles we later
query.

Behaviour parity notes baked into the builder below:

- **Debris**: the original loop overwrites `debris_info` for every chunk landing on the tile, so
  the *last* chunk wins (including a `null` name). We store the raw value (nullable) to match.
- **Buildings / furniture**: the original includes a tile iff the tile's top-left pixel
  (`tile * tileSize`) is inside `GetBoundingBox()`. We re-use the exact same `box.Contains(...)`
  test while stamping, so inclusion is identical (no off-by-one at box edges).
- **NPC**: the friendship string is built once per NPC instead of once per tile; the (quirky)
  original `+ ... ?? "None"` expression is preserved verbatim.

### Code

Add this nested type and builder next to `GetTileInfo` in
[`StardojoMod/actions/Actions.cs`](../StardojoMod/actions/Actions.cs):

```csharp
// Per-observe by-tile lookup tables. Built once in GetSurroundings, then queried O(1) per tile
// inside GetTileInfo, replacing the old per-tile whole-location scans.
private sealed class SurroundingsLookups
{
    public readonly Dictionary<(int, int), string?> DebrisByTile = new();
    public readonly Dictionary<(int, int), string> BuildingByTile = new();
    public readonly Dictionary<(int, int), string> FurnitureByTile = new();
    public readonly Dictionary<(int, int), string> WarpByTile = new();
    public readonly Dictionary<(int, int), string> NpcByTile = new();
}

private static SurroundingsLookups BuildSurroundingsLookups()
{
    var loc = Game1.currentLocation;
    var tileSize = Game1.tileSize;
    var lk = new SurroundingsLookups();

    // debris: each chunk lands on exactly one tile (last chunk on a tile wins, matching old code).
    foreach (Debris debris in loc.debris)
    {
        foreach (Chunk chunk in debris.Chunks)
        {
            int tx = (int)(chunk.position.X / tileSize);
            int ty = (int)(chunk.position.Y / tileSize);
            lk.DebrisByTile[(tx, ty)] = debris?.item?.BaseName ?? debris?.itemId?.Value;
        }
    }

    // buildings: stamp every tile whose top-left pixel is inside the bounding box.
    if (loc.buildings is not null)
    {
        foreach (Building building in loc.buildings)
        {
            var box = building.GetBoundingBox();
            for (int tx = box.Left / tileSize; tx <= box.Right / tileSize; tx++)
                for (int ty = box.Top / tileSize; ty <= box.Bottom / tileSize; ty++)
                    if (box.Contains(new Point(tx * tileSize, ty * tileSize)))
                        lk.BuildingByTile[(tx, ty)] = building.buildingType.Value;
        }
    }

    // furniture: same bounding-box stamping as buildings.
    if (loc.furniture is not null)
    {
        foreach (var furnitureItem in loc.furniture)
        {
            var box = furnitureItem.GetBoundingBox();
            for (int tx = box.Left / tileSize; tx <= box.Right / tileSize; tx++)
                for (int ty = box.Top / tileSize; ty <= box.Bottom / tileSize; ty++)
                    if (box.Contains(new Point(tx * tileSize, ty * tileSize)))
                        lk.FurnitureByTile[(tx, ty)] = furnitureItem.BaseName;
        }
    }

    foreach (Warp warp in loc.warps)
        lk.WarpByTile[(warp.X, warp.Y)] = warp.TargetName;

    foreach (var npc in loc.characters)
    {
        Game1.player.friendshipData.TryGetValue(npc.Name, out var friendshipData);
        lk.NpcByTile[(npc.TilePoint.X, npc.TilePoint.Y)] =
            "Name: " + npc.Name
            + " Friendship: " + Game1.player.getFriendshipLevelForNPC(npc.Name)
            + " isTalked: " + Game1.player.hasPlayerTalkedToNPC(npc.Name)
            + " GiftsToday: " + friendshipData?.GiftsToday ?? "None";
    }

    return lk;
}
```

---

## Change 2 — Build the tables once in `GetSurroundings` and pass them down

### Context

We already added a `build` stopwatch phase that currently wraps an empty region (so `build_ms ≈ 0`
today). This is exactly where the precompute belongs: the builder runs once, inside `build_ms`, and
the table is threaded into every `GetTileInfo` call inside the `scan` phase. After this change
`build_ms` shows the precompute cost and `scan_ms` should be tiny.

### Code

In [`StardojoMod/actions/Actions.cs`](../StardojoMod/actions/Actions.cs), replace the empty build
region with the actual precompute:

```csharp
// `build` phase: precompute by-tile lookup tables once, then GetTileInfo does O(1) lookups.
var buildSw = System.Diagnostics.Stopwatch.StartNew();
var lookups = BuildSurroundingsLookups();
buildSw.Stop();

var scanSw = System.Diagnostics.Stopwatch.StartNew();
```

Then pass `lookups` to both `GetTileInfo` call sites in the tile loop and the warp-supplement loop:

```csharp
TileInfo tileInfo = GetTileInfo(tileX.ToString(), tileY.ToString(), lookups);
```

```csharp
tileInfoList.Add(GetTileInfo(warp.X.ToString(), warp.Y.ToString(), lookups));
```

---

## Change 3 — Make `GetTileInfo` query the tables instead of scanning

### Context

With the tables prebuilt, the five whole-location scans collapse into five dictionary lookups. The
checks that were already O(1) stay as-is:

- `Back` layer tile properties (direct index)
- `objects.ContainsKey` / `terrainFeatures` (hashed)
- the `Farm` mailbox check (a single coordinate compare; it still overrides `building_info`)
- `isTilePlaceable(key)` (a game method)

`GetTileInfo` has no callers other than the two inside `GetSurroundings`
(`GetTileInfo` defined at line ~2914; called in the tile loop and warp-supplement loop), so we can
change its signature without an overload.

### Code

Change the signature in [`StardojoMod/actions/Actions.cs`](../StardojoMod/actions/Actions.cs):

```csharp
public static TileInfo GetTileInfo(string x, string y, SurroundingsLookups lk)
```

Replace the **buildings** scan:

```csharp
// before
if (Game1.currentLocation.buildings is not null)
{
    foreach (Building building in Game1.currentLocation.buildings)
    {
        var box = building.GetBoundingBox();
        var tileSize = Game1.tileSize;
        var xP = xI * tileSize;
        var yP = yI * tileSize;
        if (box.Contains(new Point(xP, yP)))
        {
            builing_info = building.buildingType.Value;
        }
    }
}

// after
if (lk.BuildingByTile.TryGetValue((xI, yI), out var buildingName))
{
    builing_info = buildingName;
}
```

Replace the **debris** scan:

```csharp
// before
foreach (Debris debris in Game1.currentLocation.debris.ToList())
{
    foreach (Chunk chunk in debris.Chunks.ToList())
    {
        int chunkTileX = (int)(chunk.position.X / Game1.tileSize);
        int chunkTileY = (int)(chunk.position.Y / Game1.tileSize);
        if (chunkTileX == xI && chunkTileY == yI)
        {
            debris_info = debris?.item?.BaseName;
            if (debris_info is null)
            {
                debris_info = debris?.itemId?.Value;
            }
        }
    }
}

// after
if (lk.DebrisByTile.TryGetValue((xI, yI), out var debrisName))
{
    debris_info = debrisName;
}
```

Replace the **furniture** scan:

```csharp
// before
if (Game1.currentLocation.furniture is not null)
{
    var furnitureList = Game1.currentLocation.furniture.ToList();
    foreach (var furnitureItem in furnitureList)
    {
        if (furnitureItem.GetBoundingBox().Contains(new Point(position[0] * Game1.tileSize, position[1] * Game1.tileSize)))
        {
            furniture_info = furnitureItem.BaseName;
        }
    }
}

// after
if (lk.FurnitureByTile.TryGetValue((xI, yI), out var furnitureName))
{
    furniture_info = furnitureName;
}
```

Replace the **warp** scan:

```csharp
// before
foreach(Warp warp in Game1.currentLocation.warps.ToList())
{
    if (warp.X == xI && warp.Y == yI){
        exit_info = warp.TargetName;
    }
}

// after
if (lk.WarpByTile.TryGetValue((xI, yI), out var warpTarget))
{
    exit_info = warpTarget;
}
```

Replace the **NPC** scan:

```csharp
// before
foreach(var npc in Game1.player.currentLocation.characters.ToList()){
    if (npc.TilePoint.X == xI && npc.TilePoint.Y == yI){
        Game1.player.friendshipData.TryGetValue(npc.Name, out var friendshipData);
        npc_info = "Name: " + npc.Name + " Friendship: " + Game1.player.getFriendshipLevelForNPC(npc.Name) + " isTalked: " + Game1.player.hasPlayerTalkedToNPC(npc.Name) + " GiftsToday: " + friendshipData?.GiftsToday ?? "None";
        break;
    }
}

// after
if (lk.NpcByTile.TryGetValue((xI, yI), out var npcInfo))
{
    npc_info = npcInfo;
}
```

The `Farm` mailbox override stays unchanged and still runs after the building lookup.

---

## Validation

1. Build the mod: `cd StardojoMod && dotnet build -c Release`.
2. Set `ModEntry.DebugLogging = true` so `PERF_SURROUND` lines are written, rebuild.
3. Run the deterministic repro (`--max-turn-count 1 --reuse-from <recorded step>`).
4. Inspect with `cli/analyze_perf.py <Stardew>/Mods/StardojoMod` and check the
   `GetSurroundings phase breakdown`:
   - `scan_ms` should drop from ~130 ms to single digits.
   - `build_ms` should be small (a few ms at most) and roughly constant in the tile count.
5. Optional: re-run `cli/trace_game.sh` and confirm `ExportGameData_v2` avg falls into the
   single-digit-ms range in the flame graph.
6. Flip `DebugLogging` back to `false` for normal runs.

## Risks / parity

- **Behaviour**: lookups reproduce the original semantics (last-write-wins debris incl. null,
  identical bounding-box inclusion, identical NPC string). The output JSON should be unchanged.
- **Multiple matches per tile**: where the old code's `foreach` would keep the last match, the
  dictionary's last write wins in the same iteration order — equivalent.
- **`.ToList()` allocations**: removed from the hot path; collections are now enumerated once in
  the builder (no per-tile copies).
