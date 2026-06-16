# Fixture + One-Shot Program-Eval System — Implementation Notes

This is a detailed walkthrough of what was built to implement
[`fixture-eval-system-plan.md`](./fixture-eval-system-plan.md). It is meant to be readable on its
own — you should not need to have followed the planning discussion to understand it.

---

## 1. What this system is for

We want to **compare how different LLMs and different prompts write a program to one-shot a task**
in Stardew Valley (the first target task is `clear_all_debris_in_farm`).

Concretely: the agent, at each step, sends the model a big prompt (task description + game
observation + skill library + a screenshot) and asks it to write a Python program / pick actions.
We want to take **one frozen game situation** and ask *many* models and *many* prompt variants the
same question, then eyeball the programs they produce — **without running the live game each time**
(the game is slow, stateful, and not always available).

Two nouns drive everything:

- **Fixture** — a frozen snapshot of one planning situation: the structured observation plus
  everything else needed to rebuild that step's prompt. Think "a saved test case."
- **Trial** — one model's answer to one fixture under one prompt version: the raw response, the
  parsed program, the actions, token usage, cost, latency. One fixture has many trials
  (model × prompt × repeat).

So the workflow is: **capture a fixture once → run a sweep of trials against it offline → browse
the results in the viewer.**

---

## 2. The core architectural decision (read this first)

The single most important design choice, which every phase below depends on:

> **We never store the rendered prompt. We store only the *structured inputs*, and we re-derive
> the prompt on demand using one shared renderer.**

### Why this matters

The prompt the model sees is produced by a templating function:

```
structured inputs (observation, task, skill library, ...) + prompt template
        │
        ▼  render
   list of chat messages  ──►  the LLM
```

Previously the agent ran that render, sent it to the model, and **saved the rendered messages** to
disk (`planning.jsonl`) for the viewer to display. That has two problems for an eval system:

1. **Drift / duplication.** If we also stored the structured observation, we'd have two copies of
   "the same thing" that can disagree. Which is the source of truth?
2. **The eval harness must re-render anyway.** Sweeping prompt versions *is* re-rendering the same
   observation through different templates. So a renderer that takes structured input → messages
   has to exist regardless.

The decision: make that renderer the **one source of truth**, used in three places —

- **Agent (runtime):** renders to actually call the model.
- **Viewer (display):** renders lazily, at read time, to show "what the model saw."
- **Eval harness:** renders the frozen fixture under each prompt version being tested.

…and store only the structured inputs. The prompt is always a *derived view*.

### How we keep provenance without storing the prompt

If we don't store the prompt text, how do we know later exactly what was sent? Two labels travel
with every record:

- **`prompt_version`** — the template's filename stem (e.g. `"action_planning_open"`), which is its identity. No registry: the name resolves directly to `res/stardew/prompts/templates/<name>.md`.
- **`render_hash`** — `sha256` of the *rendered text* at the moment it was sent.

When the viewer re-renders later, it recomputes `render_hash` and compares to the stored one. A
mismatch = **renderer drift** (the rendering code or template changed since the run), which the UI
flags with a warning. This is provenance verification in ~64 bytes instead of a full prompt copy.

---

## 3. Glossary

| Term | Meaning |
|------|---------|
| **observation (`obs`)** | The structured game-state dict produced by the env each step (location, inventory, surroundings, screenshot paths, …). |
| **`params` / `template_params`** | The full dict fed to the renderer: the observation **plus** task description, skill library, action history, etc. This is exactly what gets frozen into a fixture. |
| **tripartite prompt** | The message layout this codebase uses: `[system message, one combined user message]`, where the user message is *text before the screenshot* + *screenshot(s)* + *text after*. |
| **prompt template** | A `.md` text file with `<$placeholder$>` slots (e.g. `<$task_description$>`). |
| **`prompt_version`** | The template's filename stem; resolves directly to `res/stardew/prompts/templates/<name>.md` (no registry). |
| **`render_hash`** | sha256 of the *text-only* rendered messages (image base64 excluded), used for drift detection. |
| **fixture** | Frozen planning context for one step → `fixtures/<id>/fixture.json` (+ copied screenshots). |
| **trial** | One model+prompt answer to a fixture → `fixtures/<id>/trials/<trial_id>.json`. |
| **lazy rendering** | Building the prompt from stored `params` at read time, instead of reading a stored prompt. |

---

## 4. End-to-end data flow

```
   LIVE RUN (agent)                              OFFLINE EVAL (no game)
   ───────────────                               ──────────────────────
 run_planning(obs)
   │  build template_params (obs + task + skills + history)
   │  plan_once(): render(embed_images=True) → call model → parse
   ▼
 writes per step:
   planning.jsonl      (raw_response, reasoning, program, actions, image paths)
   observations.jsonl  (params, prompt_version, render_hash)   ◄── source of truth
   images/stepNNNNNN_*.jpeg
        │
        │  "Save as fixture" (button or cli/make_fixture.py)
        ▼
 fixtures/<id>/
   fixture.json        (context.params + prompt_version + hashes, copied from observations.jsonl)
   images/0.jpeg ...
        │
        │  cli/run_fixture_eval.py  --models A B  --prompts action_planning_open  --repeats N
        │     for each (model × prompt × repeat): plan_once() → write trial
        ▼
   trials/<trial_id>.json   (model, prompt_version, raw_response, program, usage, cost, latency, render_hash)

   VIEWER (read-only, also re-renders prompts on demand)
   ─────────────────────────────────────────────────────
   GET /api/runs/{id}       → parser.py renders each step's prompt lazily from observations.jsonl
   GET /api/fixtures        → list fixtures
   GET /api/fixtures/{id}/trials[/{trial_id}]  → table rows + full trial (prompt re-rendered)
```

The key thing to notice: **`observations.jsonl` is the hinge.** It's what the viewer renders from,
and it's what a fixture is copied from. The rendered prompt exists only transiently (to call the
model) and is recomputed wherever it's needed for display.

---

## 5. On-disk formats

### `agent/runs/<run_id>/observations.jsonl` (new, one row per step)

```jsonc
{
  "step_num": 0,
  "ts": 1733300000.0,
  "params": { /* the full template_params: obs + task_description + skill_library + ... */ },
  "prompt_version": "action_planning_open",
  "render_hash": "sha256:…"    // hash of the text-only rendered messages at send time
}
```

`planning.jsonl` keeps `raw_response` / `reasoning` / `program` / `actions` / `image_paths`, but
**no longer has a `messages` field** (the rendered prompt).

### `fixtures/<fixture_id>/fixture.json`

```jsonc
{
  "id": "clear_all_debris_in_farm__<run_id>__step000000",
  "name": "Clear all debris — initial state",
  "created_at": 1733300100.0,
  "source": { "run_id": "<run_id>", "step_num": 0 },
  "task": { "name": "clear_all_debris_in_farm", "description": "…" },
  "context": {
    "params": { /* same shape as observations.jsonl params; image_paths rewritten fixture-relative */ },
    "prompt_version": "action_planning_open",
    "render_hash": "sha256:…",
    "image_paths": ["images/0.jpeg"]
  },
  "notes": null
}
```

### `fixtures/<fixture_id>/trials/<trial_id>.json`

```jsonc
{
  "trial_id": "google-gemini-2.5-flash__action_planning_open__a1b2c3",
  "model": "google/gemini-2.5-flash",
  "prompt_version": "action_planning_open",
  "render_hash": "sha256:…",          // NOT the prompt text — just its hash
  "raw_response": "Reasoning:\n…\nProgram:\n```python\n…",
  "reasoning": "…",
  "program": { "name": "clear_all_debris", "code": "def clear_all_debris(...): ..." },
  "actions": ["clear_all_debris(...)"],
  "usage": { "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost": 0.0 },
  "cost_usd": 0.0,
  "latency_ms": 0,
  "error": null
}
```

---

## 6. Files changed

| Area | File | New? |
|------|------|------|
| Shared renderer | [`agent/stardojo/planner/prompt_render.py`](../agent/stardojo/planner/prompt_render.py) | new |
| Prompt-template resolver | [`agent/stardojo/planner/prompt_templates.py`](../agent/stardojo/planner/prompt_templates.py) | new |
| Env-independent planning core | [`agent/stardojo/planner/plan_once.py`](../agent/stardojo/planner/plan_once.py) | new |
| Provider delegates to renderer | [`agent/stardojo/provider/llm/openai.py`](../agent/stardojo/provider/llm/openai.py) | edited |
| Structured-only logging + plan_once | [`agent/stardojo/stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py) | edited |
| Viewer ↔ renderer bridge | [`viewer/backend/agent_bridge.py`](../viewer/backend/agent_bridge.py) | new |
| Lazy run-prompt rendering | [`viewer/backend/parser.py`](../viewer/backend/parser.py) | edited |
| Fixture capture (shared) | [`viewer/backend/fixture_capture.py`](../viewer/backend/fixture_capture.py) | new |
| Fixture read/render parser | [`viewer/backend/fixtures.py`](../viewer/backend/fixtures.py) | new |
| Endpoints (POST + GETs) | [`viewer/backend/app.py`](../viewer/backend/app.py) | edited |
| Capture CLI | [`cli/make_fixture.py`](../cli/make_fixture.py) | new |
| Sweep CLI | [`cli/run_fixture_eval.py`](../cli/run_fixture_eval.py) | new |
| Frontend API + types | [`viewer/frontend/src/lib/api.ts`](../viewer/frontend/src/lib/api.ts) | edited |
| Fixtures UI | [`App.tsx`](../viewer/frontend/src/App.tsx), [`ViewSwitch`](../viewer/frontend/src/components/ViewSwitch.tsx), [`FixtureSidebar`](../viewer/frontend/src/components/FixtureSidebar.tsx), [`FixtureDetail`](../viewer/frontend/src/components/FixtureDetail.tsx), [`TrialsTable`](../viewer/frontend/src/components/TrialsTable.tsx), [`TrialDetail`](../viewer/frontend/src/components/TrialDetail.tsx) | new/edited |
| "Save as fixture" button | [`viewer/frontend/src/components/StepPanel.tsx`](../viewer/frontend/src/components/StepPanel.tsx) | edited |

---

## Phase 0 — The shared renderer (the linchpin)

**Problem.** The "structured inputs → chat messages" transform lived as a method
(`assemble_prompt_tripartite`) duplicated inside every LLM provider class (`openai.py`,
`claude.py`, `gemini.py`, …). The viewer couldn't reuse it without importing a whole provider
(which pulls in config, network clients, etc.), and there was no single place that defined "the
prompt."

**Change.** Extract the transform into one standalone module,
[`prompt_render.py`](../agent/stardojo/planner/prompt_render.py), that depends on **stdlib only at
import time**. The heavy base64 image encoder is imported *lazily*, inside the branch that needs
it, so a text-only consumer (the viewer) never loads it.

### 0.1 The renderer

The function splits the template into paragraphs (on blank lines), uses the first paragraph as the
system message, finds the `<$image_introduction$>` paragraph to know where screenshots go, and
substitutes `<$placeholder$>` slots from `params`:

> [`agent/stardojo/planner/prompt_render.py`](../agent/stardojo/planner/prompt_render.py)

```python
def assemble_tripartite_messages(template_str, params, *, embed_images=True):
    # 1. split template into non-empty paragraphs
    paragraphs = [p for p in re.findall(_PARAGRAPH_RE, template_str) if p.strip() != ""]
    # 2. first paragraph = system message
    system_message = {"role": "system", "content": [{"type": "text", "text": f"{paragraphs[0]}"}]}
    # 3. locate the <$image_introduction$> paragraph; text before it = part1, after it = part2
    ...
    combined_user_message = {"role": "user", "content": []}
    # part1 text (placeholders substituted; empty ones drop the paragraph) ...
    # 4. screenshots: a label per image, optionally followed by the base64 image
    if image_idx is not None and image_intro not in (None, "", []):
        paths = _valid_image_paths(params)
        encoded = []
        if embed_images:                                # heavy import only when needed
            from stardojo.utils.encoding_utils import encode_data_to_base64_path
            for path in paths:
                out = encode_data_to_base64_path(path)
                encoded.append(out[0] if isinstance(out, list) else out)
        ordered = list(reversed(encoded))               # newest screenshot first
        for i in range(len(paths)):
            label = ("This is a screenshot of the current step of the game."
                     if i == 0 else f"This is the game screenshot from {i} steps ago")
            combined_user_message["content"].append({"type": "text", "text": label})
            if embed_images:
                combined_user_message["content"].append(
                    {"type": "image_url", "image_url": {"url": f"{ordered[i]}"}})
    # part2 text ...
    return [system_message, combined_user_message]
```

**The `embed_images` flag is the crux of "render in three places":**

- `embed_images=True` (agent, harness): each screenshot label is followed by the actual base64
  image — this is what gets sent to the model.
- `embed_images=False` (viewer): the screenshot **labels are kept but the base64 is omitted**.
  The viewer shows the textual prompt as a transcript and serves the real screenshots separately
  from disk, so it never needs to inline megabytes of base64.

This faithfully reproduces the old behavior where the agent stored an "image-stripped" copy of the
messages for the viewer — except now nothing is stored; it's recomputed.

### 0.2 Deterministic hashing

`render_hash` hashes the **text-only** messages (images always stripped first), so the hash is the
*textual identity* of the prompt and is reproducible across machines (base64 of the same JPEG can
differ byte-for-byte, so it must be excluded):

> [`agent/stardojo/planner/prompt_render.py`](../agent/stardojo/planner/prompt_render.py)

```python
def render_hash(messages):
    """Stable sha256 over the *text-only* rendered messages (image base64 excluded)."""
    text_only = strip_image_parts(messages)
    blob = json.dumps(text_only, ensure_ascii=False, sort_keys=False)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()
```

Note the screenshot *labels* survive stripping, so the hash still reflects how many screenshots
were attached and in what order — drift detection stays meaningful without depending on volatile
base64.

### 0.3 Prompt-template resolver

`prompt_version` **is** the template's filename stem (e.g. `action_planning_open`). There is no
registry: the name resolves directly to `res/stardew/prompts/templates/<name>.md`. Reproducibility
is carried by `render_hash` (hash of the rendered text) and the viewer's drift check — not by the
name. (Convention: rev the filename, e.g. `*_v2`, when you meaningfully change a prompt; this is now
a guideline, not something a registry enforces.) The name flows in from stored JSON and becomes a
path, so the resolver rejects path separators / `..`.

> [`agent/stardojo/planner/prompt_templates.py`](../agent/stardojo/planner/prompt_templates.py)

```python
DEFAULT_TEMPLATE = "action_planning_open"  # filename stem under TEMPLATES_DIR
TEMPLATES_DIR = _AGENT_ROOT / "res/stardew/prompts/templates"

def template_path(name):  # <dir>/<name>.md, with path-traversal hardening
    return TEMPLATES_DIR / f"{_safe_name(name)}.md"

def load_template(name):   # used by agent, viewer, and harness
    return template_path(name).read_text(encoding="utf-8")
```

### 0.4 The provider now delegates

So there is exactly one implementation, the active provider's `assemble_prompt_tripartite` just
calls the shared function (OpenRouter inherits this from `OpenAIProvider`). Behavior is unchanged
for live runs; the code is just no longer duplicated:

> [`agent/stardojo/provider/llm/openai.py`](../agent/stardojo/provider/llm/openai.py)

```python
def assemble_prompt_tripartite(self, template_str=None, params=None):
    return assemble_tripartite_messages(template_str, params or {}, embed_images=True)
```

---

## Phase 1 — Store structured inputs, render the prompt lazily

**Problem.** The agent used to write the rendered `messages` into `planning.jsonl`, and the viewer
read them back. That stored prompt is exactly what we decided *not* to keep.

**Change (agent side).** Stop writing `messages`. Add a new sidecar, `observations.jsonl`, that
records the structured `params` plus the prompt provenance. `planning.jsonl` keeps everything else
(response, program, actions, image paths).

> [`agent/stardojo/stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py)

```python
def _log_observation(self, step_num, params, prompt_version, render_hash):
    record = {
        "step_num": step_num, "ts": time.time(), "params": params,
        "prompt_version": prompt_version, "render_hash": render_hash,
    }
    self._append_jsonl("observations.jsonl", record, step_num)
```

In `run_planning`, the agent records the template it actually loaded (its filename stem, derived
from the configured path in `__init__`), runs the planning core (`plan_once`, see Phase 3, which
returns the `render_hash`), then writes both sidecars:

> [`agent/stardojo/stardojo_stalley_agent.py`](../agent/stardojo/stardojo_stalley_agent.py) — `run_planning`

```python
prompt_version = self.prompt_version   # template stem, set in __init__ from the configured path
result = plan_once(params=template_params, template_str=self.template, llm_provider=self.llm_provider)
...
self._log_planning(step_num, obs, response, action_planning_reasoning, program, skill_steps)
self._log_observation(step_num, template_params, prompt_version, result.render_hash)
```

**Change (viewer side).** The viewer is a separate process. To reuse the agent's renderer it adds
`<repo>/agent` to `sys.path` and imports the (import-light) planner modules. This is the only
coupling between viewer and agent:

> [`viewer/backend/agent_bridge.py`](../viewer/backend/agent_bridge.py)

```python
_AGENT_ROOT = Path(__file__).resolve().parents[2] / "agent"
if str(_AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(_AGENT_ROOT))
from stardojo.planner import prompt_templates
from stardojo.planner.prompt_render import assemble_tripartite_messages, render_hash

def render_text_messages(params, version):
    if not version:                       # legacy/unknown -> caller shows "not reconstructable"
        return [], None
    try:
        template = prompt_templates.load_template(version)
    except (ValueError, OSError):          # unsafe/unknown name or missing file
        return [], None
    messages = assemble_tripartite_messages(template, params or {}, embed_images=False)
    return messages, render_hash(messages)   # embed_images=False: text + labels, no base64
```

The run parser builds each step's `llm_input` by **rendering on read** from the stored observation,
comparing the freshly computed hash to the stored one to flag drift. It also keeps a fallback for
old runs that still have an inline prompt:

> [`viewer/backend/parser.py`](../viewer/backend/parser.py)

```python
def llm_input(planning, observation):
    p = planning or {}
    if observation is not None:                       # Phase-1+ run
        params, version = observation.get("params", {}), observation.get("prompt_version")
        messages, recomputed = render_text_messages(params, version)
        stored = observation.get("render_hash")
        return {"messages": messages, "images": p.get("image_paths", []),
                "prompt_version": version,
                "render_drift": bool(stored and recomputed and stored != recomputed),
                "reconstructable": bool(messages)}
    legacy = p.get("messages")                        # pre-Phase-1 run: prompt stored inline
    return {"messages": legacy or [], "images": p.get("image_paths", []),
            "prompt_version": None, "render_drift": False, "reconstructable": legacy is not None}
```

The `LlmInput` React component reads the two new flags and shows the prompt version, a "renderer
drift" banner when `render_drift` is true, and a "prompt not reconstructable" banner for legacy
runs.

**Net effect:** new runs store no prompt; the viewer shows the prompt by recomputing it, and warns
if the rendering no longer matches what was sent.

---

## Phase 2 — Capturing a fixture (button + CLI, one shared function)

**Problem.** A fixture must be creatable from a real run/step, and from two entry points (a button
in the viewer, and a CLI for scripting). Those two paths must produce *identical* files.

**Change.** One function, `capture_fixture(...)`, does all the work; the CLI and the HTTP endpoint
are thin wrappers over it. It:

1. validates the run id against path traversal,
2. reads the step's row from `observations.jsonl` (errors clearly if absent — i.e. a legacy run),
3. copies that step's screenshots into the fixture, renumbered `0.jpeg, 1.jpeg, …`,
4. rewrites `params["image_paths"]` to those fixture-relative paths (so the fixture is
   self-contained and the harness can find the images),
5. writes `fixture.json` with the frozen `params` + provenance, never overwriting an existing id.

> [`viewer/backend/fixture_capture.py`](../viewer/backend/fixture_capture.py)

```python
def capture_fixture(*, runs_root, fixtures_root, run_id, step_num, name=None, full_obs=False):
    run_dir = _safe_run_dir(runs_root, run_id)                       # reject traversal / missing run

    observations = {o["step_num"]: o for o in _read_jsonl(.../OBSERVATIONS) if "step_num" in o}
    obs_row = observations.get(step_num)
    if obs_row is None:
        raise CaptureError(f"no structured observation for step {step_num} ...")  # legacy run

    run_images = planning.get(step_num, {}).get("image_paths", [])
    fixture_id, fixture_dir = _unique_fixture_dir(fixtures_root,      # never overwrite: suffix -2, -3
        _SAFE_RE.sub("_", f"{task}__{run_id}__step{step_num:06d}"))

    # copy screenshots -> fixtures/<id>/images/0.jpeg, 1.jpeg, ...
    fixture_image_paths = [...]

    params = dict(obs_row.get("params", {}))
    params["image_paths"] = list(fixture_image_paths)                # fixture-relative

    fixture = {
        "id": fixture_id, "name": name or default, "created_at": time.time(),
        "source": {"run_id": run_id, "step_num": step_num},
        "task": {"name": task, "description": params.get("task_description")},
        "context": {"params": params,
                    "prompt_version": obs_row.get("prompt_version"),
                    "render_hash": obs_row.get("render_hash"),
                    "image_paths": fixture_image_paths},
        "notes": None,
    }
    # write fixtures/<id>/fixture.json (+ create empty trials/ dir)
```

**The single mutating endpoint.** Everything else in the viewer backend is read-only; this is the
only `POST`. It just calls `capture_fixture` and maps a `CaptureError` to HTTP 409:

> [`viewer/backend/app.py`](../viewer/backend/app.py)

```python
@app.post("/api/fixtures")
def create_fixture(body: dict = Body(...)):
    run_id, step_num = body.get("run_id"), body.get("step_num")
    if not run_id or step_num is None:
        raise HTTPException(400, "run_id and step_num are required")
    try:
        return capture_fixture(runs_root=RUNS_ROOT, fixtures_root=FIXTURES_ROOT,
                               run_id=run_id, step_num=int(step_num), name=body.get("name"))
    except CaptureError as e:
        raise HTTPException(409, str(e))
```

**The button.** `StepPanel` (the run viewer's step view, which already knows the current
`run_id`/`step_num`) gets a "Save as fixture" button. It prompts for an optional name, POSTs, and
alerts the new id. It's disabled for in-progress steps:

> [`viewer/frontend/src/components/StepPanel.tsx`](../viewer/frontend/src/components/StepPanel.tsx)

```tsx
<Button variant="outline" size="sm" onClick={handleSaveFixture}
        disabled={!step || step.state === "active" || saving}>
  <Bookmark /> Save as fixture
</Button>
```

**The CLI** is the same call from the terminal:

> [`cli/make_fixture.py`](../cli/make_fixture.py)

```
uv run python cli/make_fixture.py --run <run_id> --step 0 [--name "Clear all debris — initial state"]
```

This ships independently of the full Fixtures tab (Phase 5) — you can capture fixtures from the run
viewer you already use.

---

## Phase 3 — The eval harness (`plan_once` + the sweep CLI)

**Problem.** For trials to be meaningful, the offline harness must build the prompt, call the
model, and parse the response **exactly** like a live run does — otherwise we'd be evaluating a
different code path than production.

**Change.** Extract the render → call → parse core of `run_planning` into a pure function,
`plan_once`, with **no skill registration and no env interaction**. The live agent and the harness
both call it, guaranteeing identical behavior. It returns a `PlanResult` dataclass with everything
needed to either log a step or write a trial:

> [`agent/stardojo/planner/plan_once.py`](../agent/stardojo/planner/plan_once.py)

```python
@dataclass
class PlanResult:
    messages: list        # the rendered prompt (used for the call; NOT persisted)
    render_hash: str
    raw_response: str | None
    reasoning: str
    program: dict | None  # {name, code}
    actions: list
    usage: dict
    latency_ms: int
    error: str | None

def plan_once(*, params, template_str, llm_provider, model=None, temperature=None) -> PlanResult:
    messages = assemble_tripartite_messages(template_str, params, embed_images=True)
    rhash = render_hash(messages)
    t0 = time.time()
    try:
        response, info = llm_provider.create_completion(messages, **kwargs)
    except Exception as e:        # a failed call becomes a per-trial error, not a crashed sweep
        return PlanResult(messages=messages, render_hash=rhash, raw_response=None, ...,
                          error=f"{type(e).__name__}: {e}")
    processed = parse_semi_formatted_text(response or "")     # same parser the agent uses
    program = _program_obj(normalize_program(processed.get("program", "")))   # extract def name
    actions = [a for a in (processed.get("actions", []) or []) if a]
    return PlanResult(messages=messages, render_hash=rhash, raw_response=response,
                      reasoning=processed.get("reasoning", ""), program=program,
                      actions=actions, usage=info or {}, latency_ms=int((time.time()-t0)*1000))
```

`run_planning` was refactored to call `plan_once` for that core and keep the agent-only concerns
(registering generated skills, updating history, writing the two sidecars) around it.

**The sweep CLI** loads a fixture, then runs every `(model × prompt × repeat)` combination. Because
`plan_once` is synchronous and the bottleneck is the network, it parallelizes with
`asyncio.to_thread` under a concurrency limit. Each result is written as one trial JSON — note it
stores `render_hash` (provenance) but **not** the prompt text:

> [`cli/run_fixture_eval.py`](../cli/run_fixture_eval.py)

```python
result = await asyncio.to_thread(plan_once, params=params, template_str=templates[version],
                                 llm_provider=provider, model=model, temperature=args.temperature)
trial = {"trial_id": trial_id, "model": model, "prompt_version": version,
         "render_hash": result.render_hash,
         "raw_response": result.raw_response, "program": result.program, "actions": result.actions,
         "usage": result.usage, "cost_usd": (result.usage or {}).get("cost"),
         "latency_ms": result.latency_ms, "error": result.error}
(trials_dir / f"{trial_id}.json").write_text(json.dumps(trial, indent=2))
```

The fixture's `params` carry fixture-relative `image_paths`; the CLI resolves them to absolute
paths before rendering so the screenshots embed correctly. A trial id is
`<model-slug>__<prompt_version>__<short render hash>[__rN]`.

> [`cli/run_fixture_eval.py`](../cli/run_fixture_eval.py)

```
uv run python cli/run_fixture_eval.py --fixture <id> \
    --models google/gemini-2.5-flash openai/gpt-5-mini --prompts action_planning_open --repeats 2 --concurrency 4
```

---

## Phase 4 — Read/render API for fixtures

**Problem.** The viewer needs to list fixtures, show a fixture's detail/observation, list its
trials for a table, and open a single trial — including the prompt that trial used (which we don't
store).

**Change.** A `FixtureParser` mirrors the existing `RunParser`. List/detail/trial-summary methods
are plain disk reads. The interesting one is `get_trial`: it re-renders the prompt **on demand**
from the fixture's `params` + the trial's `prompt_version`, and flags drift against the trial's
stored `render_hash`:

> [`viewer/backend/fixtures.py`](../viewer/backend/fixtures.py)

```python
def get_trial(self, fixture_id, trial_id):
    trial = _read_json(.../trials/f"{trial_id}.json")
    fx = _read_json(.../FIXTURE_JSON) or {}
    params = fx.get("context", {}).get("params", {})
    messages, recomputed = render_text_messages(params, trial.get("prompt_version"))
    stored = trial.get("render_hash")
    trial["prompt_messages"] = messages                              # added on read, not stored
    trial["render_drift"] = bool(stored and recomputed and stored != recomputed)
    return trial
```

Trial *summaries* (table rows) expose just what the table needs: model, prompt version, status
(error vs ok), total tokens, cost, latency, program name, created-at.

**Endpoints** added to [`app.py`](../viewer/backend/app.py) (only the first is a write):

```
POST /api/fixtures                            # capture (Phase 2)
GET  /api/fixtures                            # list rows
GET  /api/fixtures/{id}                       # detail: task, params, images, prompt_version
GET  /api/fixtures/{id}/trials                # table rows
GET  /api/fixtures/{id}/trials/{trial_id}     # full trial + prompt rendered on demand + render_drift
GET  /api/fixtures/{id}/images/{name}         # serve a fixture screenshot (path-safe)
```

A new `STARDOJO_FIXTURES_ROOT` env var (default `<repo>/fixtures`) mirrors the existing
`STARDOJO_RUNS_ROOT`, so the fixtures location is configurable/testable.

---

## Phase 5 — The Fixtures UI

**Problem.** The viewer was a single run-viewer. We need a second top-level view for fixtures, with
a table to compare trials and a drawer to inspect one.

**Change.** `App.tsx` gains a `view` state (`"runs" | "fixtures"`) and renders one of two layouts
inside the shared sidebar provider; a small `ViewSwitch` segmented control in each sidebar header
toggles between them:

> [`viewer/frontend/src/App.tsx`](../viewer/frontend/src/App.tsx)

```tsx
const [view, setView] = useState<View>("runs")
return view === "runs"
  ? <RunsView onViewChange={setView} />
  : <FixturesView onViewChange={setView} />
```

New components (under [`viewer/frontend/src/components/`](../viewer/frontend/src/components/)):

- **[`FixtureSidebar`](../viewer/frontend/src/components/FixtureSidebar.tsx)** — lists fixtures
  (name + trial count), with the [`ViewSwitch`](../viewer/frontend/src/components/ViewSwitch.tsx).
- **[`FixtureDetail`](../viewer/frontend/src/components/FixtureDetail.tsx)** — a header (name, task,
  source run/step, prompt version) and three tabs:
  - **Trials** → the `TrialsTable`,
  - **Observation** → a `JsonTree` of the structured `params` (what the model was given),
  - **Context** → task description, the fixture's screenshots (served from
    `/api/fixtures/{id}/images/...`), and the skill library.
  Clicking a table row opens the trial drawer.
- **[`TrialsTable`](../viewer/frontend/src/components/TrialsTable.tsx)** — a sortable table where
  rows are trials and columns are model / prompt / status / tokens / cost / latency / program.
  Hand-rolled with existing shadcn primitives (**no new npm dependency**), click-sortable headers.
- **[`TrialDetail`](../viewer/frontend/src/components/TrialDetail.tsx)** — a `Sheet` (side drawer)
  showing the parsed **program** (the artifact you're comparing), the actions, reasoning, a
  collapsible raw response, usage/cost/latency badges, and the **prompt rendered on demand** with a
  drift badge:

> [`viewer/frontend/src/components/TrialDetail.tsx`](../viewer/frontend/src/components/TrialDetail.tsx)

```tsx
<Section title="Prompt (rendered on demand)">
  <Transcript messages={trial.prompt_messages} />
</Section>
```

The data layer in [`lib/api.ts`](../viewer/frontend/src/lib/api.ts) gained the `FixtureSummary` /
`FixtureDetail` / `TrialSummary` / `TrialDetail` types, the SWR hooks `useFixtures` / `useFixture` /
`useTrials` / `useTrial`, and the `saveFixture` POST helper used by the button.

---

## Verification performed

- Shared renderer + prompt-version load + `render_hash` (text-only) exercised directly.
- Agent file + all backend/CLI modules byte-compile under `uv`.
- End-to-end on a synthetic structured run: `capture_fixture` → `FixtureParser.list/get/trials` →
  lazy trial-prompt render with `render_drift=False`.
- FastAPI app imports with all 9 routes; `GET /api/fixtures` → `200 []`, `GET /api/runs` → `200`,
  malformed `POST /api/fixtures` → `400`.
- Frontend `tsc -b` passes clean.

## Notes / follow-ups

- **Existing runs** created before Phase 1 have no `observations.jsonl`, so their prompts are shown
  via the legacy inline fallback and they are **not** capturable as fixtures. New runs are.
- Only the active OpenRouter/OpenAI path was switched to delegate to the shared renderer. The other
  providers ([`claude.py`](../agent/stardojo/provider/llm/claude.py),
  [`gemini.py`](../agent/stardojo/provider/llm/gemini.py),
  [`restful_claude.py`](../agent/stardojo/provider/llm/restful_claude.py)) still have their own
  copies; migrating them is out of scope here.
- Live sweeps require `OPENROUTER_API_KEY`; [`cli/run_fixture_eval.py`](../cli/run_fixture_eval.py)
  warns and records per-trial errors if a call fails rather than aborting the whole sweep.
```
