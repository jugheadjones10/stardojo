# Commit split plan

This document plans how the current pile of uncommitted work is split into a series of
logical commits. Several files appear in more than one commit because different hunks in the
same file belong to different features (noted as **(partial)** with the scope).

**Conventions**
- Files marked **(partial)** are hunk-split: only the listed hunks go into that commit.
- Files with no marker are committed whole (or are new files added whole).
- A recoverable backup of all tracked changes was saved to a `refs/backup/pre-split-*` ref
  before any staging, so nothing can be lost.

**Decisions already made**
- Generated/binary artifacts (`viewer/frontend/.vite/deps/**`, `env/trace_*.nettrace` +
  `*.speedscope.json`, root `trace_*` files, `env/tasks/saves/**/*.bak_pausefix`) are added
  to `.gitignore` and **not** committed (commit 1).
- Sample data under `fixtures/**` and `replays/**` **is** committed, in the fixture-eval and
  replay commits respectively.

---

## 1. `chore: gitignore generated build/trace/backup artifacts`

Keeps generated and large binary artifacts out of version control: the Vite dependency
pre-bundle cache, `dotnet-trace` perf captures (`.nettrace` / `.speedscope.json`), and the
`.bak_pausefix` save backups left behind by the pause-fix editing workflow. These are
reproducible outputs, not source, so they should never be committed.

- [.gitignore](../.gitignore) — add `viewer/frontend/.vite/`, `*.nettrace`,
  `*.speedscope.json`, `*.bak_pausefix`.

---

## 2. `perf: instrument mod hot paths and rotate per-run logs`

The mod logged ~10-15 synchronous `File.AppendAllText` lines per RPC on the game main thread,
which starved the render loop, and all runs appended to one ever-growing `MyModLog.txt`. This
commit rotates the log per run, adds per-command / per-phase `PERF*` timing lines, memoizes the
expensive per-tile Back-layer property lookup, and removes dead capture/timing code
(`drawMethod`, `updatePixelData`, `OnSaveLoaded`, `time_point_*` console prints). The Python
side gains a per-primitive perf log and the analysis CLIs that consume it.

- [StardojoMod/ModEntry.cs](../StardojoMod/ModEntry.cs) **(partial)** — `LogFileName` field
  (L43), per-run log rotation (L355–363) on `load_game_record`; plus removal of `time_point_*`
  prints and dead `drawMethod` / `_helper` / `updatePixelData` / `OnSaveLoaded`.
- [StardojoMod/actions/Actions.cs](../StardojoMod/actions/Actions.cs) **(partial)** — `LogToFile`
  (L114) + `LogFileName`, `_tilePropCache` (L112) + `BuildTilePropertiesString` (L2939) +
  `GetTileInfo` memoization (L2992–2999), `TileTimings` (L2921) + `PERF_SURROUND` (L3212–3225) /
  `PERF_PROPS` (L3226), `GetSurroundings(size, mod)` signature (L3107), dormant
  `CancelToolAnimationAfterHit` helper (L737); `time_point_*` removal.
- [StardojoMod/actions/ActionsAPI.cs](../StardojoMod/actions/ActionsAPI.cs) **(partial)** —
  `LogToFile` (L22) + `PERF_MOVE` timing line (L155) and move-progress logging.
- [env/actions.py](../env/actions.py) **(partial)** — `_PERF_LOG` (L26), `set_perf_log_path`
  (L29), `_perf_record` (L38), and the connect/total timing capture in `_post_message` (L139–213).
- [env/llm_env.py](../env/llm_env.py) **(partial)** — default the per-run `perf.jsonl` path (L482)
  via `actions.set_perf_log_path`.
- [agent/stardojo/gameio/game_manager.py](../agent/stardojo/gameio/game_manager.py) **(partial)**
  — `skill_end` timestamp (L186–200) in the per-action timings.
- [cli/analyze_perf.py](../cli/analyze_perf.py)
- [cli/analyze_speedscope.py](../cli/analyze_speedscope.py)
- [cli/flame_dig.py](../cli/flame_dig.py)
- [cli/trace_game.sh](../cli/trace_game.sh)
- [specs/analyze_perf_test.py](../specs/analyze_perf_test.py)
- [specs/perf_log_test.py](../specs/perf_log_test.py)
- [docs/perf-debugging-harness-plan.md](perf-debugging-harness-plan.md)
- [docs/gettileinfo-perf-plan.md](gettileinfo-perf-plan.md)

> Note: the `ModEntry.HandleMessage` / `waitForReady` rewrite interleaves this commit's
> perf-timing with commit 3's `busy:` plumbing in the same hunks. Those hunks land in
> **commit 3** (they can't be cleanly separated); this commit takes only the separable
> `ModEntry` hunks above.

---

## 3. `feat: surface blocking/busy game state to action primitives`

Previously, when the game was in a non-interactive state (pass-out, end-of-day save, level-up
menu, fade, tool animation) primitives silently blocked until the Python socket timed out, and
moves issued while a menu was open hung forever. This commit makes `waitForReady` return a
structured `busy:<reason>`, exposes transient `event_state` flags in the observation, makes
`move_relative` fail fast on an open menu and report `warped:<location>` when pathing crosses a
warp, and threads all of this into the Python `(success, reason)` parsing.

- [StardojoMod/ModEntry.cs](../StardojoMod/ModEntry.cs) **(partial)** — `waitForReady` returning
  `busy:<reason>`, and the `HandleMessage` dispatcher rewrite (carries commit 2's perf timing).
- [StardojoMod/actions/Actions.cs](../StardojoMod/actions/Actions.cs) **(partial)** —
  `GameState` `PassingOut` / `FadeToBlack` / `EventUp` / `UsingTool` flags, generic
  `CurrentMenuData` menu-type fallback.
- [StardojoMod/actions/ActionsAPI.cs](../StardojoMod/actions/ActionsAPI.cs) **(partial)** —
  `move_relative` menu-open guard and end-on-warp detection.
- [env/actions.py](../env/actions.py) **(partial)** — `busy:` handling in
  `_parse_move_response` and the new `_parse_action_response`.
- [env/stardew_env.py](../env/stardew_env.py) **(partial)** — `event_state` block in the
  processed observation.
- [env/obs_profiles.py](../env/obs_profiles.py) **(partial)** — `event_state` in `CORE_KEYS`.
- [agent/stardojo/environment/stardew/atomic_skills/basic_skills.py](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py) **(partial)** — `move` docstring documenting `warped:`/`menu_open`.
- [docs/event-state-surfacing-plan.md](event-state-surfacing-plan.md)
- [specs/action_response_test.py](../specs/action_response_test.py)

---

## 4. `feat: lightweight screenshot-less observation path`

Serializing/transferring the ~11 MB base64 screenshot on every observe is wasteful when the
caller does not need the image (in-program `observe()`, symbolic-only planning). This adds an
`observe_v2_light` mod command and a `process_media=False` preprocessing path that skips all
image work.

- [StardojoMod/actions/Actions.cs](../StardojoMod/actions/Actions.cs) **(partial)** —
  `MinimalLightObserve`, `ExportGameData_v2(..., includeScreenshot)`, minimal `GatherGameData`
  payload, `ScreenShot` skip.
- [StardojoMod/actions/ActionsAPI.cs](../StardojoMod/actions/ActionsAPI.cs) **(partial)** —
  `observe_v2_light` command.
- [env/actions.py](../env/actions.py) **(partial)** — `observe_light`.
- [env/stardew_env.py](../env/stardew_env.py) **(partial)** — `_get_state_obs`,
  `obs_preprocess(process_media=...)`, image_obs-gated screenshot fetch in `_get_obs`.
- [env/llm_env.py](../env/llm_env.py) **(partial)** — light-obs sourcing in
  `_get_llm_observation` (shape only; see commit 10 for the canonical-obs body).
- [docs/observe-light-state-fetch-plan.md](observe-light-state-fetch-plan.md)

---

## 5. `feat: expose exhausted flag and map size in observations`

Surfaces two pieces of state the planner needs: the persistent `exhausted` player flag (distinct
from low energy) and the current map's tile dimensions (so waypoint grids can be grounded in the
real map size).

- [StardojoMod/actions/Actions.cs](../StardojoMod/actions/Actions.cs) **(partial)** —
  `Player.Exhausted`, `GameMetaData.LocationName` / `MapSize`.
- [env/stardew_env.py](../env/stardew_env.py) **(partial)** — `exhausted` and `map_size` fields.
- [env/obs_profiles.py](../env/obs_profiles.py) **(partial)** — `map_size` / `exhausted` in
  `CORE_KEYS`.
- [docs/exhaustion-observation-plan.md](exhaustion-observation-plan.md)

---

## 6. `feat: re-enable global exits list and off-map move guard`

Restores the top-level `exits` list (parsed into absolute tile coords), injects boundary-row warp
tiles into `surroundings`, rejects off-map move targets that are not registered warps, and updates
`basic_knowledge` to describe exits as warps you step onto.

- [StardojoMod/actions/Actions.cs](../StardojoMod/actions/Actions.cs) **(partial)** —
  `StartAutoPathing` off-map/warp guard, `GetSurroundings` warp-tile injection.
- [env/stardew_env.py](../env/stardew_env.py) **(partial)** — `exits` parsing and
  `basic_knowledge` guidance.
- [docs/exit-house-door-observation-fix.md](exit-house-door-observation-fix.md)

---

## 7. `feat: handle level-up menu via confirm_level_up`

Adds a `confirm_level_up` primitive (with profession choice on skill 5/10), surfaces the level-up
menu's choices like a dialogue, and lets the menu through `waitForReady`.

- [StardojoMod/actions/Actions.cs](../StardojoMod/actions/Actions.cs) **(partial)** —
  `LevelUpMenu` responses in `GetCurrentMenuData`.
- [StardojoMod/actions/ActionsAPI.cs](../StardojoMod/actions/ActionsAPI.cs) **(partial)** —
  `confirm_level_up` command.
- [StardojoMod/ModEntry.cs](../StardojoMod/ModEntry.cs) **(partial)** — `confirm_level_up`
  allowance in `waitForReady` (if separable from commit 3's hunk; otherwise folded into 3).
- [env/actions.py](../env/actions.py) **(partial)** — `confirm_level_up` proxy method.
- [agent/stardojo/environment/stardew/atomic_skills/basic_skills.py](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py) **(partial)** — `confirm_level_up` skill + `__all__`.
- [docs/consolidate-levelup-into-choose-option-plan.md](consolidate-levelup-into-choose-option-plan.md)

---

## 8. `refactor: ast-based skill-call parsing and generated/primitive skill protection`

Replaces the brittle regex skill-call parser with an `ast`-based one (handles nested literals,
multiline calls), takes the outer function when a generated skill defines nested helpers, only
reveals source for generated skills (not primitives), and protects primitive names from being
overwritten by generated skills.

- [agent/stardojo/environment/skill_registry.py](../agent/stardojo/environment/skill_registry.py)
- [agent/stardojo/utils/json_utils.py](../agent/stardojo/utils/json_utils.py) **(partial)** —
  `_parse_action_calls` + its use in `parse_semi_formatted_text`.
- [specs/skill_registry_execution_test.py](../specs/skill_registry_execution_test.py) **(partial)**
  — parsing / registration / collision tests.
- [specs/json_utils_test.py](../specs/json_utils_test.py) **(partial)** — multiline / malformed
  action-block tests.

---

## 9. `feat: observe() and log() program primitives`

Adds two primitives callable from inside generated programs: `observe()` (returns the live
observation dict) and `log()` (records a structured note fed back on later steps). Wires the
injected `obs_provider` / `log_sink` / `trace_sink` through `SkillExecutor` and registers the
new skill names.

- [agent/stardojo/environment/stardew/atomic_skills/basic_skills.py](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py) **(partial)** — `observe` / `log` skills, `obs_provider` / `log_sink` globals, `__all__`.
- [env/llm_env.py](../env/llm_env.py) **(partial)** — `SkillExecutor` `obs_provider` /
  `log_sink` / `trace_sink` params, `_traced` wrapper, namespace exposure.
- [agent/conf/env_config_stardew.json](../agent/conf/env_config_stardew.json) **(partial)** —
  `observe` / `log` in `skill_names_basic`.
- [docs/observe-primitive-action-plan.md](observe-primitive-action-plan.md)
- [docs/log-primitive-plan.md](log-primitive-plan.md)

---

## 10. `feat: single canonical JSON observation for prompt and observe()`

Makes the observation rendered into the prompt (`<$observation$>`) and the one returned by
`observe()` identical and JSON-clean: structured `surroundings` / `inventory` lists, screenshot
dropped, transport-only keys stripped.

- [env/llm_env.py](../env/llm_env.py) **(partial)** — `OBSERVATION_TRANSPORT_KEYS`,
  `_get_llm_observation` body, structured `surroundings` / `inventory`, `screenshot` pop.
- [env/stardew_env.py](../env/stardew_env.py) **(partial)** — `image_paths` list-copy.
- [agent/stardojo/stardojo_stalley_agent.py](../agent/stardojo/stardojo_stalley_agent.py)
  **(partial)** — observation passed as `observation` param in `run_planning`.
- [docs/observe-obs-unification-plan.md](observe-obs-unification-plan.md)
- [specs/obs_unification_test.py](../specs/obs_unification_test.py)

---

## 11. `feat: program return value and completion-mismatch feedback`

Standardizes the program contract to return `(success, reason)`, persists it to
`program_results.jsonl` next to the authoritative task-checker verdict, and feeds back a
corrective `task_status_note` when a program claimed success but the task is not actually done.
Also makes every primitive return `(success, reason)`.

- [agent/stardojo/constants.py](../agent/stardojo/constants.py) — `LAST_RESULT`.
- [agent/stardojo/gameio/game_manager.py](../agent/stardojo/gameio/game_manager.py) **(partial)**
  — record `LAST_RESULT` from the skill response.
- [env/actions.py](../env/actions.py) **(partial)** — `(success, reason)` returns across
  `craft` / `use` / `interact` / `choose_*` / `attach_*` / `menu` etc.
- [agent/stardojo/environment/stardew/atomic_skills/basic_skills.py](../agent/stardojo/environment/stardew/atomic_skills/basic_skills.py) **(partial)** — primitives returning the parsed tuple.
- [env/llm_env.py](../env/llm_env.py) **(partial)** — `_record_program_result`, verdict wiring
  in `step()`.
- [agent/stardojo/stardojo_stalley_agent.py](../agent/stardojo/stardojo_stalley_agent.py)
  **(partial)** — `_record_program_result`, `_program_results_payload`, `_task_status_note`.
- [agent/res/stardew/prompts/templates/action_planning_open.md](../agent/res/stardew/prompts/templates/action_planning_open.md) **(partial)** — return-tuple rule + `<$program_results$>` / `<$task_status_note$>`.
- [docs/program-return-value-history-plan.md](program-return-value-history-plan.md)
- [specs/program_results_test.py](../specs/program_results_test.py)

---

## 12. `refactor: migrate .prompt templates to .md`

Renames every prompt template from `.prompt` to `.md`, updates `PROMPT_EXT`, the config paths,
and removes the obsolete `BasePlanner` re-export.

- All `agent/res/stardew/prompts/templates/*.prompt` → `*.md` renames (cultivation, shopping,
  farm_clearup, info gathering, toolbar, self_reflection, task_inference, success_detection).
- [agent/stardojo/planner/planner.py](../agent/stardojo/planner/planner.py) **(partial)** —
  `PROMPT_EXT = ".md"`.
- [agent/stardojo/planner/stardew_planner.py](../agent/stardojo/planner/stardew_planner.py)
  **(partial)** — `PROMPT_EXT = ".md"`.
- [agent/stardojo/planner/__init__.py](../agent/stardojo/planner/__init__.py) — drop
  `BasePlanner` import.
- [agent/conf/env_config_stardew.json](../agent/conf/env_config_stardew.json) **(partial)** —
  template paths switched to `.md`.
- [docs/prompt-version-overhaul-plan.md](prompt-version-overhaul-plan.md)

---

## 13. `feat: one-shot program paradigm with shared plan_once renderer`

Introduces the whole-task one-shot program paradigm: a shared, env-independent
render→call→parse core (`plan_once` + `prompt_render` + `prompt_templates`) used by live runs,
the viewer, and the fixture harness; previous-execution trace + return-value feedback; and the
new `stalley_one_shot_v1` template.

- [agent/stardojo/planner/plan_once.py](../agent/stardojo/planner/plan_once.py)
- [agent/stardojo/planner/prompt_render.py](../agent/stardojo/planner/prompt_render.py)
- [agent/stardojo/planner/prompt_templates.py](../agent/stardojo/planner/prompt_templates.py)
- [agent/stardojo/provider/llm/openai.py](../agent/stardojo/provider/llm/openai.py) **(partial)**
  — delegate `assemble_prompt_tripartite` to the shared renderer.
- [agent/stardojo/stardojo_stalley_agent.py](../agent/stardojo/stardojo_stalley_agent.py)
  **(partial)** — `plan_once` integration, `prompt_version`, `_record_execution_trace`,
  `_previous_execution_trace_payload`, `_previous_return_value_payload`.
- [env/llm_env.py](../env/llm_env.py) **(partial)** — `trace_sink` wiring,
  `_record_execution_trace` plumbing.
- [agent/stardojo/config/config.py](../agent/stardojo/config/config.py) **(partial)** —
  `skill_library_with_code = True`, `max_tokens` bump.
- [agent/stardojo/utils/json_utils.py](../agent/stardojo/utils/json_utils.py) **(partial)** —
  keep `Hypothesis N:` lines inside the reflection blob.
- [agent/conf/env_config_stardew.json](../agent/conf/env_config_stardew.json) **(partial)** —
  `action_planning_open` → `stalley_one_shot_v1.md`.
- [agent/res/stardew/prompts/templates/stalley_one_shot_v1.md](../agent/res/stardew/prompts/templates/stalley_one_shot_v1.md)
- [agent/res/stardew/prompts/templates/action_planning_open_one_shot.md](../agent/res/stardew/prompts/templates/action_planning_open_one_shot.md)
- [agent/res/stardew/prompts/templates/changelog/README.md](../agent/res/stardew/prompts/templates/changelog/README.md)
- [agent/res/stardew/prompts/templates/changelog/stalley_one_shot_v1.md](../agent/res/stardew/prompts/templates/changelog/stalley_one_shot_v1.md)
- [specs/plan_once_test.py](../specs/plan_once_test.py)
- [specs/prompt_templates_test.py](../specs/prompt_templates_test.py)
- [specs/execution_trace_test.py](../specs/execution_trace_test.py)
- [specs/stalley_agent_planning_test.py](../specs/stalley_agent_planning_test.py) **(partial)** —
  trace / return-value tests.
- [docs/one-shot-program-paradigm-plan.md](one-shot-program-paradigm-plan.md)

---

## 14. `fix: robust OpenRouter response handling and switch comp model`

OpenRouter returns HTTP 200 even on upstream errors, truncation (`finish_reason == "length"`),
or empty content; reading `choices[0]` blindly turned these into opaque downstream errors. This
fails fast with actionable messages, and switches the completion model to `openai/gpt-5.5`.

- [agent/stardojo/provider/llm/openrouter.py](../agent/stardojo/provider/llm/openrouter.py) —
  `_message_from_response`.
- [agent/conf/openrouter_config.json](../agent/conf/openrouter_config.json) — `comp_model`.
- [specs/openrouter_provider_test.py](../specs/openrouter_provider_test.py) **(partial)** —
  error/no-choices/empty/truncation tests.

---

## 15. `fix: write per-step video clips directly to disk`

Replaces the unbounded in-RAM `FrameBuffer` (which OOM'd long runs) with a capture thread that
writes each step's clip straight to disk, and drops the now-unused per-action video seek in the
viewer.

- [agent/stardojo/provider/video/video_recorder.py](../agent/stardojo/provider/video/video_recorder.py)
- [agent/stardojo/config/config.py](../agent/stardojo/config/config.py) **(partial)** — drop
  `frames_per_slice`.
- [env/llm_env.py](../env/llm_env.py) **(partial)** — per-step `clip_path` to `resume_capture`,
  `_append_step_record` shape, recorder-optional `run_stardojo`, `image_obs=False`,
  `max_turn_count` cap, `>=` step check.
- [viewer/backend/parser.py](../viewer/backend/parser.py) **(partial)** — `_clip_video` from
  on-disk clip, drop per-action `video` windows.
- [viewer/frontend/src/components/VideoPlayer.tsx](../viewer/frontend/src/components/VideoPlayer.tsx)
- [viewer/frontend/src/components/StepPanel.tsx](../viewer/frontend/src/components/StepPanel.tsx)
  **(partial)** — if any video-only changes (else folded into commit 16/17).
- [docs/remove-frame-buffer-plan.md](remove-frame-buffer-plan.md)

> Note: `reuse_from` / `max_turn_count` in `run_stardojo` belong to commit 17 (replay); only the
> recorder/video hunks land here. They are adjacent in `run_stardojo` and may be split carefully.

---

## 16. `feat: fixture-eval system for offline prompt/model comparison`

Freezes a run's step (observation + planning context) as a **fixture**, runs **trials**
(model × prompt) offline via the shared renderer, and browses them in the viewer. Includes lazy
prompt re-rendering from stored structured params with render-hash provenance.

- [viewer/backend/agent_bridge.py](../viewer/backend/agent_bridge.py)
- [viewer/backend/fixtures.py](../viewer/backend/fixtures.py)
- [viewer/backend/fixture_capture.py](../viewer/backend/fixture_capture.py)
- [viewer/backend/app.py](../viewer/backend/app.py) **(partial)** — fixtures/trials routes,
  `delete_run`, CORS methods.
- [viewer/backend/parser.py](../viewer/backend/parser.py) **(partial)** — `observations.jsonl`,
  `llm_input` lazy render, `delete_run`.
- [cli/make_fixture.py](../cli/make_fixture.py)
- [cli/run_fixture_eval.py](../cli/run_fixture_eval.py)
- [agent/stardojo/stardojo_stalley_agent.py](../agent/stardojo/stardojo_stalley_agent.py)
  **(partial)** — `_log_observation` (observations.jsonl), `_append_jsonl`, planning-sidecar split.
- [viewer/frontend/src/App.tsx](../viewer/frontend/src/App.tsx)
- [viewer/frontend/src/components/FixtureSidebar.tsx](../viewer/frontend/src/components/FixtureSidebar.tsx)
- [viewer/frontend/src/components/FixtureDetail.tsx](../viewer/frontend/src/components/FixtureDetail.tsx)
- [viewer/frontend/src/components/TrialsTable.tsx](../viewer/frontend/src/components/TrialsTable.tsx)
- [viewer/frontend/src/components/TrialDetail.tsx](../viewer/frontend/src/components/TrialDetail.tsx)
- [viewer/frontend/src/components/ViewSwitch.tsx](../viewer/frontend/src/components/ViewSwitch.tsx)
- [viewer/frontend/src/components/CodeBlock.tsx](../viewer/frontend/src/components/CodeBlock.tsx)
- [viewer/frontend/src/components/ui/dropdown-menu.tsx](../viewer/frontend/src/components/ui/dropdown-menu.tsx)
- [viewer/frontend/src/components/JsonTree.tsx](../viewer/frontend/src/components/JsonTree.tsx)
- [viewer/frontend/src/components/LlmInput.tsx](../viewer/frontend/src/components/LlmInput.tsx)
- [viewer/frontend/src/components/LlmOutput.tsx](../viewer/frontend/src/components/LlmOutput.tsx)
- [viewer/frontend/src/components/RunSidebar.tsx](../viewer/frontend/src/components/RunSidebar.tsx)
- [viewer/frontend/src/components/StepPanel.tsx](../viewer/frontend/src/components/StepPanel.tsx)
  **(partial)** — save-fixture + delete-run UI.
- [viewer/frontend/package.json](../viewer/frontend/package.json) +
  [package-lock.json](../viewer/frontend/package-lock.json) — `prism-react-renderer`.
- `viewer/frontend/src/assets/goat.png`
- `fixtures/**` sample data (fixture.json, images, trial json).
- [docs/fixture-eval-system-plan.md](fixture-eval-system-plan.md)
- [docs/fixture-eval-system-implementation.md](fixture-eval-system-implementation.md)
- [agent/res/stardew/prompts/templates/action_planning_open_clear_farm.md](../agent/res/stardew/prompts/templates/action_planning_open_clear_farm.md) — prompt variant referenced by sample trials (could move to commit 18).

---

## 17. `feat: step-output replay and zero-token reuse`

Saves a step's output (program + actions) to `replays/` and lets `--reuse-from` inject it as
step 0 with no LLM call (deterministic repro).

- [viewer/backend/replay_capture.py](../viewer/backend/replay_capture.py)
- [viewer/backend/app.py](../viewer/backend/app.py) **(partial)** — `/api/replays` route.
- [agent/stardojo/config/config.py](../agent/stardojo/config/config.py) **(partial)** —
  `reuse_from`.
- [env/llm_env.py](../env/llm_env.py) **(partial)** — `reuse_from` / `max_turn_count` plumbing in
  `run_stardojo` + CLI args.
- [agent/stardojo/stardojo_stalley_agent.py](../agent/stardojo/stardojo_stalley_agent.py)
  **(partial)** — `_load_reuse_artifact`, `_maybe_inject_reused_plan`, `_REPLAYS_ROOT`.
- [viewer/frontend/src/components/StepPanel.tsx](../viewer/frontend/src/components/StepPanel.tsx)
  **(partial)** — save-replay UI.
- [specs/replay_capture_test.py](../specs/replay_capture_test.py)
- [specs/stalley_agent_planning_test.py](../specs/stalley_agent_planning_test.py) **(partial)** —
  reuse tests.
- `replays/**` sample data.
- [docs/replay-step-output-plan.md](replay-step-output-plan.md)

---

## 18. `feat: clear-farm task and benchmark template-saves docs`

Adds the "clear all debris in farm" task and documents the benchmark template-save folders.

- [env/tasks/task_suite/farming.yaml](../env/tasks/task_suite/farming.yaml) **(partial)** —
  `clear_all_debris_in_farm`.
- [cli/count_farm_debris.py](../cli/count_farm_debris.py)
- [env/tasks/saves/README.md](../env/tasks/saves/README.md)
- [env/tasks/utils/load_save.py](../env/tasks/utils/load_save.py) **(partial)** — README pointer.
- [docs/mkdocs.yml](mkdocs.yml) **(partial)** — nav entry.
- [docs/docs_src/benchmarking/2_3_template_saves.md](docs_src/benchmarking/2_3_template_saves.md)
- [viewer/guide/1b-screen-recording-and-clips.md](../viewer/guide/1b-screen-recording-and-clips.md)
  **(partial)** — README cross-link.
- [docs/farm-clearup-task-plan.md](farm-clearup-task-plan.md)

---

## Open uncertainties for review

- **Mod hunk coupling (commits 2/3/7):** `ModEntry.HandleMessage` / `waitForReady` combine
  perf-timing, `busy:` plumbing, and the level-up allowance in the same hunks. I'll keep the
  inseparable parts in commit 3 and only split what's cleanly separable. Tell me if you'd rather
  fold all three mod-dispatcher commits into one.
- **`run_stardojo` coupling (commits 15/17):** recorder/video changes and `reuse_from`/
  `max_turn_count` are interleaved in the same function; I'll split by hunk where clean.
- **`action_planning_open_clear_farm.md`:** referenced by sample trials (commit 16) but
  conceptually a clear-farm prompt (commit 18). Flag your preference.
- **`docs/surroundings-observation.md`, `docs/viewport-surroundings-plan.md`,
  `docs/move-failure-reason-plan.md`, `docs/task-observation-filtering-*.md`:** reference docs
  whose code is partly already committed or unchanged; I'll attach them to the closest related
  commit (6, 3, or 8) unless you want a separate `docs:` commit.
