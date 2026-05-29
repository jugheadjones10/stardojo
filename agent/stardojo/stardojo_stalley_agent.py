import json
import os

from stardojo.provider.llm.llm_factory import LLMFactory
from stardojo.environment.skill_registry_factory import SkillRegistryFactory
from stardojo.environment.ui_control_factory import UIControlFactory
from stardojo.utils.file_utils import assemble_project_path, read_resource_file
from stardojo.utils.string_utils import replace_unsupported_chars
from stardojo.gameio.game_manager import GameManager
from stardojo.config import Config
from stardojo.log import Logger
from stardojo.utils.json_utils import parse_semi_formatted_text
from env.env_constants import *
from stardojo import constants
from log_processor import process_log_messages

config = Config()
logger = Logger()

class StalleyAgent():

    def __init__(self,
                 llm_provider_config_path: str,
                 embed_provider_config_path: str,
                 task_description: str):
        self.llm_provider_config_path = llm_provider_config_path
        self.embed_provider_config_path = embed_provider_config_path
        self.task_description = task_description

        config.set_logger_dirs()

        # Init template
        template_path = config.planner_params["prompt_paths"]["templates"]["action_planning_open"]
        self.template = read_resource_file(assemble_project_path(template_path))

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
                        
    def reconfigure_root_logger(self, port=None, task=None):
        logger._configure_root_logger(port=port, task=task)
        return logger

    def pipeline_shutdown(self):
        self.gm.cleanup_io()

        log = process_log_messages(config.work_dir)

        with open(config.work_dir + f'/logs/{self.task_description}_log.md', 'a') as f:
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

    def run_planning(self, obs, step_num, image_obs=True):
        if image_obs:
            processed_params = {
                "image_introduction": {IMAGES_INPUT_TAG_NAME: [{
                IMAGE_PATH_TAG_NAME: "../" + image_path for image_path in obs["image_paths"]
            }]},
                "toolbar_information": obs['inventory'],
            }

        else:
            processed_params = {
                "toolbar_information": obs['inventory']
            }

        template_params = {
            "task_description": self.task_description,
            "skill_library": self.skill_library,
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
        logger.debug(f'{logger.UPSTREAM_MASK}{json.dumps(message_prompts, ensure_ascii=False)}\n')

        # Call the LLM provider for decision making
        response, info = self.llm_provider.create_completion(message_prompts)

        logger.debug(f'{logger.DOWNSTREAM_MASK}{response}\n')

        if response is None or len(response) == 0:
            logger.warn('No response in decision making call')
            logger.debug(template_params)

        # Convert the response to dict
        processed_response = parse_semi_formatted_text(response)

        program = self._normalize_program(processed_response.get("program", ""))
        if program:
            register_success, register_info = self.gm.add_new_skill(skill_code=program)
            if not register_success:
                logger.warn(f"Generated skill registration failed: {register_info}")
            else:
                self._refresh_skill_library()

        skill_steps = processed_response.get("actions", [])
        if skill_steps:
            skill_steps = [action for action in skill_steps if action != ""]
        else:
            skill_steps = [""]

        if len(skill_steps) > 1:
            actions = "[" + ",".join(skill_steps) + "]"
        else:
            actions = str(skill_steps[0])

        action_planning_reasoning = processed_response.get("reasoning", "")
        print(f"Actions:\n {actions}")
        print(f"Action Planning Reasoning:\n {action_planning_reasoning}")

        return skill_steps