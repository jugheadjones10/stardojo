# Plan: expose player **exhaustion** state in the observation

## Goal

Surface Stardew's "exhausted" player state as a first-class, reliable boolean in the
observation the agent sees (and that the in-program `observe()` primitive returns), instead
of only being knowable from the transient on-screen HUD toast.

Why a boolean and not the toast: "exhausted" is a persistent player flag
(`Game1.player.exhausted.Value`), set when the farmer overexerts / passes out and cleared on
sleep. Reading the flag is deterministic; scraping the HUD toast is racy (toasts expire after
a few seconds). `Stamina`/`energy` is already in the obs, but it does **not** tell you the
farmer is in the penalized exhausted state (you can be exhausted with stamina restored after
certain events, and low stamina alone is not the same as the exhausted debuff).

## Data flow recap (where the field has to be threaded)

```
Game1.player.exhausted (C#)
  └─ Actions.GetPlayerData() → PlayerData.Exhausted            [mod, Actions.cs]
       └─ GatherGameData() → GameData.Player                    [mod, Actions.cs]
            └─ JSON over socket: obs["Player"]["Exhausted"]
                 └─ obs_preprocess() return_dict → "exhausted"  [env/stardew_env.py]
                      └─ filter_obs_for_task() CORE_KEYS         [env/obs_profiles.py]
                           └─ <$observation$> (whole-dict template) → LLM
                           └─ observe() primitive return value    [env/llm_env.py]
```

So the change touches **three files** (mod + two Python), and is essentially free on the
prompt side because the active template injects the whole observation dict as JSON.

---

## Step 1 — Mod (C#): emit `Exhausted`

### 1a. Add the field to the `PlayerData` DTO

`StardojoMod/actions/Actions.cs`, `PlayerData` class (~line 1960):

```csharp
public class PlayerData
{
    public string Name { get; set; }
    public int Health { get; set; }
    public float Stamina { get; set; }
    public bool Exhausted { get; set; }   // <-- add
    public int Money { get; set; }
    ...
}
```

### 1b. Populate it in `GetPlayerData()`

`StardojoMod/actions/Actions.cs`, `GetPlayerData()` (~line 2431), next to `Stamina`:

```csharp
var res = new PlayerData {
    Name = Game1.player.Name,
    Health = Game1.player.health,
    Stamina = Game1.player.Stamina,
    Exhausted = Game1.player.exhausted.Value,   // <-- add (NetBool → bool)
    Money = Game1.player.Money,
    ...
};
```

This automatically rides along in both `observe_v2` and `observe_v2_light`, since both call
`ExportGameData_v2 → GatherGameData → GetPlayerData`. No transport changes needed.

> Note: there is a *second*, unrelated `GetPlayerData()` in `StardojoMod/ModEntry.cs` (~line
> 863) used by a debug file export, not by `observe`. Leave it alone (or mirror the field for
> consistency, optional).

### 1c. Rebuild the mod

The C# DLL must be recompiled and redeployed for the new field to appear on the wire.
Building the Python side alone is not enough.

---

## Step 2 — Python env: curate `exhausted` into the processed obs

`env/stardew_env.py`, in `obs_preprocess`'s `return_dict.update({...})` block, next to the
existing `health`/`energy` (~line 354):

```python
"health": str(obs["Player"]["Health"]),
"energy": str(obs["Player"]["Stamina"]),
"exhausted": obs["Player"]["Exhausted"],   # <-- add (bool)
"money": str(obs["Player"]["Money"]),
```

Keep it a real `bool` (not stringified) so the template renders `true`/`false` and programs
can branch on it directly. The trailing `lowercase_keys()` pass keeps the key as
`"exhausted"`.

> Backward-compat guard (optional but recommended while old mod builds may still be in use):
> `obs["Player"].get("Exhausted", False)` so a pre-rebuild mod doesn't `KeyError`.

---

## Step 3 — Keep it through task filtering

`env/obs_profiles.py`: `exhausted` is player-global and useful for every task, so add it to
`CORE_KEYS` (~line 18) so it survives whitelist filtering for non-pass-through task types:

```python
CORE_KEYS = frozenset({
    ...
    "health", "energy", "money", "exhausted",
    ...
})
```

(For `open`/`farming` clear-farm runs filtering is pass-through/disabled, so this matters only
for the filtered task types — but it's the correct home for a universal player stat.)

---

## Step 4 — Prompt: nothing required for the active template

The live planner (`stardojo_stalley_agent.py`) renders the **entire** processed observation as
JSON via the single `<$observation$>` placeholder
(`agent/res/stardew/prompts/templates/action_planning_open_clear_farm.md`). Once Steps 1–3
land, `"exhausted": false` simply appears inside that JSON — no template edit needed.

Optional polish: mention the field in that template's observation preamble so the model knows
what it means, e.g. add a sentence: *"`exhausted` is true when the farmer is over-exerted;
prefer ending the day / sleeping rather than continuing strenuous actions."*

> Legacy granular templates (e.g. `action_planning_open.md`, which has explicit `Energy:
> <$energy$>` lines) are **not** used by the stalley agent. If any of those are revived, add a
> matching `Exhausted:\n<$exhausted$>` paragraph there too.

---

## Step 5 — `observe()` primitive parity (automatic)

`StarDojoLLM._get_llm_observation` (`env/llm_env.py`) builds from the same
`_get_state_obs → _process_obs → filter_obs_for_task` chain, so an in-program
`observe()["exhausted"]` returns the same boolean. No extra work; this is the point of routing
both paths through `obs_preprocess`.

---

## Verification

1. **Mod build** succeeds and deploys the new DLL.
2. **Raw obs** contains the field: a quick `observe()` (or `debug_get_obs`) shows
   `Player.Exhausted` in the JSON.
3. **Processed obs** shows top-level `"exhausted"`: check a fresh
   `runs/<id>/observations.jsonl` row's `params.observation.exhausted`.
4. **Filtered task types** still include it (set a filtered task type, confirm not dropped).
5. **Behavioral sanity**: drive stamina negative in a test save until the farmer passes out /
   becomes exhausted, confirm the flag flips `true`, and `false` again after sleeping.

## Files touched

| File | Change |
|---|---|
| `StardojoMod/actions/Actions.cs` | `PlayerData.Exhausted` field + populate in `GetPlayerData()` |
| `env/stardew_env.py` | curate `"exhausted"` into `obs_preprocess` return_dict |
| `env/obs_profiles.py` | add `"exhausted"` to `CORE_KEYS` |
| (optional) `action_planning_open_clear_farm.md` | one sentence documenting the field |
| (rebuild) Stardojo mod DLL | required for the new field to reach Python |
