# Template save game state

This directory holds **template Stardew Valley save folders** that the benchmark harness
copies into the live `Saves/` directory before each run. Edits here define the **initial
in-game state** for tasks that set `save: save_new`, `save: save_farming`, etc. in
`env/tasks/task_suite/*.yaml`.

Runtime tweaks applied *after* load (give items, warp, set time) live in each task's
`init_commands` and are **not** tracked here — see
[`env/tasks/utils/init_task.py`](../utils/init_task.py) for those APIs.

---

## Layout

```
env/tasks/saves/
├── save_new/StarDojo_406041616/       # early-game farm (Spring 5, Year 1)
├── save_farming/StarDojo_396780002/   # farming progression (Spring 2, Year 1)
└── save_quests/StarDojo_398533889/    # quest-focused (Spring 6, Year 1)
```

Each profile folder contains:

| File | Purpose |
|------|---------|
| `<uniqueID>` | Main save XML (single-line). **This is what you edit** for persistent initial state. |
| `SaveGameInfo` | Save metadata shown on the load screen (farm name, thumbnails, etc.). |
| `*.bak_pausefix` | Backups from before the `pauseWhenOutOfFocus` patch (see changelog). Safe to delete once you no longer need the reference. |

All three profiles use farm name `StarDojo`. The harness renames the folder to
`<uniqueID>_Port_<port>` when copying so parallel runs do not collide
([`load_save.py`](../utils/load_save.py)).

---

## How the harness uses these files

On task start, [`load_save()`](../utils/load_save.py):

1. Deletes any existing `~/.config/StardewValley/Saves/<id>_Port_<port>/` (macOS/Linux;
   `%APPDATA%/StardewValley/Saves/` on Windows).
2. `copytree`s the matching template from `env/tasks/saves/<save_type>/`.
3. Renames the inner save file to match the port-suffixed folder name.
4. Calls `load_game_record_until_world_ready()` so the mod loads that save in-game.
5. Runs optional `init_commands` from the task YAML (runtime mutations via `InitTaskAPI`).

**Implication:** editing the live save under `~/.config/...` does not persist across runs.
Always change the templates in **this directory** (or patch checkpoint bundled saves the
same way — see [`docs/checkpoints-feature.md`](../../../docs/checkpoints-feature.md)).

---

## Documented modifications to template XML

Changes intentionally made to the main save XML (`<uniqueID>` file), as opposed to vanilla
exported saves.

| Date | Save profiles | XML change | Reason |
|------|---------------|------------|--------|
| 2026-06 (approx.) | `save_new`, `save_farming`, `save_quests` | `<pauseWhenOutOfFocus>true</pauseWhenOutOfFocus>` → `false` | The agent runs with the game window unfocused (IDE/terminal has focus). Stardew's default `true` freezes simulation and breaks action execution, observations, and screen recording. Loading a save replaces `Game1.options` from the save XML, so this must be set in the template (and in any checkpoint bundled save), not only at mod startup. |

Pre-patch copies are kept as `*.bak_pausefix` next to each main save file.

**When adding a new modification:** append a row to this table with the date, affected
profiles, exact XML/tag (or a short diff description), and why the harness needs it.

---

## Editing template save XML

### `pauseWhenOutOfFocus` (most common)

Inside the main save file, find the `<options>` section:

```xml
<pauseWhenOutOfFocus>false</pauseWhenOutOfFocus>
```

Must be `false` for agent runs. Global `startup_preferences` does **not** override this —
the embedded save options win on load.

### General workflow

1. **Back up** the file (copy to `*.bak_<reason>` or use git).
2. Edit the single-line XML. Prefer targeted search-and-replace on a known tag rather than
   hand-editing megabytes of line-wrapped content.
3. **Validate** the file still parses as XML, e.g. `python3 -c "import xml.etree.ElementTree as ET; ET.parse('path/to/save')"` (Stardew uses a custom root but ElementTree catches gross corruption).
4. Run a smoke task that uses the profile and confirm observation/action ticks advance
   while the game window is unfocused.
5. **Record the change** in the table above.

### Creating a new template profile

1. Play to the desired state in Stardew, save, and copy the save folder from the live
   `Saves/` directory into `env/tasks/saves/<new_profile_name>/`.
2. Apply harness-specific patches from this README (at minimum `pauseWhenOutOfFocus=false`).
3. Point tasks at it with `save: <new_profile_name>` in the task YAML.
4. Document the baseline game state (season, day, inventory, farm layout) in the changelog
   table or a short comment in the task suite doc.

---

## XML state vs runtime `init_commands`

| Mechanism | When applied | Examples | Documented here? |
|-----------|--------------|----------|------------------|
| Template save XML | On load; reset every run | Starting day, farm layout, options, inventory baked into save | **Yes** (this file) |
| `init_commands` in task YAML | After load, per task | `set_time(time=900)`, `add_item_by_name(...)`, `warp_shop(...)` | Task YAML + `InitTaskAPI` |
| Checkpoint bundled save | On resume from checkpoint | Mid-run world state captured by `write_checkpoint` | [`docs/checkpoints-feature.md`](../../../docs/checkpoints-feature.md) |

Use XML when the **same starting state** should be shared across many tasks. Use
`init_commands` for per-task setup on top of a shared save.

---

## `pauseWhenOutOfFocus` and the mod

[`ModEntry.cs`](../../../StardojoMod/ModEntry.cs) sets `Game1.options.pauseWhenOutOfFocus = false`
once in `Entry()` when SMAPI loads the mod. That runs on the title screen **before** a save
is loaded; `SaveGame.Load()` then replaces `Game1.options` with the options serialized in
the save file. So the mod line alone does **not** keep the game unfocused-paused off
in-game.

**The template save XML is the source of truth.** Every profile under `env/tasks/saves/`
and every checkpoint bundled save you resume from must contain
`<pauseWhenOutOfFocus>false</pauseWhenOutOfFocus>`. There is no `SaveLoaded` handler that
re-applies the setting after load.

---

## Related docs

- Harness copy logic: [`env/tasks/utils/load_save.py`](../utils/load_save.py)
- Post-load task setup: [`env/tasks/utils/init_task.py`](../utils/init_task.py)
- Screen-recording context for `pauseWhenOutOfFocus`:
  [`viewer/guide/1b-screen-recording-and-clips.md`](../../../viewer/guide/1b-screen-recording-and-clips.md)
- Debris counting against a template save: [`cli/count_farm_debris.py`](../../../cli/count_farm_debris.py)
