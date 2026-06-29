# Consolidate level-up handling into the `choose_option` primitive

## Goal

Let the agent dismiss the end-of-day level-up menu — and **choose a profession** on skill
levels 5 & 10 — through the existing `choose_option` primitive instead of a dedicated
`confirm_level_up` primitive. The agent should read the choices from the observation
(`current_menu.responses`, already implemented) and select one by index, exactly the way it
answers the "do you want to go to sleep?" Yes/No `DialogueBox`.

This replaces the `confirm_level_up` primitive that currently exists (added in a prior step).

## Context / how we got here

`choose_option` is a single menu-interaction verb that **dispatches on the active menu type**.
The agent always calls `choose_option(index)`; the mod decides what that means based on which
menu is open:

```182:225:StardojoMod/actions/ActionsAPI.cs
        public static void choose_option(string index, string quality, string direction, Mod mod)
        {
            int indexI = int.Parse(index);
            ...
            if (indexI <= 0)
            {
                Actions.exit_menu();
            }
            else
            {
                indexI = indexI - 1;
            }
            if (Game1.activeClickableMenu is ShopMenu)
            {
                ...
            }
            else if (Game1.activeClickableMenu is DialogueBox)
            {
                Actions.select_dialogue(indexI, mod);
            }
            else if (Game1.activeClickableMenu is ItemGrabMenu)
            {
                ...
            }
            else
            {
                Actions.exit_menu();
            }
        }
```

For the sleep dialogue, `DialogueBox` options are surfaced to the agent in
`current_menu.responses`, and `select_dialogue` selects one by **routing a synthetic
left-click to the response component**. Every menu `choose_option` supports works this way:
"selecting option *i*" == "clicking component *i*".

We originally added a separate `confirm_level_up` primitive because the level-up menu does
**not** fit that model, for two reasons:

1. **The busy-gate blocks every non-allowlisted command while a `LevelUpMenu` is up.**
   `waitForReady` bails immediately so the agent can't even reach the menu:

```301:304:StardojoMod/ModEntry.cs
                if (activeClickableMenu is StardewValley.Menus.LevelUpMenu)
                {
                    Monitor.Log($"{methodName} not ready: LevelUpMenu", LogLevel.Debug);
                    return "busy:menu:LevelUpMenu";
                }
```

2. **`LevelUpMenu.receiveLeftClick` is a no-op.** The decompiled menu overrides
   `receiveLeftClick(x, y)` to an empty body and reads raw mouse state inside its own
   `update()` loop. So the click-routing `choose_option` uses (e.g. `select_dialogue`) does
   nothing on it. The menu has to be driven through its public state machine
   (`okButtonClicked()` for a regular level; `professions.Add(...)` +
   `getImmediateProfessionPerk(...)` + `RemoveLevelFromLevelList()` + `isActive = false` for a
   profession level — `okButtonClicked()` alone silently drops the profession).

The realization that unlocks consolidation: reason (1) is a *policy* choice, not a hard
constraint. If we make the busy-bail **conditional on the command name** — keep bailing for
everything except `choose_option` — then `choose_option` reaches the menu and we can give it a
`LevelUpMenu` branch that drives the state machine. Reason (2) doesn't go away, but it's
internal: the `LevelUpMenu` branch just won't share the click-routing code the other branches
use.

## Is this the right approach?

It's a reasonable trade, and it's what we're choosing, but it's worth being honest about the
tension:

- **Pro:** one menu-interaction verb for the agent. The agent's mental model is uniform —
  "read `current_menu.responses`, call `choose_option(index)`" — across dialogues, shops, and
  now level-ups. One fewer primitive in the action set and one fewer entry in the
  `waitForReady` allowlist.
- **Con:** `waitForReady` gains knowledge of a specific action name (`"choose_option"`) and a
  specific menu's semantics. That coupling is a mild smell — the gate is supposed to be a
  generic "is the game interactable?" check, and now it encodes "…unless this is the command
  that interacts with this menu." We accept it because the alternative (a dedicated primitive)
  spreads level-up handling across an extra verb + allowlist entry, and the agent-facing
  benefit of a single verb is real.
- **Note:** the "reuse" is partly superficial. `choose_option`'s `LevelUpMenu` branch shares
  the *entry point and the index convention* with the other branches, but **not** the
  implementation (it drives a state machine instead of routing a click). That's fine — a
  shared, predictable interface is the point — but we shouldn't pretend it collapses into the
  existing dispatch logic.

Mitigation for the coupling smell: centralize the "which commands may act on a blocking menu"
decision in one clearly-named place (a small helper / explicit comment) rather than scattering
`methodName == "choose_option"` checks.

---

## Changes

### C1. Make the `LevelUpMenu` busy-bail conditional; drop `confirm_level_up` from the allowlist

**Context.** This is the change that makes consolidation possible. Today `waitForReady`
allowlists `confirm_level_up` (returns `null` early, fully bypassing all busy checks) and
unconditionally bails on `LevelUpMenu` for everything else. We want the opposite shape: no
special allowlist entry, but the `LevelUpMenu` bail skipped for `choose_option` so it can act
on the menu while every other action still gets the informative `busy:menu:LevelUpMenu`
reason.

Note we deliberately do **not** allowlist `choose_option` (which would skip the
`passingOut` / `SaveGameMenu` / animation checks too). We only want it exempt from the
`LevelUpMenu` check specifically, so it still respects every other blocking state.

File: [`StardojoMod/ModEntry.cs`](StardojoMod/ModEntry.cs)

Remove `confirm_level_up` from the allowlist:

```csharp
            if (methodName == "resume" || methodName == "pause" || methodName == "observe" || methodName == "get_surroundings" || methodName == "load_game_record" || methodName == "observe_v2" || methodName == "observe_v2_light")
            {
                return null;
            }
```

Make the `LevelUpMenu` bail conditional:

```csharp
                // choose_option is the one command allowed to act on the LevelUpMenu (it
                // presses OK / picks a profession). Every other command still gets the
                // informative busy reason so it fails fast instead of no-op'ing silently.
                if (activeClickableMenu is StardewValley.Menus.LevelUpMenu && methodName != "choose_option")
                {
                    Monitor.Log($"{methodName} not ready: LevelUpMenu", LogLevel.Debug);
                    return "busy:menu:LevelUpMenu";
                }
```

> The `SaveGameMenu` and `passingOut` bails above are unchanged. When the `LevelUpMenu` is the
> active menu, `choose_option` falls through to the normal `canExit` check; at end-of-night the
> player isn't using a tool / passing out, so `canExit` is true and the command proceeds. (If a
> brief `fadeToBlack` is in progress it may return `busy:fading` and the agent retries — see
> Pitfalls.)

### C2. Give `choose_option` a `LevelUpMenu` branch and a string return; delete `confirm_level_up`

**Context.** `choose_option` is currently `void`, so its reply is always the generic
`"Message received"` ack (which parses to `(True, None)`). To let it act on the level-up menu
and report level-up-specific failures, it needs (a) a `LevelUpMenu` branch handled *before* the
generic `index <= 0 → exit_menu` rule (closing a `LevelUpMenu` would drop a profession), and
(b) a string return so failure reasons can surface. The state-machine logic already lives in
`confirm_level_up`; we move it into a private helper and delete the public `confirm_level_up`.

File: [`StardojoMod/actions/ActionsAPI.cs`](StardojoMod/actions/ActionsAPI.cs)

Rework `choose_option` to return a string and intercept `LevelUpMenu` first:

```csharp
        // Returns "true" on success, "false%<reason>" for level-up-specific failures
        // (no_level_up_menu / level_up_not_ready), or the generic ack for other menus.
        public static string choose_option(string index, string quality, string direction, Mod mod)
        {
            int indexI = int.Parse(index);
            int qualityI = int.Parse(quality);
            int directionI = int.Parse(direction);

            // LevelUpMenu must be handled before the generic index<=0 "close" rule, because
            // closing it would fire okButtonClicked() and silently drop a profession. It also
            // can't be driven by click-routing (its receiveLeftClick is a no-op), so it gets a
            // bespoke state-machine path. `indexI` is the 1-based choice the agent picked from
            // current_menu.responses (ignored on a regular level-up, which only has "OK").
            if (Game1.activeClickableMenu is LevelUpMenu levelUpMenu)
            {
                return ResolveLevelUp(levelUpMenu, indexI, mod);
            }

            if (indexI <= 0)
            {
                Actions.exit_menu();
            }
            else
            {
                indexI = indexI - 1;
            }
            if (Game1.activeClickableMenu is ShopMenu)
            {
                if (directionI == 0) { Actions.buy_from_shop(indexI, qualityI, mod); }
                else { Actions.sell_to_shop_by_index(indexI, mod); }
            }
            else if (Game1.activeClickableMenu is DialogueBox)
            {
                Actions.select_dialogue(indexI, mod);
            }
            else if (Game1.activeClickableMenu is ItemGrabMenu)
            {
                if (directionI == 0) { take_from_chest(index, quality, mod); }
                else { put_to_chest(index, quality, mod); }
            }
            else
            {
                Actions.exit_menu();
            }
            return "true";
        }
```

Add the private helper (this is the body of the old `confirm_level_up`, minus the
"no LevelUpMenu" guard since the caller already type-checked):

```csharp
        // Drives the LevelUpMenu state machine. `choice` is the 1-based profession index
        // (matching current_menu.responses[].responseKey); 0 / out-of-range falls back to the
        // first option so a run never stalls. Once isActive flips false the menu's own
        // update() calls exitThisMenu() and the end-of-night menu stack advances on its own.
        private static string ResolveLevelUp(LevelUpMenu menu, int choice, Mod mod)
        {
            if (!menu.isActive || !menu.informationUp)
            {
                return "false%level_up_not_ready";
            }

            if (menu.isProfessionChooser)
            {
                // professionsToChoose is private and populated on the menu's first update()
                // tick (gated by hasUpdatedProfessions).
                if (!menu.hasUpdatedProfessions)
                {
                    return "false%level_up_not_ready";
                }
                var field = typeof(LevelUpMenu).GetField("professionsToChoose",
                    System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
                var professions = field?.GetValue(menu) as System.Collections.Generic.List<int>;
                if (professions == null || professions.Count == 0)
                {
                    return "false%level_up_not_ready";
                }

                int idx = (choice >= 1 && choice <= professions.Count) ? choice - 1 : 0;
                int chosen = professions[idx];
                if (!Game1.player.professions.Contains(chosen))
                {
                    Game1.player.professions.Add(chosen);
                }
                menu.getImmediateProfessionPerk(chosen);
                menu.isProfessionChooser = false;
                menu.RemoveLevelFromLevelList();
                menu.isActive = false;
                menu.informationUp = false;
                mod.Monitor.Log($"choose_option(LevelUpMenu): profession {chosen} (choice {choice})", LogLevel.Info);
            }
            else
            {
                menu.okButtonClicked();
                mod.Monitor.Log("choose_option(LevelUpMenu): pressed OK", LogLevel.Info);
            }
            return "true";
        }
```

Then **delete** the public `confirm_level_up(string choiceS, Mod mod)` method (lines around
319–381 currently).

> Note: the `no_level_up_menu` reason no longer applies (the caller only enters the branch
> when the active menu *is* a `LevelUpMenu`), so we drop it. The relevant level-up reason is
> `level_up_not_ready` (menu still appearing / professions not yet populated → re-observe and
> retry).

### C3. Update the Python `choose_option` parser; delete `ActionProxy.confirm_level_up`

**Context.** `ActionProxy.choose_option` currently parses with `_parse_action_response`, which
only recognizes `busy:` and otherwise returns `(True, None)`. That would turn a new
`"false%level_up_not_ready"` reply into a false success. It needs the richer parse (handles
`"true"`, `"false%<reason>"`, `busy:`, generic ack, and `None`) — the same shape the deleted
`confirm_level_up` used.

File: [`env/actions.py`](env/actions.py)

```python
    def choose_option(self, option_index: int, quantity: int = None, direction: int = None) -> tuple[bool, str | None]:
        if quantity is None:
            quantity = 0
        if direction is None:
            direction = 0
        message = f"choose_option%{option_index}%{quantity}%{direction}"
        raw = self._post_message(message)
        if raw is None:
            return False, "no_response"
        text = raw.strip()
        if text.startswith("busy:"):
            return False, text
        head, sep, reason = text.partition("%")
        reason = reason.strip()
        if head == "false" and sep and reason:
            return False, reason
        # "true" or any generic ack ("Message received") -> success.
        return True, None
```

Then **delete** `ActionProxy.confirm_level_up` (added in the prior step).

### C4. Document `LevelUpMenu` on the `choose_option` skill; remove the `confirm_level_up` skill

**Context.** The agent learns what actions exist and how to use them from the registered skill
docstrings. We extend `choose_option`'s docstring to cover the level-up case (read
`current_menu.responses`, pass the index; regular level-up = `choose_option(1)`) and remove the
now-deleted `confirm_level_up` skill and its `__all__` entry.

File: [`agent/stardojo/environment/stardew/atomic_skills/basic_skills.py`](agent/stardojo/environment/stardew/atomic_skills/basic_skills.py)

- Extend the `choose_option` docstring with a paragraph: when
  `current_menu["type"] == "LevelUpMenu"`, call `choose_option(1)` to press OK on a regular
  level-up; on a profession level (skill 5/10) read `current_menu["responses"]` (each has a
  `responsekey` index and `responsetext` describing the profession) and pass the chosen index
  as `choose_option(<responsekey>)`. `quantity`/`direction` are ignored for this menu.
- Delete the `@register_skill("confirm_level_up")` function and its `"confirm_level_up"` entry
  in `__all__`.

### C5. Keep the profession choices in the observation (no change)

**Context.** `GetCurrentMenuData` already surfaces the profession options under
`current_menu.responses` for a `LevelUpMenu` profession chooser (added in the prior step). This
is what makes "read the options, pick an index" work, and it's menu-shaped exactly like the
`DialogueBox` responses, so no change is needed.

File: [`StardojoMod/actions/Actions.cs`](StardojoMod/actions/Actions.cs) (`GetCurrentMenuData`,
`LevelUpMenu` branch — leave as-is).

### C6. Point the prompt at `choose_option` for the level-up menu

**Context.** The one-shot prompt currently tells the agent to call `confirm_level_up()`.
Update it to describe the consolidated flow so generated programs use `choose_option`.

File: [`agent/res/stardew/prompts/templates/stalley_one_shot_v1.md`](agent/res/stardew/prompts/templates/stalley_one_shot_v1.md)

- In "Notes on observation", change the `LevelUpMenu` guidance to: call `choose_option(1)` to
  press OK on a regular level-up; on a profession level (5/10) read `current_menu.responses`
  and pass the chosen `responsekey` as `choose_option(<index>)`.
- In the action-primitives note, change "If you get `busy:menu:LevelUpMenu`, call
  `confirm_level_up()`" to "…use `choose_option` to dismiss / choose on the level-up menu".

### C7. Replace the `confirm_level_up` tests with `choose_option` tests

**Context.** The parser change is the easy thing to get wrong (a `false%` reply silently
becoming success), so it needs coverage. We move the `confirm_level_up` parser tests onto
`choose_option`.

File: [`specs/action_response_test.py`](specs/action_response_test.py)

- Remove the `test_confirm_level_up_*` tests.
- Add tests that `choose_option`:
  - `"true"` → `(True, None)`; generic `"Message received"` → `(True, None)`.
  - `"false%level_up_not_ready"` → `(False, "level_up_not_ready")`.
  - `"busy:menu:LevelUpMenu"` → `(False, "busy:menu:LevelUpMenu")`.
  - `None` → `(False, "no_response")`.
  - the wire message is `choose_option%<index>%0%0` (index forwarded).

---

## Pitfalls

1. **Parser regression (highest risk).** If C3 is skipped, `choose_option` keeps using
   `_parse_action_response` and a `"false%level_up_not_ready"` reply parses as success — the
   agent thinks the level-up was confirmed when it wasn't. C7 guards this.
2. **`index <= 0` must not reach the close path for a `LevelUpMenu`.** The `LevelUpMenu` branch
   must be evaluated **before** the `if (indexI <= 0) exit_menu()` line, or a `choose_option(0)`
   on a level-up menu would close it via `cleanupBeforeExit → okButtonClicked()` and drop the
   profession. C2 orders it correctly.
3. **First-call race.** `professionsToChoose` is populated on the menu's first `update()` tick.
   If the agent calls `choose_option` the very instant the menu opens, it gets
   `level_up_not_ready`; it should re-`observe()` and retry. Document this in the skill/prompt
   so generated programs loop rather than give up.
4. **Lost busy signal for non-`choose_option` actions — verify it's preserved.** With the
   conditional gate, `use`/`move`/`interact` (method names ≠ `choose_option`) still return
   `busy:menu:LevelUpMenu`, which is what we want. Double-check no other agent-facing command
   needs to act on this menu.
5. **`methodName` string coupling.** The gate now hard-codes `"choose_option"`. If the command
   is ever renamed, this silently breaks (the menu becomes unreachable again). Keep the literal
   next to a comment, or factor it into a named helper.
6. **`canExit` during the menu.** Removing the unconditional bail for `choose_option` relies on
   `canExit` being true while the level-up menu sits open. That holds at end-of-night, but a
   transient `fadeToBlack` can make `choose_option` wait up to ~4s then return `busy:fading`;
   acceptable (agent retries), but worth knowing when reading logs.

## Test plan

- Python: `./.venv/bin/python -m pytest specs/action_response_test.py specs/skill_registry_execution_test.py -q`
  (parser + skill registration).
- Mod: `cd StardojoMod && dotnet build -c Release` (compiles; reflection field name correct).
- Manual in-game: sleep into a normal level-up → `choose_option(1)` presses OK and the
  end-of-night sequence advances; sleep into a level-5 skill → `current_menu.responses` lists
  two professions and `choose_option(2)` grants the second profession (verify the perk applied
  and the menu closed).

## Open questions

- Should `choose_option` on a regular level-up accept any index (treat all as "OK"), or should
  only `choose_option(1)` be the documented call? (Plan: accept any; document `1`.)
- Do we want to keep a thin `confirm_level_up` alias for backward-compat with any existing saved
  programs/replays, or hard-remove it? (Plan: hard-remove; it was added very recently.)
