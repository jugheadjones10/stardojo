# Plan: lightweight screenshot-less `observe()` (`observe_v2_light`)

## Goal

Make the in-program `observe()` primitive cheap by fetching **game state only** — no
screenshot. Today every `observe()` triggers a full observation, whose response payload is
dominated by the base64-encoded screenshot (~viewport*4 bytes → ~8 MB raw, ~11 MB base64)
serialized into JSON and pushed over the socket. Generated programs call `observe()` in
tight loops (e.g. once per tool swing), so this transfer cost stacks up and makes the game
feel like it grinds to a halt.

The fix: a new **mod command** `observe_v2_light%{size}` that returns the exact same JSON as
`observe_v2` but with `ScreenShot` set to null, plus a **Python** path that uses it for
`observe()` while the per-step planning obs keeps using the full (screenshot-bearing) fetch.

## Why `observe_v2_light` (the name matters)

The Python socket layer routes observe responses by substring. In `ActionProxy._post_message`:

```206:207:env/actions.py
            client_socket.sendall(message.encode('utf-8'))
            is_observe = "observe" in message and "observe_v2" not in message
```

- `is_observe == True` → read the reply from the **mmap** file (legacy `observe`).
- `is_observe == False` → read the reply from the **socket** until `<EOF>` (this is how
  `observe_v2` already works).

Because `"observe_v2_light"` contains `"observe_v2"`, `is_observe` is `False` → it uses the
socket path (correct), and `"observe" in message` is `True` → it gets the 30 s timeout
branch. **So no change to `_post_message` is required.** This is exactly why we picked this
name over `observe_state`.

On the mod side, command dispatch is reflection-based on the first `%`-separated token:

```333:336:StardojoMod/ModEntry.cs
            var method = typeof(ActionsAPI).GetMethod(methodName);
            if (method == null)
            {
                method = typeof(InitTaskAPI).GetMethod(methodName);
            }
```

So the command `observe_v2_light%3` invokes `ActionsAPI.observe_v2_light("3", mod)`. String
return values are framed with `<EOF>` and sent over the socket:

```247:251:StardojoMod/ModEntry.cs
                        string? returnValueS = returnValue?.ToString();
                        byte[] msg = Encoding.ASCII.GetBytes((returnValueS ?? "Message received") + "<EOF>");
                        ...
                        await stream.WriteAsync(msg, 0, msg.Length);
```

## The contract

- **Command:** `observe_v2_light%{surroundings_size}`
- **Response:** identical JSON to `observe_v2`, except `ScreenShot` is `null` (everything
  else — `Player`, `GameState`, `Farm`, `SurroundingsData`, `Crops`, `Buildings`, etc. —
  byte-for-byte the same).
- **Transport:** socket, `<EOF>`-terminated string (same as `observe_v2`).
- **Readiness:** returns immediately (does not wait on tool/animation state), like `observe_v2`.

## Mod-side changes (C#)

### 1. `StardojoMod/actions/ActionsAPI.cs` — new entry point

```csharp
public static string observe_v2_light(string sizeS, Mod mod)
{
    var size = int.Parse(sizeS);
    // Same data as observe_v2 but without the screenshot payload.
    var data = Actions.ExportGameData_v2(size, mod, includeScreenshot: false);
    mod.Monitor.Log("light data received");
    return data;
}
```

### 2. `StardojoMod/actions/Actions.cs` — thread an `includeScreenshot` flag

`ExportGameData_v2` and `GatherGameData` gain an optional flag (defaults preserve current
behavior). Only `ScreenShot` is affected.

```csharp
public static string ExportGameData_v2(int size, Mod mod, bool includeScreenshot = true)
{
    var gameData = GatherGameData(size, mod, includeScreenshot);
    var settings = new JsonSerializerSettings
    {
        ReferenceLoopHandling = ReferenceLoopHandling.Ignore,
        Formatting = Formatting.Indented
    };
    var j_info = JsonConvert.SerializeObject(gameData, settings);
    return j_info;
}

private static GameData GatherGameData(int size, Mod mod, bool includeScreenshot = true)
{
    ...
    var res = new GameData()
    {
        Player = playerData,
        ...
        // pixelData is the continuously-captured back buffer; skip it for the light fetch
        // so we don't serialize / transfer ~11 MB of base64 per call.
        ScreenShot = includeScreenshot ? pixelData : null,
        ...
    };
    return res;
}
```

> Note: `pixelData` is captured on an ongoing basis by `updatePixelData` (GPU back-buffer
> read), independent of `observe`. The light path does not change that background capture;
> it only avoids **serializing and transferring** the screenshot in the response — which is
> the dominant per-call cost.

### 3. `StardojoMod/ModEntry.cs` — make it skip the readiness wait

`observe_v2` returns immediately; mirror that for the light variant so a mid-program poll
doesn't block on tool/animation state.

```260:263:StardojoMod/ModEntry.cs
            if (methodName == "resume" || methodName == "pause" || methodName == "observe" || methodName == "get_surroundings" || methodName == "load_game_record" || methodName == "observe_v2")
            {
                return;
            }
```

becomes:

```csharp
            if (methodName == "resume" || methodName == "pause" || methodName == "observe"
                || methodName == "get_surroundings" || methodName == "load_game_record"
                || methodName == "observe_v2" || methodName == "observe_v2_light")
            {
                return;
            }
```

## Python-side changes

The key design point: **only `observe()` uses the light path.** The per-step planning obs
must keep fetching the screenshot (the LLM still receives the image via `image_paths`), so
`_get_processed_obs()` is unchanged and a new parallel path feeds `observe()`.

### 1. `env/actions.py` — new proxy method (no `_post_message` change)

```python
def observe_light(self, surroundings_size: int = 3) -> str:
    """State-only observation (no screenshot). Mirrors observe() but calls the mod's
    observe_v2_light command, whose response omits the ScreenShot payload."""
    message = f"observe_v2_light%{surroundings_size}"
    return self._post_message(message)
```

(Routing/timeout already correct because the message contains `observe_v2`; see above.)

### 2. `env/stardew_env.py` — state-only fetch + guard media side-effects

Add a sibling to `_get_obs` that skips the base64 decode / numpy reshape and tells
`obs_preprocess` not to touch media:

```python
def _get_state_obs(self) -> dict:
    """Game state only (no screenshot). Used by the observe() primitive."""
    obs_json = json.loads(self.action_proxy.observe_light(self.surroundings_size))
    obs_json['Player']['Position'] = [obs_json['Player']['Position']['X'],
                                      obs_json['Player']['Position']['Y']]
    # No ScreenShot to decode; skip image save / video frame writes.
    return self.obs_preprocess(obs_json, 3, 3, process_media=False)
```

Guard the two screenshot-dependent blocks in `obs_preprocess` behind a new
`process_media` flag (and a defensive null check, since `ScreenShot` is now `null`):

```python
def obs_preprocess(self, obs: dict, obs_size_x=3, obs_size_y=3, process_media: bool = True) -> dict:
    if process_media and self.image_save_path is not None and obs.get('ScreenShot') is not None:
        ...   # existing JPEG-save block, unchanged
    if process_media and self.output_video and obs.get('ScreenShot') is not None:
        ...   # existing video-frame block, unchanged
    # ...rest of obs_preprocess (surroundings/crop remapping, return_dict, lowercase) unchanged
```

`image_paths` is still set from `self.image_paths` (the last full-step screenshots), which is
harmless because `observe()` strips `image_paths` from the canonical observation anyway.

### 3. `env/llm_env.py` — route `observe()` through the light path

Add a state-only processed path and point `_get_observation` (which backs
`obs_provider`/`observe()`) at it. Leave `_get_processed_obs` (planning) untouched.

```python
def _get_state_processed_obs(self):
    obs = super()._get_state_obs()
    obs['action'] = self.last_action
    obs = self._process_obs(obs)   # tile/inventory/time; pop('screenshot') is a no-op now
    return filter_obs_for_task(obs, self.task_type, config.obs_filtering_enabled)

def _get_observation(self) -> dict:
    obs = self._get_state_processed_obs()
    return {k: v for k, v in obs.items() if k not in OBSERVATION_TRANSPORT_KEYS}
```

(`_process_obs` already does `obs.pop('screenshot', None)`; with the light fetch the key is
`None`/absent, so the pop is a harmless no-op.)

## Why parity and serializability still hold

- Both the planning obs and `observe()` run the same `_process_obs` + `filter_obs_for_task`
  and strip `image_paths`. The planning path already drops `screenshot` in `_process_obs`,
  so **neither** representation contains a screenshot — the dict **shapes are identical**;
  only the fetch cost/timing differs. The existing prompt↔`observe()` parity test continues
  to hold.
- The light response carries `ScreenShot: null` → lowercases to `screenshot: None` →
  popped by `_process_obs`. No numpy array is ever produced on this path, so the result is
  JSON-serializable by construction.

## Risks / edge cases

- **Lockstep deploy:** `observe()` will fail until the mod ships `observe_v2_light`
  (reflection won't find the method → mod logs "No such method", Python gets an empty/None
  reply). Land the mod build and the Python change together.
- **Mod field name:** if the mod omits `ScreenShot` entirely (NullValueHandling.Ignore)
  rather than emitting `null`, Python is still fine — `obs.get('ScreenShot')` is `None`
  either way.
- **Background capture unchanged:** this does not reduce the cost of `updatePixelData`'s
  ongoing GPU back-buffer reads; it only removes the per-`observe` serialize+transfer. If
  the back-buffer read itself proves costly, that's a separate follow-up (e.g. gate capture
  on sample rate, already partially present via `sampleRate`).
- **Other callers of `obs_preprocess`/`ExportGameData_v2`:** the new params default to the
  current behavior, so existing call sites are unaffected.

## Test plan

1. **Python unit (no game):** stub `action_proxy.observe_light` to return an `observe_v2`-shaped
   JSON string with `"ScreenShot": null`; assert `_get_state_obs()` returns a dict with no
   numpy screenshot and that `obs_preprocess(..., process_media=False)` does not call image
   save / video write (e.g. with `image_save_path` set + a temp dir, assert no file written).
2. **Serializability:** `_get_state_processed_obs()` (with the stub) is `json.dumps`-able and
   has no `screenshot` key.
3. **Parity:** the canonical observation shape from the light path matches the planning
   path's shape (same keys after stripping `image_paths`).
4. **Mod build:** compile `StardojoMod`; smoke-test `observe_v2_light%3` returns valid JSON
   with `ScreenShot: null` and is materially smaller than `observe_v2%3`.
5. **Live latency check:** measure wall-clock per `observe()` before/after; confirm the
   debris-clearing skill no longer stalls the game.

## Files touched

- `StardojoMod/actions/ActionsAPI.cs` — add `observe_v2_light`.
- `StardojoMod/actions/Actions.cs` — `includeScreenshot` flag on `ExportGameData_v2` / `GatherGameData`.
- `StardojoMod/ModEntry.cs` — add `observe_v2_light` to the `waitForReady` early-return list.
- `env/actions.py` — add `ActionProxy.observe_light`.
- `env/stardew_env.py` — add `_get_state_obs`; add `process_media` flag to `obs_preprocess`.
- `env/llm_env.py` — add `_get_state_processed_obs`; point `_get_observation` at it.
- `specs/` — light-path unit + serializability + parity tests.
