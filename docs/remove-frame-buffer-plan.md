# Remove the in-RAM video frame buffer (write per-step clips straight to disk)

## Problem

A run was OOM-killed by macOS (exit code `137` = SIGKILL) mid-step. The cause is
`FrameBuffer.queue` in the screen recorder: an **unbounded Python list** of full-resolution
BGR frames (~2.85 MB each at the `(953, 1044)` capture region). The capture thread appends a
frame every grab (~8 fps ≈ 23 MB/s) while `capture_enabled` is True, and the buffer is only
emptied *between* steps via `clear_frame_buffer()`.

Under the one-shot program paradigm a single step now runs a long-lived program (the step-0
`clear_all_debris_in_farm` scan ran ~500 s), so the buffer grows to ~11 GB before it is ever
cleared. On a 24 GB machine alongside Cursor/Chrome/Stardew this crosses the memory ceiling and
the kernel kills the process. (`self.max_size = 10000` was clearly meant to cap this but is
never referenced — a dead variable.)

## Decision

The OOM is caused purely by **retaining frames in RAM**, not by writing video to disk. So we
keep per-step video and fix the leak by changing *how* the clip is produced:

- **Before:** capture thread appends every frame to an in-RAM `FrameBuffer`; after the step
  ends, `get_video()` reads the buffer and encodes a clip into `video_splits/`.
- **After:** the capture thread opens a fresh `cv2.VideoWriter` for the current step and writes
  each grabbed frame **straight to that step's clip file on disk**, then releases it when the
  step ends. No frame is ever retained in Python past the single local `frame` variable.

Result: **per-step video is preserved** (one clip per step, exactly what the viewer plays
today), with **zero frames held in memory**. We drop **per-action seeking** (the per-action
`{start_s, end_s}` badges inside a clip) as agreed — the per-step clip itself stays.

Scope is the active path only (`StalleyAgent` via `env/llm_env.py` +
`agent/.../video_recorder.py` + the viewer). The legacy ReAct pipeline modules also reference
the buffer/clip methods, but they are not on the active path and are out of scope (see
"Out of scope / known dead references").

---

## Change 1 — Recorder writes a per-step clip directly to disk

**Context / why.** `FrameBuffer` and the methods that read it (`get_frames`,
`get_frames_to_latest`, `get_video`, `clear_frame_buffer`) only exist to retain frames in RAM
so a clip can be cut afterward. We replace that with a capture loop that owns a per-step
`cv2.VideoWriter` and writes frames to it as they are grabbed. The writer lifecycle is driven by
the existing `resume_capture`/`pause_capture` toggles, which already bracket exactly one step's
program execution. To keep it lock-free, **only the capture thread touches the writer**; the
main thread merely sets two fields (`capture_enabled` and the target clip path).

File: [`agent/stardojo/provider/video/video_recorder.py`](../agent/stardojo/provider/video/video_recorder.py)

**1a. Delete the entire `FrameBuffer` class** (currently lines ~46–99). Nothing replaces it.

**1b. `VideoRecordProvider.__init__`** — drop the buffer/frame-tracking attributes and the
continuous-slice machinery (`frames_per_slice`, the `videos/` dir, `_new_writer`); add a
`_clip_path` slot the main thread sets per step. Keep `video_splits_dir` (where per-step clips
land) and fix the thread target signature:

```python
        self.fps = config.video_fps
        self.video_path = video_path
        self.screen_region = config.env_region
        self.window_id = config.env_window_id
        self.frame_size = (self.screen_region[2], self.screen_region[3])

        self.thread_flag = True
        self.capture_enabled = False   # only grab during action execution
        self._clip_path = None         # set by resume_capture; read by the capture thread

        self.thread = threading.Thread(
            target=self.capture_screen,
            name='Screen Capture'
        )
        self.thread.daemon = True

        self.video_splits_dir = os.path.join(os.path.dirname(self.video_path), 'video_splits')
        os.makedirs(self.video_splits_dir, exist_ok=True)
```

Removed here: `self.max_size`, `self.frames_per_slice`, `self.frames_count`,
`self.current_frame_id`, `self.current_frame`, `self.frame_buffer`, the `videos/` dir, and the
`args=(self.frame_buffer, )` on the thread. (`pre_text`/`nlp`/OCR block is untouched.)

**1c. Delete the now-dead methods:** `get_frames`, `get_frames_to_latest`, `get_video`,
`clear_frame_buffer`, `get_current_frame`, `get_current_frame_id`, `_new_writer`.

**1d. `capture_screen`** — own a per-step writer; open it lazily on the first frame of a step
(so a 0-frame step produces no file), switch when the target clip path changes, and release it
the moment capture is disabled:

```python
    def capture_screen(self):
        logger.write('Screen capture started')

        with mss.mss() as sct:
            region = self.screen_region
            region = {
                "left": region[0],
                "top": region[1],
                "width": region[2],
                "height": region[3],
            }

            use_window_capture = _IS_MAC and self.window_id is not None

            def grab_bgr():
                """Return a BGR frame: window-targeted on macOS, else screen-region via mss."""
                if use_window_capture:
                    win = _grab_window_bgr(self.window_id)
                    if win is not None:
                        return win
                return cv2.cvtColor(np.array(sct.grab(region)), cv2.COLOR_BGRA2BGR)

            # Probe one grab to learn the TRUE pixel size; the writer must match the
            # captured frame size or OpenCV writes nothing.
            probe = grab_bgr()
            self.frame_size = (probe.shape[1], probe.shape[0])  # (width, height)

            writer = None
            writer_path = None

            def close_writer():
                nonlocal writer, writer_path
                if writer is not None:
                    writer.release()
                    writer = None
                    writer_path = None

            while self.thread_flag:
                try:
                    if not self.capture_enabled:
                        close_writer()
                        time.sleep(0.02)
                        continue

                    frame = grab_bgr()
                    if (frame.shape[1], frame.shape[0]) != self.frame_size:
                        frame = cv2.resize(frame, self.frame_size)

                    # Open (or switch to) this step's clip writer lazily, so a step that
                    # captures no frame never creates an empty file.
                    if writer is None or writer_path != self._clip_path:
                        close_writer()
                        writer_path = self._clip_path
                        writer = cv2.VideoWriter(
                            writer_path, cv2.VideoWriter_fourcc(*'avc1'), self.fps, self.frame_size)

                    writer.write(frame)

                    time.sleep(config.duplicate_frames / config.video_fps - 0.05)

                except KeyboardInterrupt:
                    logger.write('Screen capture interrupted')
                    self.finish_capture()

            close_writer()
```

**1e. `resume_capture` takes the step's clip path; `pause_capture` unchanged in spirit.** The
main thread sets the target path *before* enabling capture, so the capture thread always reads a
valid path:

```python
    def resume_capture(self, clip_path):
        self._clip_path = clip_path
        self.capture_enabled = True

    def pause_capture(self):
        self.capture_enabled = False
```

`start_capture` and `finish_capture` are unchanged. Frames are encoded with `avc1` (H.264) so
the clips play in the browser, same codec the old `get_video` used.

> Note on timing: writes happen only while `capture_enabled` is True (i.e. during program
> execution, not during the paused planning phase), so each clip contains exactly that step's
> gameplay — same scoping as today. The capture thread releases the previous writer within one
> loop iteration (≤ ~0.1 s) of `pause_capture`, well before the next step's program runs.

---

## Change 2 — Step loop names the per-step clip and records it

**Context / why.** `StarDojoLLM.step()` already brackets execution with
`resume_capture()` / `pause_capture()`. It now needs to (a) hand the recorder a deterministic
per-step clip path and (b) record that filename in `steps.jsonl` so the viewer can fetch it. The
old frame-id / `get_video` / `clear_frame_buffer` calls go away.

File: [`env/llm_env.py`](../env/llm_env.py)

**2a. The recorder block in `step()`** (currently lines ~384–402) becomes:

```python
        step_num = self.step_num
        clip_file = f"step_{step_num:06d}.mp4"
        if self.recorder is not None:
            clip_path = os.path.join(self.recorder.video_splits_dir, clip_file)
            self.recorder.resume_capture(clip_path)
        step_exec_start = time.time()

        exec_info = self.agent.gm.execute_actions(action, self.skill_executer)

        step_exec_end = time.time()
        if self.recorder is not None:
            self.recorder.pause_capture()
            self._append_step_record(step_num, clip_file, step_exec_start, step_exec_end,
                                     exec_info.get("action_timings", None))
```

Removed: `get_current_frame_id` (start/end frame ids), the `get_video(...)` call, and
`clear_frame_buffer()`. `clip_file` is now a deterministic name, not derived from a returned
clip path.

**2b. `_append_step_record`** (currently lines ~322–336) drops the frame-id/fps fields but keeps
`clip_file` (and per-step timing + `action_timings`, still used by the viewer timeline):

```python
    def _append_step_record(self, step_num, clip_file, exec_start, exec_end, action_timings=None):
        record = {
            "step_num": step_num,
            "clip_file": clip_file,
            "step_exec_start": exec_start,  # wall-clock epoch
            "step_exec_end": exec_end,
            "action_timings": action_timings or [],   # per-action [{skill_name, exec_start, exec_end}]
        }
        path = os.path.join(config.work_dir, "steps.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
            f.flush()
```

Removed fields: `start_frame_id`, `end_frame_id`, `fps`.

---

## Change 3 — Viewer backend: keep the clip, drop per-action seek windows

**Context / why.** The per-step clip block stays (it's the per-step video the user wants), but
its duration must come from wall-clock timing now (no frame ids/fps), and the per-action
`{start_s, end_s}` windows — which only existed for in-clip seeking — are removed.

File: [`viewer/backend/parser.py`](../viewer/backend/parser.py)

**3a. `_clip_video`** (lines ~158–172) — build the clip block from `clip_file` + wall-clock
duration, and guard against a missing file (a 0-frame step writes no clip). `_clip_video` is
module-level, so it takes the already-resolved `run_dir` (the `_build_manifest` call site has it
as a local) rather than reaching for the `RunParser.run_dir` method:

```python
def _clip_video(run_id, run_dir, step, state):
    """Build the step's {clip_url, duration_s} block, or None if there is no clip on disk."""
    if state == "active" or not step:
        return None
    clip = step.get("clip_file")
    if not clip:
        return None
    if not os.path.exists(os.path.join(run_dir, VIDEO_DIR, clip)):
        return None
    start, end = step.get("step_exec_start"), step.get("step_exec_end")
    duration = (end - start) if (start is not None and end is not None and end > start) else None
    return {
        "clip_url": f"/api/runs/{run_id}/video/{clip}",
        "duration_s": duration,
    }
```

**3b. `_action_items`** (lines ~121–155) — drop the `step_exec_start` parameter and the `video`
window; an action item is now just text/skill/params/status:

```python
def _action_items(action_calls, timings, state):
    """Zip planning.jsonl action call strings with steps.jsonl `action_timings` (for skill_name)."""
    timings = timings or []
    items = []
    for i, text in enumerate(action_calls or []):
        win = timings[i] if i < len(timings) else None
        skill_name, params = _parse_action_call(text)
        if win and win.get("skill_name"):
            skill_name = skill_name or win["skill_name"]
        items.append(
            {
                "index": i,
                "text": text,
                "skill_name": skill_name,
                "params": params,
                "status": "active" if state == "active" else "complete",
            }
        )
    return items
```

**3c. The step-dict assembly** (lines ~358–363) — keep `"video"`, drop the per-action
`step_exec_start` argument:

```python
                    "video": _clip_video(run_id, run_dir, s, state),
                    "actions": _action_items(
                        (p or {}).get("actions", []),
                        (s or {}).get("action_timings"),
                        state,
                    ),
```

The `/api/runs/{id}/video/{clip}` endpoint and `VIDEO_DIR = "video_splits"` are unchanged.

---

## Change 4 — Viewer frontend: plain per-step player, no seek badges

**Context / why.** The clip player stays, but the per-action seek logic (`seekTo`,
`onTimeUpdate` window tracking, the per-action `<Badge>` buttons) is removed along with the
`action.video` field it depended on. `VideoPlayer` slims down to a plain `<video>` element.

**4a. `VideoPlayer`** [`viewer/frontend/src/components/VideoPlayer.tsx`](../viewer/frontend/src/components/VideoPlayer.tsx) —
reduce to just the clip element (drop the refs, state, seek handlers, loop/seek UI):

```tsx
import type { Step } from "@/lib/api"

export function VideoPlayer({ step }: { step: Step }) {
  if (!step.video) return null
  return (
    <div className="border-b p-4">
      <video
        src={step.video.clip_url} // already "/api/runs/{id}/video/{clip}"
        controls
        className="mx-auto max-h-[52vh] w-full rounded-lg border bg-black object-contain"
      />
    </div>
  )
}
```

**4b. API types** [`viewer/frontend/src/lib/api.ts`](../viewer/frontend/src/lib/api.ts) — remove
only the per-action `video` field; keep `Step.video`:

```ts
export interface ActionItem {
  index: number
  text: string
  skill_name: string | null
  params: Record<string, unknown>
  status: string
}
```

(`Step.video: { clip_url: string; duration_s: number | null } | null` stays as-is.)

**4c. `StepPanel`** [`viewer/frontend/src/components/StepPanel.tsx`](../viewer/frontend/src/components/StepPanel.tsx) —
no change to the `<VideoPlayer step={step} />` mount; the active-step hint that says
"The clip and outputs appear once the step finishes." (line ~220) stays accurate.

---

## Out of scope / known dead references

These legacy ReAct-pipeline files call the removed recorder methods. They are **not** on the
active `StalleyAgent` path (verified: `env/llm_env.py` runs `StalleyAgent`, which never
constructs or calls the recorder, `self_reflection`, `information_gathering`, or `video_clip`).
They are left untouched; if the ReAct pipeline is ever revived it will need its own rework:

- `agent/stardojo/provider/process/self_reflection.py` (`get_frames`)
- `agent/stardojo/provider/process/information_gathering.py` (`get_video`)
- `agent/stardojo/provider/video/video_clip.py` (`get_video`, `get_current_frame_id`)
- `agent/stardojo/provider/execute/skill_execute.py`, `agent/stardojo/module/executor.py`,
  `agent/stardojo/runner/stardew_runner.py`, `stardew_runner_react.py`
  (`get_current_frame_id`)
- `agent/stardojo/provider/module/skill_curation.py` (`clear_frame_buffer`)

## What still works after this change

- **Per-step video is preserved** — one clip per step in `video_splits/step_NNNNNN.mp4`, served
  by the existing `/api/runs/{id}/video/{clip}` endpoint and played by `VideoPlayer`.
- The clip is recorded only during action execution (the unchanged `resume_capture` /
  `pause_capture` bracketing), so it scopes to the step's program — same as today.
- `steps.jsonl` still records per-step timing and `action_timings` for the viewer timeline.
- Memory is now flat with respect to recording: no frame is ever retained in Python past the
  single local `frame` variable inside the capture loop.

## What breaks (accepted)

- **Per-action seeking** (the in-clip `{start_s, end_s}` badges) is removed.
- The continuous full-run `videos/` slices are no longer produced (they were redundant with the
  per-step clips and never served to the viewer).
