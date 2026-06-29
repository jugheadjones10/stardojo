import os.path
import json
import datetime

from stardew_env import *
from agent.stardojo.stardojo_react_agent import *
from agent.stardojo.stardojo_stalley_agent import *
from stardojo.provider.video.video_recorder import VideoRecordProvider
from tasks.base import *
import importlib.util
import uuid
import sys
import logging
from env.tasks.base import *
from env.tasks.utils import load_task
from env.tasks.utils import checkpoints
from env.tasks.utils.init_task import InitTaskProxy
from env.obs_profiles import filter_obs_for_task
from stardojo import constants
from stardojo.utils.file_utils import assemble_project_path
import argparse

from typing import Any, Callable, Optional

# Keys present in the processed obs that are transport/rendering artifacts rather than game
# state. They are excluded from the canonical LLM-facing observation (the one rendered as
# <$observation$> in the prompt and returned by observe()). The agent's run_planning strips
# the same set when building the observation, so the two stay identical. (The screenshot
# numpy array is removed earlier, in StarDojoLLM._process_obs.)
OBSERVATION_TRANSPORT_KEYS = ("image_paths",)


class SkillExecutor:
    def __init__(
        self,
        actionproxy: Any,
        obs_provider: Optional[Callable[[], dict]] = None,
        log_sink: Optional[Callable[..., None]] = None,
        trace_sink: Optional[Callable[[dict], None]] = None,
        refine_sink: Optional[Callable[..., Any]] = None,
        trace_cursor: Optional[Callable[[], tuple]] = None,
        module_name: str = "stardojo.environment.stardew.atomic_skills.basic_skills",
    ) -> None:
        self.actionproxy = actionproxy
        # Stored under a leading underscore so _build_execution_namespace (which skips
        # "_"-prefixed names) does not expose the raw provider/sink in generated programs;
        # only the `observe` / `log` skills should be reachable there.
        self._obs_provider = obs_provider
        self._log_sink = log_sink
        # trace_sink(entry: dict) records one execution-trace entry per primitive call made
        # from inside a running program. None disables tracing (e.g. the offline harness).
        self._trace_sink = trace_sink
        # Refine-on-failure callbacks are also private to keep generated-program namespaces
        # limited to real action primitives and registered skills.
        self._refiner = refine_sink
        self._trace_cursor = trace_cursor
        self.module_name = module_name
        self._load_skills()

    def _load_skills(self):
        
        unique_id = uuid.uuid4().hex
        unique_module_name = f"{self.module_name}_{unique_id}"

        
        if unique_module_name in sys.modules:
            skill_module = sys.modules[unique_module_name]
        else:
            
            spec = importlib.util.find_spec(self.module_name)
            if spec is None:
                raise ImportError(f"Module {self.module_name} not found.")

           
            skill_module = importlib.util.module_from_spec(spec)

           
            spec.loader.exec_module(skill_module)

           
            sys.modules[unique_module_name] = skill_module

        
        setattr(skill_module, 'actionproxy', self.actionproxy)
        setattr(skill_module, 'obs_provider', self._obs_provider)
        setattr(skill_module, 'log_sink', self._log_sink)

        # Only the module's registered skills (its __all__) are wrapped for tracing; the
        # module also exposes imported helpers/classes (e.g. Config, ActionProxy) that a
        # generated program must never see traced. Falls back to no wrapping when __all__ is
        # absent or tracing is disabled.
        skill_names = set(getattr(skill_module, "__all__", []) or [])
        for func_name in dir(skill_module):
            func = getattr(skill_module, func_name)
           
            if callable(func) and not func_name.startswith("__"):
                if (self._trace_sink is not None
                        and func_name in skill_names
                        and func_name not in self._UNTRACED_SKILLS):
                    func = self._traced(func_name, func)
                setattr(self, func_name, func)

    # Skills excluded from execution tracing. observe() fires constantly inside loops and its
    # result is the whole game-state dict (useless to record verbatim, noisy as a marker); the
    # program is told to log() the slice of state it cares about, so log notes proxy observe.
    _UNTRACED_SKILLS = frozenset({"observe"})

    def _traced(self, name: str, func: Callable) -> Callable:
        """Wrap a skill so every call appends one ordered execution-trace entry (call + result,
        or call + error on a raised primitive) before propagating normally."""
        def wrapper(*args, **kwargs):
            entry = {"skill": name, "args": list(args), "kwargs": dict(kwargs)}
            try:
                result = func(*args, **kwargs)
            except Exception as e:
                entry["error"] = f"{type(e).__name__}: {e}"
                self._emit_trace(entry)
                raise
            entry["result"] = result
            self._emit_trace(entry)
            return result
        return wrapper

    def _emit_trace(self, entry: dict) -> None:
        # Tracing must never break a running program: swallow any sink failure.
        if self._trace_sink is None:
            return
        try:
            self._trace_sink(entry)
        except Exception:
            pass


class StarDojoLLM(StarDojo):

    def __init__(
            self, port: int = 10783,
            save_index: int = 0,
            new_game: bool = False,
            is_RL: bool = False,
            image_save_path: str = None,
            agent: PipelineRunner = None,
            task: TaskBase = None,
            image_obs: bool = False,
            needs_pausing: bool = True,
            output_video: bool = False,
            recorder: VideoRecordProvider = None,
            surroundings_size: int = 3,
            task_name: str = None,
            task_id: int = None,
            resume_game_record_name: str = None,
            initial_step_num: int = 0,
    ) -> None:
        super().__init__(port, save_index, new_game, is_RL, image_save_path, output_video=output_video,
                         surroundings_size=surroundings_size)
        self.agent = agent
        self.task = task
        self.task_name = task_name
        self.task_id = task_id
        self.current_game_record_name = None
        self.abort_stage = None
        # Canonical task type used to pick the prompt-facing observation whitelist.
        self.task_type = task.task_type if task is not None else None
        self.needs_pausing = needs_pausing
        self.skill_executer = SkillExecutor(
            actionproxy=self.action_proxy,
            obs_provider=self._get_llm_observation,
            # Read self.step_num at call time so each logged note is attributed to the
            # planning step whose program is currently executing.
            log_sink=lambda message, level, fields: self.agent._record_program_log(
                self.step_num, message, level, fields
            ),
            # Same attribution: the trace of the program running this step is keyed to
            # self.step_num so the next planning step can feed back the previous execution.
            trace_sink=lambda entry: self.agent._record_execution_trace(
                self.step_num, entry
            ),
            refine_sink=(
                None if getattr(config, "subfunction_refine_max_attempts", 0) == 0 else
                lambda name, args, kwargs, result, attempt, cursor, entry_skill, call_stack=None: self.agent.refine_subfunction(
                    step_num=self.step_num,
                    skill_name=name,
                    args=args,
                    kwargs=kwargs,
                    last_result=result,
                    attempt=attempt,
                    observation=self._get_llm_observation(),
                    trace_cursor=cursor,
                    entry_skill=entry_skill,
                    call_stack=call_stack,
                )
            ),
            trace_cursor=lambda: self.agent._subfn_cursor(self.step_num),
        )
        self.last_action = None
        self.image_obs = image_obs
        self.step_num = int(initial_step_num or 0)
        self.task_proxy = InitTaskProxy(port)
        self.recorder = recorder
        if task is not None:
            self.action_proxy.wait_for_server()
            if resume_game_record_name:
                self.task_proxy.load_game_record_until_world_ready(resume_game_record_name)
                self.current_game_record_name = resume_game_record_name
            else:
                self.current_game_record_name = task.init_task(self.task_proxy)
            self.action_proxy.set_mmap_reader()
            self.agent.reconfigure_root_logger(port=None, task=None)

    def get_last_part(self, s):
        if isinstance(s, str):
            return s.split('.')[-1]
        else:
            try:
                s = str(s)
                return s.split('.')[-1]
            except:
                return s

    def _tile_info_preprocess(self, obs : dict):
        surroundings = obs['surroundingsdata']
        center_postion = obs['player']['position']  # [x_c, y_c]
        new_surroundings = []
        for tile in surroundings:
            new_tile = {}
            abs_position = tile['position'] #[x, y]

            rel_position = [abs_position[0] - center_postion[0], abs_position[1] - center_postion[1]]
            new_tile['position'] = rel_position
            objects = []
            if tile['building_info'] != '':
                objects.append(self.get_last_part(tile['building_info']))

            if tile['crop_at_tile'] != None:
                if isinstance(tile['crop_at_tile'], str):
                    objects.append(tile['crop_at_tile'])
                else:
                    objects.append(tile['crop_at_tile']['seed_name'])

            if tile['debris_at_tile'] != '':
                objects.append(self.get_last_part(tile['debris_at_tile']))

            if tile['object_at_tile'] != '':
                objects.append(self.get_last_part(tile['object_at_tile']))

            if tile['terrain_at_tile'] != '':
                objects.append(self.get_last_part(tile['terrain_at_tile']))

            if tile['furniture_at_tile'] != '':
                objects.append(self.get_last_part(tile['furniture_at_tile']))

            if len(objects) != 0:
                new_tile['object'] = objects # else, no object list!

            if tile['exit_info'] != '':
                new_tile['exit to other scene (go to this tile and you will move to other scene)'] = tile['exit_info']

            if tile['npc_info'] != '':
                new_tile['npc on this tile'] = tile['npc_info']

            if tile['tile_properties'] != '':
                new_tile['tile_properties'] = tile['tile_properties']

            new_surroundings.append(new_tile)

        # Keep surroundings as structured tiles (list of dicts) so the canonical observation
        # is clean JSON; the prompt renderer json.dumps's it. (Previously flattened to a
        # bespoke string via __tile_postprocess, which has been removed.)
        obs['surroundings'] = new_surroundings
        obs.pop('surroundingsdata')

        return obs

    def _process_index(self, obs :dict):
        # Normalize inventory into structured slot dicts so the canonical observation is
        # clean JSON, e.g.
        #   [{"name": "Axe", "quantity": 1}, {"name": None, "quantity": None}]
        # -> [{"slot_index": 0, "name": "Axe", "quantity": 1},
        #     {"slot_index": 1, "name": None, "quantity": None}]
        # An empty slot is name=None, quantity=None.
        inventory = obs['inventory']
        new_inventory = []
        for i, item in enumerate(inventory):
            new_item = {"slot_index": i, "name": item["name"], "quantity": item["quantity"]}
            # waterleft/watercapacity are only present on watering cans (None otherwise).
            if item.get("waterleft") is not None:
                new_item["water_left"] = item["waterleft"]
            if item.get("watercapacity") is not None:
                new_item["water_capacity"] = item["watercapacity"]
            new_inventory.append(new_item)

        obs['inventory'] = new_inventory

        return obs

    def _process_time(self, obs: dict):

        time_val = obs['time']

        if isinstance(time_val, str):
            time_val = int(time_val)

        time_str = f"{time_val:04d}"  

        hour = int(time_str[:2])  
        minute = time_str[2:]  

        if hour < 12:
            period = "AM"
            display_hour = hour if hour != 0 else 12 
        else:
            period = "PM"
            display_hour = hour - 12 if hour != 12 else 12 

        if hour >= 24:
            display_hour = hour - 24
            period = "AM"

        new_time = f"{display_hour}:{minute} {period}"
        obs['time'] = new_time

        return obs


    def _process_obs(self, obs : dict):
        obs = self._tile_info_preprocess(obs)
        obs = self._process_index(obs)
        obs = self._process_time(obs)
        # The decoded screenshot is a numpy array (not JSON-serializable) and images reach
        # the model via image_paths, so it has no place in the processed/LLM-facing obs.
        obs.pop('screenshot', None)
        # XX Date XX time
        return obs

    def _get_obs(self):
        obs = super()._get_obs()
        obs['action'] = self.last_action
        return obs

    def _get_processed_obs(self):
        obs = super()._get_obs()
        obs['action'] = self.last_action
        obs = self._process_obs(obs)
        return filter_obs_for_task(obs, self.task_type, config.obs_filtering_enabled)

    def _get_llm_observation(self) -> dict:
        """The single canonical, JSON-serializable observation dict.

        This is exactly what the observe() primitive returns AND (shape-wise) what is
        rendered into the prompt as <$observation$>, so the agent knows the precise shape it
        will get back at runtime. It is sourced from the lightweight, screenshot-less fetch
        (observe_v2_light) so an in-program observe() does not pay the screenshot
        serialize/transfer cost; processing/filtering matches _get_processed_obs, and
        transport-only keys (image_paths) are dropped (the screenshot never exists here).
        """
        obs = self._get_state_obs()
        obs['action'] = self.last_action
        obs = self._process_obs(obs)  # tile/inventory/time; pop('screenshot') is a no-op here
        obs = filter_obs_for_task(obs, self.task_type, config.obs_filtering_enabled)
        return {k: v for k, v in obs.items() if k not in OBSERVATION_TRANSPORT_KEYS}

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
            f.flush()  # flush per line so the file is complete/readable even if a run is interrupted

    def _record_program_result(self, step_num, exec_info, completed):
        """Persist the program's (success, reason) verdict for this step next to the
        authoritative task-checker result, so the next planning step can detect when the
        program's self-assessment was wrong (claimed done, but the task is not).

        We trust the (bool, str) contract and do not coerce it; the whole thing is wrapped
        best-effort so a malformed/absent return can never crash the step - at worst the
        step goes unrecorded.
        """
        try:
            recorder = getattr(self.agent, "_record_program_result", None)
            if recorder is None:
                return
            if exec_info.get(constants.ERRORS):
                recorder(step_num, success=False,
                         reason=exec_info.get(constants.ERRORS_INFO, ""),
                         task_completed=completed)
                return
            result = exec_info.get(constants.LAST_RESULT)
            if result is None:
                return  # nop / no program ran -> nothing to record
            success, reason = result  # trust the (bool, str) contract
            recorder(step_num, success=success, reason=reason, task_completed=completed)
        except Exception as e:
            logging.log(logging.WARNING, f"recording program result failed: {e}")

    def _write_checkpoint(self, phase, step_num, resume_step_num, abort_stage=None, error=None):
        if not self.current_game_record_name:
            return None
        try:
            manifest = checkpoints.write_checkpoint(
                proxy=self.task_proxy,
                agent=self.agent,
                work_dir=config.work_dir,
                current_game_record_name=self.current_game_record_name,
                task_name=self.task_name,
                task_id=self.task_id,
                phase=phase,
                step_num=step_num,
                resume_step_num=resume_step_num,
                abort_stage=abort_stage,
                error=error,
            )
            logging.info(
                "Wrote %s checkpoint for step %s: %s",
                phase,
                step_num,
                manifest.get("game_record_name"),
            )
            return manifest
        except Exception as e:
            logging.warning("checkpoint write failed for phase %s step %s: %s", phase, step_num, e)
            return None

    def step(self, autoAction=None):
        self.abort_stage = "planning"
        obs = self._get_processed_obs()
        if self.needs_pausing:
            logging.log(logging.INFO, f"Starting to plan, the game is paused.")
            self.action_proxy.pause_game()
        try:
            skill_steps = self.agent.run_planning(obs, image_obs=self.image_obs, step_num = self.step_num)
        except Exception as e:
            logging.log(logging.ERROR, f"Error in planning: {e}")
            if self.needs_pausing:
                logging.log(logging.INFO, f"Finished planning, the game is resumed.")
                self.action_proxy.resume_game()
            return self.obs, 0, False, False, {}
        if self.needs_pausing:
            logging.log(logging.INFO, f"Finished planning, the game is resumed.")
            self.action_proxy.resume_game()
        action = skill_steps

        # ----- record ONLY during action execution -----
        self.abort_stage = "execution"
        step_num = self.step_num
        clip_file = f"step_{step_num:06d}.mp4"
        if self.recorder is not None:
            clip_path = os.path.join(self.recorder.video_splits_dir, clip_file)
            self.recorder.resume_capture(clip_path)
        step_exec_start = time.time()
        try:
            exec_info = self.agent.gm.execute_actions(action, self.skill_executer)
        except KeyboardInterrupt:
            # Index the partial clip before propagating; run_stardojo's finally block
            # calls finish_capture(), which closes the active step writer.
            if self.recorder is not None:
                self._append_step_record(
                    step_num, clip_file, step_exec_start, time.time(), None,
                )
            raise
        step_exec_end = time.time()
        if self.recorder is not None:
            self.recorder.pause_capture()
            self._append_step_record(step_num, clip_file,
                                     step_exec_start, step_exec_end, exec_info.get("action_timings", None))
        # ------------------------------------------------

        self.last_action = action[0]

        self.step_num += 1

        res_params = {
            "exec_info": exec_info,
        }

        if hasattr(self.agent, "memory"):
            self.agent.memory.update_info_history(res_params)

        
        info = {
            "records": exec_info
        }
        obs = self._get_obs()
        self.obs = obs
        self.step_count += 1

        # Compute the authoritative task-checker verdict once, record the program's own
        # (success, reason) verdict against it (so the next step can see a self-assessment
        # mismatch), then return that verdict as `terminated`.
        self.abort_stage = "evaluation"
        completed = self.task.evaluate(self.obs, self.task_proxy)['completed']
        self._record_program_result(step_num, exec_info, completed)
        self._write_checkpoint(
            phase="end",
            step_num=step_num,
            resume_step_num=self.step_num,
        )
        self.abort_stage = None

        # observation, reward (not yet), terminated, truncated (not yet), info
        return self.obs, 0, completed, False, info


def write_run_status(status, **fields):
    """Overwrite runs/<run_id>/status.json with the run's current state.

    Single current-state doc (not append-only): we write "running" at start and a terminal
    state on exit. Best-effort - status I/O must never crash or mask a run's real outcome.
    """
    record = {"status": status, **fields}
    path = os.path.join(config.work_dir, "status.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False)
        f.flush()


def run_stardojo(
    port: int,
    save_index: int,
    new_game: bool,
    image_save_path: str,
    output_video: bool,
    task_name: str,
    task_id: int,
    checkpoint_interval: int = 5,
    env_config_path: str = "./conf/env_config_stardew.json",
    llm_config_path: str = "./conf/openrouter_config.json",
    embed_config_path: str = "./conf/openrouter_config.json",
    surroundings_size: int = 3,
    obs_filtering: bool = False,
    reuse_from: str | None = None,
    max_turn_count: int | None = None,
    resume_from_checkpoint: str | None = None,
    subfunction_refine: bool = True,
):

    logging.basicConfig(
        filename='app.log',
        filemode='a',
        format='%(asctime)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
        level=logging.INFO
    )

    config.checkpoint_interval = checkpoint_interval
    config.obs_filtering_enabled = obs_filtering
    config.reuse_from = reuse_from   # consumed by StalleyAgent at step 0

    config.load_env_config(env_config_path)
    config.subfunction_refine_max_attempts = (
        config.DEFAULT_SUBFUNCTION_REFINE_MAX_ATTEMPTS if subfunction_refine else 0
    )

    resume_checkpoint = None
    if resume_from_checkpoint:
        resume_checkpoint = checkpoints.resolve_checkpoint(
            resume_from_checkpoint,
            runs_root=assemble_project_path("./runs"),
        )

    task = load_task.load_task(task_name, task_id)

    # Give this run its own directory: agent/runs/<timestamp>_<task_name>_<task_description>/
    run_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{task_name}_{task.llm_description}"
    config.set_work_dir_base(run_id)
    logging.info(f"Run output directory: {config.work_dir}")

    # Default the per-primitive perf log into this run's directory so it is always captured
    # without setting STARDOJO_PERF_LOG by hand; the env var, if set, still overrides this.
    # work_dir already exists (set_work_dir_base mkdir's it). actions is the same top-level
    # module stardew_env's live ActionProxy uses, so this targets the _PERF_LOG it reads.
    import actions
    actions.set_perf_log_path(os.path.join(config.work_dir, "perf.jsonl"))

    if task.difficulty == "easy":
        config.max_turn_count = 30
    elif task.difficulty == "medium":
        config.max_turn_count = 50
    else:
        config.max_turn_count = 200

    # CLI override: --max-turn-count caps the run at exactly that many executed steps. With
    # --reuse-from <replay> --max-turn-count 1 this runs the saved program once with zero LLM
    # calls (deterministic perf repro).
    if max_turn_count is not None:
        config.max_turn_count = max_turn_count

    # react_agent = PipelineRunner(
    #     llm_provider_config_path=llm_config_path,
    #     embed_provider_config_path=embed_config_path,
    #     task_description=task.llm_description,
    #     use_self_reflection=False,
    #     use_task_inference=False
    # )
    react_agent = StalleyAgent(
        llm_provider_config_path=llm_config_path,
        embed_provider_config_path=embed_config_path,
        task_description=task.description_for_llm,
    )
    atexit.register(exit_cleanup, react_agent)

    if resume_checkpoint is not None:
        checkpoints.restore_generated_skills(
            react_agent,
            resume_checkpoint.get("generated_skills", []),
        )
        checkpoints.restore_agent_history(
            react_agent,
            resume_checkpoint.get("agent_history", []),
        )

    initial_step_num = int((resume_checkpoint or {}).get("resume_step_num", 0))

    resume_game_record_name = None
    if resume_checkpoint is not None:
        resume_game_record_name = checkpoints.materialize_checkpoint_game_record(
            resume_checkpoint
        )

    try:
        stardojo_env = StarDojoLLM(
            port=port,
            save_index=save_index,
            new_game=new_game,
            image_save_path=image_save_path,
            agent=react_agent,
            needs_pausing=True,
            image_obs=False,  # TEMP: symbolic-only planning to test perf (no screenshot in prompt)
            task=task,
            output_video=output_video,
            surroundings_size=surroundings_size,
            task_name=task_name,
            task_id=task_id,
            resume_game_record_name=resume_game_record_name,
            initial_step_num=initial_step_num,
        )
    finally:
        if resume_game_record_name is not None:
            checkpoints.remove_materialized_game_record(resume_game_record_name)

    # Game must be running before we resolve the capture window. VideoRecordProvider
    # copies config.env_region at construction time, so set the region first.
    # Only run the screen-capture thread when video is actually requested: on macOS it grabs
    # the game window via CGWindowListCreateImage during action execution, which competes with
    # the game for the window server / GPU and visibly degrades in-game animation.
    if output_video:
        config.set_capture_region()
        logging.info(f"Capture region: {config.env_region}")
        recorder = VideoRecordProvider()
        recorder.start_capture()
        stardojo_env.recorder = recorder
    else:
        stardojo_env.recorder = None

    # Run-status metadata, reused for the terminal write in the finally below.
    run_meta = {
        "task": task.llm_description,
        "started_at": time.time(),
        "pid": os.getpid(),
    }
    if resume_checkpoint is not None:
        run_meta["resumed_from_checkpoint"] = resume_checkpoint.get("_checkpoint_path")
        run_meta["resumed_from_game_record"] = resume_checkpoint.get("game_record_name")
    write_run_status("running", **run_meta)

    time.sleep(1)

    final_status = "error"  # overwritten below; stays "error" only if we never classify
    terminated = truncated = False
    step = stardojo_env.step_num
    try:
        while not terminated and not truncated:
            logging.info(f"Running Task: {task.llm_description}, Step {step}")
            obs, reward, terminated, truncated, info = stardojo_env.step()
            step += 1

            # >= (not >) so a cap of N runs exactly N steps; --max-turn-count 1 -> one step.
            if step >= config.max_turn_count:
                print(f'Reached max_turn_count ({config.max_turn_count}), exiting.')
                break

            if terminated:
                stardojo_env.action_proxy.exit_to_title()
                print('Task completed, exiting.')
                break

        final_status = "completed" if terminated else "truncated"
    except KeyboardInterrupt:
        print('Interrupted by user.')
        final_status = "interrupted"
        if "stardojo_env" in locals():
            stardojo_env._write_checkpoint(
                phase="abort",
                step_num=stardojo_env.step_num,
                resume_step_num=stardojo_env.step_num,
                abort_stage=stardojo_env.abort_stage or "unknown",
            )
    except Exception as e:
        logging.exception("Run failed")
        final_status = "error"
        run_meta["error"] = str(e)
        if "stardojo_env" in locals():
            stardojo_env._write_checkpoint(
                phase="abort",
                step_num=stardojo_env.step_num,
                resume_step_num=stardojo_env.step_num,
                abort_stage=stardojo_env.abort_stage or "unknown",
                error=e,
            )
    finally:
        if stardojo_env.recorder is not None:
            stardojo_env.recorder.finish_capture()
        react_agent.pipeline_shutdown()
        stardojo_env.exit()
        write_run_status(final_status, **run_meta, ended_at=time.time())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run StarDojo LLM Task")
    parser.add_argument("--port", type=int, default=6000, help="Port number for the environment")
    parser.add_argument("--save_index", type=int, default=0, help="Save index slot")
    parser.add_argument("--new_game", action="store_true", help="Start a new game")
    parser.add_argument("--image_save_path", type=str, default="../env/screen_shot_buffer", help="Directory to save screenshots")
    parser.add_argument("--output_video", action="store_true", help="Whether to record output video")
    parser.add_argument("--task_name", type=str, default="farming_lite", help="Name of the task to load")
    parser.add_argument("--task_id", type=int, default=0, help="ID of the task to load")
    parser.add_argument("--checkpoint_interval", type=int, default=5, help="Deprecated; checkpoints are saved after every completed step")
    parser.add_argument("--env_config_path", type=str, default="./conf/env_config_stardew.json", help="Path to environment config")
    parser.add_argument("--llm_config_path", type=str, default="./conf/openrouter_config.json", help="Path to LLM config")
    parser.add_argument("--embed_config_path", type=str, default="./conf/openrouter_config.json", help="Path to embedding config")
    parser.add_argument("--surroundings_size", type=int, default=3, help="Tile observation window half-width: N>=0 -> (2N+1)^2 patch, -1 -> full camera viewport")
    parser.add_argument("--obs_filtering", action="store_true", help="Trim prompt observation to the task type's whitelist")
    parser.add_argument("--reuse-from", dest="reuse_from", type=str, default=None,
                        help="Replay id (under replays/) or path to a replay.json. Its program + "
                             "actions are injected as step 0's output, skipping that LLM call.")
    parser.add_argument("--max-turn-count", dest="max_turn_count", type=int, default=None,
                        help="Override the difficulty-based step cap. Stops after exactly this "
                             "many executed steps. With --reuse-from <replay> --max-turn-count 1 "
                             "this runs the saved program once with zero LLM calls (perf repro).")
    parser.add_argument("--resume-from-checkpoint", dest="resume_from_checkpoint", type=str, default=None,
                        help="Checkpoint id from checkpoint.json game_record_name, e.g. "
                             "SDCheckpoint_<run_id>_step000004_end")
    parser.add_argument("--subfunction-refine", dest="subfunction_refine",
                        action=argparse.BooleanOptionalAction, default=True,
                        help="Enable or disable recursive focused refinement for failing generated sub-functions.")
    args = parser.parse_args()

    run_stardojo(
        port=args.port,
        save_index=args.save_index,
        new_game=args.new_game,
        image_save_path=args.image_save_path,
        output_video=args.output_video,
        task_name=args.task_name,
        task_id=args.task_id,
        checkpoint_interval=args.checkpoint_interval,
        env_config_path=args.env_config_path,
        llm_config_path=args.llm_config_path,
        embed_config_path=args.embed_config_path,
        surroundings_size=args.surroundings_size,
        obs_filtering=args.obs_filtering,
        reuse_from=args.reuse_from,
        max_turn_count=args.max_turn_count,
        resume_from_checkpoint=args.resume_from_checkpoint,
        subfunction_refine=args.subfunction_refine,
    )
