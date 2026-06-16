# Surfacing blocking game-events (exhaustion sleep, level-up / save menus, fades)

## Problem

When the game enters a non-interactive event — the player passing out from exhaustion,
the end-of-day `SaveGameMenu` / `LevelUpMenu` / `ShippingMenu`, or any `fadeToBlack`
transition — action primitives (`use`, `turn`, `interact`, …) hang until the Python
socket times out (5s each, see `ActionProxy._post_message`), producing a storm of
`Error: timed out` and wasting minutes per event. The agent's program has no way to know
this is happening: the timed-out calls return `None` (silently swallowed), and the
observation does not name these menus or expose the transient event flags.

The mod *already detects* every one of these states; it just consumes them internally to
decide whether to keep waiting, and never reports them. This plan surfaces that
information through **two complementary channels**: the observation (so the program can
proactively avoid acting) and the primitive return values (so a blocked call fails fast
and self-describes instead of timing out).

## Root cause (reference)

`waitForReady` blocks any action command until the game is interactable:

```266:298:StardojoMod/ModEntry.cs
            while (true)
            {
                var usingTool = Game1.player.UsingTool;
                ...
                var passingOut = Game1.player.FarmerSprite.isPassingOut();
                var activeClickableMenu = Game1.activeClickableMenu;
                var fading = Game1.fadeToBlack;
                if (activeClickableMenu is StardewValley.Menus.SaveGameMenu)
                {
                    await Task.Delay(100);
                    continue;
                }
                var canExit = !usingTool && !paused && !usingWeapon && !toolAnimation && !passingOut && !fading;
                if (canExit) { break; }
                else { ... await Task.Delay(100); }
            }
```

`observe_v2` / `observe_v2_light` are exempt from `waitForReady` (early-return allowlist
at `ModEntry.cs:260`), so `observe()` returns even mid-event — which is what makes the
observation channel viable.

The dispatcher already writes a method's return value back to the socket, defaulting to
`"Message received"` for `void` commands:

```243:252:StardojoMod/ModEntry.cs
                        string? returnValueS = returnValue?.ToString();
                        byte[] msg = Encoding.ASCII.GetBytes((returnValueS ?? "Message received") + "<EOF>");
                        ...
                        await stream.WriteAsync(msg, 0, msg.Length);
```

So surfacing through return values is mostly about (a) the mod producing a meaningful
string instead of blocking, and (b) the Python side parsing it instead of discarding it.

---

## Part A — Surface event state in the observation (additive, low-risk)

### A1. Name every menu (so `LevelUpMenu` etc. stop collapsing to "No Menu")

`GetCurrentMenuData` only special-cases a handful of menu types; everything else falls to
`else -> null`, which `GatherGameData` turns into `{ type = "No Menu" }`
(`Actions.cs:2333`). A `LevelUpMenu`, `SaveGameMenu`, or `ShippingMenu` is therefore
invisible to the agent.

**Change** (`Actions.cs`, `GetCurrentMenuData` final `else`):

```csharp
            else
            {
                // Fallback: still report the concrete menu type so the agent can see
                // blocking menus (LevelUpMenu, SaveGameMenu, ShippingMenu, GameMenu, …)
                // even when we don't extract structured contents for them.
                return new CurrentMenuData
                {
                    type = menu.GetType().Name
                };
            }
```

No Python change needed — `obs_preprocess` already passes `CurrentMenuData` through as
`current_menu` (`env/stardew_env.py:383`), and `current_menu` is already in
`obs_profiles.CORE_KEYS`. The program reads `obs["current_menu"]["type"]`.

### A2. Export the transient event flags

Add the busy flags the mod already computes to the observation so `observe()` reports
"I'm mid-event" even though it bypasses `waitForReady`.

**Mod — extend `GameStateData`** (`Actions.cs:2071`):

```csharp
        public class GameStateData
        {
            public int Time { get; set; }
            public int DayOfMonth { get; set; }
            public string Season { get; set; }
            public int Year { get; set; }
            public string Weather { get; set; }
            // Transient "game is busy / non-interactive" flags. True while an event,
            // cutscene, menu transition, pass-out, or tool animation is in progress.
            public bool PassingOut { get; set; }
            public bool FadeToBlack { get; set; }
            public bool EventUp { get; set; }
            public bool UsingTool { get; set; }
        }
```

Populate them where `gameStateData` is built in `GatherGameData`:

```csharp
            // (in the GameStateData initializer)
                PassingOut = Game1.player.FarmerSprite.isPassingOut(),
                FadeToBlack = Game1.fadeToBlack,
                EventUp = Game1.eventUp,
                UsingTool = Game1.player.UsingTool,
```

**Python — expose them** (`env/stardew_env.py`, inside the `return_dict.update({...})`
block near line 369):

```python
            "event_state": {
                "passing_out": obs["GameState"]["PassingOut"],
                "fade_to_black": obs["GameState"]["FadeToBlack"],
                "event_up": obs["GameState"]["EventUp"],
                "using_tool": obs["GameState"]["UsingTool"],
            },
```

**Whitelist it** so it survives `--obs_filtering` (`env/obs_profiles.py`, add to
`CORE_KEYS`):

```python
    "health", "energy", "money", "exhausted", "event_state",
```

> Note: keys are lowercased by `lowercase_keys`, so the program reads
> `obs["event_state"]["passing_out"]`.

---

## Part B — Surface blocking events in primitive return values (fixes the timeout)

### B1. Mod: bound `waitForReady` and report a `busy:<reason>` instead of spinning

Today `waitForReady` returns `Task` (no value) and loops forever until interactable.
Change it to return a reason string when it gives up, so the caller can short-circuit.

**`waitForReady` → `Task<string?>`** (`ModEntry.cs:258`):

```csharp
        // Returns null once the game is interactable. Returns "busy:<reason>" if a
        // blocking event is in progress and either (a) it is a known long event we should
        // not wait out, or (b) the bounded wait budget is exhausted. Keeping the cap below
        // the Python socket timeout (5s for non-move commands) means the caller gets an
        // informative reply instead of a silent timeout.
        private async Task<string?> waitForReady(string methodName)
        {
            if (methodName is "resume" or "pause" or "observe" or "get_surroundings"
                or "load_game_record" or "observe_v2" or "observe_v2_light")
            {
                return null;
            }

            int waited = 0;
            const int maxWaitTicks = 40;   // 40 * 100ms ≈ 4s, under the 5s socket timeout

            while (true)
            {
                var passingOut = Game1.player.FarmerSprite.isPassingOut();
                var fading = Game1.fadeToBlack;
                var menu = Game1.activeClickableMenu;

                // Known long / unrecoverable-by-waiting events: bail immediately so the
                // agent is told what is happening rather than blocking ~4s first.
                if (passingOut) return "busy:passing_out";
                if (menu is StardewValley.Menus.SaveGameMenu) return "busy:menu:SaveGameMenu";
                if (menu is StardewValley.Menus.LevelUpMenu) return "busy:menu:LevelUpMenu";

                var usingTool = Game1.player.UsingTool;
                var paused = Game1.paused;
                var usingWeapon = Game1.player.FarmerSprite.isUsingWeapon();
                var toolAnimation = Game1.player.FarmerSprite.isOnToolAnimation();

                var canExit = !usingTool && !paused && !usingWeapon && !toolAnimation
                              && !passingOut && !fading;
                if (canExit) return null;

                if (waited++ >= maxWaitTicks)
                {
                    // Transient state (tool/weapon animation, brief fade) that did not
                    // clear in time. Report it so the call fails fast and the agent can
                    // re-observe and retry rather than eating a socket timeout.
                    if (fading) return "busy:fading";
                    if (toolAnimation || usingWeapon || usingTool) return "busy:using_tool";
                    return "busy:unknown";
                }
                await Task.Delay(100);
            }
        }
```

**Short-circuit in `HandleMessageInMain`** (`ModEntry.cs:340`): if `waitForReady`
returns a reason, return it as the response without invoking the method.

```csharp
            var busy = await waitForReady(methodName);
            if (busy != null)
            {
                LogToFile($"not ready, returning {busy} for method: {methodName}");
                return busy;          // dispatcher writes "busy:<reason><EOF>"
            }
```

> Design note: `use`/`interact` issue a `turn` then a `use`/`interact` (two `_post_message`
> calls). With the bounded wait, the first sub-call returns `busy:*` quickly, the second
> too — both fast, both reporting the same reason. We surface the reason from the final
> sub-call (see B2).

### B2. Python: parse the action reply instead of discarding it

Add one shared parser and have the `void` `ActionProxy` methods return it. This mirrors
`move`'s existing `(success, reason)` contract and feeds the execution trace.

**`env/actions.py` — shared parser:**

```python
    def _parse_action_response(self, raw: str | None) -> tuple[bool, str | None]:
        """Parse a generic (non-move) action reply into (success, reason_or_none).

        - None                -> (False, "no_response")   # socket timeout / mod down
        - "busy:<reason>"     -> (False, "busy:<reason>")  # blocking event in progress
        - anything else       -> (True, None)              # e.g. "Message received"
        """
        if raw is None:
            return False, "no_response"
        text = raw.strip()
        if text.startswith("busy:"):
            return False, text
        return True, None
```

Have each `void` action method return `self._parse_action_response(self._post_message(...))`:
`use`, `turn`, `interact`, `choose_item`, `craft`, `choose_option`, `attach_item`,
`unattach_item`, `exit_menu`, `open_map`. For `use`/`interact`, surface the *final*
sub-call's result:

```python
    def use(self, direction: int) -> tuple[bool, str | None]:
        self.turn(direction)                         # response ignored; same state as below
        return self._parse_action_response(self._post_message("use"))

    def interact(self, direction: int) -> tuple[bool, str | None]:
        self.turn(direction)
        return self._parse_action_response(self._post_message("interact"))

    def turn(self, direction: int) -> tuple[bool, str | None]:
        if direction < 0 or direction > 3:
            return False, "invalid_direction"
        return self._parse_action_response(self._post_message(f"turn%{direction}"))
```

**`basic_skills.py` — return the pair from the skill wrappers** so it lands in the trace.
E.g.:

```python
@register_skill("use")
def use(direction):
    """... Returns (success, reason): (True, None) on success; (False, reason) on failure,
    where reason may be "no_response" (timeout) or "busy:<state>" (a blocking game event
    such as busy:passing_out, busy:menu:LevelUpMenu, busy:fading)."""
    direction_int = _dir_to_int(direction)
    return actionproxy.use(direction_int)
```

Update the docstrings of `use`/`turn`/`interact`/`choose_item`/etc. with a `Returns:`
section documenting the new contract and the `busy:*` / `no_response` reason codes
(mirroring how `move`'s docstring enumerates its reason codes).

### Reason-code vocabulary

| reason                    | meaning                                                       |
|---------------------------|---------------------------------------------------------------|
| `no_response`             | socket timeout / mod unresponsive                             |
| `busy:passing_out`        | player is passing out from exhaustion (day is effectively over)|
| `busy:menu:SaveGameMenu`  | end-of-day save in progress                                   |
| `busy:menu:LevelUpMenu`   | level-up dialog blocking input                                |
| `busy:fading`             | screen fade/transition in progress                            |
| `busy:using_tool`         | tool/weapon animation did not clear within the wait budget    |
| `busy:unknown`            | some other non-interactable state                             |

---

## Prompt updates (`stalley_one_shot_v1.md`)

- Document that action primitives return `(success, reason)` and that `reason` may be
  `no_response` or `busy:<state>`; the program should treat `busy:passing_out` /
  `busy:menu:*` as a hard stop (return `(False, reason)`), and may briefly re-`observe()`
  and retry on `busy:fading` / `busy:using_tool`.
- Document the new `event_state` block and the now-reliable `current_menu.type`, and that
  the program should check `exhausted` / `energy` / `event_state.passing_out` to stop
  before the game force-sleeps the player (complements the existing energy guideline).

---

## Tests

Python (specs/):
- `_parse_action_response`: `None -> (False, "no_response")`, `"busy:passing_out" ->
  (False, "busy:passing_out")`, `"Message received" -> (True, None)`,
  whitespace-trimming.
- `ActionProxy.use/turn/interact` return the parsed pair (inject a fake `_post_message`).
- `obs_preprocess` emits `event_state` from a fixture obs containing the new
  `GameState` flags, and `filter_obs_for_task` keeps `event_state` (it's in `CORE_KEYS`).
- Skill-registry / executor: a traced `use()` records `(success, reason)` in the trace
  (the original "surface what's going on" goal).

Mod (C#): no unit harness in-repo; verify manually that a forced exhaustion sleep and an
end-of-day level-up return `busy:*` quickly and that `observe()` reports the new fields.

---

## Risks / compatibility

- **Return-type change**: `ActionProxy.use/turn/interact/choose_item/...` go from `None`
  to `(bool, str|None)`. Audit callers — the RL path `convert_discrete_into_commands`
  calls these and ignores returns (safe); `SkillExecutor` traces returns (improved). Grep
  for any code doing `if not actionproxy.use(...)` style checks.
- **Double `_post_message` in use/interact**: unchanged from today (still a `turn` + the
  action); we just read the second reply. Acceptable.
- **`maxWaitTicks` tuning**: 4s keeps the reply under the 5s non-move socket timeout. If a
  legitimate tool animation routinely takes longer, raise the per-command socket timeout
  in tandem, or lengthen the cap and the timeout together.
- **Substring timeout matching** in `_post_message` is unchanged; this plan does not touch
  it. (`busy:*` replies come back well within the existing timeouts.)

## Open questions

- Should `busy:fading` / `busy:using_tool` auto-retry inside the primitive (bounded) so
  the model doesn't have to, or always be surfaced to the model? (Plan currently surfaces;
  retry is left to the program.)
- Do we want an explicit `is_night` / `time >= 2600` convenience flag in `event_state`, or
  leave time-based stopping to the program reading `time`?
