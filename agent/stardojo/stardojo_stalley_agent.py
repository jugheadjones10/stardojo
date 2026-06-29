import json
import time
import os
import shutil
from collections import deque
from stardojo.provider.llm.llm_factory import LLMFactory
from stardojo.environment.skill_registry_factory import SkillRegistryFactory
from stardojo.environment.ui_control_factory import UIControlFactory
from stardojo.utils.file_utils import assemble_project_path, get_project_root, read_resource_file
from stardojo.utils.string_utils import replace_unsupported_chars
from stardojo.gameio.game_manager import GameManager
from stardojo.config import Config
from stardojo.log import Logger
from stardojo.planner import prompt_templates
from stardojo.planner.plan_once import plan_once
from stardojo.utils.json_utils import parse_semi_formatted_text
from env.env_constants import *
from env.basic_knowledge import format_basic_knowledge
from stardojo import constants
from log_processor import process_log_messages

config = Config()
logger = Logger()

# get_project_root() returns the agent/ dir; replays/ lives at the REPO root (its parent),
# matching where the viewer backend writes them (_REPO_ROOT / "replays").
_REPLAYS_ROOT = os.path.join(os.path.dirname(get_project_root()), "replays")

class StalleyAgent():

    def __init__(self,
                 llm_provider_config_path: str,
                 embed_provider_config_path: str,
                 task_description: str):
        self.llm_provider_config_path = llm_provider_config_path
        self.embed_provider_config_path = embed_provider_config_path
        self.task_description = task_description

        config.set_logger_dirs()

        # Init template. The prompt "version" recorded for provenance is the template's own
        # filename (stem), derived from the configured path.
        template_path = config.planner_params["prompt_paths"]["templates"]["action_planning_open"]
        self.template = read_resource_file(assemble_project_path(template_path))
        self.prompt_version = prompt_templates.name_from_path(template_path)
        subfunction_template_path = config.planner_params["prompt_paths"]["templates"].get(
            "subfunction_refine",
            "./res/stardew/prompts/templates/stalley_subfunction_refine.md",
        )
        self._subfunction_template = read_resource_file(assemble_project_path(subfunction_template_path))

        # Init LLM and embedding provider(s)
        self.lf = LLMFactory()
        self.llm_provider, self.embed_provider = self.lf.create(self.llm_provider_config_path,
                                                           self.embed_provider_config_path)
                                    
        srf = SkillRegistryFactory()
        srf.register_builder(config.env_short_name, config.skill_registry_name)
        self.skill_registry = srf.create(config.env_short_name, skill_configs=config.skill_configs,
                                         embedding_provider=self.embed_provider)

        ucf = UIControlFactory()
        ucf.register_builder(config.env_short_name, config.ui_control_name)
        self.env_ui_control = ucf.create(config.env_short_name)

        # Init game manager
        self.gm = GameManager(env_name=config.env_name,
                              embedding_provider=self.embed_provider,
                              llm_provider=self.llm_provider,
                              skill_registry=self.skill_registry,
                              ui_control=self.env_ui_control,
                              )
        # Init skill library
        skills = self.gm.retrieve_skills(query_task=self.task_description,
                                         skill_num=config.skill_configs[constants.SKILL_CONFIG_MAX_COUNT],
                                         screen_type=constants.GENERAL_GAME_INTERFACE)

        self.skill_library = self.gm.get_skill_information(skills, config.skill_library_with_code)

        self.checkpoint_path = os.path.join(config.work_dir, 'checkpoints')
        os.makedirs(self.checkpoint_path, exist_ok=True)

        # Rolling per-step history fed back into the planner prompt. Bounded so the prompt
        # can't grow without limit over a long run. Lives only for this run.
        self.history_max_steps = config.action_history_max_steps
        self.history = deque(maxlen=self.history_max_steps)

        # Carries the reason the previous step's program was rejected at registration time (and
        # thus never executed) into the next planning prompt, so the model fixes the program
        # instead of silently regenerating the same rejected code. "" when the last program ran.
        self._last_register_error = ""

        # Per-step monotonic counter for execution-trace entries, so the ordered timeline of
        # primitive calls within one program run survives (ts alone is too coarse).
        self._trace_seq = {}
        self._trace_buffer = {}
        self._log_buffer = {}
        self._subfn_return_history = {}

        # Zero-token step-0 replay: optionally load a prior step's saved output. Consumed once, on
        # the first planning step; any failure falls through to normal LLM planning.
        self._reuse_artifact = self._load_reuse_artifact(getattr(config, "reuse_from", None))
        self._reuse_consumed = False

    def reconfigure_root_logger(self, port=None, task=None):
        logger._configure_root_logger(port=port, task=task)
        return logger

    def pipeline_shutdown(self):
        self.gm.cleanup_io()

        log = process_log_messages(config.work_dir)

        log_name = self.task_description[:60].replace("/", "_")
        with open(config.work_dir + f'/logs/{log_name}_log.md', 'a') as f:
            log = replace_unsupported_chars(log)
            f.write(log)

        logger.write('>>> Markdown generated.')
        logger.write('>>> Bye.')

    def _normalize_program(self, program):
        program = (program or "").strip()
        if program.lower() in {"none", "null"}:
            return ""

        return program

    def _refresh_skill_library(self):
        skills = self.gm.retrieve_skills(query_task=self.task_description,
                                         skill_num=config.skill_configs[constants.SKILL_CONFIG_MAX_COUNT],
                                         screen_type=constants.GENERAL_GAME_INTERFACE)
        self.skill_library = self.gm.get_skill_information(skills, config.skill_library_with_code)

    def _record_history(self, step_num, reasoning, created_skill, actions):
        """Append a compact record of this step for use as prompt context next step.

        We keep it small on purpose: the *actions* (skill calls) are the signal for spotting
        repetition, `created_skill` flags when abstraction already happened, and `intent` is a
        one-line gist of the reasoning so the model remembers *why* without re-reading a wall of
        text."""
        intent = (reasoning or "").strip().splitlines()
        self.history.append({
            "step_num": step_num,
            "intent": (intent[0][:200] if intent else ""),
            "actions": [a for a in (actions or []) if a],
            "created_skill": created_skill,
        })

    def _action_history_payload(self):
        """Return the rolling history as a list[dict] for the prompt. The assembler json.dumps's
        it (so the viewer renders it as a JSON tree, like the action set); an empty list makes
        the assembler drop the whole history paragraph."""
        payload = []
        for e in self.history:
            entry = {"step_num": e["step_num"], "actions": e["actions"]}
            if e["intent"]:
                entry["intent"] = e["intent"]
            if e["created_skill"]:
                entry["created_skill"] = e["created_skill"]
            payload.append(entry)
        return payload

    def _record_program_log(self, step_num, message, level="info", fields=None):
        """Persist one program-emitted note to runs/<run_id>/program_log.jsonl.

        Invoked from inside a running program via the injected ``log()`` primitive (wired in
        ``StarDojoLLM`` through ``SkillExecutor``). Must never raise into the program, so the
        payload is coerced to JSON-safe values and the write is best-effort (``_append_jsonl``
        swallows IO failures). Reserved keys stay at the top level; caller-supplied extras are
        nested under ``fields`` so they can never clobber ``step_num``/``ts``/``level``/``message``.
        """
        def _safe(value):
            try:
                return json.loads(json.dumps(value))      # keep JSON-serializable values as-is
            except (TypeError, ValueError):
                return str(value)                          # fall back to repr for the rest
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "level": str(level),
            "message": _safe(message),
        }
        if fields:
            record["fields"] = _safe(fields)
        if not hasattr(self, "_log_buffer"):
            self._log_buffer = {}
        self._log_buffer.setdefault(step_num, []).append(record)
        self._append_jsonl("program_log.jsonl", record, step_num)

    def _record_execution_trace(self, step_num, entry):
        """Persist one execution-trace entry to runs/<run_id>/execution_trace.jsonl.

        Invoked from inside a running program via the tracing wrapper around each primitive
        (wired in ``StarDojoLLM`` through ``SkillExecutor``'s ``trace_sink``). Each entry is
        one primitive call - ``{skill, args, kwargs}`` plus either ``result`` or ``error`` -
        and ``log()`` notes flow through the same path, so the file is the ordered timeline
        of what the step's program actually did. A per-step ``seq`` preserves order. Must
        never raise into the program: the payload is coerced to JSON-safe values and the
        write is best-effort.
        """
        def _safe(value):
            try:
                return json.loads(json.dumps(value))      # keep JSON-serializable values as-is
            except (TypeError, ValueError):
                return str(value)                          # fall back to repr for the rest
        seq = self._trace_seq.get(step_num, 0)
        self._trace_seq[step_num] = seq + 1
        # Coerce per field so one non-serializable value (e.g. a set in result) degrades to a
        # string in place rather than stringifying the whole entry and losing its keys.
        entry = entry if isinstance(entry, dict) else {"entry": entry}
        safe_entry = {str(k): _safe(v) for k, v in entry.items()}
        record = {
            "step_num": step_num,
            "seq": seq,
            "ts": time.time(),
            **safe_entry,
        }
        if not hasattr(self, "_trace_buffer"):
            self._trace_buffer = {}
        self._trace_buffer.setdefault(step_num, []).append(record)
        self._append_jsonl("execution_trace.jsonl", record, step_num)

    def _format_subfunction_action(self, skill_name, args, kwargs):
        """Format the sub-function invocation for the refinement prompt's Actions block."""
        parts = [repr(a) for a in args]
        for key, value in kwargs.items():
            parts.append(f"{key}={repr(value)}")
        return f"{skill_name}({', '.join(parts)})"

    def _subfn_cursor(self, step_num):
        """Return the trace/log buffer lengths at sub-function entry for scoped prompts."""
        if not hasattr(self, "_trace_buffer"):
            self._trace_buffer = {}
        if not hasattr(self, "_log_buffer"):
            self._log_buffer = {}
        return (
            len(self._trace_buffer.get(step_num, [])),
            len(self._log_buffer.get(step_num, [])),
        )

    def _record_subfunction_return(self, step_num, skill_name, attempt, last_result):
        """Append one sub-function return value and return that function's attempt history."""
        if not hasattr(self, "_subfn_return_history"):
            self._subfn_return_history = {}
        success = (
            bool(last_result[0])
            if isinstance(last_result, (tuple, list)) and len(last_result) >= 1
            else False
        )
        reason = (
            last_result[1]
            if isinstance(last_result, (tuple, list)) and len(last_result) >= 2
            else ""
        )
        history = self._subfn_return_history.setdefault((step_num, skill_name), [])
        history.append({"attempt": attempt, "success": success, "reason": str(reason)})
        return history

    def _subfunction_trace_payload(self, step_num, cursor, head=40, tail=40):
        """Return trace records emitted since a sub-function-entry cursor."""
        if cursor is None:
            return []
        if not hasattr(self, "_trace_buffer"):
            self._trace_buffer = {}
        trace = self._trace_buffer.get(step_num, [])[cursor[0]:]
        if len(trace) <= head + tail:
            return trace
        omitted = len(trace) - head - tail
        return trace[:head] + [{"elided": f"... {omitted} trace entries omitted ..."}] + trace[-tail:]

    def _subfunction_log_payload(self, step_num, cursor):
        """Return log records emitted since a sub-function-entry cursor."""
        if cursor is None:
            return []
        if not hasattr(self, "_log_buffer"):
            self._log_buffer = {}
        return self._log_buffer.get(step_num, [])[cursor[1]:]

    def _record_subfunction_refinement(self, step_num, skill_name, attempt, last_result,
                                       refined, note="", code=None, failed_skill_name=None,
                                       selected_skill_name=None, call_stack=None):
        """Persist one focused sub-function refinement attempt."""
        reason = (
            last_result[1]
            if isinstance(last_result, (tuple, list)) and len(last_result) >= 2
            else ""
        )
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "skill_name": skill_name,
            "attempt": attempt,
            "trigger_reason": str(reason),
            "refined": bool(refined),
            "note": note,
        }
        if failed_skill_name is not None:
            record["failed_skill_name"] = failed_skill_name
        if selected_skill_name is not None:
            record["selected_skill_name"] = selected_skill_name
        if call_stack is not None:
            record["call_stack"] = call_stack
        if code is not None:
            record["code"] = code
        self._append_jsonl("subfunction_refinements.jsonl", record, step_num)

    def _subfunction_refinement_candidates(self, failed_skill_name, call_stack):
        """Return generated stack frames with source available for selectable refinement."""
        frames = call_stack or [{
            "skill_name": failed_skill_name,
            "args": [],
            "kwargs": {},
            "failed": True,
        }]
        candidates = []
        seen = set()
        for idx, frame in enumerate(frames):
            name = str(frame.get("skill_name") or "")
            if not name or name in seen:
                continue
            skill = self.skill_registry.skills.get(name)
            if skill is None:
                continue
            seen.add(name)
            candidates.append({
                "index": idx,
                "skill_name": name,
                "args": frame.get("args", []),
                "kwargs": frame.get("kwargs", {}),
                "failed": bool(frame.get("failed")),
                "code": skill.skill_code,
            })
        return candidates

    def _parse_refinement_target(self, raw_response, default_skill_name):
        """Extract the optional Target section from a focused refinement response."""
        try:
            parsed = parse_semi_formatted_text(raw_response or "")
        except Exception:
            return default_skill_name
        target = str(parsed.get("target") or "").strip()
        if not target:
            return default_skill_name
        target = target.replace("`", "").strip()
        return target.splitlines()[0].strip()

    def refine_subfunction(self, *, step_num, skill_name, args, kwargs, last_result,
                           attempt, observation, trace_cursor=None, entry_skill=None,
                           call_stack=None):
        """Refine one failing generated sub-function in place and return its new callable."""
        max_attempts = getattr(config, "subfunction_refine_max_attempts", 0)
        if attempt >= max_attempts:
            print(
                f"Sub-function refine: {skill_name} — attempt budget exhausted "
                f"({max_attempts} max)"
            )
            self._record_subfunction_refinement(
                step_num, skill_name, attempt, last_result, refined=False,
                note="attempt budget exhausted",
                failed_skill_name=skill_name,
                selected_skill_name=skill_name,
                call_stack=call_stack,
            )
            return None

        candidates = self._subfunction_refinement_candidates(skill_name, call_stack)
        candidate_names = {c["skill_name"] for c in candidates}
        if not candidates:
            return None
        skill = self.skill_registry.skills.get(skill_name)

        failure_reason = ""
        if isinstance(last_result, (tuple, list)) and len(last_result) >= 2:
            failure_reason = str(last_result[1])

        return_history = self._record_subfunction_return(
            step_num, skill_name, attempt, last_result
        )
        sub_trace = self._subfunction_trace_payload(step_num, trace_cursor)
        sub_log = self._subfunction_log_payload(step_num, trace_cursor)

        print(
            f"\nSub-function refine: {skill_name} "
            f"(step {step_num}, attempt {attempt + 1}/{max_attempts})"
        )
        if call_stack:
            print("Call stack: " + json.dumps(
                [{"skill_name": f.get("skill_name"), "args": f.get("args", []),
                  "kwargs": f.get("kwargs", {}), "failed": bool(f.get("failed"))}
                 for f in call_stack],
                ensure_ascii=False,
            ))
        print(f"Call args: {json.dumps({'args': args, 'kwargs': kwargs}, ensure_ascii=False)}")
        print(f"Failure: {failure_reason or last_result}")
        if return_history:
            print(f"Return history: {json.dumps(return_history, ensure_ascii=False)}")
        if sub_log:
            print(f"Sub-function log ({len(sub_log)} notes): "
                  f"{json.dumps(sub_log, ensure_ascii=False)}")
        if sub_trace:
            print(f"Sub-function trace ({len(sub_trace)} entries)")

        parent_function_name = entry_skill or ""
        parent_function_code = ""
        if entry_skill:
            parent = self.skill_registry.skills.get(entry_skill)
            if parent is not None:
                parent_function_code = parent.skill_code

        self.gm.pause_game()
        try:
            focused_params = {
                "task_description": self.task_description,
                "basic_knowledge": format_basic_knowledge(),
                "subfunction_name": skill_name,
                "subfunction_code": skill.skill_code if skill is not None else "",
                "call_stack": [
                    {"skill_name": f.get("skill_name"), "args": f.get("args", []),
                     "kwargs": f.get("kwargs", {}), "failed": bool(f.get("failed"))}
                    for f in (call_stack or [])
                ],
                "candidate_functions": candidates,
                "parent_function_name": parent_function_name,
                "parent_function_code": parent_function_code,
                "subfunction_action": self._format_subfunction_action(
                    skill_name, args, kwargs
                ),
                "call_args": {"args": args, "kwargs": kwargs},
                "failure_reason": failure_reason,
                "attempt": attempt + 1,
                "observation": observation,
                "skill_library": self.skill_library,
                "subfunction_execution_trace": sub_trace,
                "subfunction_log": sub_log,
                "subfunction_return_history": return_history,
            }
            result = plan_once(
                params=focused_params,
                template_str=self._subfunction_template,
                llm_provider=self.llm_provider,
            )
            self._log_usage(step_num, result.usage)
        finally:
            self.gm.unpause_game()

        refined_code = result.program["code"] if result.program else ""
        if result.error:
            print(f"Sub-function refine LLM/parse error: {result.error}")
        if result.reasoning:
            print(f"Sub-function Refinement Reasoning:\n {result.reasoning}")
        selected_skill_name = self._parse_refinement_target(result.raw_response, skill_name)
        if selected_skill_name not in candidate_names:
            note = (
                f"model selected invalid target {selected_skill_name!r}; "
                f"valid targets: {sorted(candidate_names)}"
            )
            print(f"Sub-function refine: {skill_name} — {note}")
            self._record_subfunction_refinement(
                step_num, selected_skill_name, attempt, last_result, refined=False,
                note=note,
                failed_skill_name=skill_name,
                selected_skill_name=selected_skill_name,
                call_stack=call_stack,
            )
            return None
        if not refined_code:
            print(f"Sub-function refine: {selected_skill_name} — no program returned")
            self._record_subfunction_refinement(
                step_num, selected_skill_name, attempt, last_result, refined=False,
                note=result.error or "model returned no program",
                failed_skill_name=skill_name,
                selected_skill_name=selected_skill_name,
                call_stack=call_stack,
            )
            return None
        returned_name = result.program.get("name") if result.program else None
        if returned_name and returned_name != selected_skill_name:
            note = (
                f"model selected {selected_skill_name!r} but returned "
                f"function {returned_name!r}"
            )
            print(f"Sub-function refine: {skill_name} — {note}")
            self._record_subfunction_refinement(
                step_num, selected_skill_name, attempt, last_result, refined=False,
                note=note,
                failed_skill_name=skill_name,
                selected_skill_name=selected_skill_name,
                call_stack=call_stack,
            )
            return None

        register_success, register_info = self.gm.add_new_skill(skill_code=refined_code)
        if not register_success:
            print(f"Sub-function refine: {selected_skill_name} — registration failed: {register_info}")
            self._record_subfunction_refinement(
                step_num, selected_skill_name, attempt, last_result, refined=False,
                note=register_info,
                failed_skill_name=skill_name,
                selected_skill_name=selected_skill_name,
                call_stack=call_stack,
            )
            return None

        self._refresh_skill_library()
        self._record_subfunction_refinement(
            step_num, selected_skill_name, attempt, last_result, refined=True,
            note=result.reasoning, code=refined_code,
            failed_skill_name=skill_name,
            selected_skill_name=selected_skill_name,
            call_stack=call_stack,
        )
        print(f"Sub-function refine: {selected_skill_name} — refined, retrying")
        print(f"Refined program:\n{refined_code}")
        return {
            "skill_name": selected_skill_name,
            "skill_function": self.skill_registry.skills[selected_skill_name].skill_function,
        }

    def _previous_execution_trace_payload(self, head=60, tail=60):
        """Return the previous execution's trace (ordered) for <$previous_execution_trace$>.

        At planning time the current step's program has not run yet, so the highest step_num
        present in execution_trace.jsonl is the *previous* execution. A runaway loop can emit
        thousands of entries, so we keep the first ``head`` + last ``tail`` with an elision
        marker. Best-effort: a missing/half-written file yields [], which makes the assembler
        drop the whole <$previous_execution_trace$> paragraph."""
        records = self._read_jsonl("execution_trace.jsonl")
        if not records:
            return []
        last_step = max(r.get("step_num", -1) for r in records)
        trace = sorted(
            (r for r in records if r.get("step_num") == last_step),
            key=lambda r: r.get("seq", 0),
        )
        if len(trace) <= head + tail:
            return trace
        omitted = len(trace) - head - tail
        return trace[:head] + [{"elided": f"... {omitted} trace entries omitted ..."}] + trace[-tail:]

    def _previous_return_value_payload(self):
        """The most recent program's reported outcome, for <$previous_execution_return_value$>.

        Returns "" (so the renderer drops the paragraph) when no program has run yet. The
        completion-mismatch directive is still surfaced separately via _task_status_note."""
        results = self._program_results_payload()
        if not results:
            return ""
        last = results[-1]
        return {
            "success": last.get("success"),
            "reason": last.get("reason"),
            "task_completed": last.get("task_completed"),  # ground-truth checker verdict
        }

    def _read_jsonl(self, filename):
        """Read all JSON records from runs/<run_id>/<filename> (oldest first). Best-effort: a
        missing file yields []; a half-written tail line is tolerated by skipping blanks."""
        path = os.path.join(config.work_dir, filename)
        records = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        records.append(json.loads(line))
        except FileNotFoundError:
            return []
        except Exception as e:
            logger.warn(f"reading {filename} failed: {e}")
        return records

    def _program_log_payload(self):
        """Return all program_log.jsonl records for this run as a list[dict] for the prompt.

        Full history is intentional: the planner sees every note its programs logged this run.
        Best-effort: a missing or half-written file yields an empty list, which makes the
        assembler drop the whole <$program_log$> paragraph."""
        path = os.path.join(config.work_dir, "program_log.jsonl")
        records = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        records.append(json.loads(line))
        except FileNotFoundError:
            return []
        except Exception as e:
            logger.warn(f"reading program_log failed: {e}")
        return records

    def _record_program_result(self, step_num, success, reason, task_completed):
        """Persist one program outcome to runs/<run_id>/program_results.jsonl.

        success/reason: the (bool, str) the program returned. task_completed: the
        authoritative task-checker verdict for this step. ``mismatch`` is the actionable
        case - the program claimed success but the task is not actually done. Best-effort
        (via _append_jsonl); must never crash a run.
        """
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "success": bool(success),
            "reason": reason,
            "task_completed": bool(task_completed),
            "mismatch": bool(success) and (not task_completed),
        }
        self._append_jsonl("program_results.jsonl", record, step_num)

    def _program_results_payload(self):
        """Return all program_results.jsonl records for this run (oldest first) as a
        list[dict] for the prompt. Best-effort: a missing/half-written file yields an empty
        list, which makes the assembler drop the whole <$program_results$> paragraph."""
        path = os.path.join(config.work_dir, "program_results.jsonl")
        records = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        records.append(json.loads(line))
        except FileNotFoundError:
            return []
        except Exception as e:
            logger.warn(f"reading program_results failed: {e}")
        return records

    def _task_status_note(self):
        """Derive the corrective directive for the next planning step.

        Returns "" (so the renderer drops the <$task_status_note$> paragraph) unless there is
        something actionable to correct. A registration failure takes priority: the previous
        program never ran, so the model must fix and resubmit it before anything else."""
        if self._last_register_error:
            return (
                "IMPORTANT: your previous program was REJECTED at registration and was NOT "
                f"executed. Reason: {self._last_register_error} Fix the program and resubmit it."
            )

        results = self._program_results_payload()
        if not results:
            return ""
        if results[-1].get("mismatch"):
            return (
                "IMPORTANT: your previous program returned success=True, but the automated task "
                "checker reports the task is NOT yet complete. Your completion judgment was wrong. "
                "Refine the program to actually finish the task, and reconsider the condition you "
                "use to decide the task is done (it is currently too optimistic)."
            )
        return ""

    def _log_usage(self, step_num, info):
        """Append one token/cost record per step to runs/<run_id>/usage.jsonl.

        Best-effort: usage logging must never crash a run, so failures are swallowed.
        """
        info = info or {}
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "model": info.get("model") or getattr(self.llm_provider, "llm_model", None),
            "prompt_tokens": info.get("prompt_tokens"),
            "completion_tokens": info.get("completion_tokens"),
            "total_tokens": info.get("total_tokens"),
            "cost": info.get("cost"),  # native cost if the provider gave one, else None
            "system_fingerprint": info.get("system_fingerprint"),
        }
        try:
            path = os.path.join(config.work_dir, "usage.jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                f.flush()
        except Exception as e:
            logger.warn(f"usage logging failed for step {step_num}: {e}")

    def _log_planning(self, step_num, obs, raw_response, reasoning, plan, program, actions, error=None):
        """Per-step LLM *output* sidecar. The rendered prompt is intentionally NOT stored here;
        it is recomputed on demand from observations.jsonl by the shared renderer (see
        _log_observation)."""
        images = self._persist_step_images(step_num, obs.get("image_paths", []))
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "image_paths": images,
            "raw_response": raw_response,
            "reasoning": reasoning,
            "plan": plan,
            "program": program or None,
            "actions": actions,
            "error": error,
        }
        self._append_jsonl("planning.jsonl", record, step_num)

    def _log_observation(self, step_num, params, prompt_version, render_hash):
        """Per-step structured-input sidecar: the exact ``params`` fed to the renderer plus the
        prompt provenance (template version + text-render hash). This is the single source of
        truth from which the prompt is re-rendered for the viewer and for fixtures."""
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "params": params,
            "prompt_version": prompt_version,
            "render_hash": render_hash,
        }
        self._append_jsonl("observations.jsonl", record, step_num)

    def _append_jsonl(self, filename, record, step_num):
        """Append one JSON record to runs/<run_id>/<filename>. Best-effort: logging must never
        crash a run, so failures are swallowed with a warning."""
        try:
            path = os.path.join(config.work_dir, filename)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                f.flush()
        except Exception as e:
            logger.warn(f"{filename} logging failed for step {step_num}: {e}")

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

    def _load_reuse_artifact(self, reuse_from):
        """Resolve --reuse-from (a replay id or a path to replay.json) and load it. Returns the
        artifact dict, or None when not provided / unreadable (so the run just plans normally)."""
        if not reuse_from:
            return None
        if os.path.isfile(reuse_from):
            path = reuse_from
        else:
            path = os.path.join(_REPLAYS_ROOT, reuse_from, "replay.json")
        try:
            with open(path, encoding="utf-8") as f:
                artifact = json.load(f)
            logger.write(f"Loaded reuse artifact {artifact.get('id', reuse_from)} for step-0 injection.")
            return artifact
        except Exception as e:
            logger.warn(f"--reuse-from {reuse_from!r} could not be loaded ({e}); planning normally.")
            return None

    def _maybe_inject_reused_plan(self, obs, step_num):
        """Zero-token step-0 replay: inject a saved program + actions instead of calling the LLM.
        Returns the same shape (skill_steps) as run_planning, or None on any miss (no artifact /
        wrong step / empty / registration failure) so the caller falls back to LLM planning."""
        if step_num != 0 or self._reuse_artifact is None or self._reuse_consumed:
            return None
        self._reuse_consumed = True  # attempt at most once; on failure we fall back to the LLM

        artifact = self._reuse_artifact
        program = (artifact.get("program") or {}).get("code") or ""
        actions = [a for a in (artifact.get("actions") or []) if a]
        if not program and not actions:
            logger.warn("reuse artifact has no program/actions; falling back to LLM planning.")
            return None

        logger.write(f"Injecting reused output from {artifact.get('id')} "
                     f"(source {artifact.get('source')}); skipping LLM call for step 0.")

        created_skill = None
        if program:
            register_success, register_info = self.gm.add_new_skill(skill_code=program)
            if not register_success:
                logger.warn(f"Reused skill registration failed: {register_info}; falling back to LLM.")
                return None
            self._refresh_skill_library()

        skill_steps = actions or [""]
        if program and skill_steps and skill_steps[0]:
            created_skill, _ = self.skill_registry.convert_expression_to_skill(skill_steps[0])
        actions_str = "[" + ",".join(skill_steps) + "]" if len(skill_steps) > 1 else str(skill_steps[0])
        reasoning = f"(reused from {artifact.get('id')}; no LLM call)"
        print(f"Actions:\n {actions_str}")
        print(f"Action Planning Reasoning:\n {reasoning}")

        self._record_history(step_num, reasoning, created_skill, skill_steps)
        # raw_response=None marks this step as injected (no prompt/response). We deliberately skip
        # _log_observation: there was no rendered prompt, so there is nothing to reconstruct.
        self._log_planning(step_num, obs, None, reasoning, "", program, skill_steps, error=None)
        return skill_steps

    def run_planning(self, obs, step_num, image_obs=True):
        # Zero-token replay: on the first planning step, inject a saved program + actions instead
        # of calling the LLM. Any miss returns None and we plan normally below.
        injected = self._maybe_inject_reused_plan(obs, step_num)
        if injected is not None:
            return injected

        # The LLM-facing observation must be IDENTICAL to what observe() returns at runtime,
        # so the model knows the exact shape it will get back. observe() returns the env's
        # canonical observation (processed obs minus transport keys); mirror that here by
        # stripping the same key(s). Keep this list in sync with
        # env.llm_env.OBSERVATION_TRANSPORT_KEYS (single well-known key: "image_paths").
        observation = {k: v for k, v in obs.items() if k not in ("image_paths",)}

        processed_params = {"observation": observation}
        if image_obs:
            processed_params["image_introduction"] = {IMAGES_INPUT_TAG_NAME: [{
                IMAGE_PATH_TAG_NAME: "../" + image_path for image_path in obs.get("image_paths", [])
            }]}

        template_params = {
            "task_description": self.task_description,
            "basic_knowledge": format_basic_knowledge(),
            "skill_library": self.skill_library,
            "action_history": self._action_history_payload(),
            "program_log": self._program_log_payload(),
            "program_results": self._program_results_payload(),
            "task_status_note": self._task_status_note(),
            # One-shot paradigm: feed back only the *previous* execution's trace + return
            # value (scoped to one step), not the aggregated run-long history above.
            "previous_execution_trace": self._previous_execution_trace_payload(),
            "previous_execution_return_value": self._previous_return_value_payload(),
            "exec_info": {
                "errors": False,
                "errors_info": ""
            },
            "action_planning_reasoning": "",
            "self_reflection_reasoning": "",
            "summarization": "",
            "subtask_description": "",
            "subtask_reasoning": "",
            **processed_params,
        }

        # Render -> call -> parse via the shared, env-independent core (same path the fixture-eval
        # harness uses). Registration/history/logging below stay here in the agent.
        result = plan_once(params=template_params, template_str=self.template,
                           llm_provider=self.llm_provider)

        logger.debug(f'{logger.UPSTREAM_MASK}{json.dumps(result.messages, ensure_ascii=False)}\n')
        self._log_usage(step_num, result.usage)
        logger.debug(f'{logger.DOWNSTREAM_MASK}{result.raw_response}\n')

        response = result.raw_response
        # plan_once never raises: a failed model call or an unparseable response comes back as
        # result.error with raw_response preserved. Surface it loudly (and persist it below) so a
        # "No response"/empty-actions step is actually diagnosable instead of silent.
        if result.error:
            logger.error(f"Planning call/parse failed: {result.error}")
        if response is None or len(response) == 0:
            logger.warn('No response in decision making call')
            logger.debug(template_params)

        created_skill = None
        program = result.program["code"] if result.program else ""
        if program:
            register_success, register_info = self.gm.add_new_skill(skill_code=program)
            if not register_success:
                logger.warn(f"Generated skill registration failed: {register_info}")
                self._last_register_error = register_info
            else:
                self._last_register_error = ""
                self._refresh_skill_library()

        skill_steps = result.actions or [""]
        if program and not register_success:
            # The planned actions call into the program we just failed to register; executing
            # them would hit a missing entry skill or a missing sibling helper. Skip execution;
            # _task_status_note surfaces the registration error to the next planning step.
            skill_steps = [""]
        elif program and register_success and skill_steps and skill_steps[0]:
            created_skill, _ = self.skill_registry.convert_expression_to_skill(skill_steps[0])

        if len(skill_steps) > 1:
            actions = "[" + ",".join(skill_steps) + "]"
        else:
            actions = str(skill_steps[0])

        action_planning_reasoning = result.reasoning
        if result.plan:
            print(f"Plan:\n {result.plan}")
        print(f"Actions:\n {actions}")
        print(f"Action Planning Reasoning:\n {action_planning_reasoning}")

        self._record_history(step_num, action_planning_reasoning, created_skill, skill_steps)
        self._log_planning(step_num, obs, response,
                           action_planning_reasoning, result.plan, program, skill_steps, error=result.error)
        self._log_observation(step_num, template_params, self.prompt_version, result.render_hash)

        return skill_steps
