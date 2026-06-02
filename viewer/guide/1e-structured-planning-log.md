# Step 1e — Emit a structured planning log

> Part of the Stalley Log Viewer build. This is a Part-1 instrumentation step that makes the
> backend (Part 2) simple and robust: instead of reverse-engineering `stardojo.log` with
> brittle regex, we write the per-step LLM I/O as structured JSON **at the source**, where it
> still exists as Python objects. Pairs with 1c (`usage.jsonl`) — same pattern, different data.

## Objective

Write one JSON line per step to `runs/<run_id>/planning.jsonl` capturing everything the viewer
needs about a step's decision: the input messages, the screenshots, and the parsed output
(reasoning / generated program / actions). This becomes the **primary** source the backend
reads; the `stardojo.log` parser is demoted to a legacy fallback (see
[`2-fastapi-backend.md`](2-fastapi-backend.md)).

```
agent/runs/<run_id>/
  planning.jsonl     # <- this step: per-step LLM input + output
  images/            # <- this step: per-run copies of the step screenshots
  steps.jsonl        # 1b
  usage.jsonl        # 1c
  status.json        # 1d
```

## Background: the data already exists (then gets flattened)

`run_planning` in
[`agent/stardojo/stardojo_stalley_agent.py`](../../agent/stardojo/stardojo_stalley_agent.py)
already holds every value we want as a structured object, moments before it's serialized into
the text log:

```128:162:agent/stardojo/stardojo_stalley_agent.py
        message_prompts = self.llm_provider.assemble_prompt(template_str=self.template, params=template_params)
        logger.debug(f'{logger.UPSTREAM_MASK}{json.dumps(message_prompts, ensure_ascii=False)}\n')

        # Call the LLM provider for decision making
        response, info = self.llm_provider.create_completion(message_prompts)

        logger.debug(f'{logger.DOWNSTREAM_MASK}{response}\n')
        ...
        processed_response = parse_semi_formatted_text(response)

        program = self._normalize_program(processed_response.get("program", ""))
        ...
        action_planning_reasoning = processed_response.get("reasoning", "")
```

- `message_prompts` — the assembled messages (what the backend calls `llm_input.messages`).
- `response` — the raw model output (`llm_output_raw`).
- `processed_response` / `program` / `action_planning_reasoning` / `skill_steps` — the parsed
  reasoning, generated program, and actions.
- `obs["image_paths"]` — the screenshots shown to the model this step.

The backend currently re-derives all of this from `stardojo.log`. Logging it directly removes
that entire parse layer.

### Two traps to avoid

1. **Don't dump base64 into `planning.jsonl`.** `assemble_prompt` embeds screenshots into
   `message_prompts` as `data:image/...;base64,…` URIs — that's exactly the bloat that makes
   `stardojo.log` painful. We **strip** those image parts out of the logged messages and rely on
   the record's top-level `image_paths` for the screenshots.

2. **Screenshot paths are not stable.** Screenshots live in a **shared** buffer outside the run
   dir, are **pruned** as a bounded deque fills, and are **reused across runs** on the same
   port:

```287:303:env/stardew_env.py
        if self.image_save_path != None:
            os.makedirs(self.image_save_path, exist_ok=True)

            img_name = f"screenshot_{self.port}_{self.step_count}.jpeg"
            img_path = f"{self.image_save_path}/{img_name}"
            ...
            if not img_path in self.image_paths and len(self.image_paths) == self.image_paths.maxlen:
                old_img_path = self.image_paths[0]
                if os.path.exists(old_img_path):
                    os.remove(old_img_path)  # deleted!
            if not img_path in self.image_paths:
                self.image_paths.append(img_path)
                img.save(img_path, 'JPEG')
```

   So just logging the path would leave the viewer pointing at a file that a later step (or a
   later run) deletes/overwrites. We must **copy** each step's screenshots into the run's own
   `images/` dir, and log those run-relative paths — keeping the run self-contained (the whole
   point of 1a).

---

## Edit 1 — write `planning.jsonl` (with persisted images)

File: [`agent/stardojo/stardojo_stalley_agent.py`](../../agent/stardojo/stardojo_stalley_agent.py)

Add `time` and `shutil` to the imports (the file already imports `json`/`os`). Then add three
helpers to `StalleyAgent` and one call in `run_planning`.

**(a) Persist this step's screenshots into the run dir:**

```python
    def _persist_step_images(self, step_num, image_paths):
        """Copy a step's screenshots into runs/<run_id>/images/ so they survive the shared
        buffer's pruning/overwrite. Returns run-relative paths to log."""
        out_dir = os.path.join(config.work_dir, "images")
        os.makedirs(out_dir, exist_ok=True)
        persisted = []
        for i, src in enumerate(list(image_paths or [])):
            if not src or not os.path.exists(src):
                continue
            name = f"step{step_num:06d}_{i}.jpeg"
            try:
                shutil.copy2(src, os.path.join(out_dir, name))
                persisted.append(f"images/{name}")     # run-relative; backend serves these
            except Exception as e:
                logger.warn(f"image persist failed ({src}): {e}")
        return persisted
```

**(b) Strip base64 image parts out of the messages.** The messages are the literal LLM API
payload, so they carry each screenshot inline as a `data:image/...;base64,…` URL. We don't log
those bytes at all — the step's screenshots are already captured (with run-relative paths) in
the record's top-level `image_paths`. So the logged messages just drop the image data, leaving
the prompt text intact:

```python
    @staticmethod
    def _strip_message_images(messages):
        """Return a copy of the messages with inline base64 image parts removed. The screenshots
        live in the record's top-level `image_paths`; here we only keep the prompt text, so
        planning.jsonl stays small and free of base64."""
        out = []
        for msg in messages:
            content = msg.get("content")
            if not isinstance(content, list):
                out.append(msg)
                continue
            new_content = [
                part for part in content
                if not (isinstance(part, dict) and part.get("type") == "image_url")
            ]
            out.append({**msg, "content": new_content})
        return out
```

> This intentionally **does not** try to re-associate each image part with a path. Pairing by
> position is fragile — and actually wrong here, because `assemble_prompt` embeds screenshots in
> `reversed()` order (most-recent first) while the persisted paths are forward-ordered. Sidestep
> the whole problem: screenshots come from `image_paths`, text comes from `messages`. The only
> thing lost is the exact interleaving of a frame within the prompt, which this UI doesn't need
> (it shows the current frame + a few history frames as a group).

**(c) The writer** (mirrors 1c's `_log_usage`: append + flush, best-effort):

```python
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
        try:
            path = os.path.join(config.work_dir, "planning.jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                f.flush()
        except Exception as e:
            logger.warn(f"planning logging failed for step {step_num}: {e}")
```

**(d) Call it in `run_planning`**, right before the `return` (everything it needs is already
in scope):

```python
        action_planning_reasoning = processed_response.get("reasoning", "")
        print(f"Actions:\n {actions}")
        print(f"Action Planning Reasoning:\n {action_planning_reasoning}")

        self._log_planning(step_num, obs, message_prompts, response,
                           action_planning_reasoning, program, skill_steps)

        return skill_steps
```

> Order it **after** parsing so `program`/`skill_steps`/`reasoning` are populated, but it's
> independent of the usage log (1c) — both can live next to each other.

The resulting line (image parts stripped from `messages`; screenshots live in `image_paths`):

````jsonc
{
  "step_num": 0, "ts": 1780299396.66,
  "image_paths": ["images/step000000_0.jpeg"],
  "messages": [ {"role": "system", "content": [{"type": "text", "text": "..."}]},
                {"role": "user", "content": [{"type": "text", "text": "..."}]} ],
  "raw_response": "Reasoning:\n...\nProgram:\n```python\n...\n```\nActions:\n...",
  "reasoning": "1. The current purpose is ...",
  "program": "def cut_weed_with_scythe_from_adjacent(...): ...",
  "actions": ["cut_weed_with_scythe_from_adjacent(move_x=-2, move_y=3, direction=\"left\")"]
}
````

---

## Edit 2 (optional) — per-action timing in `steps.jsonl`

This is the piece that lets the backend retire the log parser **entirely** (option 1 in guide
2). Today, per-action `[start, end]` windows only exist as `Executing skill` / `Finished
executing skill` log lines. Capture them structurally instead, in the executor loop that
already logs them:

File: [`agent/stardojo/gameio/game_manager.py`](../../agent/stardojo/gameio/game_manager.py)

```137:190:agent/stardojo/gameio/game_manager.py
    def execute_actions(self, actions, executer) -> Dict[str, Any]:
        ...
            for skill in actions:
                ...
                logger.write(f"Executing skill: {skill_name} with params: {skill_params}")
                ...
                skill_response = self.skill_registry.execute_skill(skill_name=skill_name, skill_params=skill_params, executer = executer)
                ...
                self.post_action_wait()
                logger.write(f"Finished executing skill: {skill} and wait.")
```

Wrap each iteration with `time.time()` and collect into `exec_info`:

```python
        timings = []
        ...
            for skill in actions:
                ...
                _t0 = time.time()
                logger.write(f"Executing skill: {skill_name} with params: {skill_params}")
                skill_response = self.skill_registry.execute_skill(...)
                ...
                self.post_action_wait()
                logger.write(f"Finished executing skill: {skill} and wait.")
                timings.append({"skill_name": skill_name, "exec_start": _t0, "exec_end": time.time()})

        exec_info["action_timings"] = timings
```

Then thread it into the step record — this needs **two** edits in
[`env/llm_env.py`](../../env/llm_env.py), not just the call site.

**(a) Add an `action_timings` parameter to `_append_step_record` and write it as
`action_timings`** (a distinct key from `planning.jsonl`'s `actions`, which holds the call
strings — these are execution timestamps):

```python
    def _append_step_record(
        self, step_num, clip_file, start_frame_id, end_frame_id, exec_start, exec_end,
        action_timings=None,
    ):
        record = {
            "step_num": step_num,
            "clip_file": clip_file,
            "start_frame_id": start_frame_id,
            "end_frame_id": end_frame_id,
            "step_exec_start": exec_start,  # wall-clock epoch; used later for per-action seeks
            "step_exec_end": exec_end,
            "fps": self.recorder.fps if self.recorder is not None else None,
            "action_timings": action_timings or [],   # per-action [{skill_name, exec_start, exec_end}]
        }
        path = os.path.join(config.work_dir, "steps.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
            f.flush()
```

**(b) Pass the timings at the call site** in `StarDojoLLM.step()` (the `exec_info` returned by
`execute_actions` now carries `action_timings`):

```python
        exec_info = self.agent.gm.execute_actions(action, self.skill_executer)
        ...
            self._append_step_record(
                step_num,
                clip_file,
                start_frame_id,
                end_frame_id,
                step_exec_start,
                step_exec_end,
                action_timings=exec_info.get("action_timings"),
            )
```

The backend then converts those epochs to clip-relative seconds against `step_exec_start` (no
log timestamps, no timezone guesswork). Defaulting to `[]` keeps old readers happy and means a
step with no actions still serializes cleanly.

> Keep this optional/secondary: Edit 1 alone already replaces the bulk of the log parser. Edit
> 2 just closes the last gap (per-action seek) without the log.

---

## Verify it works

Run a short task, then inspect the new artifacts:

```bash
RUN=$(ls -td agent/runs/*/ | head -1)
cat "$RUN"planning.jsonl | head -1 | python -m json.tool | head -40
ls "$RUN"images/        # one (or more) jpeg per step, copied from the buffer
```

Checks:

- **Line count == number of steps.**
- **No base64.** `grep -c base64 "$RUN"planning.jsonl` should be `0` — image parts are stripped
  from `messages`; screenshots are referenced only by `image_paths`.
- **`image_paths` resolve** under the run dir (`"$RUN"images/step000000_0.jpeg` exists).
- **`reasoning`/`actions`/`program`** match what the model produced that step (cross-check
  against `stardojo.log` once).
- Readable **mid-run**: `tail -f "$RUN"planning.jsonl` shows a new line as each step's LLM call
  returns.
- (Edit 2) `steps.jsonl` lines carry an `"action_timings"` array with `exec_start`/`exec_end`.

---

## Gotchas & notes

- **Messages don't carry images; `image_paths` does.** `_strip_message_images` removes image
  parts entirely rather than pairing them to paths — deliberately. Positional pairing is fragile
  and would be wrong anyway: `assemble_prompt` embeds screenshots in `reversed()` order while the
  persisted paths are forward-ordered. The viewer renders text from `messages` and screenshots
  from the top-level `image_paths`; the per-frame interleaving in the prompt is not preserved
  (and not needed by this UI).
- **Copy at planning time, not later.** The screenshots for the current step exist in the
  buffer *now*; a few steps later the deque may have deleted them. `_persist_step_images` runs
  inside `run_planning`, so it copies while they're still present.
- **Best-effort, like 1c/1d.** Persisting/logging is wrapped so a disk hiccup can't crash a
  run; you just lose that line.
- **`stardojo.log` stays as-is.** This is additive — the human log and markdown export are
  untouched. We're adding a machine-readable sidecar, not changing the logger.
- **`planning.jsonl` is required by the viewer.** The backend reads it as the sole source (no
  log fallback — see guide 2). Runs without it simply don't appear in the viewer.
- **Size.** With images stripped, a planning line is a few KB (mostly the prompt text), so the
  file stays small and quick to parse — unlike the multi-MB `stardojo.log`.

---

## Done when

- [ ] `run_planning` calls `_log_planning(...)`, appending one flushed JSON line per step to
      `runs/<run_id>/planning.jsonl`.
- [ ] Each step's screenshots are copied into `runs/<run_id>/images/` and referenced by
      run-relative path; **no base64** appears in `planning.jsonl`.
- [ ] The record carries `messages`, `raw_response`, `reasoning`, `program`, `actions`, and
      `image_paths`.
- [ ] (Optional) `execute_actions` records per-action `exec_start`/`exec_end`, and
      `steps.jsonl` gains an `action_timings` array — so the backend needs no log for timing.
- [ ] A real run produces a `planning.jsonl` readable mid-run, with one line per step.

Next step: back to **Part 2 — the FastAPI backend**, which now reads `planning.jsonl` as its
primary source and only falls back to parsing `stardojo.log` for legacy runs.
