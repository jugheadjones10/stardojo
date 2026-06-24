"""RunParser — turn a run's structured sidecars into the frontend manifest.

Everything comes from the machine-readable per-step sidecars emitted by Part 1:

  planning.jsonl  -> per-step LLM I/O (messages / reasoning / program / actions / image paths)  [PRIMARY]
  steps.jsonl     -> per-step clip + exec window (+ per-action `action_timings`, 1e Edit 2)
  usage.jsonl     -> per-step tokens + native cost
  status.json     -> run lifecycle state

`stardojo.log` is intentionally **never** read. A run without `planning.jsonl` is not viewable.
"""

import ast
import json
import os
import re
import shutil
from typing import Optional

from .agent_bridge import render_text_messages
from .pricing import context_frac, step_cost

PLANNING = "planning.jsonl"
OBSERVATIONS = "observations.jsonl"
STEPS = "steps.jsonl"
USAGE = "usage.jsonl"
SUBFUNCTION_REFINEMENTS = "subfunction_refinements.jsonl"
STATUS = "status.json"
VIDEO_DIR = "video_splits"
IMAGES_DIR = "images"

_RUN_ID_RE = re.compile(r"^\d{8}_\d{6}_(.*)$")
_DEF_RE = re.compile(r"def\s+([A-Za-z_]\w*)\s*\(")


# --------------------------------------------------------------------------- I/O helpers


def _read_jsonl(path: str) -> list:
    """Parse a JSONL file, skipping blank/partial trailing lines (live runs flush mid-write)."""
    out = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                # Fail soft: a malformed/half-flushed line must not 500 the whole manifest.
                continue
    return out


def _read_json(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _count_lines(path: str) -> int:
    if not os.path.exists(path):
        return 0
    n = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                n += 1
    return n


# --------------------------------------------------------------------------- parsing helpers


def _task_from_id(run_id: str) -> str:
    m = _RUN_ID_RE.match(run_id)
    return m.group(1) if m else run_id


def _program_obj(code: Optional[str]) -> Optional[dict]:
    """Wrap a generated-program code string as {name, code}; None when no program this step."""
    if not code:
        return None
    m = _DEF_RE.search(code)
    return {"name": m.group(1) if m else None, "code": code}


def _top_level_function_sources(code: Optional[str]) -> dict:
    """Return {function_name: isolated_source} for top-level defs in a generated Program block."""
    if not code:
        return {}
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {}
    out = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            segment = ast.get_source_segment(code, node)
            if segment:
                out[node.name] = segment
    return out


def _parse_action_call(text: str):
    """Best-effort split of a call string like `cut_weed(stand_x=-2, direction="left")` into
    (skill_name, params). Falls back to a regex name match if it isn't valid Python."""
    skill_name, params = None, {}
    try:
        call = ast.parse(text.strip(), mode="eval").body
        if isinstance(call, ast.Call):
            if isinstance(call.func, ast.Name):
                skill_name = call.func.id
            elif isinstance(call.func, ast.Attribute):
                skill_name = call.func.attr
            for i, arg in enumerate(call.args):
                try:
                    params[f"arg{i}"] = ast.literal_eval(arg)
                except Exception:
                    params[f"arg{i}"] = ast.unparse(arg)
            for kw in call.keywords:
                if kw.arg is None:
                    continue
                try:
                    params[kw.arg] = ast.literal_eval(kw.value)
                except Exception:
                    params[kw.arg] = ast.unparse(kw.value)
    except (SyntaxError, ValueError):
        m = re.match(r"\s*([A-Za-z_]\w*)\s*\(", text or "")
        if m:
            skill_name = m.group(1)
    return skill_name, params


def _action_items(action_calls, timings, step_exec_start=None, state="complete"):
    """Zip planning.jsonl action call strings with steps.jsonl `action_timings` (for skill_name).

    Action text/order comes from the call strings; the timing window only backfills skill_name
    when the call string didn't carry it.
    """
    timings = timings or []
    items = []
    for i, text in enumerate(action_calls or []):
        win = timings[i] if i < len(timings) else None
        skill_name, params = _parse_action_call(text)
        if win and win.get("skill_name"):
            skill_name = skill_name or win["skill_name"]
        video = None
        if win and step_exec_start is not None:
            start = win.get("exec_start")
            end = win.get("exec_end")
            if start is not None and end is not None:
                video = {
                    "start_s": max(0.0, start - step_exec_start),
                    "end_s": max(0.0, end - step_exec_start),
                }
        items.append(
            {
                "index": i,
                "text": text,
                "skill_name": skill_name,
                "params": params,
                "status": "active" if state == "active" else "complete",
                "video": video,
            }
        )
    return items


def _clip_video(run_id, run_dir, step, state):
    """Build the step's {clip_url, duration_s} block, or None if there is no clip on disk."""
    if state == "active" or not step:
        return None
    clip = step.get("clip_file")
    if not clip:
        return None
    start, end = step.get("step_exec_start"), step.get("step_exec_end")
    duration = (end - start) if (start is not None and end is not None and end > start) else None
    return {
        "clip_url": f"/api/runs/{run_id}/video/{clip}",
        "duration_s": duration,
    }


def _refinement_obj(record: dict) -> dict:
    """Normalize one sub-function-refinement sidecar record for the frontend."""
    return {
        "step_num": record.get("step_num"),
        "ts": record.get("ts"),
        "skill_name": str(record.get("skill_name") or ""),
        "failed_skill_name": str(record.get("failed_skill_name") or record.get("skill_name") or ""),
        "selected_skill_name": str(record.get("selected_skill_name") or record.get("skill_name") or ""),
        "call_stack": record.get("call_stack") or [],
        "attempt": record.get("attempt"),
        "trigger_reason": str(record.get("trigger_reason") or ""),
        "refined": bool(record.get("refined")),
        "note": str(record.get("note") or ""),
        "previous_code": None,
        "code": record.get("code") if record.get("code") is not None else None,
    }


def _usage_summary(records: list, pricing: dict):
    """Aggregate all usage rows attributed to one step."""
    if not records:
        return None, {"prompt": None, "completion": None, "total": None}, None, None

    def sum_field(name):
        values = [r.get(name) for r in records if r.get(name) is not None]
        return sum(values) if values else None

    tokens = {
        "prompt": sum_field("prompt_tokens"),
        "completion": sum_field("completion_tokens"),
        "total": sum_field("total_tokens"),
    }
    model = next((r.get("model") for r in records if r.get("model")), None)
    context_record = next((r for r in records if r.get("prompt_tokens") is not None), None)
    costs = [step_cost(r, pricing) for r in records]
    known_costs = [c for c in costs if c is not None]
    cost = sum(known_costs) if known_costs else None
    return model, tokens, context_frac(context_record, pricing), cost


def llm_input(planning: Optional[dict], observation: Optional[dict]) -> dict:
    """Build the step's LLM-input block, rendering the prompt lazily from the stored observation.

    New runs store structured `params` in observations.jsonl; we re-render text-only messages via
    the shared renderer and flag drift if the recomputed render hash differs from the stored one.
    Legacy runs (no observation) fall back to any prompt that was stored inline on planning.jsonl.
    """
    p = planning or {}
    images = p.get("image_paths", [])
    if observation is not None:
        params = observation.get("params", {})
        version = observation.get("prompt_version")
        messages, recomputed = render_text_messages(params, version)
        stored = observation.get("render_hash")
        return {
            "messages": messages,
            "images": images,
            "prompt_version": version,
            "render_drift": bool(stored and recomputed and stored != recomputed),
            "reconstructable": bool(messages),
        }
    # Legacy fallback: prompt was stored inline (pre-Phase-1 runs).
    legacy = p.get("messages")
    return {
        "messages": legacy if legacy is not None else [],
        "images": images,
        "prompt_version": None,
        "render_drift": False,
        "reconstructable": legacy is not None,
    }


# --------------------------------------------------------------------------- RunParser


class RunParser:
    def __init__(self, runs_root: str, pricing: dict):
        self.runs_root = runs_root
        self.pricing = pricing
        self._cache = {}  # run_id -> (cache_key, manifest)

    # -- locating runs -----------------------------------------------------

    def run_dir(self, run_id: str) -> str:
        return os.path.join(self.runs_root, run_id)

    def is_run(self, run_id: str) -> bool:
        """A run is viewable iff it has planning.jsonl (no log fallback)."""
        return os.path.isfile(os.path.join(self.run_dir(run_id), PLANNING))

    def list_run_ids(self) -> list:
        return [
            name
            for name in os.listdir(self.runs_root)
            if os.path.isfile(os.path.join(self.runs_root, name, PLANNING))
        ]

    def delete_run(self, run_id: str) -> bool:
        """Permanently remove a run's directory. Returns False if it isn't a valid run.

        Resolves the target strictly inside `runs_root` (reject traversal) before deleting.
        """
        if not self.is_run(run_id):
            return False
        root = os.path.abspath(self.runs_root)
        target = os.path.abspath(self.run_dir(run_id))
        if os.path.commonpath([root, target]) != root or target == root:
            return False
        shutil.rmtree(target)
        self._cache.pop(run_id, None)
        return True

    # -- caching -----------------------------------------------------------

    def _cache_key(self, run_dir: str):
        def sig(name):
            try:
                s = os.stat(os.path.join(run_dir, name))
                return (s.st_size, s.st_mtime_ns)
            except FileNotFoundError:
                return None

        return (
            sig(PLANNING),
            sig(OBSERVATIONS),
            sig(USAGE),
            sig(SUBFUNCTION_REFINEMENTS),
            sig(STEPS),
            sig(STATUS),
        )

    # -- run list ----------------------------------------------------------

    def list_runs(self) -> list:
        out = []
        for run_id in self.list_run_ids():
            try:
                out.append(self._summary(run_id))
            except Exception:
                # One bad run shouldn't sink the whole list.
                continue
        out.sort(key=lambda r: (r.get("start_time") or 0), reverse=True)
        return out

    def _summary(self, run_id: str) -> dict:
        run_dir = self.run_dir(run_id)
        status = _read_json(os.path.join(run_dir, STATUS)) or {}
        usage = _read_jsonl(os.path.join(run_dir, USAGE))
        started, ended = status.get("started_at"), status.get("ended_at")
        return {
            "id": run_id,
            "task": status.get("task") or _task_from_id(run_id),
            "start_time": started,
            "duration": (ended - started) if (started and ended) else None,
            "num_steps": _count_lines(os.path.join(run_dir, PLANNING)),
            "model": usage[0].get("model") if usage else None,
            "total_tokens": sum((u.get("total_tokens") or 0) for u in usage),
            "total_cost": self._total_cost(usage),
            "status": status.get("status", "running"),
        }

    def _total_cost(self, usage: list) -> Optional[float]:
        total, seen = 0.0, False
        for u in usage:
            c = step_cost(u, self.pricing)
            if c is not None:
                total += c
                seen = True
        return total if seen else None

    # -- full manifest -----------------------------------------------------

    def get_manifest(self, run_id: str) -> Optional[dict]:
        if not self.is_run(run_id):
            return None
        run_dir = self.run_dir(run_id)
        key = self._cache_key(run_dir)
        cached = self._cache.get(run_id)
        if cached and cached[0] == key:
            return cached[1]  # unchanged sidecars -> reuse; running runs grow so key changes
        manifest = self._build_manifest(run_id, run_dir)
        self._cache[run_id] = (key, manifest)
        return manifest

    def _build_manifest(self, run_id: str, run_dir: str) -> dict:
        planning = _read_jsonl(os.path.join(run_dir, PLANNING))
        observations = _read_jsonl(os.path.join(run_dir, OBSERVATIONS))
        steps_raw = _read_jsonl(os.path.join(run_dir, STEPS))
        usage_raw = _read_jsonl(os.path.join(run_dir, USAGE))
        refinement_raw = _read_jsonl(os.path.join(run_dir, SUBFUNCTION_REFINEMENTS))
        status = _read_json(os.path.join(run_dir, STATUS)) or {}

        planning_by = {p["step_num"]: p for p in planning if "step_num" in p}
        obs_by = {o["step_num"]: o for o in observations if "step_num" in o}
        steps_by = {s["step_num"]: s for s in steps_raw if "step_num" in s}
        usage_by = {}
        for u in usage_raw:
            if "step_num" in u:
                usage_by.setdefault(u["step_num"], []).append(u)
        refinements_by = {}
        for r in refinement_raw:
            if "step_num" in r:
                refinements_by.setdefault(r["step_num"], []).append(_refinement_obj(r))
        for records in refinements_by.values():
            records.sort(key=lambda r: (r.get("ts") is None, r.get("ts") or 0, r.get("attempt") or 0))

        run_status = status.get("status", "running")
        live = run_status == "running"

        # A live run's sidecars can be out of step with each other; whichever is "ahead" defines
        # the trailing step. Union the step numbers so we never drop an in-progress step.
        all_nums = sorted(
            set(planning_by) | set(obs_by) | set(steps_by) | set(usage_by) | set(refinements_by)
        )
        last_num = all_nums[-1] if all_nums else None

        steps_out = []
        for num in all_nums:
            p, s = planning_by.get(num), steps_by.get(num)
            usage_records = usage_by.get(num, [])
            # "active" = still executing. It's ONLY the trailing step of a *live* run that has
            # not yet written its execution record. Usage (`u`) is LLM-specific and is
            # legitimately absent for injected/replay steps (no LLM call), so it must not gate
            # completeness -- otherwise such a step spins forever. The steps.jsonl record (`s`)
            # is the execution-finished signal that holds for both LLM and injected steps.
            state = "active" if (live and num == last_num and (s is None or p is None)) else "complete"

            model, tokens, context_window, cost = _usage_summary(usage_records, self.pricing)
            refinements = refinements_by.get(num, [])
            previous_by_skill = _top_level_function_sources((p or {}).get("program"))
            for refinement in refinements:
                skill_name = refinement.get("skill_name")
                previous_code = previous_by_skill.get(skill_name)
                refinement["previous_code"] = previous_code
                if refinement.get("code"):
                    previous_by_skill[skill_name] = refinement["code"]
            steps_out.append(
                {
                    "step_num": num,
                    "state": state,
                    "start_time": (s or {}).get("step_exec_start")
                    or ((p or {}).get("ts") if p else None),
                    "end_time": (s or {}).get("step_exec_end"),
                    "model": model,
                    "context_window": context_window,
                    "tokens": tokens,
                    "cost_usd": cost,
                    "video": _clip_video(run_id, run_dir, s, state),
                    "actions": _action_items(
                        (p or {}).get("actions", []),
                        (s or {}).get("action_timings"),
                        (s or {}).get("step_exec_start"),
                        state,
                    ),
                    "program": _program_obj((p or {}).get("program")),
                    "refinements": refinements,
                    "plan": (p or {}).get("plan", ""),
                    "reasoning": (p or {}).get("reasoning", ""),
                    "llm_input": llm_input(p, obs_by.get(num)),
                    "llm_output_raw": (p or {}).get("raw_response"),
                }
            )

        started, ended = status.get("started_at"), status.get("ended_at")
        model = usage_raw[0].get("model") if usage_raw else None
        return {
            "run": {
                "id": run_id,
                "task": status.get("task") or _task_from_id(run_id),
                "start_time": started,
                "end_time": ended,
                "duration_s": (ended - started) if (started and ended) else None,
                "status": run_status,
                "live": live,
                "model": model,
                "num_steps": len(planning),
                "totals": {
                    "prompt_tokens": sum((u.get("prompt_tokens") or 0) for u in usage_raw),
                    "completion_tokens": sum((u.get("completion_tokens") or 0) for u in usage_raw),
                    "total_tokens": sum((u.get("total_tokens") or 0) for u in usage_raw),
                    "cost_usd": self._total_cost(usage_raw),
                },
            },
            "steps": steps_out,
        }
