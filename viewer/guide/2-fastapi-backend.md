# Step 2 — The FastAPI backend

> Part of the Stalley Log Viewer build. Part 1 (1a–1d) made every run a self-contained
> directory with per-step clips, token/cost usage, and a status marker. This step builds the
> **read-only backend** that turns those raw artifacts into a clean JSON the frontend can
> render — plus video/image serving. No frontend yet.

## Objective

A small FastAPI app that:

1. **Lists runs** under `agent/runs/` for the sidebar.
2. **Assembles one run** into a structured `manifest` — per-step LLM input (messages +
   screenshots), output (reasoning / generated program / actions), per-action timing,
   tokens/cost/context — purely from the **structured per-step sidecars**
   (`planning.jsonl` / `steps.jsonl` / `usage.jsonl` / `status.json`).
3. **Streams video clips** with HTTP Range (so the player can seek per action).
4. **Serves screenshots** referenced by path in `planning.jsonl`.
5. Stays **live-aware**: re-reads running runs and tolerates an incomplete trailing step.

> **Design shift from the original plan.** The plan had the backend reverse-engineer everything
> from `stardojo.log` with brittle regex — re-deriving data (`messages`, `reasoning`, `program`,
> `actions`) that already exists as structured Python objects in `run_planning` before it's
> flattened to text, and extracting base64 screenshots out of the log. Instead, the backend
> reads only the structured sidecars: **`planning.jsonl`** (emitted at the source — Part-1 step
> **1e**), plus `steps.jsonl` / `usage.jsonl` / `status.json` from 1b–1d. **`stardojo.log` is
> not consumed at all** — it stays purely as a human/debug log. The "plumbing" (lists, video
> range, image serving, caching) is unchanged.
>
> This means a run **must** have `planning.jsonl` to appear in the viewer. Runs that predate 1e
> aren't supported (re-run them, or backfill the sidecars); there is intentionally **no log
> fallback**.

---

## What a run directory gives us

After Part 1, a run looks like this (verified against a real run):

```
agent/runs/20260601_153550_farming_lite_clear_10_weeds_with_scythe/
  logs/
    stardojo.log                      # human/debug log; NOT consumed by the API
    clear_10_weeds_with_scythe_log.md # markdown export (pipeline_shutdown); ignore for the API
  planning.jsonl                      # per-step LLM I/O (messages/reasoning/program/actions) — PRIMARY
  steps.jsonl                         # per-step clip + exec window (1b)
  usage.jsonl                         # per-step tokens + cost (1c)
  status.json                         # run state (1d)
  video_splits/video_000040.mp4       # per-step clips the viewer plays
  videos/video_slice_000000.mp4       # continuous capture (ignore)
```

The sidecars are already machine-readable. Their **real** schemas:

```1:3:agent/runs/20260601_153550_farming_lite_clear_10_weeds_with_scythe/steps.jsonl
{"step_num": 0, "clip_file": "video_-00001.mp4", "start_frame_id": -1, "end_frame_id": 40, "step_exec_start": 1780299397.490932, "step_exec_end": 1780299401.863913, "fps": 8}
{"step_num": 1, "clip_file": "video_000040.mp4", "start_frame_id": 40, "end_frame_id": 73, "step_exec_start": 1780299418.306614, "step_exec_end": 1780299421.9135869, "fps": 8}
{"step_num": 2, "clip_file": "video_000073.mp4", "start_frame_id": 73, "end_frame_id": 105, "step_exec_start": 1780299432.691204, "step_exec_end": 1780299436.2597399, "fps": 8}
```

> The lines above are from a run that predates **1e Edit 2**. With that edit applied, each
> `steps.jsonl` line also carries an `action_timings` array, e.g.
> `"action_timings": [{"skill_name": "cut_weed_with_scythe_from_adjacent", "exec_start": 1780299397.6, "exec_end": 1780299401.8}]`
> — the per-action timing the backend uses for click-to-seek. (This is distinct from
> `planning.jsonl`'s `actions`, which holds the action *call strings* — see below.)

```1:1:agent/runs/20260601_153550_farming_lite_clear_10_weeds_with_scythe/usage.jsonl
{"step_num": 0, "ts": 1780299396.668565, "model": "openai/gpt-5.4-20260305", "prompt_tokens": 8826, "completion_tokens": 502, "total_tokens": 9328, "cost": 0.029595, "system_fingerprint": null}
```

- **`steps.jsonl`** → clip filename + `step_exec_start/end` (epoch floats) + per-action
  `action_timings` (1e Edit 2). These epochs are the anchor for converting action windows into
  clip-relative seconds.
- **`usage.jsonl`** → tokens + `cost` (or `null` → compute from a pricing table).
- **`status.json`** → `running|completed|truncated|error|interrupted` + `started_at`/`ended_at`.

### Prerequisite: `planning.jsonl` (Part-1 instrumentation)

This is the **sole** source for the per-step LLM I/O (what the original plan would have parsed
out of `stardojo.log`). It's emitted in `run_planning`
([`agent/stardojo/stardojo_stalley_agent.py`](../../agent/stardojo/stardojo_stalley_agent.py)),
right where the structured values already exist (`message_prompts`, `response`,
`processed_response`, `obs["image_paths"]`) — *before* they get flattened into the text log.
One flushed JSON line per step:

````jsonc
{
  "step_num": 0,
  "ts": 1780299396.66,
  "image_paths": ["images/step000000_0.jpeg"], // run-relative copies (1e), NOT base64
  "messages": [ /* assemble_prompt() output with image parts STRIPPED (1e); text only */ ],
  "raw_response": "Reasoning:\n...\nProgram:\n```python\n...\n```\nActions:\n...",
  "reasoning": "…",
  "program": "def cut_weed_with_scythe_from_adjacent(...): ...",  // or null
  "actions": ["cut_weed_with_scythe_from_adjacent(move_x=-2, move_y=3, direction=\"left\")"]
}
````

> The runtime edit that writes `planning.jsonl` is **1e**
> ([`1e-structured-planning-log.md`](1e-structured-planning-log.md)); this guide just consumes
> the file. Logging **image paths** (copied into the run's `images/`) instead of inline base64
> is the whole point — the backend serves those files directly and never touches base64 for new
> runs.

With `planning.jsonl`, the messages / reasoning / program / actions all come straight from JSON
(here `actions` is the list of action **call strings** the LLM chose). The one remaining piece is
per-**action** timing: `steps.jsonl` records step-level `step_exec_start/end`, and **1e Edit 2**
extends each `steps.jsonl` line with an `action_timings: [{skill_name, exec_start, exec_end}]`
array (epoch floats). The backend zips the two together for per-action seek.

> **Required for per-action seek.** Since the log is not consumed, per-action `[start_s, end_s]`
> ranges exist **only** if `steps.jsonl` carries the per-action timing from 1e Edit 2. If a run
> lacks it, actions still render — they just don't offer click-to-seek (`video: null`).

The remainder of this guide is all structured-sidecar reading; there is no log parsing.

---

## Backend layout

```
viewer/backend/
  app.py             # FastAPI app, CORS, endpoints
  parser.py          # RunParser: structured sidecars -> manifest
  pricing.py         # load model_pricing.json, compute cost/context
  model_pricing.json # {model: {input_per_1m, output_per_1m, context_window}} (seed; you edit)
```

`RUNS_ROOT` defaults to `<repo>/agent/runs` (reuse `get_project_root()` from
`agent/stardojo/utils/file_utils.py`), overridable via env var for tests.

---

## `parser.py` — RunParser

The parser builds the manifest entirely from the **structured sidecars**. There is no log
parsing — a run without `planning.jsonl` simply isn't viewable.

Responsibilities, in order:

1. **Locate** the sidecars for a run id; if `planning.jsonl` is missing, the run is not viewable
   (skip it / 404).
2. **Build per-step records** from `planning.jsonl` (`step_num`, `messages`, `reasoning`,
   `program`, `actions`, `image_paths`).
3. **Merge** `steps.jsonl` (clip + step exec window + per-action timing), `usage.jsonl`
   (tokens/cost), and `status.json`; attach per-action `[start_s, end_s]` ranges.
4. **Compute** cost (native `usage.cost` else pricing table) + context-window fraction.

### Read `planning.jsonl`

This is almost the whole parser: load JSONL, key by `step_num`, done. No regex, no ANSI, no
base64.

```python
import json, os

def _read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]

def build_steps(run_dir):
    planning = _read_jsonl(f"{run_dir}/planning.jsonl")
    steps = []
    for p in planning:
        steps.append({
            "step_num": p["step_num"],
            "reasoning": p.get("reasoning", ""),
            "program": p.get("program") or None,
            "actions": p.get("actions", []),
            "llm_output_raw": p.get("raw_response"),
            "llm_input": {
                "messages": p.get("messages", []),
                "images": p.get("image_paths", []),   # served directly; no base64
            },
        })
    return steps
```

> A live run's `planning.jsonl` may end mid-step (the line is flushed only after the LLM
> responds). The last `steps.jsonl`/`usage.jsonl` line can also lag. Whichever sidecar is
> "ahead" defines the trailing step; mark a step `state="active"` when its `planning`/`usage`
> data isn't there yet and emit it anyway.

### Per-action clip ranges

Action **text/order** comes from `planning.jsonl`'s `actions` (the call strings). Per-action
**timing** comes from the `action_timings` windows in `steps.jsonl` (1e Edit 2: each line carries
`action_timings: [{skill_name, exec_start, exec_end}]`). Convert each epoch window to
clip-relative seconds against the same line's `step_exec_start`:

```python
def action_ranges(actions, timing, step_exec_start):
    # timing[i] = {"skill_name", "exec_start", "exec_end"} (epoch) or None if unavailable
    out = []
    for i, text in enumerate(actions):
        win = timing[i] if i < len(timing) else None
        out.append({
            "index": i,
            "text": text,
            "skill_name": win["skill_name"] if win else None,
            "video": None if not win else {
                "start_s": max(0.0, win["exec_start"] - step_exec_start),
                "end_s": win["exec_end"] - step_exec_start,
            },
        })
    return out
```

If a line has no per-action timing (1e Edit 2 not applied, or an active step), emit the actions
with `video: null`; the frontend just won't offer click-to-seek for them.

---

## Cost & context (`pricing.py`)

```python
def step_cost(usage: dict, pricing: dict) -> float | None:
    if usage.get("cost") is not None:        # native cost (OpenRouter, 1c)
        return usage["cost"]
    p = pricing.get(usage.get("model"))
    if not p:
        return None
    return (usage["prompt_tokens"]   / 1_000_000 * p["input_per_1m"]
          + usage["completion_tokens"] / 1_000_000 * p["output_per_1m"])

def context_frac(usage: dict, pricing: dict) -> float | None:
    p = pricing.get(usage.get("model"))
    cw = p and p.get("context_window")
    return (usage["prompt_tokens"] / cw) if cw else None
```

`model_pricing.json` is a seed you maintain (real prices/limits per model). Because each step
sends a **fresh** prompt (no chat-history accumulation — see the plan), `prompt_tokens` *is*
the step's context usage; no cross-step bookkeeping.

---

## Caching for live runs

Reading the sidecars is cheap, but rebuilding the manifest on every request is still wasteful
for completed runs. Cache the built manifest keyed by the sidecar fingerprints and rebuild only
on change:

```python
def cache_key(run_dir):
    def sig(p):
        try: s = os.stat(p); return (s.st_size, s.st_mtime_ns)
        except FileNotFoundError: return None
    return (sig(f"{run_dir}/planning.jsonl"),
            sig(f"{run_dir}/usage.jsonl"),
            sig(f"{run_dir}/steps.jsonl"),
            sig(f"{run_dir}/status.json"))
```

- **Completed runs** build once and stay cached.
- **Running runs** rebuild whenever a sidecar grows. Never serve a stale manifest for a
  `running` run.

---

## Endpoints (`app.py`)

```python
GET /api/runs
  -> [{id, task, start_time, duration, num_steps, model, total_tokens, total_cost, status}]
     (status includes "running"; sort by start_time desc)

GET /api/runs/{id}
  -> full manifest (schema below), including current status + a `live` flag

GET /api/runs/{id}/video/{clip}
  -> stream video_splits/{clip} with HTTP Range support (seeking). 206 Partial Content.

GET /api/runs/{id}/images/{name}
  -> serve a screenshot from runs/<id>/images/ (1e) (image/jpeg)
```

Notes:

- **CORS** for the Vite dev origin (`http://localhost:5173`).
- **Range support is mandatory** for `<video>` seeking — return `206` with
  `Content-Range`/`Accept-Ranges`, or use a helper that does (e.g. Starlette's file response
  patterns). Without it, per-action seek won't work.
- **Path-safety:** `{clip}`/`{name}` must be validated (no `..`); only serve from the run's
  `video_splits/` and `images/` dirs.
- **What counts as a run:** any folder under `agent/runs/` containing `planning.jsonl`. Folders
  without it (legacy runs, partial dirs) are skipped from the list.

### Manifest schema (per run)

```jsonc
{
  "run": {
    "id", "task", "start_time", "end_time", "duration_s",
    "status",        // running|completed|truncated|error|interrupted
    "live",          // status == "running"
    "model", "num_steps",
    "totals": { "prompt_tokens", "completion_tokens", "total_tokens", "cost_usd" }
  },
  "steps": [{
    "step_num", "state",            // complete | active
    "start_time", "end_time", "model",
    "context_window", "tokens": {"prompt","completion","total"}, "cost_usd",
    "video": { "clip_url", "duration_s" } | null,   // null for active step / 0-frame step
    "actions": [{ "index", "text", "skill_name", "params", "status",
                  "video": { "start_s", "end_s" } | null }],
    "program": { "name", "code" } | null,
    "reasoning",
    "llm_input": { "messages": [...],   // text only; image parts stripped (1e)
                   "images": [...] },   // run-relative screenshot paths (planning.jsonl image_paths)
    "llm_output_raw"
  }]
}
```

For an `active` step, `video` is `null` and `llm_output_raw`/usage may be absent until the LLM
responds — the frontend shows an "in progress" placeholder.

---

## Wiring (`pyproject.toml`)

Add the backend deps (the project uses `uv`; `pyproject.toml` already pins everything):

```bash
uv add fastapi uvicorn
```

Run it:

```bash
uv run uvicorn viewer.backend.app:app --reload --port 8000
```

---

## Verify it works

With a finished run present:

```bash
# list
curl -s localhost:8000/api/runs | python -m json.tool | head -30

# one run's manifest
RID=$(curl -s localhost:8000/api/runs | python -c "import sys,json;print(json.load(sys.stdin)[0]['id'])")
curl -s "localhost:8000/api/runs/$RID" | python -m json.tool | head -60

# video range (expect HTTP/1.1 206 Partial Content)
CLIP=video_000040.mp4
curl -s -D - -o /dev/null -H "Range: bytes=0-1023" "localhost:8000/api/runs/$RID/video/$CLIP" | head
```

Checks:

- `num_steps` matches the `planning.jsonl` line count.
- Each step has `reasoning`, an `actions` list, and (where a clip exists) `video.clip_url`.
- Action `video.start_s/end_s` are small non-negative clip-relative seconds (when per-action
  timing from 1e Edit 2 is present).
- `cost_usd` is the native value when `usage.cost` is set, else the table computation.
- For a **running** run, hitting `/api/runs/{id}` twice a few seconds apart shows new steps,
  and the trailing step is `state: "active"` without crashing.
- A run **without** `planning.jsonl` is omitted from `/api/runs` (no log fallback).

---

## Gotchas & notes

- **`stardojo.log` is never read.** Everything comes from the structured sidecars. The log
  stays for human debugging only; if you find yourself regex-parsing it here, stop — the data
  is in `planning.jsonl`/`steps.jsonl`.
- **All timing is epoch-based.** `planning.jsonl`/`steps.jsonl`/`usage.jsonl` use `time.time()`
  epochs, so per-action ranges are just `exec_start - step_exec_start` — no timezone parsing, no
  ANSI stripping, no marker matching.
- **No base64.** New runs reference image **paths** (`runs/<id>/images/…`, 1e); serve those
  files directly.
- **Fail soft per step.** A malformed `planning.jsonl` line shouldn't 500 the whole manifest;
  skip/mark it and continue.
- **Incomplete trailing step is normal**, not an error (live runs). Always emit it.
- **Don't serve `videos/` or the `_log.md`.** The player uses `video_splits/` only; the
  markdown export is for humans.
- **0-frame clips.** A step whose actions finished in <~0.5s may have `clip_file=None`/no clip
  (1b). Emit `video: null` and let the frontend skip the player for that step.
- **`step 0` clip naming.** Real runs show `clip_file: "video_-00001.mp4"` with
  `start_frame_id: -1`. Serve the filename verbatim from `steps.jsonl`; don't assume a
  zero-padded positive id.

---

## Done when

- [ ] `viewer/backend/{app.py,parser.py,pricing.py,model_pricing.json}` exist; `uv add
      fastapi uvicorn` done.
- [ ] **Prerequisites (Part-1 edits):** `planning.jsonl` is emitted in `run_planning` (1e) with
      messages, reasoning, program, actions, and **image paths** (not base64); `steps.jsonl`
      carries per-action `exec_start`/`exec_end` (1e Edit 2) for per-action seek.
- [ ] `RunParser` builds steps **only** from `planning.jsonl` (no log parsing); a run without it
      is omitted from the list.
- [ ] Screenshots come from `planning.jsonl` image paths and are served via `/images/` from
      `runs/<id>/images/`.
- [ ] `steps.jsonl` / `usage.jsonl` / `status.json` are merged; cost uses native `usage.cost`
      else the pricing table; context fraction = `prompt_tokens / context_window`.
- [ ] Manifest cache is mtime/size-aware; running runs re-read and tolerate an incomplete
      trailing step (`state: "active"`).
- [ ] `/api/runs`, `/api/runs/{id}`, video Range streaming (206), and image serving all work
      against a real run.

Next step: **Part 3 — the Vite + React frontend** (run/step sidebar, per-step video with
click-to-seek actions, LLM I/O panels, and cost/context analytics; polls running runs).
```