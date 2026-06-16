# Fixture + One-Shot Program-Eval System — Plan

## Goal

Compare how different **models** and **prompt versions** write programs to one-shot a task
(starting with `clear_all_debris_in_farm`). We freeze a single game **observation** (a
"fixture"), run the existing planning prompt against it with various model/prompt
combinations **without touching the live game**, and inspect the programs each produces in a
table UI in the viewer.

A **fixture** is a single captured game observation (plus the surrounding prompt context
needed to reproduce a planning call). A **trial** is one LLM call against a fixture with a
specific (model, prompt version) and its parsed output.

This doc is intended to also seed a reusable fixture workflow we will lean on throughout the
project.

---

## Background: how planning works today (grounded)

The one-shot "write a program" behavior we want to evaluate lives entirely in
`run_planning` in [`stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py):

1. It builds `template_params` from the task, the skill library (the action set string), the
   action history, and the spread-in observation dict:

```225:245:agent/stardojo/stardojo_stalley_agent.py
        template_params = {
            "task_description": self.task_description,
            "skill_library": self.skill_library,
            "action_history": self._action_history_payload(),
            "exec_info": {
                "errors": False,
                "errors_info": ""
            },
            "action": "",
            "action_planning_reasoning": "",
            "self_reflection_reasoning": "",
            "summarization": "",
            # "toolbar_information": None,
            "subtask_description": "",
            "subtask_reasoning": "",
            **processed_params,
            **obs,
        }

        message_prompts = self.llm_provider.assemble_prompt(template_str=self.template, params=template_params)
```

2. It calls the model and parses the semi-formatted `Reasoning / Program / Actions` response:

```247:280:agent/stardojo/stardojo_stalley_agent.py
        response, info = self.llm_provider.create_completion(message_prompts)
        ...
        processed_response = parse_semi_formatted_text(response)
        ...
        program = self._normalize_program(processed_response.get("program", ""))
        if program:
            register_success, register_info = self.gm.add_new_skill(skill_code=program)
```

3. The prompt template is the single file
   [`action_planning_open.prompt`](../agent/res/stardew/prompts/templates/action_planning_open.prompt),
   loaded once in the agent constructor; the model is `comp_model` in
   [`openrouter_config.json`](../agent/conf/openrouter_config.json) (currently
   `google/gemini-2.5-flash`).

4. Each step is logged to `planning.jsonl` by `_log_planning`:

```156:172:agent/stardojo/stardojo_stalley_agent.py
    def _log_planning(self, step_num, obs, messages, raw_response, reasoning, program, actions):
        images = self._persist_step_images(step_num, obs.get("image_paths", []))
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "image_paths": images,
            "messages": self._strip_message_images(messages),
            "raw_response": raw_response,
            "reasoning": reasoning,
            "program": program or None,
            "actions": actions,
        }
```

The viewer ([`viewer/backend/parser.py`](../viewer/backend/parser.py),
[`viewer/backend/app.py`](../viewer/backend/app.py)) is a **read-only** FastAPI service over
`agent/runs/` that turns these sidecars into a per-run manifest.

### Core decision: structured obs is the only stored form; the prompt is always derived

We do **not** store the rendered prompt anywhere. `planning.jsonl` today stores the rendered
`messages` (line 78 above); we are **removing** that. Going forward we persist only the
**structured** planning inputs (the `obs` dict + the other prompt context), and treat the
rendered prompt as a *derived view* recomputed on demand by a single shared renderer.

That renderer — `structured context (+ template) → messages` — has exactly one implementation,
imported by all three consumers:

- **Agent (runtime):** unchanged behavior; it renders to build the LLM input and calls the model.
- **Viewer (display):** renders **lazily** at fetch time to show "what the model saw"; it does
  not read a stored prompt.
- **Fixture harness:** renders the frozen fixture context under each prompt version under test.

This makes the structured obs the single source of truth and removes any drift between a "stored
prompt" and the structured state. The eval harness needs this renderer regardless (varying prompt
versions *is* re-rendering), so sharing it everywhere is nearly free.

Provenance is preserved **without** storing the prompt text:

- Each record/trial pins a **`prompt_version` + template content hash**, and templates are treated
  as **immutable, versioned files** (add new versions; never edit in place).
- Each record/trial also stores a **`render_hash`** (hash of the rendered messages at write time).
  The viewer recomputes and compares; a mismatch flags **renderer drift** — provenance
  verification for ~64 bytes instead of the full prompt.

### What actually determines a planning prompt

The prompt is a function of more than the observation:

- `obs` (the game observation; the centerpiece of a fixture)
- `task_description` (per task)
- `skill_library` (the action-set string from `get_from_skill_library`, which now hides
  primitive source — see [`skill_registry.py`](../agent/stardojo/environment/skill_registry.py))
- `action_history` (empty for a clean one-shot)
- the prompt **template** (the thing we want to version)

For reproducible evals a fixture must freeze the **whole planning context**, not just `obs`.
We keep `obs` as the conceptual centerpiece but bundle the rest so trials are deterministic.

---

## Design overview

```
 Run (agent/runs/<run_id>/)                   Fixtures (fixtures/<fixture_id>/)
 ┌──────────────────────────────┐   capture   ┌───────────────────────────────┐
 │ observations.jsonl           │ ──────────▶ │ fixture.json (structured obs   │
 │   = structured obs + context │             │   + context + prompt_version)  │
 │   + prompt_version + hashes  │             │ images/*.jpeg                  │
 │ images/stepNNNNNN_*.jpeg     │             │ trials/<trial_id>.json    ◀──┐ │
 │ (NO rendered prompt stored)  │             └──────────────────────────────┼─┘
 └──────────────────────────────┘                                            │
            │                                   cli/run_fixture_eval.py ──────┘
            │ render lazily                     (model × prompt sweep, no game)
            ▼                                             │
   shared renderer  ◀───────────── imported by ──────────┤
   structured (+ template) → messages                     │
            ▲                                              ▼
   viewer ──reads + renders──▶ Runs: derived prompt; Fixtures: trials table + outputs
```

Principles:

1. **One shared renderer.** `structured context (+ template) → messages` lives in a single
   dependency-light module imported by the agent, the viewer backend, and the harness. Nothing
   stores the rendered prompt; it is always derived.
2. **Structured-only persistence.** Runs and fixtures store the structured inputs plus a
   `prompt_version` and content/render hashes; the prompt is recomputed for display and eval.
3. **Trials via CLI; viewer reads + renders (+ one capture write).** Trials are produced by a CLI
   (reproducible, scriptable for batch sweeps) and written to disk as JSON. The viewer is
   otherwise file-only over disk, and now also *renders* (calls the shared renderer) rather than
   reading stored prompt text. The **one** mutating endpoint we add is **"Save as fixture"**
   (`POST /api/fixtures`), which writes a fixture from a run+step using the same capture function
   the CLI calls. The heavier "trigger an eval sweep from the UI" endpoint stays a later optional
   enhancement.

---

## Data model & on-disk layout

New top-level `fixtures/` directory (sibling of `agent/`, `docs/`, `cli/`):

```
fixtures/
  <fixture_id>/
    fixture.json
    images/
      0.jpeg            # screenshot(s) captured with the obs
    trials/
      <trial_id>.json
      <trial_id>.json
```

`fixture_id`: human-readable + unique, e.g. `clear_all_debris_in_farm__run20260605_153234__step000`
(or a short slug + hash). `trial_id`: `<model-slug>__<prompt_version>__<shorthash>`.

### `fixture.json`

```json
{
  "id": "clear_all_debris_in_farm__...__step000",
  "name": "Clear all debris — initial state",
  "created_at": 1733300000.0,
  "source": { "run_id": "20260605_153234_farming", "step_num": 0 },
  "task": {
    "name": "clear_all_debris_in_farm",
    "id": 210,
    "type": "farming",
    "description": "<task_description string used in the prompt>"
  },
  "context": {
    "obs": { "...": "the structured, prompt-facing observation dict" },
    "skill_library": "<action-set string from get_from_skill_library>",
    "action_history": [],
    "image_paths": ["images/0.jpeg"],
    "prompt_version": "open_v1"
  },
  "notes": "optional free text"
}
```

Design notes:
- `context` is exactly the set of inputs the shared renderer needs (the structured inputs
  `run_planning` feeds into `template_params`, minus the template itself, which is the variable
  under test). Freezing it makes trials deterministic across prompt versions.
- `context.prompt_version` records the version the fixture was *captured* under (so the fixture
  can be reproduced as-seen); trials may override it to sweep other versions.
- No rendered prompt is stored in the fixture — it is always re-rendered from `context` by the
  shared renderer.
- For a **one-shot** fixture, `action_history` is empty and `skill_library` is the base
  primitive set (no generated skills) — the cleanest "from scratch" condition. We can later add
  fixtures that include a generated skill library to test reuse.
- Store the prompt-facing (filtered) obs by default (what the agent really sees, via
  [`obs_profiles.filter_obs_for_task`](../env/obs_profiles.py)); optionally also keep the full
  obs under `context.obs_full` for building other fixtures.

### `trials/<trial_id>.json`

```json
{
  "trial_id": "gemini-2.5-flash__open_v1__a1b2c3",
  "fixture_id": "clear_all_debris_in_farm__...__step000",
  "created_at": 1733300100.0,
  "model": "google/gemini-2.5-flash",
  "prompt_version": "open_v1",
  "prompt_path": "agent/res/stardew/prompts/templates/action_planning_open.prompt",
  "prompt_hash": "sha256:...",
  "render_hash": "sha256:...",
  "params": { "temperature": null },
  "raw_response": "Reasoning:\n...\nProgram:\n```python\n...\n```\nActions:\n...",
  "reasoning": "...",
  "program": { "name": "clear_all_debris", "code": "def clear_all_debris(...):..." },
  "actions": ["clear_all_debris(...)"],
  "usage": { "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0 },
  "cost_usd": 0.0,
  "latency_ms": 0,
  "error": null
}
```

- **No prompt is stored.** The prompt the model saw is re-rendered on demand from the fixture's
  `context` + this trial's `prompt_version` via the shared renderer. `prompt_hash` (template
  content) + `render_hash` (rendered output at write time) make it auditable and let the viewer
  flag renderer drift on mismatch.
- `cost_usd` reuses the viewer's existing pricing module
  ([`viewer/backend/pricing.py`](../viewer/backend/pricing.py)).
- `error` captures non-2xx / parse failures so a failed trial still shows up in the table.

### Prompt versions

Keep prompt variants as files and record which one a trial used:

```
agent/res/stardew/prompts/templates/
  action_planning_open.prompt          # current = "open_v1"
  eval_variants/
    open_v2_terse.prompt
    open_v3_examples.prompt
```

A small registry (dict or a `prompt_versions.json`) maps `prompt_version` name → path, so the
CLI and viewer share canonical names. Each trial records both the name and a content hash for
exact provenance.

---

## Phase 0 — Shared renderer module (the linchpin)

Extract the pure `structured context (+ template) → messages` transform into a small,
dependency-light module (e.g. `agent/stardojo/planner/prompt_render.py`) that does **not** pull in
the game/env or the provider network stack.

- Today this logic is `assemble_prompt` / `assemble_prompt_tripartite` on the LLM provider class
  ([`claude.py`](../agent/stardojo/provider/llm/claude.py)) — essentially `<$placeholder$>`
  substitution plus `image_introduction` handling. Factor the text-substitution core out so it
  runs without a provider instance.
- Signature (roughly):
  `render_planning_messages(*, obs, task_description, skill_library, action_history, template, image_paths=()) -> messages`.
- **Pure + deterministic** (no wall-clock/RNG; stable key ordering) so `render_hash` is meaningful.
- The agent's `run_planning` switches to calling this module (behavior unchanged); the provider's
  `assemble_prompt` can delegate to it so there is only one copy.

This module is what makes lazy rendering, faithful run replay, and the harness all possible.

---

## Phase 1 — Structured-only persistence + lazy run rendering

Stop storing the rendered prompt; store the structured inputs and render on read.

- Change `_log_planning` ([`stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py))
  to **drop `messages`** and write a separate `observations.jsonl` sidecar row:
  `{ step_num, obs, task_description, skill_library, action_history, prompt_version, prompt_hash, render_hash }`.
  (`planning.jsonl` keeps `raw_response`/`reasoning`/`program`/`actions`/`image_paths`; the
  separate sidecar keeps each file lean since obs can be large.)
- Update the viewer's [`parser.py`](../viewer/backend/parser.py) to build `llm_input.messages` by
  calling the **shared renderer** on the stored structured row + the recorded `prompt_version`,
  instead of reading a stored prompt. Recompute `render_hash` and surface a drift warning on
  mismatch.
- Add `cli/render_step_prompt.py --run --step` so the old "grep the prompt in `planning.jsonl`"
  workflow (see [`action-history-and-skill-abstraction.md`](../agent/guide/action-history-and-skill-abstraction.md))
  has an equivalent that renders via the shared module.
- Backwards compatibility: old runs have no `observations.jsonl`; the parser falls back to any
  legacy stored `messages` if present, else shows "prompt not reconstructable."

---

## Phase 2 — Fixture capture (CLI + "Save as fixture" button)

Capture is exposed two ways — a CLI and a run-viewer button — both backed by **one** capture
function so the on-disk result is identical regardless of entry point.

### 2a. Shared capture function

A pure helper, e.g. `capture_fixture(...)` in `viewer/backend/fixture_capture.py` (importable by
the CLI):

```python
def capture_fixture(*, run_id: str, step_num: int, name: str | None = None,
                    full_obs: bool = False) -> str:  # returns fixture_id
    """Read runs/<run_id>/observations.jsonl for step_num, copy its screenshots,
    pull task metadata, and write fixtures/<fixture_id>/fixture.json. Pure disk I/O;
    no game/LLM. Raises if the run/step or observations.jsonl is missing."""
```

Behavior:
- Read the run's `observations.jsonl` (Phase 1) for the chosen step; if missing, raise a clear
  error (legacy runs without it are not capturable).
- Copy the step's screenshots from `runs/<run_id>/images/` into `fixtures/<fixture_id>/images/`.
- Pull `task` metadata from the task suite (e.g. `clear_all_debris_in_farm` →
  [`farming.yaml`](../env/tasks/task_suite/farming.yaml), id 210, type `farming`).
- Write `fixture.json` with the frozen `context` (including the captured `prompt_version`).
- Safety: validate `run_id`/`step_num` (reuse the `_safe_file` path-traversal guard from
  [`app.py`](../viewer/backend/app.py)); if `fixture_id` already exists, suffix it (don't
  overwrite).

### 2b. CLI (thin wrapper)

```
uv run python cli/make_fixture.py --run 20260605_153234_farming --step 0 \
    [--name "Clear all debris — initial state"] [--full-obs]
```

Just parses args and calls `capture_fixture(...)`; prints the new `fixture_id`.

### 2c. "Save as fixture" from the run viewer (implement now)

This is the single write endpoint the backend gains, plus a button in the existing run viewer —
and it ships **independently of the full Fixtures tab (Phase 5)**, so you can capture fixtures from
the run viewer you already use.

- **Endpoint:** `POST /api/fixtures` with body `{ run_id, step_num, name?, full_obs? }` →
  `{ fixture_id }`. The handler calls `capture_fixture(...)` and returns the new id (409/400 on
  conflict or bad input). Added to [`app.py`](../viewer/backend/app.py).
- **UI:** a "Save as fixture" button in `StepPanel` (the panel already knows the current
  `run_id` + `step_num`). On click, open a small dialog for an optional name, POST, then toast the
  result with a link to the new fixture (once Phase 5 exists; until then, just the id).
- Keep this the **only** mutating route; everything else stays read-only.

For the immediate goal we can also capture a fixture directly at task start (a fresh
`clear_all_debris_in_farm` load) rather than from a historical run, since that is the true
one-shot initial state.

---

## Phase 3 — Eval harness (the core)

### 3a. Refactor: extract env-independent planning

Today `run_planning` mixes three concerns: (1) build prompt, (2) call LLM + parse, (3) register
skill + drive the env. Extract the env-independent core into a pure function — built on the Phase 0
renderer — reused by both the live agent and the harness:

```python
# proposed: agent/stardojo/planner/plan_once.py (or a staticmethod on the agent)
def plan_once(*, context, template, llm_provider, model=None) -> PlanResult:
    """Render via the shared renderer, call the model, and parse the response.
    No skill registration, no env interaction. `context` is the fixture/step
    structured context. Returns raw_response, reasoning, program, actions,
    usage, latency, render_hash (the rendered messages are used for the call
    but NOT persisted)."""
    messages = render_planning_messages(**context, template=template)   # Phase 0 module
    response, usage = llm_provider.create_completion(messages, model=model)
    parsed = parse_semi_formatted_text(response)
    ...
```

`run_planning` then calls `plan_once` and keeps the registration/execution that follows. This
guarantees the eval path is identical to production rendering, calling, and parsing.

### 3b. The sweep CLI

Add `cli/run_fixture_eval.py`:

```
uv run python cli/run_fixture_eval.py \
    --fixture clear_all_debris_in_farm__...__step000 \
    --models google/gemini-2.5-flash openai/gpt-5-mini openai/gpt-5.5 \
    --prompts open_v1 open_v2_terse \
    [--repeats 3] [--temperature 0.2] [--concurrency 4]
```

Behavior:
- Load `fixture.json` → `context`.
- For each (model × prompt × repeat): build an `llm_provider` configured for that model, load the
  prompt version's template, call `plan_once`, time it, compute cost via pricing, hash the rendered
  messages into `render_hash`, and write a `trials/<trial_id>.json` (no prompt text stored).
  `--repeats` appends a sample index to the trial id to study variance.
- Reuse `create_completion_async` (already present in the providers) + asyncio for `--concurrency`
  so model sweeps are fast.
- Never touches the game; safe to run on a laptop while the env is down.

Stretch (later): **execution scoring** — load the fixture's save in the game and actually run the
generated program to measure task success/debris-cleared. Powerful but heavy (needs the env and
the save); explicitly out of scope for first cut, but the trial schema leaves room (`score`
field) for it.

---

## Phase 4 — Backend API (read + render additions)

Extend [`viewer/backend/app.py`](../viewer/backend/app.py) with a parallel surface for fixtures,
mirroring the run endpoints. Add a `FixtureParser` analogous to `RunParser`. Both the run parser
and this one now import the **shared renderer** (Phase 0) to derive prompts on read.

- `GET /api/fixtures` → list: `[{ id, name, task, source, created_at, num_trials }]`
- `GET /api/fixtures/{id}` → fixture detail: task, `context.obs`, image list, `skill_library`
- `GET /api/fixtures/{id}/trials` → trial summaries (table rows): `model`, `prompt_version`,
  `status`, `tokens`, `cost_usd`, `latency_ms`, `program.name`, `created_at`, `trial_id`
- `GET /api/fixtures/{id}/trials/{trial_id}` → full trial: raw response, program code, actions,
  reasoning, usage, **plus the prompt rendered on demand** from the fixture `context` + the trial's
  `prompt_version` (with a `render_drift` flag when the recomputed hash ≠ stored `render_hash`)
- `GET /api/fixtures/{id}/images/{name}` → serve fixture screenshot (reuse `_safe_file`)
- `POST /api/fixtures` (capture from run+step) — **already added in Phase 2c**; calls
  `capture_fixture(...)`. This is the one mutating route.
- New env var `STARDOJO_FIXTURES_ROOT` (default `<repo>/fixtures`), mirroring `STARDOJO_RUNS_ROOT`.

Optional later:
- `POST /api/fixtures/{id}/eval` (trigger a sweep by shelling out to `run_fixture_eval.py`)

No new backend libraries required.

---

## Phase 5 — Viewer UI

### 5a. Top-level navigation (Runs ↔ Fixtures)

`App.tsx` is currently a single run-viewer shell (RunSidebar | StepSidebar | StepPanel). Add a
top-level view switch between **Runs** and **Fixtures**.

- Lightweight first cut: a `view` state (`"runs" | "fixtures"`) + a small top nav, no router.
- If it grows (deep-linking to a fixture/trial), add `react-router-dom` (new dep) with
  `/runs/...` and `/fixtures/...` routes. Recommend starting without it.

### 5b. Fixtures view layout

```
┌───────────────┬─────────────────────────────────────────────────────────────┐
│ FixtureSidebar│  FixtureDetail                                                │
│ (list of      │  ┌─ header: fixture name, task, source run/step ───────────┐ │
│  fixtures)    │  ├─ Tabs: [ Trials ] [ Observation ] [ Prompt context ]    │ │
│               │  │  Trials  → TrialsTable (model × prompt matrix)           │ │
│  - pick one   │  │  Obs     → JSON tree (@uiw/react-json-view, already used) │ │
│               │  │  Context → skill_library + task_description + screenshot  │ │
│               │  └──────────────────────────────────────────────────────────┘ │
│               │  TrialDetail (drawer/sheet on row click): prompt, raw, program │
└───────────────┴─────────────────────────────────────────────────────────────┘
```

Reuse existing pieces: `Sheet`/`resizable`/`Tabs`/`Card`/`Badge`/`ScrollArea` already exist in
`components/ui/`, `JsonTree.tsx` for the observation, SWR (`@/lib/api`) for fetching, the existing
sidebar pattern from `RunSidebar`/`StepSidebar`.

### 5c. TrialsTable (the heart of the UI)

A sortable/filterable table where **rows = trials** and columns expose the properties you asked
for: model, prompt version, status, total tokens, cost, latency, program name, created_at, and a
"view" affordance.

- **Recommended new lib: `@tanstack/react-table`** (headless) for sorting, column filters,
  column visibility, and (optionally) grouping by model or prompt — styled with the existing
  shadcn primitives. This is the one genuinely new frontend dependency I'd add.
  - Alternative (no new dep): a hand-rolled `<table>` with manual sort. Fine for a first cut, but
    TanStack pays off quickly once you sweep many models × prompts × repeats.
- Niceties: filter chips for model / prompt_version; a toggle to **group by prompt version** (or
  model); a "compare" multi-select to pin 2–3 trials side by side.
- A shadcn `Table` component isn't in `components/ui/` yet — add via the shadcn CLI
  (`shadcn add table`), or render TanStack rows with the existing primitives.

### 5d. TrialDetail

On row click, open a `Sheet`/side panel showing:
- The parsed **program** (syntax-highlighted Python) — the main artifact you're comparing.
- `actions`, `reasoning`, raw response (collapsible), and the **prompt rendered on the fly** from
  the fixture context + this trial's `prompt_version` (with a drift badge if the recomputed
  `render_hash` differs from the stored one).
- Usage/cost/latency badges.

Syntax highlighting (optional new lib): `shiki` (best fidelity, heavier) or
`react-syntax-highlighter`/`prismjs` (lighter). Today code is shown as pre-wrapped text in
`JsonTree`/`LlmOutput`; highlighting is a nice-to-have, not required.

### 5e. Compare view (stretch)

Select N trials → render their programs in side-by-side columns (and optionally a text diff via
a small diff lib like `diff`/`diff-match-patch`). Great for eyeballing how `gpt-5.5` vs
`gemini-2.5-flash` structure the same skill.

---

## Libraries summary

| Area | Library | Status | Notes |
|------|---------|--------|-------|
| Trials table | `@tanstack/react-table` | **new (recommended)** | headless sort/filter/group; style with shadcn |
| shadcn `table` primitive | shadcn CLI `add table` | new (generated) | or render TanStack with existing primitives |
| Code highlighting | `shiki` or `react-syntax-highlighter` | new (optional) | nicer program rendering in TrialDetail |
| Routing | `react-router-dom` | new (optional) | only if we want deep links; start with a view-switch state |
| Diff (compare) | `diff` / `diff-match-patch` | new (stretch) | side-by-side program diffs |
| JSON view | `@uiw/react-json-view` | already present | observation rendering |
| Charts | `recharts` | already present | optional cost/latency-by-model charts |
| Backend | — | none | FastAPI + pathlib; pricing module already exists |
| Shared renderer | extracted from `assemble_prompt` (`claude.py`) | refactor (no dep) | pure structured→messages; imported by agent + viewer + harness |
| Harness | existing OpenRouter provider, `parse_semi_formatted_text`, pricing | none | reuse production rendering + call + parse path |

---

## Phasing & rollout order

1. **Phase 0** — Extract the shared renderer module. Linchpin; agent behavior unchanged.
2. **Phase 1** — Structured-only persistence (`observations.jsonl`, drop stored `messages`) +
   lazy run-viewer rendering via the shared renderer.
3. **Phase 2** — Shared `capture_fixture(...)`; `cli/make_fixture.py`; `POST /api/fixtures` +
   **"Save as fixture"** button in the run viewer's `StepPanel` (ships without the full Fixtures
   tab); define `fixtures/` schema; capture the `clear_all_debris_in_farm` initial-state fixture.
4. **Phase 3** — Extract `plan_once` (on top of the renderer); `cli/run_fixture_eval.py`; produce
   trials for a first model × prompt sweep. *At this point you can already compare programs from JSON.*
5. **Phase 4** — `FixtureParser` + read+render fixture/trial endpoints.
6. **Phase 5** — Viewer Fixtures tab: fixture list, observation view, **TrialsTable**, TrialDetail.
7. **Stretch** — compare view, syntax highlighting, "Run eval sweep" from UI, in-game execution
   scoring (`score` per trial).

Phases 0–1 are a focused refactor (single renderer, structured-only storage) that also improves
the existing run viewer; Phases 2–3 deliver the research capability (write programs with different
models/prompts, inspect them); Phases 4–5 make it pleasant; the rest is polish.

---

## Open questions / decisions to confirm

1. **Fixture scope:** confirm bundling the full planning context (obs + task_description +
   skill_library + action_history) into the fixture, vs. treating skill_library / task as
   separately selectable knobs at eval time. Recommendation: bundle (deterministic), but allow
   the CLI to override `--skill-library <variant>` later.
2. **Capture source:** for `clear_all_debris_in_farm`, capture from a fresh task load (true
   one-shot initial state) or from a historical run's step 0? Recommendation: fresh load.
3. **Renderer extraction feasibility:** confirm `assemble_prompt`/`assemble_prompt_tripartite` in
   [`claude.py`](../agent/stardojo/provider/llm/claude.py) can be factored into a pure module
   without dragging in provider/env state (it appears to be string substitution + image handling,
   but verify before committing to Phase 0).
4. **`observations.jsonl` vs. inlining obs into `planning.jsonl`:** recommend a separate sidecar to
   keep each file lean. We are dropping stored `messages` from `planning.jsonl` either way.
5. **Drift policy:** when `render_hash` mismatches on read (renderer changed), do we just warn, or
   also offer "re-render under current renderer"? Recommend warn-only first.
6. **Template immutability:** enforce "new prompt version = new file" (never edit a versioned
   template in place) so `prompt_hash` stays meaningful. Recommend yes.
7. **One new frontend dep (`@tanstack/react-table`) acceptable?** Recommended for the matrix UI.
8. **Repeats/variance:** do we want `--repeats` from day one to measure non-determinism across
   identical (model, prompt)? Cheap to include in the schema now.
9. **Cost guardrails:** a `--max-cost` / dry-run estimate before large sweeps?

---

## Code map (entry points to touch)

| Concern | Where |
|---------|-------|
| Prompt assembly to extract into the shared renderer (Phase 0) | [`claude.py`](../agent/stardojo/provider/llm/claude.py) |
| Planning flow (calls renderer; to extract `plan_once`) | [`stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py) |
| Prompt template (version under test) | [`action_planning_open.prompt`](../agent/res/stardew/prompts/templates/action_planning_open.prompt) |
| Model config | [`openrouter_config.json`](../agent/conf/openrouter_config.json) |
| Observation filtering / shape | [`obs_profiles.py`](../env/obs_profiles.py) |
| Skill-library string shown to LLM | [`skill_registry.py`](../agent/stardojo/environment/skill_registry.py) |
| Task definition (id 210) | [`farming.yaml`](../env/tasks/task_suite/farming.yaml) |
| Per-step logging → structured-only `observations.jsonl` (Phase 1 hook) | [`stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py) |
| Viewer backend (render lazily; fixture GETs + `POST /api/fixtures`) | [`app.py`](../viewer/backend/app.py), [`parser.py`](../viewer/backend/parser.py), [`pricing.py`](../viewer/backend/pricing.py) |
| Shared fixture-capture helper (CLI + endpoint) | `viewer/backend/fixture_capture.py` |
| Viewer shell (add Fixtures view) | [`App.tsx`](../viewer/frontend/src/App.tsx) |
| "Save as fixture" button | [`StepPanel.tsx`](../viewer/frontend/src/components/StepPanel.tsx) |
| Existing UI primitives to reuse | [`components/ui/`](../viewer/frontend/src/components/ui/) |
| New CLIs | `cli/make_fixture.py`, `cli/run_fixture_eval.py` |
