# Template save game state

Benchmark tasks start from **template save folders** under [`env/tasks/saves/`](../../../env/tasks/saves/).
The harness copies a template into the live Stardew `Saves/` directory on every run, then
loads it in-game. Edits to those templates define the **initial XML game state** (starting
day, farm layout, embedded options, inventory, etc.).

Per-task runtime setup (`init_commands` in task YAML — warp, give items, set time) is
applied **after** load via `InitTaskAPI` and is configured in the task suite files, not in
the save XML.

**Canonical documentation** (changelog of XML edits, editing workflow, file layout):

→ [`env/tasks/saves/README.md`](../../../env/tasks/saves/README.md)

## Quick reference

| Template | Folder | Typical use |
|----------|--------|-------------|
| `save_new` | `StarDojo_406041616` | Early farm; many `farming.yaml` / `open.yaml` tasks |
| `save_farming` | `StarDojo_396780002` | Farming progression tasks |
| `save_quests` | `StarDojo_398533889` | Quest-focused tasks |

Tasks select a profile with `save: save_new` (etc.) in `env/tasks/task_suite/*.yaml`.

## Known XML modification

All current templates set `<pauseWhenOutOfFocus>false</pauseWhenOutOfFocus>` so the game
keeps simulating while its window is unfocused during agent runs. Save load replaces
`Game1.options` from the save XML, so this flag must live in the template (and in checkpoint
bundled saves), not only in mod startup code.

When you change template XML, update the changelog table in
[`env/tasks/saves/README.md`](../../../env/tasks/saves/README.md).
