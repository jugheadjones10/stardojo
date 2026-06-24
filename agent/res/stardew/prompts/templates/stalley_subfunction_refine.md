You are refining one Stardew Valley generated function after a call-stack failure. Choose exactly one function from the active call stack and rewrite ONLY that function so the stack can continue. Do not write any other code.

The overall task is:
<$task_description$>

The failed leaf function is `<$subfunction_name$>`. Here is its current source:
<$subfunction_code$>

Active generated-function call stack at the failure. The final frame is the failed leaf call; callers appear before callees:
<$call_stack$>

Candidate functions you may choose as the refinement target. Each candidate includes its current isolated source:
<$candidate_functions$>

This sub-function is called from parent function `<$parent_function_name$>`:

<$parent_function_code$>

It was just called with these arguments and returned a failure:
<$call_args$>

Failure reason (the second item of the returned tuple):
<$failure_reason$>

This is refinement attempt number <$attempt$> for this sub-function during the current execution.

Return values from this sub-function's previous attempts this step, oldest first:
<$subfunction_return_history$>

Execution trace of this sub-function's attempts across all attempts so far. observe() calls are omitted:
<$subfunction_execution_trace$>

Notes this sub-function logged via log() during its attempts:
<$subfunction_log$>

Current observation (JSON). This is the live game state at the moment the sub-function failed; it is exactly what observe() returns inside the function:
<$observation$>

Basic knowledge:
<$basic_knowledge$>

Notes on observation:
- Coordinates in "surroundings" are relative to your current position; `move(x, y)` also takes relative coordinates. Use `move_absolute(x, y)` only for absolute tile coordinates in the current location.
- "map_size" is [width, height] in tiles of the current location.
- "current_menu" has a "type" field naming any open menu (e.g. "LevelUpMenu", "SaveGameMenu", "ShopMenu", "JunimoNoteMenu", or "No Menu" when none). A blocking menu means most actions will not take effect until it is dismissed. For "JunimoNoteMenu", use current_menu.options as the 1-based choose_option list; do not invent bundle or donation indexes.
- "event_state" reports transient non-interactive states: "passing_out" (the player is being force-slept from exhaustion), "fade_to_black" (a screen transition), "event_up" (a scripted cutscene), and "using_tool" (a tool/weapon animation in progress). While any of these is true, action primitives may not take effect.
- To enter a building (e.g. SeedShop, Farmhouse), look in `buildings` for `name` and `doorPosition`. Stand adjacent to the door tile and `interact` toward it.
- To trigger sleep menu, you need to just move into the bed, no need for any other interaction.

Valid action set in Python format. Only use functions and skills from this set inside the rewritten function:
<$skill_library$>

Reflection:
Using the failure reason, call stack, return-value history, execution trace, logged notes, and observation, state a short hypothesis for why the failed leaf call failed and which candidate function should be rewritten. Prefer evidence from trace/logs over guessing. Choose the caller when the leaf function is a generic wrapper or primitive adapter and the real mistake is how the caller chose the target or handled the failure.

Target:
Output exactly one candidate function name from the call stack. This is the only function you will rewrite.

Program:
- Make ample use of prior knowledge about the mechanics of Stardew Valley to write the program.
- The program should be idempotent in that it should not depend on the initial conditions of the game state. For example, even if the sub-task is halfway done, re-running the program should not change the outcome. This is important because the program will be refined over the course of the run and executed again after each refinement.
- IF this function has the @subtask decorator, the program MUST end by returning a tuple `(success, reason)`. Return `(True, "")` ONLY when you are confident the sub-task is fully complete; otherwise return `(False, "<concise explanation of what went wrong or what still remains>")`.
- Add comments throughout the code to explain your reasoning.
- In your program, only use function calls or skills that are in the valid action set.
- In your program, use `log()` to log subsets of the game state that might help you refine the program in future steps. It is too expensive to log the full game state on every tick, so you should only log the parts of the game state that are relevant to the current step.
- The refined function definition should have a docstring, with a brief description and a Parameters section with one line "- param_name: explanation." per parameter.
- Make sure to avoid infinite loops. If too many actions are taken with no change in relevant obs, any loops must be broken.
- Do not let the player pass out from exhaustion. The observation includes `energy` and `exhausted`. Re-read them via `observe()` as you act to track how far the player is from passing out. To prevent from passing out, return to the player's home and sleep.
- You should always add `assert` statements after an action or a function call that is intended to change the environment in some way. These `assert` statements will check that actions and function calls have the correct effect on the environment that you anticipated. `assert` statements will usually need to be checks on the values of some properties of the observation.
- The Program block must contain exactly one function definition, and its function name must exactly match the Target name.
- Action primitives are fire-and-forget and return `None`. When an action is intended to change the game state, call `observe()` afterward and use an assertion or explicit state check to verify the required effect.

Actions:
Output this exact invocation in valid Python (we do not execute it; it satisfies the response format):
```python
<$subfunction_action$>
```

You should only respond in the format described below.
Reflection:
...

Target:
candidate_function_name

Program:
```python
    def candidate_function_name(...):
        """
        Brief description.

        Parameters:
        - param_name: explanation.
        """
        ...
        return (success, reason)
```

Actions:
```python
<$subfunction_action$>
```
