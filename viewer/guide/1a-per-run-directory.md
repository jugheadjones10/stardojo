# Step 1a — Give every run its own directory

> Part of the Stalley Log Viewer build. This is the **first** backend-instrumentation
> step. It does not touch the viewer itself — it just changes where a run writes its
> files so that runs stop overwriting each other.

## Objective

Right now every run writes to the **same** files, so you only ever have *one* run on
disk at a time. The viewer needs a **list of runs**, so each run must land in its own
folder:

```
agent/runs/
  20260529_164801_craft_1_cherry_bomb_1/      <- one run
    logs/
      stardojo.log
      craft_1_cherry_bomb_log.md
    checkpoints/
  20260529_173015_farming_lite_0/             <- another run
    logs/
      ...
```

The folder name (the "run id") encodes a timestamp + task so runs sort chronologically
and are easy to identify.

---

## Background: how output paths work today

Three pieces cooperate to decide where a run writes.

### 1. `Config` owns `work_dir`

In [`agent/stardojo/config/config.py`](../../agent/stardojo/config/config.py):

```python
root_dir = '.'
work_dir_base = './runs'      # class default
```

In `__init__`, `_set_dirs()` turns that into an absolute path:

```python
def _set_dirs(self) -> None:
    self.root_dir = get_project_root()
    self.work_dir = assemble_project_path(self.work_dir_base)
```

`get_project_root()` (in [`agent/stardojo/utils/file_utils.py`](../../agent/stardojo/utils/file_utils.py))
walks up from `agent/stardojo/utils/` to **`agent/`**. So:

- `work_dir_base = './runs'` → `work_dir = <repo>/agent/runs`

That is exactly why your current logs live in `agent/runs/logs/`.

There is already a helper meant for sub-folders, but **it has a bug for our purposes**:

```python
def set_work_dir_base(self, log_dir_name=None):
    self.work_dir_base = './runs'
    if log_dir_name is not None:
        self.work_dir_base = os.path.join(self.work_dir_base, log_dir_name)
    # NOTE: it never recomputes self.work_dir, so the change has no effect!
```

It updates `work_dir_base` but never calls `_set_dirs()`, so `work_dir` still points at
the old location. We'll fix that.

### 2. `Config` is a Singleton

`Config` (and `Logger`) use the `Singleton` metaclass
([`agent/stardojo/utils/singleton.py`](../../agent/stardojo/utils/singleton.py)):

```python
def __call__(cls, *args, **kwargs):
    if cls not in cls._instances:
        cls._instances[cls] = super().__call__(*args, **kwargs)
    return cls._instances[cls]
```

Meaning: the **first** `Config()` call anywhere constructs it; every later `Config()`
returns that same object. So `__init__` (and the default `work_dir`) is decided once,
early, at import time. To change `work_dir` we must **mutate the existing singleton**
(call a method on it), not hope a later `Config()` re-runs `__init__`. It won't.

### 3. The logger reads `work_dir` when it attaches its file handler

`StalleyAgent.__init__` calls `config.set_logger_dirs()`
([`agent/stardojo/stardojo_stalley_agent.py`](../../agent/stardojo/stardojo_stalley_agent.py)):

```python
def set_logger_dirs(self) -> None:        # in config.py
    Path(self.work_dir).mkdir(parents=True, exist_ok=True)
    Logger.work_dir = self.work_dir
```

The actual `stardojo.log` file handler is created later, inside
`Logger._configure_root_logger()` (called via `reconfigure_root_logger` from
`StarDojoLLM.__init__`), using `self.work_dir`:

```python
if self.work_dir is not None:
    self.log_dir = os.path.join(self.work_dir, self.log_dir)   # work_dir/logs
    ...
    file_handler = logging.FileHandler(os.path.join(self.log_dir, self.log_file), mode='w', ...)
```

**The key takeaway:** `work_dir` is consumed for both the checkpoint folder and the log
file. So we must set the per-run `work_dir` **before** `StalleyAgent` is constructed in
`run_stardojo`. If we set it too late, logs/checkpoints go to the wrong place.

---

## The change

Two small edits.

### Edit 1 — make `set_work_dir_base` actually recompute `work_dir`

File: [`agent/stardojo/config/config.py`](../../agent/stardojo/config/config.py)

Find:

```python
def set_work_dir_base(self, log_dir_name=None):
    self.work_dir_base = './runs'
    if log_dir_name is not None:
        self.work_dir_base = os.path.join(self.work_dir_base, log_dir_name)
```

Change to:

```python
def set_work_dir_base(self, log_dir_name=None):
    self.work_dir_base = './runs'
    if log_dir_name is not None:
        self.work_dir_base = os.path.join(self.work_dir_base, log_dir_name)
    self._set_dirs()  # recompute self.work_dir from the new base
```

Why: this is the cleanest fix. Now `set_work_dir_base("foo")` reliably points
`work_dir` at `<repo>/agent/runs/foo`. Everything downstream (logger, checkpoints,
markdown export) reads `work_dir`, so they all follow automatically.

### Edit 2 — pick a run id and apply it early in `run_stardojo`

File: [`env/llm_env.py`](../../env/llm_env.py)

At the top of the file, add an explicit import (don't rely on the `from stardew_env import *`
star-import to provide `datetime`):

```python
import datetime
```

Then in `run_stardojo(...)`, right **after** `config.load_env_config(env_config_path)`
and **before** `react_agent = StalleyAgent(...)` is created, insert:

```python
# Give this run its own directory: agent/runs/<timestamp>_<task>_<id>/
run_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{task_name}_{task_id}"
config.set_work_dir_base(run_id)
logging.info(f"Run output directory: {config.work_dir}")
```

For reference, the surrounding code should end up looking like:

```python
config.checkpoint_interval = checkpoint_interval
config.load_env_config(env_config_path)

run_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{task_name}_{task_id}"
config.set_work_dir_base(run_id)
logging.info(f"Run output directory: {config.work_dir}")

task = load_task.load_task(task_name, task_id)
...
react_agent = StalleyAgent(...)   # now reads the per-run work_dir
```

That ordering is the whole point: by the time `StalleyAgent.__init__` runs
`config.set_logger_dirs()` and builds `checkpoint_path = os.path.join(config.work_dir, 'checkpoints')`,
`work_dir` already points at the per-run folder.

> Tip: `task_name` is usually a clean string like `craft_1_cherry_bomb`, so it is
> filesystem-safe. If you ever use task names with spaces or slashes, sanitize them, e.g.
> `safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in task_name)`.

---

## Verify it works

### Quick offline sanity check (no game needed)

From the `agent/` directory, in a Python shell:

```python
from stardojo.config import Config

c = Config()
c.set_work_dir_base("testrun_123")
print(c.work_dir)   # -> <repo>/agent/runs/testrun_123
```

If the path ends in `agent/runs/testrun_123`, Edit 1 is correct. (You can delete that
folder if `set_logger_dirs` happened to create it.)

### Real run check

Start a short task as you normally would, then confirm a fresh per-run folder appeared:

```bash
ls -la agent/runs/
# expect a new dir like 20260529_164801_craft_1_cherry_bomb_1/

ls -la agent/runs/20260529_*_craft_1_cherry_bomb_1/logs/
# expect: stardojo.log  and (after the run ends) craft_1_cherry_bomb_log.md
```

Run a second task and confirm a **second** folder is created without disturbing the
first. That's the success criterion for 1a: runs no longer overwrite each other.

---

## Gotchas & notes

- **Old/legacy data stays put.** Your current flat `agent/runs/logs/` and
  `agent/runs/checkpoints/` from previous runs remain. The viewer's backend (built
  later) will treat *any* folder that contains `logs/stardojo.log` as a run, and will
  also special-case the legacy flat layout, so you don't have to move anything.

- **`work_dir` must be set before the agent is built.** This is the one ordering rule.
  If you put the `set_work_dir_base` call after `StalleyAgent(...)`, logs and checkpoints
  will go to the default `agent/runs/` again.

- **Don't expect a new `Config()` to reset the path.** Because of the Singleton, calling
  `Config()` elsewhere returns the same instance with the per-run `work_dir` you set.
  This is actually what we want — the recorder and usage logger in later steps will read
  the same `config.work_dir`.

- **Optional cleanup (not required for 1a):** the very top of `run_stardojo` calls
  `logging.basicConfig(filename='app.log', ...)`, which writes an `app.log` into the
  current working directory. The UAC logger later reconfigures logging with `force=True`,
  so this file is mostly vestigial. You can leave it; if it bothers you, point it at
  `config.work_dir` after you set the run id, or remove it.

- **Re-running in one process would compound the log path.** `_configure_root_logger`
  does `self.log_dir = os.path.join(self.work_dir, self.log_dir)`. In the normal CLI flow
  it runs once per process, so this is fine. Only relevant if you ever loop multiple runs
  inside a single process — out of scope for 1a.

---

## Done when

- [ ] `set_work_dir_base` recomputes `work_dir` (Edit 1).
- [ ] `run_stardojo` builds a `run_id` and calls `set_work_dir_base(run_id)` before
      creating `StalleyAgent` (Edit 2).
- [ ] Two consecutive runs produce two separate `agent/runs/<run_id>/` folders, each with
      its own `logs/stardojo.log`.

Next step: **1b — wire continuous screen recording and cut a per-step clip.**
