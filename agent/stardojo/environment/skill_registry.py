"""Base class for Skill Registry."""
import os
import inspect
import base64
import re
import ast
import time
from copy import deepcopy
from typing import Type, AnyStr, List, Any, Dict, Tuple

import numpy as np

from stardojo import constants
from stardojo.config import Config
from stardojo.log import Logger
from stardojo.utils.json_utils import load_json, save_json
from stardojo.utils.dict_utils import kget
from stardojo.environment.skill import Skill
from stardojo.environment.utils import serialize_skills, deserialize_skills
from stardojo.utils.check import is_valid_value
from stardojo.gameio.io_env import IOEnvironment
from stardojo.constants import *


config = Config()
logger = Logger()
io_env = IOEnvironment()


SKILLS = {}


def subtask(skill):
    """Mark a generated function as a subtask-level operation."""
    setattr(skill, "_stardojo_is_subtask", True)
    return skill


def register_skill(name):
    def decorator(skill):

        skill_name = name
        skill_function = skill
        skill_code = inspect.getsource(skill)

        # Remove unnecessary annotation in skill library
        if f"@register_skill(\"{name}\")\n" in skill_code:
            skill_code = skill_code.replace(f"@register_skill(\"{name}\")\n", "")

        skill_code_base64 = base64.b64encode(skill_code.encode('utf-8')).decode('utf-8')

        skill_ins = Skill(skill_name,
                       skill_function,
                       None, # skill_embedding
                       skill_code,
                       skill_code_base64)
        SKILLS[skill_name] = skill_ins

        return skill_ins

    return decorator


class _RefinementRetry(Exception):
    """Internal signal used to retry a selected generated skill higher in the stack."""

    def __init__(self, target_skill: str):
        super().__init__(target_skill)
        self.target_skill = target_skill


class SkillRegistry():
    """Base class for Skill Registry."""

    def __init__(self,
                 *args,
                 skill_configs: dict[str, Any] = config.skill_configs,
                 embedding_provider = None,
                 **kwargs):

        super(SkillRegistry, self).__init__()

        self.skill_from_default = skill_configs[constants.SKILL_CONFIG_FROM_DEFAULT]
        self.skill_mode = skill_configs[constants.SKILL_CONFIG_MODE]
        self.skill_names_basic = skill_configs[constants.SKILL_CONFIG_NAMES_BASIC]
        self.skill_names_allow = skill_configs[constants.SKILL_CONFIG_NAMES_ALLOW]
        self.skill_names_deny = skill_configs[constants.SKILL_CONFIG_NAMES_DENY]
        skill_names_others = kget(skill_configs, constants.SKILL_CONFIG_NAMES_OTHERS, default=dict())
        self.skill_names_movement = kget(skill_names_others, constants.SKILL_CONFIG_NAMES_MOVEMENT, default=[])
        self.skill_names_map = kget(skill_names_others, constants.SKILL_CONFIG_NAMES_MAP, default=[])
        self.skill_names_trade = kget(skill_names_others, constants.SKILL_CONFIG_NAMES_TRADE, default=[])
        self.recent_skills = []

        if skill_configs[constants.SKILL_CONFIG_REGISTERED_SKILLS] is not None:
            self.skill_registered = skill_configs[constants.SKILL_CONFIG_REGISTERED_SKILLS]
        else:
            self.skill_registered = SKILLS

        if self.skill_mode == constants.SKILL_LIB_MODE_BASIC:
            self.skill_library_filename = constants.SKILL_BASIC_LIB_FILE
        elif self.skill_mode == constants.SKILL_LIB_MODE_FULL:
            self.skill_library_filename = constants.SKILL_FULL_LIB_FILE
        else:
            self.skill_from_default = True

        self.embedding_provider = embedding_provider

        self.skills = {}

        os.makedirs(config.skill_local_path, exist_ok=True)
        if self.skill_from_default and os.path.exists(os.path.join(config.skill_local_path, self.skill_library_filename)):
            self.skills = self.load_skills_from_file(os.path.join(config.skill_local_path, self.skill_library_filename))
        else:
            self.skills = self.load_skills_from_scripts()

        self.skills = self.filter_skills(self.skills)


    def set_embedding_provider(self, embedding_provider):
        self.embedding_provider = embedding_provider


    def get_embedding(self, skill_name, skill_doc):
        return np.array(self.embedding_provider.embed_query('{}: {}'.format(skill_name, skill_doc)))


    def load_skills_from_file(self, file_path) -> Dict[str, Skill]:

        logger.write(f"Loading skills from {file_path}")

        skill_local = load_json(file_path)
        skill_local = deserialize_skills(skill_local)

        skills = {}

        for skill_name in skill_local.keys():

            skill_embedding = skill_local[skill_name].skill_embedding
            skill_code_base64 = base64.b64encode(skill_local[skill_name].skill_code.encode('utf-8')).decode('utf-8')

            regenerate_flag = False

            if skill_code_base64 != skill_local[skill_name].skill_code_base64: # The skill_code is modified
                regenerate_flag = True

            if not is_valid_value(skill_embedding): # The skill_embedding is invalid
                regenerate_flag = True

            if skill_name not in self.skill_registered.keys(): # The skill is not in the skill registry
                regenerate_flag = True

            if not regenerate_flag:
                logger.debug(f"No need to regenerate skill {skill_name}")
                skills[skill_name] = Skill(skill_name,
                                           self.skill_registered[skill_name].skill_function,
                                           skill_local[skill_name].skill_embedding,
                                           skill_local[skill_name].skill_code,
                                           skill_code_base64)
            else: # skill_code has been modified, we should recompute embedding
                logger.write(f"Regenerate skill {skill_name}")
                self.register_skill_from_code(skill_local[skill_name].skill_code)

        self.store_skills_to_file(file_path, skills)

        return skills


    def load_skills_from_scripts(self) -> Dict[str, Skill]:

        logger.write("Loading skills from scripts")

        skills = {}
        for skill_name in self.skill_registered.keys():

            skill_embedding = self.skill_registered[skill_name].skill_embedding
            skill_code_base64 = base64.b64encode(self.skill_registered[skill_name].skill_code.encode('utf-8')).decode('utf-8')

            regenerate_flag = False

            if skill_code_base64 != self.skill_registered[skill_name].skill_code_base64: # The skill_code is modified
                regenerate_flag = True

            if not is_valid_value(skill_embedding): # The skill_embedding is invalid
                regenerate_flag = True

            if not regenerate_flag:
                logger.debug(f"No need to regenerate skill {skill_name}")
                skills[skill_name] = Skill(skill_name,
                                           self.skill_registered[skill_name].skill_function,
                                           self.skill_registered[skill_name].skill_embedding,
                                           self.skill_registered[skill_name].skill_code,
                                           skill_code_base64)
            else: # skill_code has been modified, we should recompute embedding
                logger.write(f"Regenerate skill {skill_name}")
                skills[skill_name] = Skill(skill_name,
                                           self.skill_registered[skill_name].skill_function,
                                           self.get_embedding(skill_name, inspect.getdoc(self.skill_registered[skill_name].skill_function)),
                                           self.skill_registered[skill_name].skill_code,
                                           skill_code_base64)

        self.store_skills_to_file(os.path.join(config.skill_local_path, self.skill_library_filename), skills)

        return skills


    def filter_skills(self, skills) -> Dict[str, Skill]:

        filtered_skills = {}

        if self.skill_mode == constants.SKILL_LIB_MODE_BASIC:
            for skill_name in self.skills:
                if skill_name in self.skill_names_basic:
                    filtered_skills[skill_name] = self.skills[skill_name]
        elif self.skill_mode == constants.SKILL_LIB_MODE_FULL:
            filtered_skills = deepcopy(skills)
        else:
            filtered_skills = deepcopy(skills)

        return filtered_skills


    def convert_expression_to_skill(self, expression: str = "open_map()"):
        try:
            parsed = ast.parse(expression, mode='eval')

            if isinstance(parsed.body, ast.Call):
                skill_name, skill_params = self.extract_function_info(expression)
                return skill_name, skill_params
            elif isinstance(parsed.body, ast.List):

                skills_list = []
                for call in parsed.body.elts:
                    if isinstance(call, ast.Call):
                        call_str = ast.unparse(call).strip()
                        skill_name, skill_params = self.extract_function_info(call_str)
                        skills_list.append((skill_name, skill_params))
                    else:
                        raise ValueError("Input must be a list of function calls")
                return skills_list
            else:
                raise ValueError("Input must be a function call or a list of function calls")

        except SyntaxError as e:
            raise ValueError(f"Error parsing input: {e}")


    def extract_function_info(self, input_string: str = "open_map()"):
        '''
        Output format:
        {
            "x": ...,
            "y": ...,
            "other_params": [..., ...] //Unlabeled paramaters 
        }
        '''
        call_text = input_string.strip().replace("=false", "=False").replace("=true", "=True")
        try:
            parsed_call = ast.parse(call_text, mode='eval')
        except SyntaxError:
            raise ValueError("Invalid function call/arg format to parse.")

        call_node = parsed_call.body
        if not isinstance(call_node, ast.Call) or not isinstance(call_node.func, ast.Name):
            raise ValueError("Invalid function call format string.")

        function_name = call_node.func.id
        arguments = {}
        positional = []

        for arg in call_node.args:
            try:
                positional.append(ast.literal_eval(arg))
            except ValueError:
                raise ValueError(f"Unable to evaluate positional argument: {ast.dump(arg)}")

        for keyword in call_node.keywords:
            if keyword.arg is None:
                raise ValueError("Expanded keyword arguments are not supported.")
            try:
                arguments[keyword.arg] = ast.literal_eval(keyword.value)
            except ValueError:
                raise ValueError(f"Unable to evaluate keyword argument '{keyword.arg}': {ast.dump(keyword.value)}")

        arguments["other_params"] = positional
        return function_name, arguments


    def convert_code_to_skill_info(self, skill_code: str):
        tree = ast.parse(skill_code)
        function_name = None
        arguments = {}
        # Generated skills may define nested helper functions; the registered skill is the
        # outer/top-level function, not the last helper encountered by ast.walk().
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                function_name = node.name
                break
        return function_name, arguments


    def get_from_skill_library(self,
                               skill_name: str,
                               skill_library_with_code: bool = False) -> Dict:

        skill = self.skills[skill_name]
        skill_function = skill.skill_function

        docstring = inspect.getdoc(skill_function)

        skill_code = ""
        for item in self.skills:
            if item == skill_name:
                skill_code = self.skills[item].skill_code
                break

        if docstring:

            params = inspect.signature(skill_function).parameters

            if len(params) > 0:
                param_descriptions = {}

                for param in params.values():
                    name = param.name
                    param_description = re.search(rf"- {name}: (.+).", docstring).group(1)
                    param_descriptions[name] = param_description

                res =  {
                    "function_expression": f"{skill_name}({', '.join(params.keys())})",
                    "description": docstring,
                    "parameters": param_descriptions,
                }
            else:
                res =  {
                    "function_expression": f"{skill_name}()",
                    "description": docstring,
                    "parameters": {},
                }
        else:
            res =  None

        # Only reveal source for LLM-generated programs, not the built-in primitives.
        # Primitives (registered via @register_skill) live in skill_registered; their
        # bodies call the module global `actionproxy`, which is NOT in the generated-
        # skill exec namespace. Showing that source led the LLM to mimic
        # `actionproxy.<x>(...)` in new programs, which then failed with
        # "name 'actionproxy' is not defined". Generated programs are only in self.skills,
        # so absence from skill_registered marks a skill as generated.
        is_generated = skill_name not in self.skill_registered
        if skill_library_with_code and res is not None and is_generated:
            res["code"] = skill_code

        return res


    def get_skill_code(self, skill: Any) -> Tuple[str, str]:

        info = None
        try:
            skill_name, _ = self.extract_function_info(skill)
        except:
            skill_name = skill

        skill_code = None
        for item in self.skills:
            if item == skill_name:
                skill_code = self.skills[item].skill_code
                break

        if skill_code is None:
            info = f"Skill '{skill_name}' not found in the registry."

        return skill_code, info


    def execute_skill(self,
                      executer,
                      skill_name: str = "open_map",
                      skill_params: Dict = None
                      ):
        try:
            positional = skill_params["other_params"]
            skill_params.pop("other_params")
            if skill_name not in self.skills:
                raise ValueError(f"Function '{skill_name}' not found in the skill library.")

            if hasattr(executer, skill_name):
                skill_response = getattr(executer, skill_name)(*positional, **skill_params)
            else:
                namespace = self._build_execution_namespace(executer, entry_skill=skill_name)
                skill_response = namespace[skill_name](*positional, **skill_params)
        except AssertionError as e:
            skill_response = self._assertion_failure_result(e)
        except Exception as e:
            logger.error(f"Error executing skill {skill_name}: {e}")
            raise e

        return skill_response


    def _build_execution_namespace(self, executer, entry_skill=None) -> Dict[str, Any]:
        namespace = {"__builtins__": __builtins__, "subtask": subtask}

        for attr_name in dir(executer):
            if attr_name.startswith("_"):
                continue

            attr = getattr(executer, attr_name)
            if callable(attr):
                namespace[attr_name] = attr

        for skill_name, skill in self.skills.items():
            if skill_name not in namespace:
                exec(skill.skill_code, namespace)

        refiner = getattr(executer, "_refiner", None)
        cursor_fn = getattr(executer, "_trace_cursor", None)
        call_stack = []
        if refiner is not None:
            for skill_name in list(self.skills.keys()):
                if skill_name in getattr(self, "skill_registered", {}):
                    continue
                if skill_name not in namespace:
                    continue
                namespace[skill_name] = self._wrap_refinable(
                    skill_name,
                    namespace,
                    refiner,
                    cursor_fn,
                    entry_skill,
                    call_stack,
                    allow_refine=(skill_name != entry_skill),
                )

        return namespace

    def _is_contract_failure(self, result) -> bool:
        """Return True for the generated-skill (success, reason) failure contract."""
        return isinstance(result, tuple) and len(result) >= 1 and not result[0]

    def _assertion_failure_result(self, error) -> Tuple[bool, str]:
        """Convert generated assertion failures into the standard skill failure contract."""
        message = str(error).strip() or "Assertion failed"
        return (False, f"assertion_failed: {message}")

    def _is_assertion_failure(self, result) -> bool:
        """Return True when a result came from a generated assertion failure."""
        return (
            isinstance(result, tuple)
            and len(result) >= 2
            and isinstance(result[1], str)
            and result[1].startswith("assertion_failed:")
        )

    def _has_subtask_decorator(self, skill_code: str) -> bool:
        """Return True when the top-level generated function has @subtask."""
        try:
            tree = ast.parse(skill_code)
        except SyntaxError:
            return False

        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Name) and decorator.id == "subtask":
                    return True
            return False
        return False

    def _is_subtask_skill(self, name: str) -> bool:
        """Return True for generated skills explicitly marked with @subtask."""
        skill = self.skills.get(name)
        return skill is not None and self._has_subtask_decorator(skill.skill_code)

    def _should_refine_result(self, name, result, allow_refine) -> bool:
        """Return True when a generated result should trigger focused refinement."""
        if not allow_refine:
            return False
        if self._is_assertion_failure(result):
            return True
        if not self._is_subtask_skill(name):
            return False
        return self._is_contract_failure(result)

    def _call_stack_frame(self, name, args, kwargs):
        """Return the LLM-facing frame for one generated-skill invocation."""
        return {
            "skill_name": name,
            "args": list(args),
            "kwargs": dict(kwargs),
        }

    def _selected_refinement_target(self, refined, default_name):
        """Normalize old callable and new dict refiner return values."""
        if isinstance(refined, dict):
            return refined.get("skill_name") or default_name
        return default_name

    def _wrap_refinable(self, name, namespace, refiner, cursor_fn, entry_skill=None,
                        call_stack=None, allow_refine=True):
        """Wrap a generated skill so selected stack frames can be refined and retried."""
        func = namespace[name]

        def wrapper(*args, **kwargs):
            cursor = cursor_fn() if cursor_fn is not None else None
            current = func
            stack = call_stack if call_stack is not None else []
            frame = self._call_stack_frame(name, args, kwargs)
            stack.append(frame)
            try:
                attempt = 0
                while True:
                    try:
                        result = current(*args, **kwargs)
                    except AssertionError as e:
                        result = self._assertion_failure_result(e)
                    except _RefinementRetry as retry:
                        if retry.target_skill != name:
                            raise
                        exec(self.skills[name].skill_code, namespace)
                        current = namespace[name]
                        namespace[name] = self._wrap_refinable(
                            name,
                            namespace,
                            refiner,
                            cursor_fn,
                            entry_skill,
                            stack,
                            allow_refine=allow_refine,
                        )
                        attempt += 1
                        continue

                    if not self._should_refine_result(name, result, allow_refine):
                        return result

                    stack[-1]["failed"] = True
                    refined = refiner(
                        name,
                        list(args),
                        dict(kwargs),
                        result,
                        attempt,
                        cursor,
                        entry_skill,
                        [dict(frame) for frame in stack],
                    )
                    stack[-1].pop("failed", None)
                    if refined is None:
                        return result

                    selected_name = self._selected_refinement_target(refined, name)
                    if selected_name != name:
                        raise _RefinementRetry(selected_name)

                    # The refined function must execute inside this shared namespace so its body
                    # resolves primitives and sibling generated skills exactly like the entry skill.
                    exec(self.skills[name].skill_code, namespace)
                    current = namespace[name]
                    namespace[name] = self._wrap_refinable(
                        name,
                        namespace,
                        refiner,
                        cursor_fn,
                        entry_skill,
                        stack,
                        allow_refine=allow_refine,
                    )
                    attempt += 1
            finally:
                stack.pop()

        return wrapper


    def execute_nop_skill(self):
        time.sleep(2)


    def register_skill_from_code(self, skill_code: str, overwrite = False) -> Tuple[bool, str]:
        """Register the skill function from the code string.

        Args:
            skill_code: the code of skill.
            overwrite: the flag indicates whether to overwrite the skill with the same name or not.

        Returns:
            bool: the true value means that there is no problem in the skill_code. The false value means that we may need to re-generate it.
            str: the detailed information about the bool.
        """
        def lower_func_name(skill_code):
            skill_name, _ = self.convert_code_to_skill_info(skill_code)
            replaced_name = skill_name.lower()

            # Built-in primitives (registered from the .py scripts and tracked in
            # skill_registered) must never be overwritten by generated code, so a generated
            # skill that collides with a primitive's name is given a distinct "_generated"
            # name instead. A generated skill that collides with another *generated* skill is
            # left untouched here so the overwrite path below can refine it in place (replace
            # its source under the same name) - that is what lets the agent improve a skill it
            # authored on an earlier step.
            if replaced_name in getattr(self, "skill_registered", {}):
                replaced_name = replaced_name+'_generated'

            return skill_code.replace(skill_name, replaced_name)

        def check_docstring(skill) -> Tuple[bool, str]:
            # A generated skill is exposed in the action set via get_from_skill_library,
            # which needs a docstring (and a "- param: ..." line per parameter) to build
            # the skill's description. Without one the skill is registered but renders as
            # null in the action set, so reject it here and let the agent regenerate it.
            docstring = inspect.getdoc(skill)
            if not docstring:
                return False, (
                    "The skill is missing a docstring. Add a docstring with a short "
                    "description and, for each parameter, a line of the form "
                    "'- param_name: explanation.'"
                )
            for param in inspect.signature(skill).parameters.values():
                if not re.search(rf"- {param.name}: (.+).", docstring):
                    return False, (
                        f"The docstring is missing a description for parameter "
                        f"'{param.name}'. Add a line of the form "
                        f"'- {param.name}: explanation.'"
                    )
            return True, ""

        def check_protection_conflict(skill):
            for word in self.skill_names_allow:
                if word in skill:
                    return True

            for word in self.skill_names_deny:
                if word in skill:
                    return False

            return True

        info = None

        # This rejects some simple sibling helper functions defined by the LLM, so we comment it out for now.
        # if skill_code.count('(') < 2:
        #     info = "Skill code contains no functionality."
        #     logger.error(info)
        #     return True, info

        skill_code = lower_func_name(skill_code)
        skill_name, _ = self.convert_code_to_skill_info(skill_code)

        # Always avoid adding skills that are ambiguous with existing pre-defined ones.
        if check_protection_conflict(skill_name) == False:
            info = f"Skill '{skill_name}' conflicts with protected skills."
            for word in self.skill_names_deny:
                if word in skill_name:
                    for protected_skill in self.skill_names_basic:
                        if word in protected_skill:
                            self.recent_skills.append(protected_skill)
            logger.write(info)
            return True, info

        if overwrite:
            if skill_name in self.skills:
                if (
                    self._is_subtask_skill(skill_name)
                    and not self._has_subtask_decorator(skill_code)
                ):
                    info = (
                        f"Skill '{skill_name}' is a @subtask function; "
                        "the replacement must keep the @subtask decorator."
                    )
                    logger.error(info)
                    return False, info
                self.delete_skill(skill_name)
                logger.write(f"Skill '{skill_name}' will be overwritten.")

        if skill_name in self.skills:
            info = f"Skill '{skill_name}' already exists."
            logger.write(info)
            return True, info

        try:
            validation_namespace = {"subtask": subtask}
            exec(skill_code, validation_namespace)
            skill = validation_namespace[skill_name]
        except:
            info = "The skill code is invalid."
            logger.error(info)
            return False, info

        docstring_ok, docstring_info = check_docstring(skill)
        if not docstring_ok:
            logger.error(docstring_info)
            return False, docstring_info

        skill_code_base64 = base64.b64encode(skill_code.encode('utf-8')).decode('utf-8')
        skill_ins = Skill(skill_name,
                          skill,
                          self.get_embedding(skill_name, inspect.getdoc(skill)),
                          skill_code,
                          skill_code_base64)

        self.skills[skill_name] = skill_ins
        self.recent_skills.append(skill_name)

        info = f"Skill '{skill_name}' has been registered."
        logger.write(info)
        return True, info


    def _split_top_level_functions(self, code: str) -> List[Tuple[str, str]]:
        """Return each top-level function definition in code with its isolated source."""
        tree = ast.parse(code)
        lines = code.splitlines()
        functions = []
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                start_line = node.lineno
                if node.decorator_list:
                    start_line = min(decorator.lineno for decorator in node.decorator_list)
                segment = "\n".join(lines[start_line - 1:node.end_lineno])
                if segment:
                    functions.append((node.name, segment))
        return functions


    def register_program_from_code(self, skill_code: str, overwrite = True) -> Tuple[bool, str]:
        """Register every top-level function in a generated Program block as a skill.

        Registration is all-or-nothing: the entry skill resolves its sibling helpers through
        the shared execution namespace, which only contains *registered* skills. Leaving the
        entry skill registered while a helper failed validation would make the entry skill
        raise NameError at call time, so on any failure we delete the skills this call already
        added and report the failure.
        """
        try:
            functions = self._split_top_level_functions(skill_code)
        except SyntaxError:
            return self.register_skill_from_code(skill_code, overwrite=overwrite)

        if len(functions) <= 1:
            return self.register_skill_from_code(skill_code, overwrite=overwrite)

        added = []
        for _name, source in functions:
            before = set(self.skills)
            ok, info = self.register_skill_from_code(source, overwrite=overwrite)
            if not ok:
                for skill_name in added:
                    self.delete_skill(skill_name)
                return False, info
            added.extend(set(self.skills) - before)
        return True, f"registered {len(functions)} functions"


    def delete_skill(self, skill_name: str) -> None:

        try:
            skill_name, _ = self.extract_function_info(skill_name)
        except:
            skill_name = skill_name

        if skill_name in self.skills:
            del self.skills[skill_name]
        if skill_name in self.recent_skills:
            position = self.recent_skills.index(skill_name)
            self.recent_skills.pop(position)


    def retrieve_skills(self, query_task: str, skill_num: int, screen_type: str) -> List[str]:
        skill_num = min(skill_num, len(self.skills))
        target_skills = [skill for skill in self.recent_skills]

        task_emb = np.array(self.embedding_provider.embed_query(query_task))

        sorted_skills = sorted(self.skills.items(), key=lambda x: -np.dot(x[1].skill_embedding, task_emb))

        for skill in sorted_skills:

            skill_name, skill = skill

            if len(target_skills) >= skill_num:
                break
            else:
                if skill_name not in target_skills:
                    target_skills.append(skill_name)

        self.recent_skills = []

        # Add required skills based on screen type
        if screen_type == constants.GENERAL_GAME_INTERFACE:
            target_skills += [skill for skill in self.skill_names_movement]
        elif screen_type == constants.TRADE_INTERFACE or screen_type == constants.SATCHEL_INTERFACE:
            target_skills += [skill for skill in self.skill_names_trade]
        elif screen_type == constants.MAP_INTERFACE:
            target_skills += [skill for skill in self.skill_names_map]

        return target_skills


    def register_available_skills(self, candidates:List[str]) -> None:
        for skill_key in candidates:
            if skill_key not in self.skills:
                logger.error(f"Skill '{skill_key}' does not exist.")

        for skill_key in list(self.skills.keys()):
            if skill_key not in candidates:
                del self.skills[skill_key]


    def get_all_skills(self) -> List[str]:
        return list(self.skills.keys())


    def convert_str_to_func(self, skill_name, skill_local):
        exec(skill_local[skill_name].skill_code)
        skill = eval(skill_name)
        return skill


    def store_skills_to_file(self,
                             file_path: str,
                             skills: Dict[str, Skill]) -> None:
        serialized_skills = serialize_skills(skills)
        save_json(file_path, serialized_skills, indent=4)
