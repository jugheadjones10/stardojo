# Plan: Full Viewport Tile Observation

This document specifies the changes needed to let the agent receive **every tile
currently visible in the camera viewport** (the region shown in the screenshot),
instead of only the fixed **7×7** patch around the player. It explains the
current behavior, the design decision, the exact edits, and the trade-offs.

Read [`surroundings-observation.md`](./surroundings-observation.md) first — this
plan builds directly on that pipeline.

---

## 1. Context: what happens today

The agent's structured tile data ("surroundings") is produced by asking the SMAPI
mod for everything within **`size = 3`** tiles of the player:

```320:323:env/actions.py
    def observe(self) -> str:
        message = "observe_v2%3"
        ret_str = self._post_message(message)
        return ret_str
```

On the mod side, `GetSurroundings(size)` clamps a square window around the
player's tile to the map bounds:

```2843:2846:StardojoMod/actions/Actions.cs
            int minX = Math.Max(0, xI - size);
            int maxX = Math.Min(mapWidth - 1, xI + size);
            int minY = Math.Max(0, yI - size);
            int maxY = Math.Min(mapHeight - 1, yI + size);
```

That yields up to **7×7 = 49 tiles**. Everything downstream — id→name cleanup,
empty-field pruning, absolute→relative coordinate conversion, the prompt's
`<$surroundings$>` block, and the task evaluators — consumes the resulting
`SurroundingsData` generically.

### The problem

The **screenshot** the agent looks at shows the whole **camera viewport**
(~20×12 ≈ 240 tiles), but its **structured tile list** only describes 49. The
agent can *see* objects in the image that are absent from its tile data. We want
the structured data to cover the same area as the screenshot: the viewport.

> **Viewport vs whole map.** "Viewport" = what the camera currently renders
> (moves with the player, matches the screenshot, ~240 tiles). "Whole map" = the
> entire location including off-screen tiles (~5,000+ on a Farm). This plan targets
> the **viewport**; the whole-map variant is noted at the end.

---

## 2. Key facts that make this cheap

1. **The downstream pipeline is generic.** `obs_preprocess` →
   `_tile_info_preprocess` → `__tile_postprocess` operate on whatever tiles are in
   `SurroundingsData`. The relative-coordinate conversion is keyed off the player,
   so a wider window still renders correctly:

```161:162:env/llm_env.py
            rel_position = [abs_position[0] - center_postion[0], abs_position[1] - center_postion[1]]
            new_tile['position'] = rel_position
```

   **Implication:** if we change *which* tiles fill `SurroundingsData`, the agent
   automatically receives them in the existing relative format. No changes to the
   preprocessing or prompt assembly are required.

2. **`obs_size_x` / `obs_size_y` are vestigial.** They are declared but never used;
   the real window knob is the `observe()` message + the mod:

```264:267:env/stardew_env.py
    def obs_preprocess(self, obs: dict, obs_size_x = 3, obs_size_y = 3) -> dict:
        '''
        ### Observation preprocesser
        - obs_x, y is the view range at x, y dirction (x - obs_size_x to x + obs_size_x), recommand 3 - 4
```

   **Implication:** do **not** waste time changing these args — they do nothing.

3. **`move(x, y)` is player-relative**, the same frame as the surroundings. A wider
   surroundings window stays consistent with how the agent moves (see
   `surroundings-observation.md` and `move_relative` in the mod). No movement
   changes are needed.

---

## 3. Design decision: opt-in, not a replacement

`SurroundingsData` is **also** read by task evaluators, which compare the window
between consecutive steps:

```24:26:env/tasks/farming.py
                self.quantity_change = surrounding_check(self.check_list, obs["surroundingsdata"],
                                                         self.last_obs["surroundingsdata"], True,
                                                         "object_at_tile")
```

Widening the window globally would change what `clear` / `till` / `sow` evaluators
count (they'd react to changes across a much larger area). To avoid silently
altering benchmark behavior, the viewport view must be **opt-in**.

**Mechanism:** reuse the existing integer protocol with a sentinel.
`size = -1` means "viewport mode". This keeps the wire format (`observe_v2%<int>`)
and the entire Python decode path unchanged.

---

## 4. The changes

### Edit 1 — Mod: derive bounds from the viewport (C#)

**File:** `StardojoMod/actions/Actions.cs`, in `GetSurroundings(int size)`.

Replace the four bound lines (2843–2846) with a branch. When `size < 0`, compute
the on-screen tile rectangle from `Game1.viewport` (pixels) divided by
`Game1.tileSize` (64 px); otherwise keep the existing player-centered square.

```csharp
int minX, maxX, minY, maxY;
if (size < 0)
{
    // Viewport mode: every tile currently on screen (matches the screenshot).
    int tile = Game1.tileSize; // 64 px
    minX = Math.Max(0, Game1.viewport.X / tile);
    maxX = Math.Min(mapWidth - 1, (Game1.viewport.X + Game1.viewport.Width) / tile);
    minY = Math.Max(0, Game1.viewport.Y / tile);
    maxY = Math.Min(mapHeight - 1, (Game1.viewport.Y + Game1.viewport.Height) / tile);
}
else
{
    var playPoint = Game1.player.TilePoint;
    minX = Math.Max(0, playPoint.X - size);
    maxX = Math.Min(mapWidth - 1, playPoint.X + size);
    minY = Math.Max(0, playPoint.Y - size);
    maxY = Math.Min(mapHeight - 1, playPoint.Y + size);
}
```

Notes:
- `Game1.viewport` already exposes `.Width` / `.Height` (used by
  `GetGameMetaData`); `.X` / `.Y` are the camera's top-left in pixels.
- `Math.Max(0, …)` handles the negative `viewport.X/Y` that occurs at map edges.
- The rest of `GetSurroundings` (the `tileX`×`tileY` loop, `GetTileInfo`, and the
  shop-counter tagging) is **unchanged**.
- `GatherGameData(size)` already forwards `size` to `GetSurroundings(size)`, so no
  other mod code changes.

### Edit 2 — Python: make the window selectable (opt-in)

**File:** `env/actions.py`, `ActionProxy.observe()`.

```python
def observe(self, surroundings_size: int = 3) -> str:
    # surroundings_size = -1 -> all tiles in the current camera viewport
    message = f"observe_v2%{surroundings_size}"
    ret_str = self._post_message(message)
    return ret_str
```

Default `3` preserves today's behavior exactly.

**File:** `env/stardew_env.py`, where `_get_obs` calls `self.action_proxy.observe()`.
Gate the wider view behind a per-run flag so it's explicit:

- Add a constructor flag (e.g. `self.viewport_obs = False`) to `StarDojo` /
  `StarDojoLLM`.
- In `_get_obs`, call `self.action_proxy.observe(-1 if self.viewport_obs else 3)`.

`StarDojoLLM` (constructed in `run_stardojo`) can then set `viewport_obs=True` to
enable it for a run. No change to `_tile_info_preprocess` or `__tile_postprocess`.

---

## 5. What you get for free

Because only the *source tiles* change, the existing pipeline still:

- maps crop/debris ids → names and prunes empty fields in `obs_preprocess`,
- converts absolute tile coords → **player-relative** `[dx, dy]`,
- flattens to the `<$surroundings$>` prompt block.

The agent now sees ~240 viewport tiles in the same format, matching the screenshot,
and `move(x, y)` remains consistent (relative, same frame).

---

## 6. Trade-offs and caveats

| Concern | Detail | Mitigation |
|---|---|---|
| **Per-tile cost** | `GetTileInfo` loops every debris/furniture/building/warp/NPC **per tile** → `O(tiles × entities)`. 49→~240 tiles is ~5× work, on the game's main thread. | Acceptable for viewport. If it stutters, invert the loops: iterate each entity collection once and bucket results by tile (`Dictionary<(int,int), TileInfo>`). |
| **Prompt size / tokens** | ~240 tiles × several fields per step → much larger prompt; risks cost blow-up and context pressure. | Empty-field pruning already helps; consider summarizing or capping if needed. |
| **Eval behavior** | Evaluators read `SurroundingsData`; a wider window changes their counts. | Opt-in (`size = -1`) leaves default `3` benchmarks untouched. |
| **Mod recompile** | Edit 1 is C# — rebuild `StardojoMod` and redeploy the DLL. | Edit 2 (Python) is hot-reloadable. |
| **mmap cap** | Only affects binary `observe` (4 MB shared-memory buffer). | `observe()` uses `observe_v2` (JSON over socket), which is uncapped. |

---

## 7. Summary of edits

| # | File | Change | Recompile? |
|---|------|--------|------------|
| 1 | `StardojoMod/actions/Actions.cs` | `GetSurroundings`: `size < 0` → viewport bounds from `Game1.viewport / Game1.tileSize` | Yes (C# mod) |
| 2a | `env/actions.py` | `observe(surroundings_size=3)` → `observe_v2%<size>` | No |
| 2b | `env/stardew_env.py` | `viewport_obs` flag; `_get_obs` passes `-1` when enabled | No |

No changes needed to: `_tile_info_preprocess`, `__tile_postprocess`, the prompt
templates, the task evaluators, or the (vestigial) `obs_size_x/y` args.

---

## 8. Variant: whole-map instead of viewport

If the goal is **every tile in the location** rather than the viewport, the only
difference is Edit 1's bounds:

```csharp
minX = 0; maxX = mapWidth - 1;
minY = 0; maxY = mapHeight - 1;
```

This is the ~5,000-tile case: it pulls in off-screen tiles the agent cannot see,
multiplies the per-tile cost and prompt size dramatically, and is best reserved for
analytics or global planning — not for direct injection into the LLM prompt. The
loop-inversion performance fix becomes effectively mandatory in that case.
