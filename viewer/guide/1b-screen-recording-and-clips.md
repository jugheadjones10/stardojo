# Step 1b — Record the screen and cut a per-step clip

> Builds on 1a (each run now has its own `agent/runs/<run_id>/` folder). Here we make
> each run record the screen **only while actions execute** and slice out one short video
> per step. Each step's clip is written **after** its actions finish, so the viewer plays
> a completed clip per step (no live/in-progress streaming).

## Objective

By the end of 1b, a run directory will contain:

```
agent/runs/<run_id>/
  logs/stardojo.log
  videos/                      <- continuous capture (execution frames only)
    video_slice_000000.mp4
  video_splits/                <- ONE clip per step (what the viewer plays)
    video_000123.mp4
    video_000456.mp4
  steps.jsonl                  <- one line per step: clip name, frame ids, exec timestamps
```

The design (decided earlier — "Option B"):

- A background thread continuously screen-grabs with `mss`, but we **gate it** so it only
  grabs during a step's action execution (the game is paused during planning, so there's
  nothing worth recording then — and recording an ~80s frozen screen every step would
  waste gigabytes of RAM/disk).
- Every grabbed frame goes into a `FrameBuffer` tagged with a monotonically increasing
  `frame_id`. To cut a step's clip we just remember the `frame_id` at execution start/end
  and call `get_video(start, end)`. **No fuzzy wall-clock alignment needed** — frame ids
  are exact.
- We record `step_exec_start` (a wall-clock epoch) per step. Later (1c/backend) the
  per-action seek ranges come from the log's `Executing skill` timestamps minus this.

## Prerequisites

- **Python deps:** `mss` and `opencv-python` must be installed (the recorder imports
  `mss` and `cv2`). `numpy` is already used. Check with `python -c "import mss, cv2"`.
- **spacy is NOT required** — the recorder currently force-loads a 560MB spacy model in
  its constructor, which we'll make optional in Edit 1.
- **macOS Screen Recording permission (important):** `mss` captures the OS screen, so the
  app that launches Python (Terminal / iTerm / VS Code) must be granted
  *System Settings → Privacy & Security → Screen Recording*. Without it, grabs come back
  black or show only the desktop. You'll likely get a permission prompt the first time.
- The game must be **visible on the primary monitor** (not minimized) during the run.

---

## Background: how `VideoRecordProvider` works

File: [`agent/stardojo/provider/video/video_recorder.py`](../../agent/stardojo/provider/video/video_recorder.py)

- `FrameBuffer` is a thread-safe list of `(frame_id, frame)` tuples with
  `get_frames(start, end)`, `get_last_frame()`, and `clear()`.
- `VideoRecordProvider.__init__` sets `video_path = config.work_dir/video.mp4`, makes
  `videos/` and `video_splits/` next to it, reads `self.screen_region = config.env_region`
  and `self.frame_size = (region[2], region[3])`, and creates the capture thread.
- `capture_screen` (the thread body) loops: `sct.grab(region)` → BGR → write to a rolling
  `videos/..._slice_NNNNNN.mp4` → push into the buffer (`current_frame_id` increments by
  `config.duplicate_frames` each grab) → sleep.
- `get_video(start_frame_id, end_frame_id)` writes the buffered frames in that id range to
  `video_splits/video_{start:06d}.mp4` and returns the path. This is our per-step clip.
- `start_capture()` / `finish_capture()` start/stop the thread.

Two things block us from using it as-is, which the edits fix:

1. **It force-loads spacy** in `__init__` (`spacy.load("en_core_web_lg")`), so importing or
   constructing it crashes unless that big model is installed — even though OCR is off by
   default (`config.ocr_enabled = False`).
2. **`config.env_region` is never set** — `_set_env_window_info()` is commented out in
   `config.load_env_config`, so reading `config.env_region` raises `AttributeError`. We
   must set a capture region before constructing the recorder.

And one macOS subtlety we design around: on a Retina/HiDPI display `sct.grab` returns
**physical** pixels (often 2x the "logical" monitor size). If the `VideoWriter` frame size
doesn't match the frames, OpenCV silently writes an **empty/black** video. We fix this by
sizing the writer from a real probe grab (Edit 2).

> The next section is a **deep-dive tutorial** on how the legacy recorder was wired into
> the old pipeline (methods, threading, lifecycle). It's reference material — if you just
> want to build 1b, skip to [Edit 1](#edit-1--make-the-spacy-load-optional).

---

## Deep dive — how the legacy recorder is wired into the old pipeline

This explains the recorder as it exists **before** our edits: every moving part, who calls
what, and what happens at each point in a run's lifecycle. Understanding this is what makes
the edits below make sense — we're re-using the same machinery, just driving it from the
Stalley path instead of the (now dead) old providers.

### The one fact that explains everything: it's a Singleton

`VideoRecordProvider` extends `BaseProvider`, which uses the `Singleton` metaclass:

```13:16:agent/stardojo/provider/base/base_provider.py
class BaseProvider(metaclass=Singleton):

    def __init__(self, *args, **kwargs):
        pass
```

```12:16:agent/stardojo/utils/singleton.py
    def __call__(cls, *args, **kwargs):
        """Call method for the singleton metaclass."""
        if cls not in cls._instances:
            cls._instances[cls] = super(Singleton, cls).__call__(*args, **kwargs)
        return cls._instances[cls]
```

Consequences you **must** internalize:

- Every `VideoRecordProvider(...)` call anywhere in the process returns the **same object**.
  So `Executor`, `SkillExecuteProvider`, `information_gathering`, `self_reflection`, etc.
  all share **one capture thread** and **one `FrameBuffer`**.
- The constructor **args are ignored after the first call**. Whoever constructs it *first*
  wins — that call decides `video_path` (and thus where `videos/` and `video_splits/` go).
  Later `VideoRecordProvider(os.path.join(config.work_dir, 'video.mp4'))` calls don't
  re-path anything.
- Because the buffer is shared, frame ids are a **global timeline**: one provider can record
  `start_frame_id` before executing a skill, and a *different* provider can later call
  `get_video(start, end)` on the same ids and get exactly those frames.

### The pieces

#### 1. `FrameBuffer` — the shared, thread-safe frame store

```18:71:agent/stardojo/provider/video/video_recorder.py
class FrameBuffer():

    def __init__(self):
        self.queue = []
        self.lock = threading.Lock()
```

It's a list of `(frame_id, frame)` tuples guarded by a `threading.Lock` (the capture thread
writes; the main thread reads). Key methods:

| Method | What it does |
|--------|--------------|
| `add_frame(frame_id, frame)` | Append one frame (called by the capture thread). |
| `get_frames(start, end)` | Return all frames with `start <= id <= end` (the clip range). |
| `get_frames_to_latest(id, n)` | Return the last `n` frames up to `id`. |
| `get_frame_by_frame_id(id)` | Find one frame by exact id. |
| `get_last_frame()` | Newest tuple, or `None`. |
| `clear()` | Empty the queue (frame ids keep counting — they are NOT reset). |

#### 2. `VideoRecordProvider.__init__` — set up, but don't start

```76:113:agent/stardojo/provider/video/video_recorder.py
    def __init__(self,
                 video_path: str = None,
                 ):
        ...
        self.screen_region = config.env_region
        self.frame_size = (self.screen_region[2], self.screen_region[3])
        ...
        self.thread = threading.Thread(
            target=self.capture_screen,
            args=(self.frame_buffer, ),
            name='Screen Capture'
        )
        self.thread.daemon = True
```

What happens here (first construction only, because Singleton):

- `video_path` defaults to `config.work_dir/video.mp4`.
- Reads capture settings from `config`: `fps = config.video_fps` (**8**),
  `frames_per_slice = config.frames_per_slice` (**1000**).
- `screen_region = config.env_region`, and `frame_size = (width, height)` from it. **This is
  the line that crashes today** — `config.env_region` is never set (see blocker #2 above).
- `current_frame_id = -1` (so before any grab, `get_current_frame_id()` returns `-1`).
- Builds the capture **thread but does not start it** (`thread.daemon = True` means it won't
  keep the process alive on exit).
- Creates `videos/` and `video_splits/` next to `video_path`.
- Force-loads spacy (blocker #1).

Note: constructing the recorder does **nothing visible** — no frames are captured until
someone calls `start_capture()`.

#### 3. `capture_screen` — the background thread body

```154:231:agent/stardojo/provider/video/video_recorder.py
    def capture_screen(self, frame_buffer: FrameBuffer):
        ...
        with mss.mss() as sct:
            ...
            while self.thread_flag:
                ...
                frame = sct.grab(region)
                ...
                video_writer.write(frame)
                self.frames_count += 1
                if self.frames_count % self.frames_per_slice == 0:
                    video_writer.release()
                    ...  # open the next videos/..._slice_NNNNNN.mp4
                self.current_frame = frame
                for i in range(config.duplicate_frames):
                    self.current_frame_id += 1
                    frame_buffer.add_frame(self.current_frame_id, frame)
                time.sleep(config.duplicate_frames / config.video_fps - 0.05)
```

Per loop iteration:

1. **Grab** the screen region with `mss` → numpy array → BGR.
2. **Write** the frame to the current rolling slice file in `videos/`. Every
   `frames_per_slice` (1000) frames it releases the writer and opens the next
   `video_slice_NNNNNN.mp4`.
3. **Buffer** the frame `config.duplicate_frames` (**4**) times, each under a new
   incrementing `current_frame_id`. So one real grab becomes 4 buffered frames / 4 ids.
4. **Sleep** `duplicate_frames / video_fps - 0.05 = 4/8 - 0.05 = 0.45s`.

Why the duplicate-frames trick? It decouples **playback fps** from **grab rate**. The clip
is written at `fps = 8`, but the thread only actually grabs about **twice per second**
(every 0.45s). Duplicating each grab 4× fills the 8 fps timeline without grabbing 8 real
screenshots per second. The frame-id counter therefore advances in **steps of 4** per grab
(`-1 → 3 → 7 → 11 …`).

(The `config.ocr_enabled` branch is dead by default — `ocr_enabled = False` — and is the
reason spacy is loaded. We drop that block in Edit 2.)

#### 4. The read/cut API (what the providers actually call)

```116:151:agent/stardojo/provider/video/video_recorder.py
    def get_frames(self, start_frame_id, end_frame_id = None):
        return self.frame_buffer.get_frames(start_frame_id, end_frame_id)
    ...
    def get_video(self, start_frame_id, end_frame_id = None):
        path = os.path.join(self.video_splits_dir, 'video_{:06d}.mp4'.format(start_frame_id))
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*'mp4v'), self.fps, self.frame_size)
        frames = self.get_frames(start_frame_id, end_frame_id)
        for frame in frames:
            writer.write(frame[1])
        writer.release()
        return path
    ...
    def get_current_frame_id(self):
        return self.current_frame_id
```

- `get_current_frame_id()` — snapshot the global timeline *now*. Providers call this right
  before and right after executing actions to bracket a step.
- `get_video(start, end)` — pull buffered frames in `[start, end]` and write them to
  `video_splits/video_{start:06d}.mp4` (named by **start frame id**, not step number).
- `get_frames(start, end)` — same range, but return raw frames (used by self-reflection to
  feed images instead of a file).
- `clear_frame_buffer()` — drop buffered frames after a step (ids keep counting).

#### 5. Start / stop

```234:244:agent/stardojo/provider/video/video_recorder.py
    def start_capture(self):
        self.thread.start()

    def finish_capture(self):
        if not self.thread.is_alive():
            logger.write('Screen capture thread is not executing')
        else:
            self.thread_flag = False
            self.thread.join()
```

`start_capture()` launches the thread (call it **once** per run). `finish_capture()` flips
`thread_flag` so the loop exits, then joins. There is no pause — once started it grabs
continuously until finished. (That "no pause" is exactly the gap Edit 2 fills with
`pause_capture`/`resume_capture`.)

### How a step flowed in the old pipeline

The frame-id bracketing pattern is the heart of the wiring. In the old executor:

```62:84:agent/stardojo/module/executor.py
        # Execute actions
        start_frame_id = self.video_recorder.get_current_frame_id()

        exec_info = self.gm.execute_actions(skill_steps)
        ...
        end_frame_id = self.video_recorder.get_current_frame_id()
```

The same shape appears in `SkillExecuteProvider`:

```50:53:agent/stardojo/provider/execute/skill_execute.py
        start_frame_id = self.video_recorder.get_current_frame_id()
        exec_info = self.gm.execute_actions(skill_steps)
        screenshot_path = self.gm.capture_screen()
        end_frame_id = self.video_recorder.get_current_frame_id()
```

Both then stash `start_frame_id` / `end_frame_id` into `LocalMemory`. A **later** provider
reads them back and cuts the clip — e.g. information gathering:

```132:156:agent/stardojo/provider/process/information_gathering.py
        start_frame_id = self.memory.get_recent_history("start_frame_id", k=1)[0]
        end_frame_id = self.memory.get_recent_history("end_frame_id", k=1)[0]
        ...
        video_clip_path = self.video_recorder.get_video(start_frame_id, end_frame_id)
```

…and self-reflection pulls raw frames over the same range:

```84:84:agent/stardojo/provider/process/self_reflection.py
            video_frames = self.video_recorder.get_frames(start_frame_id, end_frame_id)
```

Because of the Singleton, the `video_recorder` in all three of these classes is **the same
object** — that's why ids recorded in one provider resolve correctly in another.

`VideoClipProvider` is a thin alternative orchestrator that brackets ids itself (and, on
init, sleeps 2s to capture a startup clip):

```30:35:agent/stardojo/provider/video/video_clip.py
        if init:
            start_frame_id = self.video_recorder.get_current_frame_id()
            screenshot_path = self.gm.capture_screen()
            time.sleep(2)
            end_frame_id = self.video_recorder.get_current_frame_id()
            video_clip_path = self.video_recorder.get_video(start_frame_id, end_frame_id)
```

### Lifecycle, end to end (as originally intended)

1. **Construct** — runner/providers build providers; the first `VideoRecordProvider()` call
   creates the singleton (thread built, not started; `videos/` + `video_splits/` made).
2. **Start** — runner calls `start_capture()` **once**. The thread begins grabbing every
   ~0.45s, filling `videos/` slices and the shared buffer, advancing `current_frame_id` by 4
   per grab.
3. **Per step**
   - `start = get_current_frame_id()`
   - `gm.execute_actions(...)` (frames pile up in the buffer while actions run)
   - `end = get_current_frame_id()`
   - save `(start, end)` to memory
   - downstream: `get_video(start, end)` → clip in `video_splits/`, and/or
     `get_frames(start, end)` for the LLM; optionally `clear_frame_buffer()`.
4. **Finish** — runner calls `finish_capture()` on shutdown; the thread stops and the last
   slice writer is released.

### Why none of this runs today (and what 1b changes)

In the current Stalley path none of the above fires:

- The Stalley path (`env/llm_env.py` → `StalleyAgent` → `GameManager.execute_actions`)
  never imports or constructs `VideoRecordProvider`.
- In the old runners the construction **and** `start_capture()` calls are commented out
  (e.g. `agent/stardojo/runner/stardew_runner.py` lines ~92–93 and ~198), so even the
  legacy providers above are inert.
- `start_capture()` has **no live caller anywhere** in the repo, so the capture thread is
  never launched — meaning `get_current_frame_id()` would just return `-1` and
  `get_video(...)` would write an empty clip.

So the legacy design is sound but **unplugged**. The edits in this guide:

1. Make construction safe (drop the mandatory spacy load) — Edit 1.
2. Add `pause_capture`/`resume_capture` and Retina-safe sizing to `capture_screen` —
   Edit 2.
3. **Plug it into the live Stalley path**: set `config.env_region`, construct the recorder,
   `start_capture()` once, gate capture around `execute_actions` per step, cut a clip with
   `get_video`, `clear_frame_buffer()`, and log `steps.jsonl` — Edits 3–5.

In other words, 1b reuses the exact `get_current_frame_id` → `execute` →
`get_current_frame_id` → `get_video` pattern the old providers used; it just supplies the
missing `start_capture()` driver and the per-step gating the old continuous design lacked.

---

## Edit 1 — make the spacy load optional

File: [`agent/stardojo/provider/video/video_recorder.py`](../../agent/stardojo/provider/video/video_recorder.py)

At the top, **remove** the unconditional import:

```python
import spacy   # <-- delete this line
```

In `__init__`, find:

```python
        self.nlp = spacy.load("en_core_web_lg")
        self.pre_text = None
```

Replace with:

```python
        self.pre_text = None
        self.nlp = None
        if config.ocr_enabled:                 # OCR is off by default; skip the heavy load
            import spacy
            self.nlp = spacy.load("en_core_web_lg")
```

Now the recorder imports and constructs without spacy installed.

---

## Edit 2 — add pause/resume and Retina-safe sizing

Still in [`agent/stardojo/provider/video/video_recorder.py`](../../agent/stardojo/provider/video/video_recorder.py).

### 2a. New state in `__init__`

Find:

```python
        self.current_frame_id = -1
        self.current_frame = None
        self.frame_buffer = FrameBuffer()
        self.thread_flag = True
```

Add one field right after:

```python
        self.current_frame_id = -1
        self.current_frame = None
        self.frame_buffer = FrameBuffer()
        self.thread_flag = True
        self.capture_enabled = False   # only grab during action execution
```

### 2b. Pause / resume methods

Add these methods to the class (anywhere, e.g. next to `start_capture`):

```python
    def pause_capture(self):
        self.capture_enabled = False

    def resume_capture(self):
        self.capture_enabled = True
```

### 2c. Replace `capture_screen`

Replace the whole `capture_screen` method with the version below. Changes vs. the
original: (1) size the writer from a real probe grab; (2) skip grabbing while paused;
(3) drop the broken OCR block (it was gated on `config.ocr_enabled` and referenced a
commented-out extractor).

> ⚠️ Superseded on macOS: the `mp4v` codec and the `mss`-only grab shown below produce
> broken clips on macOS. See **Edit 6** for the final version (H.264 `avc1` codec +
> Quartz window-id capture). The structure here still applies; only the codec and the
> grab call changed.

```python
    def capture_screen(self, frame_buffer: FrameBuffer):
        logger.write('Screen capture started')

        video_name = os.path.split(self.video_path)[1].split('.')[0]

        with mss.mss() as sct:
            region = {
                "left": self.screen_region[0],
                "top": self.screen_region[1],
                "width": self.screen_region[2],
                "height": self.screen_region[3],
            }

            # Probe one grab to learn the TRUE pixel size. On Retina/HiDPI, grab returns
            # 2x the logical size; if the writer size doesn't match, OpenCV writes nothing.
            probe = cv2.cvtColor(np.array(sct.grab(region)), cv2.COLOR_BGRA2BGR)
            self.frame_size = (probe.shape[1], probe.shape[0])  # (width, height)

            def _new_writer():
                path = os.path.join(
                    self.video_path_dir,
                    video_name + '_slice_{:06d}.mp4'.format(self.frames_count // self.frames_per_slice))
                return cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*'mp4v'), self.fps, self.frame_size)

            video_writer = _new_writer()

            while self.thread_flag:
                try:
                    if not self.capture_enabled:
                        time.sleep(0.02)
                        continue

                    frame = cv2.cvtColor(np.array(sct.grab(region)), cv2.COLOR_BGRA2BGR)

                    video_writer.write(frame)
                    self.frames_count += 1
                    if self.frames_count % self.frames_per_slice == 0:
                        video_writer.release()
                        video_writer = _new_writer()

                    self.current_frame = frame
                    for _ in range(config.duplicate_frames):
                        self.current_frame_id += 1
                        frame_buffer.add_frame(self.current_frame_id, frame)

                    time.sleep(config.duplicate_frames / config.video_fps - 0.05)

                    if not self.thread_flag:
                        break
                except KeyboardInterrupt:
                    logger.write('Screen capture interrupted')
                    self.finish_capture()

            video_writer.release()
```

> Why `frame_size` is set inside the thread: `get_video` reuses `self.frame_size` for the
> per-step clip writer, so it must equal the actual buffered frame size. Setting it from
> the probe guarantees clips aren't empty. (Execution always happens after capture has
> started and produced frames, so `self.frame_size` is correct by the time `get_video`
> runs.)

---

## Edit 3 — create, start, and stop the recorder in the run

### 3a. Imports

In [`env/llm_env.py`](../../env/llm_env.py), at the top, add:

```python
import json
from stardojo.provider.video.video_recorder import VideoRecordProvider
```

(`json` is for `steps.jsonl`; we use the `stardojo.*` import path so the recorder shares
the same `Config` singleton as the rest of the run. We don't need `import mss` here — the
capture region is resolved inside `Config` in 3b.)

### 3b. Add `set_capture_region()` to `Config`

The recorder needs `config.env_region`. We resolve it to **just the Stardew window** when we
can find it, and fall back to the **full primary monitor** otherwise. This is a region
concern that sits next to the existing `_set_env_window_info()`, so add it as a method on
`Config` in [`agent/stardojo/config/config.py`](../../agent/stardojo/config/config.py)
(e.g. right after `_set_env_window_info`):

```python
    def _pick_largest_capture_window(self, windows, min_size: int = 200):
        """Pick the main game surface from OS window records.

        macOS returns many CGWindow entries per app (title bars, overlays, duplicates).
        Drop zero/tiny rects and take the largest by area.
        """
        candidates = [
            w for w in windows
            if w.width >= min_size and w.height >= min_size
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda w: w.width * w.height)

    def set_capture_region(self, timeout: float = 60.0, poll_interval: float = 0.5):
        """Resolve env_region for screen recording: the Stardew window if found, else the
        full primary monitor.

        This is intentionally a *lightweight* cousin of _set_env_window_info(). The
        differences matter:
          - It does NOT call check_window_conditions(), so it never asserts a 1920x1080 /
            16:9 window and never tries to resize the window (which, on macOS, is a fragile
            pyautogui mouse-drag). Recording works at any size — mss plus the VideoWriter
            probe (see video_recorder.capture_screen) handle whatever pixels come back.
          - It does NOT recompute env_resolution, resolution_ratio, or minimap_region. Those
            exist only for the legacy screenshot/vision pipeline (template matching, SoM
            augmentation, minimap cropping); recording needs none of them, and deriving them
            from a full-monitor grab would just be misleading global state.
          - It degrades gracefully to a real full-monitor region instead of the fake
            (0, 0, 1920, 1080) offline-test default that _set_env_window_info() falls back to.
          - It **polls** (up to ``timeout`` seconds) until a usable window appears. The game
            process is not running at the start of ``run_stardojo`` — Stardew launches inside
            ``StarDojoLLM.__init__`` — so a one-shot lookup before that would always miss.
          - When macOS returns many window records for one app, it picks the **largest**
            rect ≥200×200 (the main 1920×1080 surface), not the first match and not
            full-monitor.
        In short: this sets ONLY env_region and never mutates your window or the vision-
        pipeline geometry.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                windows = stardojo.gameio.gui_utils.get_named_windows_fallback(
                    self.env_name, self.win_name_pattern)
                w = self._pick_largest_capture_window(windows)
                if w is not None:
                    self.env_region = (w.left, w.top, w.width, w.height)
                    return
            except Exception as e:
                self._config_warn(f"Window lookup failed ({e}); using full monitor.")
                break
            time.sleep(poll_interval)

        if time.time() >= deadline:
            self._config_warn(
                f"No '{self.env_name}' window found within {timeout}s; using full monitor.")

        # Fall back to the whole primary monitor. Imported lazily so a bare `import Config`
        # does not pull in mss everywhere Config is used.
        import mss
        with mss.mss() as sct:
            mon = sct.monitors[1]
            self.env_region = (mon["left"], mon["top"], mon["width"], mon["height"])
```

> This follows existing Config conventions: `_set_env_window_info()` already reaches
> `stardojo.gameio.gui_utils.*` at runtime (not via a top-level import), which is why there's
> no import cycle even though `gui_utils` imports `Config`. We use `self._config_warn(...)`
> for warnings to match the rest of the class.

### 3c. Set the region and build the recorder

**After** `StarDojoLLM(...)` is constructed (that is when the game process launches and
connects), add:

```python
    config.set_capture_region()
    logging.info(f"Capture region: {config.env_region}")

    recorder = VideoRecordProvider()   # copies config.env_region at construction
    recorder.start_capture()           # thread starts, but idles until resume_capture()
    stardojo_env.recorder = recorder
```

Order matters:

- **After** `set_work_dir_base` (so `videos/` and `video_splits/` land in the run dir).
- **After** `StarDojoLLM(...)` — the Stardew window does not exist until the env starts the
  game; calling `set_capture_region()` earlier would always miss and fall back to
  full-monitor. The method polls for up to 60s by default.
- **Before** the main step loop — so the recorder is ready for the first `step()`.
- `VideoRecordProvider` reads `config.env_region` in `__init__`, so `set_capture_region()`
  must run **before** constructing the recorder.

It also relies on `config.load_env_config(...)` having run earlier in `run_stardojo` (it
sets `config.env_name = "Stardew Valley"` and `win_name_pattern`).

> **Why not just uncomment `config._set_env_window_info()`?** That method does set
> `env_region`, but it *also* (a) calls `check_window_conditions()`, which **asserts** the
> window is ≥1920×1080 and exactly 16:9 — and otherwise tries to **resize the window** (on
> macOS via a fragile pyautogui mouse-drag), and (b) recomputes `env_resolution`,
> `resolution_ratio`, and `minimap_region` for the legacy vision pipeline. For recording we
> need none of that: `mss` + the Edit 2c probe handle any size, and forcing a ratio can
> crash the run or move your windows. `set_capture_region()` sets **only** `env_region`
> and degrades gracefully to full-monitor.
>
> **Caveats.** On macOS the window is matched by `kCGWindowOwnerName`, which may be
> `"StardewValley"` (no space) rather than the configured `"Stardew Valley"`; if the lookup
> never matches, adjust `env_name`/`win_name_pattern` or accept the full-monitor fallback.
> One app often exposes many CGWindow records (title bars, thin strips, duplicates); we pick
> the largest rect ≥200×200 rather than requiring exactly one match. Screen Recording
> permission is still required either way.

### 3d. Construct the env

Build `StarDojoLLM` **without** a recorder (we attach it in 3c after the game window exists):

```python
    stardojo_env = StarDojoLLM(
        port=port,
        save_index=save_index,
        new_game=new_game,
        image_save_path=image_save_path,
        agent=react_agent,
        needs_pausing=True,
        image_obs=True,
        task=task,
        output_video=output_video,
    )
```

Then apply Edit 3c immediately after this block.

### 3e. Stop the recorder on shutdown

The loop ends in two places. Add `recorder.finish_capture()` to both. Find:

```python
        except KeyboardInterrupt:
            print('Interrupted by user.')
            react_agent.pipeline_shutdown()
            stardojo_env.exit()
            break

    react_agent.pipeline_shutdown()
    stardojo_env.exit()
```

Change to:

```python
        except KeyboardInterrupt:
            print('Interrupted by user.')
            recorder.finish_capture()
            react_agent.pipeline_shutdown()
            stardojo_env.exit()
            break

    recorder.finish_capture()
    react_agent.pipeline_shutdown()
    stardojo_env.exit()
```

---

## Edit 4 — accept the recorder in `StarDojoLLM`

File: [`env/llm_env.py`](../../env/llm_env.py), class `StarDojoLLM`.

Add a `recorder=None` parameter and store it. Find:

```python
            needs_pausing: bool = True,
            output_video: bool = False,
    ) -> None:
        super().__init__(port, save_index, new_game, is_RL, image_save_path, output_video=output_video)
        self.agent = agent
```

Change to:

```python
            needs_pausing: bool = True,
            output_video: bool = False,
            recorder=None,
    ) -> None:
        super().__init__(port, save_index, new_game, is_RL, image_save_path, output_video=output_video)
        self.recorder = recorder
        self.agent = agent
```

---

## Edit 5 — slice the clip inside `step()`

File: [`env/llm_env.py`](../../env/llm_env.py), method `StarDojoLLM.step()`.

We wrap the existing `execute_actions` call: resume capture just before it, snapshot frame
ids/time around it, pause after, cut the clip, clear the buffer, and append to
`steps.jsonl`.

Find:

```python
        if self.needs_pausing:
            logging.log(logging.INFO, f"Finished planning, the game is resumed.")
            self.action_proxy.resume_game()
        action = skill_steps
        exec_info = self.agent.gm.execute_actions(action, self.skill_executer)

        self.last_action = action[0]

        self.step_num += 1
```

Replace with:

```python
        if self.needs_pausing:
            logging.log(logging.INFO, f"Finished planning, the game is resumed.")
            self.action_proxy.resume_game()
        action = skill_steps

        # ----- record ONLY during action execution -----
        step_num = self.step_num
        start_frame_id = None
        clip_file = None
        if self.recorder is not None:
            self.recorder.resume_capture()
            start_frame_id = self.recorder.get_current_frame_id()
        step_exec_start = time.time()

        exec_info = self.agent.gm.execute_actions(action, self.skill_executer)

        step_exec_end = time.time()
        if self.recorder is not None:
            end_frame_id = self.recorder.get_current_frame_id()
            self.recorder.pause_capture()
            if start_frame_id is not None and end_frame_id > start_frame_id:
                clip_path = self.recorder.get_video(start_frame_id, end_frame_id)
                clip_file = os.path.basename(clip_path)
            self.recorder.clear_frame_buffer()
            self._append_step_record(step_num, clip_file, start_frame_id, end_frame_id,
                                     step_exec_start, step_exec_end)
        # ------------------------------------------------

        self.last_action = action[0]

        self.step_num += 1
```

Then add this helper method to `StarDojoLLM` (e.g. right above `step`):

```python
    def _append_step_record(self, step_num, clip_file, start_frame_id, end_frame_id,
                            exec_start, exec_end):
        record = {
            "step_num": step_num,
            "clip_file": clip_file,
            "start_frame_id": start_frame_id,
            "end_frame_id": end_frame_id,
            "step_exec_start": exec_start,   # wall-clock epoch; used later for per-action seeks
            "step_exec_end": exec_end,
            "fps": self.recorder.fps if self.recorder is not None else None,
        }
        path = os.path.join(config.work_dir, "steps.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
            f.flush()   # flush per line so the file is complete/readable even if a run is interrupted
```

> Note on `step_num`: it starts at 0 and increments in lockstep with the `Running Task:
> ..., Step N` log line, so the backend can join `steps.jsonl` to the parsed log by step
> number.

---

## Edit 6 — fixing broken video output on macOS (codec + window capture)

After the pipeline above was wired up, the recorded clips were broken on macOS: they
showed up **green/garbled**, sometimes **all white**, sometimes captured the **wrong
window** (e.g. Chrome), and several wouldn't play in the IDE/browser preview at all. Two
independent root causes were found and fixed. Both fixes are already applied in
[`agent/stardojo/provider/video/video_recorder.py`](../../agent/stardojo/provider/video/video_recorder.py);
this section documents what changed and why so the earlier edits make sense.

### Root cause 1 — unplayable codec (`mp4v`)

The writers were created with the `mp4v` FourCC (MPEG-4 Part 2). Those files decode fine in
some players but render **green-with-speckles or fail to load** in the IDE/Chromium-based
preview, which is what the viewer uses. Switching the FourCC to `avc1` (H.264) produces
clips that play everywhere.

This is a one-token change in **both** writer factories:

```python
    def _new_writer(self, video_name):
        path = os.path.join(
            self.video_path_dir,
            video_name + '_slice_{:06d}.mp4'.format(self.frames_count // self.frames_per_slice))
        return cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*'avc1'), self.fps, self.frame_size)

    def get_video(self, start_frame_id, end_frame_id=None):
        path = os.path.join(self.video_splits_dir, 'video_{:06d}.mp4'.format(start_frame_id))
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*'avc1'), self.fps, self.frame_size)
        ...
```

> Replaces the `mp4v` shown in Edit 2c. If `avc1` is unavailable in your OpenCV build,
> OpenCV will warn and write an empty file — verify clips actually play after changing this.

### Root cause 2 — `mss` captures the screen, not the window

`mss.grab(region)` copies whatever pixels currently occupy that screen rectangle. On macOS
that breaks in several ways the agent hits constantly:

- The game runs **fullscreen in a background Space**, so the rectangle on the active Space
  is blank/clear-colored → **green/white** frames.
- Another window (Chrome) sits **on top** of the region → we record *that* instead.
- The picked window record is **off-screen** → we grab empty desktop → **white**.

The fix is to capture the **window's own backing store by id** via Quartz
(`CGWindowListCreateImage`), which returns the game's pixels regardless of Space, focus, or
occlusion. We do this on macOS when a window id is available, and fall back to the old `mss`
region grab otherwise (non-mac, or no id):

```python
# module level
_IS_MAC = _platform.system() == "Darwin"
if _IS_MAC:
    try:
        import Quartz as _Quartz
    except Exception:
        _Quartz = None

def _grab_window_bgr(window_id):
    """Capture one window's own content by id via Quartz (macOS).
    Reads the window's backing store directly, so it works even when the window is
    occluded or in a background/fullscreen Space. Returns a BGR ndarray, or None."""
    if _Quartz is None or window_id is None:
        return None
    img = _Quartz.CGWindowListCreateImage(
        _Quartz.CGRectNull,
        _Quartz.kCGWindowListOptionIncludingWindow,
        int(window_id),
        _Quartz.kCGWindowImageBoundsIgnoreFraming | _Quartz.kCGWindowImageNominalResolution)
    ...  # decode CGImage -> contiguous BGR ndarray
```

Inside `capture_screen`, both the size-probe grab and the per-frame grab go through one
closure so window-capture and the `mss` fallback share a code path:

```python
        use_window_capture = _IS_MAC and self.window_id is not None

        def grab_bgr():
            if use_window_capture:
                win = _grab_window_bgr(self.window_id)
                if win is not None:
                    return win
            return cv2.cvtColor(np.array(sct.grab(region)), cv2.COLOR_BGRA2BGR)

        probe = grab_bgr()
        self.frame_size = (probe.shape[1], probe.shape[0])
```

### Where the window id comes from

`set_capture_region()` in `Config` (Edit 3b) already finds the largest Stardew window and
stores both its rect **and** its native id:

```python
                w = self._pick_largest_capture_window(windows)
                if w is not None:
                    self.env_region = (w.left, w.top, w.width, w.height)
                    self.env_window_id = self._window_id(w)   # macOS CGWindowNumber / Win HWND
                    return
```

The recorder reads it in `__init__` with `self.window_id = getattr(config, "env_window_id", None)`.
Because `_grab_window_bgr` is macOS-only, Windows/Linux automatically fall back to `mss`.

---

## Edit 7 — keep every frame the same size (window moved across monitors)

After the codec and window-capture fixes, real runs still emitted bursts of
`[ WARN ] global cap_ffmpeg.cpp ... write FFmpeg: Failed to write frame`, and the affected
clips were truncated. The cause: `cv2.VideoWriter` is locked to a single frame size — the size
of the **probe** grab taken when capture starts (Edit 2c). If a later grab returns a different
size, every write is silently rejected. On macOS this happens the moment the game window is
dragged to a **monitor with a different size/DPI** mid-run: Quartz then hands back
differently-sized images.

The fix is to rescale every grabbed frame back to the probe's `self.frame_size` before writing,
so the writer always receives exactly the dimensions it was created with:

```230:236:agent/stardojo/provider/video/video_recorder.py
                    frame = grab_bgr()

                    # The writer is locked to the probe's frame_size, but the captured size
                    # can change mid-run (e.g. the window is dragged to a monitor with a
                    # different size/DPI). Rescale to the fixed size so writes never fail.
                    if (frame.shape[1], frame.shape[0]) != self.frame_size:
                        frame = cv2.resize(frame, self.frame_size)
```

Frames captured on a differently-sized monitor are simply scaled into the original geometry, so
no write is ever rejected. (If you never move the window, the branch is a no-op.)

---

## Edit 8 — keep the game running while its window is unfocused

The recorder grabs the window's backing store *by id* (Edit 6), so it keeps producing frames
even when the game is in the background. But there is a second, game-side problem: while the
agent works, the Stardew window is **not focused**, and by default Stardew **pauses when its
window is inactive**. A paused game means queued actions don't execute *and* the per-step clip
is a frozen frame — recording "works" but captures nothing happening.

### Why the obvious fixes don't stick

The mod already turns the option off at load time, in
[`StardojoMod/ModEntry.cs`](../../StardojoMod/ModEntry.cs):

```csharp
Game1.options.pauseWhenOutOfFocus = false;   // in Entry()
```

But `Entry()` runs on the **title screen**. Loading a save replaces `Game1.options` wholesale
with the options serialized **inside the save** (`<pauseWhenOutOfFocus>true</...>`), so by the
time you're in-game it's `true` again. Editing `startup_preferences` doesn't help either — the
save's embedded `<options>` wins on load.

And editing the **live** save under `~/.config/StardewValley/Saves/...` is futile: the task
harness restores a pristine template on every run. In
[`env/tasks/utils/load_save.py`](../../env/tasks/utils/load_save.py), `copy_save_folder`
`rmtree`s the live folder and `copytree`s a fresh copy from `env/tasks/saves/<save_type>/`:

```37:47:env/tasks/utils/load_save.py
    if os.path.exists(dest_path):
        if overwrite:
            print(f"The save folder: {save_name}, already exists and will be overwritten.")
            shutil.rmtree(dest_path)
        else:
            print(f"The save folder: {save_name}, already exists. The copy operation cancels.")
            return


    os.makedirs(dest_path, exist_ok=True)
    shutil.copytree(source_path, dest_path, dirs_exist_ok=True)
```

### Fix A — flip the flag in the template saves (no rebuild)

> **Changelog & editing workflow:** see [`env/tasks/saves/README.md`](../../env/tasks/saves/README.md).

Edit the source saves the harness copies in, so every run loads with the option already off.
Each `save_*/<name>/<name>` file is single-line XML with exactly one occurrence:

```
<pauseWhenOutOfFocus>true</pauseWhenOutOfFocus>   ->   <pauseWhenOutOfFocus>false</pauseWhenOutOfFocus>
```

Do it for every template you run (`save_new`, `save_farming`, `save_quests`), back up the file,
and re-validate it parses as XML. This is the quick fix and needs no .NET toolchain; it only
affects the edited saves.

### Fix B — re-apply after load in the mod (not implemented)

An alternative is to subscribe to SMAPI's `GameLoop.SaveLoaded` and force the option back to
`false` after every load. **This repo does not do that** — only the one-shot `Entry()` line
above exists, and save load overwrites it. Template XML (Fix A) is the supported approach;
checkpoint bundled saves should carry the same `<pauseWhenOutOfFocus>false</pauseWhenOutOfFocus>`
patch if you capture mid-run state.

Reference implementation if you ever want it:

```csharp
// Entry(): subscribe
helper.Events.GameLoop.SaveLoaded += OnSaveLoaded;

private void OnSaveLoaded(object? sender, SaveLoadedEventArgs e)
{
    Game1.options.pauseWhenOutOfFocus = false;
}
```

> Tell-tale sign the option reverted to `true`: on macOS the clip looks otherwise correct
> (Quartz still grabs pixels) but the game is **frozen** during the execution window.

---

## Verify it works

### Optional smoke test (no game, just the recorder)

From `agent/`, with Screen Recording permission granted:

```python
import time, mss
from stardojo.config import Config
from stardojo.provider.video.video_recorder import VideoRecordProvider

c = Config()
with mss.mss() as sct:
    m = sct.monitors[1]
    c.env_region = (m["left"], m["top"], m["width"], m["height"])
c.set_work_dir_base("rec_test")

r = VideoRecordProvider()
r.start_capture()
r.resume_capture()
time.sleep(3)                      # move a window around so there's motion
fid = r.get_current_frame_id()
print("frames captured up to id:", fid)
clip = r.get_video(0, fid)
r.pause_capture(); r.finish_capture()
print("clip:", clip)
```

Open the printed clip in a video player. If it shows your screen moving (not black, not
empty), capture + sizing are correct. If it's black → Screen Recording permission. If the
file is 0–1 KB / won't play → frame-size mismatch (re-check Edit 2c probe sizing).

You can delete `agent/runs/rec_test/` afterward.

### Real run check

Run a task, then inspect the run dir:

```bash
RUN=$(ls -td agent/runs/*/ | head -1)
ls "$RUN"video_splits/      # one clip per executed step
ls "$RUN"videos/            # continuous (execution-only) slices
cat "$RUN"steps.jsonl       # one JSON line per step
```

Play a `video_splits/video_*.mp4` clip — it should show the game performing that step's
actions (walking, using a tool, a menu opening, etc.).

---

## Gotchas & notes

- **Permission first.** On macOS nothing works until the launching app has Screen
  Recording permission; the first grab may silently be black until you grant it and
  restart the app.
- **Retina sizing is handled** by the probe grab in Edit 2c. If you ever set a custom
  `config.env_region` (a window sub-rectangle), keep in mind grabs return physical pixels;
  the probe still makes the writer match.
- **Empty clips for instant steps.** If a step's actions finish in well under ~0.5s, there
  may be 0 frames; we guard with `end_frame_id > start_frame_id` and store `clip_file =
  None`. The viewer should handle a null clip for those steps (e.g. show nothing/a static
  message rather than a player).
- **Memory is bounded.** Capture is paused except during execution, and we
  `clear_frame_buffer()` after each clip, so the buffer only ever holds one step's
  execution frames. (`frame_id` is monotonic and is NOT reset by `clear`, so ids stay
  unique across steps — that's fine, `get_video` works on absolute ids.)
- **`videos/` vs `video_splits/`.** `videos/` is the raw continuous capture (now
  execution-only because we pause between steps); `video_splits/` holds the per-step clips
  the viewer actually plays. You can ignore/disable `videos/` later if you don't want it.
- **Capture region.** `config.set_capture_region()` (Edit 3b) picks the largest matching
  window rect (≥200×200) when macOS reports many records for one app, else falls back to the
  full primary monitor after the poll timeout. Full-monitor capture includes anything else on
  screen if window matching fails (e.g. owner name mismatch).
- **macOS capture is window-id based, not screen-region based** (Edit 6). It grabs the game
  window's own pixels via Quartz, so it works while the game is occluded or in a background
  Space. `mss` region capture remains the fallback for non-mac / when no window id is found.
- **Use the `avc1` (H.264) codec, not `mp4v`** (Edit 6) — `mp4v` clips render green/garbled
  or fail to load in the IDE/browser preview.
- **Frames are force-resized to the probe size** (Edit 7). Moving the game window to a
  different-size/DPI monitor mid-run no longer breaks writes (`Failed to write frame`); those
  frames are just scaled into the original geometry.
- **The game must not pause when unfocused** (Edit 8). Stardew's "Pause when window is inactive"
  freezes execution while the agent has focus elsewhere, so clips capture a frozen game. Set
  `pauseWhenOutOfFocus` off in the **template** saves under `env/tasks/saves/` (the harness
  restores templates each run, so editing the live save does nothing). Checkpoint bundled saves
  need the same flag in their save XML. The mod's `Entry()` line does not survive load.
- **This sets up, but doesn't yet use, `step_exec_start`.** Per-action seek ranges are
  computed in the backend (a later step) from the log's `Executing skill` timestamps
  relative to `step_exec_start`.

---

## Done when

- [ ] Recorder imports/constructs without spacy installed (Edit 1).
- [ ] `pause_capture`/`resume_capture` and probe-based sizing are in `capture_screen`
      (Edit 2).
- [ ] `Config.set_capture_region()` is added; `run_stardojo` calls it **after**
      `StarDojoLLM(...)` (so the game window exists), then builds + starts the recorder,
      assigns it to `stardojo_env.recorder`, and calls `finish_capture()` on both exit
      paths (Edit 3).
- [ ] `StarDojoLLM` accepts and stores `recorder` (Edit 4).
- [ ] `step()` cuts a per-step clip and appends `steps.jsonl`; helper added (Edit 5).
- [ ] A real run produces `video_splits/*.mp4` (playable, shows execution) and a populated
      `steps.jsonl`.
- [ ] Clips use the `avc1`/H.264 codec and, on macOS, capture the game window by id via
      Quartz so they show the real game (not green/white/occluding windows) (Edit 6).
- [ ] Frames that change size mid-run are resized to the writer size, so there are no
      `Failed to write frame` warnings (Edit 7).
- [ ] The game keeps ticking while its window is unfocused (`pauseWhenOutOfFocus` is `false`
      at runtime), so clips show real motion rather than a frozen frame (Edit 8).

Next step: **1c — capture per-step token usage and cost** (the discarded `info` from
`create_completion`), then the FastAPI backend.
