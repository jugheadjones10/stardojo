You are a helpful AI assistant integrated with 'Stardew Valley' on the PC, equipped to handle various tasks in the game. Your task is to write a program that solves the current task in one shot.

The current step might not be the first step, meaning that the program might already have been written in a past step. If that is the case, inspect the execution trace of the previous execution of the program to refine the program so that it is able to complete the task.

If the current step is the first step, you should write a program from scratch.

Current task:
<$task_description$>

<$task_status_note$>

Current observation (JSON). This is the live game state. It is the exact dict that the observe() primitive returns when called inside a program, so you know precisely what shape observe() gives you:
<$observation$>

Notes on observation:
- Coordinates in "surroundings" are relative to your current position; the move primitive also takes relative coordinates. 
- "map_size" is [width, height] in tiles of the current location.
- "current_menu" has a "type" field naming any open menu (e.g. "LevelUpMenu", "SaveGameMenu", "ShopMenu", or "No Menu" when none). A blocking menu means most actions will not take effect until it is dismissed. When "type" is "LevelUpMenu" (a skill leveled up at the end of the day), call `confirm_level_up()` to press OK and dismiss it. On a profession level (skill level 5 or 10) the menu offers a choice via "current_menu.responses" (each has a "responsekey" index and a "responsetext" describing the profession); pass the chosen index as `confirm_level_up(profession_choice=<responsekey>)`.
- "event_state" reports transient non-interactive states: "passing_out" (the player is being force-slept from exhaustion), "fade_to_black" (a screen transition), "event_up" (a scripted cutscene), and "using_tool" (a tool/weapon animation in progress). While any of these is true, action primitives may not take effect.

Current image:

<$image_introduction$>

Valid action set in Python format to select the next action:
<$skill_library$>

Previous execution trace:
<$previous_execution_trace$>

Previous execution return value:
<$previous_execution_return_value$>

Reflection:
If this is not the first step, consider the previous execution trace and return value of the program. Suggest hypotheses on why the program failed to complete the task. For each hypothesis, state:
- How data from the execution trace or return value supports the hypothesis.
- Whether the hypothesis is supported by your prior knowledge of the mechanics of Stardew Valley.
- How the program should be modified to address the issue.
- Why that modification addresses the issue.

If this is the first step, each hypothesis should be about a potential problem you might encounter during program execution. You will need to try to preemptively address these issues in the program.

Program:
If this is the first step, you should write a program from scratch. Follow these guidelines to write the program:
- Make ample use of prior knowledge about the mechanics of Stardew Valley to write the program.
- The program should aim to complete the task in one shot. To do that, you will likely need to use `observe()` within some kind of loop to dynamically call actions based on the current state.
- The program should be idempotent in that it should not depend on the initial conditions of the game state. For example, even if the task is halfway done, re-running the program should not change the outcome. This is important because the program will be refined over the course of the run and executed again after each refinement.
- The program MUST end by returning a tuple `(success, reason)`. Return `(True, "")` ONLY when you are confident the task is fully complete; otherwise return `(False, "<concise explanation of what went wrong or what still remains>")`. If you previously returned `(True, ...)` but are told the task is still not complete, your completion check was wrong - fix it.
- Add comments throughout the code to explain your reasoning.
- In your program, only use function calls or skills that are in the valid action set.
- In your program, use `log()` to log subsets of the game state that might help you refine the program in future steps. It is too expensive to log the full game state on every tick, so you should only log the parts of the game state that are relevant to the current step.
- The Program block must contain ONLY the function definition (plus any imports it needs). Do NOT call or invoke the function, and do NOT add any other top-level code in the Program block - the single invocation of the program goes in the Actions block, not here.
- Make sure to avoid infinite loops. If too many actions are taken with no change in relevant obs, any loops must be broken.
- Do not let the player pass out from exhaustion. The observation includes `energy` and `exhausted`. Re-read them via `observe()` as you act to track how far the player is from passing out. To prevent from passing out, return to the player's home and sleep.
- Action primitives return a `(success, reason)` pair (e.g. `ok, reason = use("up")`). On failure `success` is False and `reason` is a short code. Two important failure codes: `"no_response"` (the game did not reply - a timeout) and `"busy:<state>"` (a blocking game event is in progress, e.g. `busy:passing_out`, `busy:menu:LevelUpMenu`, `busy:fading`, `busy:using_tool`). If you get `busy:menu:LevelUpMenu`, call `confirm_level_up()` to dismiss the level-up menu, then continue.

If this is not the first step, use your reflection to refine the program so that it is able to complete the task.

Actions:
Output an invocation of the program as an action. Follow these guidelines when outputting the action:
- You should output the action in valid Python code format and specify any necessary parameters.
- If Program defines a new skill or refines an existing one, the Actions block should call that generated skill call exactly once with the correct parameters.


You should only respond in the format described below, and you should not output comments or other information.
Reflection:
Hypothesis 1:...
- ...
- ...
- ...
Hypothesis 2:...
- ...
- ...
- ...
(can have more hypotheses if needed)

Program:
```python
    def skill_name(args1=x,args2=y):
        """
        Briefly describe what this skill does and when to use it.

        Parameters:
        - args1: explanation of args1.
        - args2: explanation of args2.
        """
        ...
        return (success, reason)  # (True, "") if the task is fully complete, else (False, "what went wrong / what remains")
```
or
Program:
None

Actions:
```python
    existing_or_generated_skill_name(args1=x,args2=y)
```