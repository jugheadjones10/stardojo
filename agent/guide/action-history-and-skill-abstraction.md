# Action history → higher-level skill abstraction

> An agent-capability change (not part of the Log Viewer build). We give the Stalley planner a
> rolling **history of what it actually did** in previous steps, and we prompt it to use that
> history to notice repetition and *raise its level of abstraction* — composing recurring
> low-level skill sequences into new, reusable, higher-level skills, informed by Stardew Valley
> domain knowledge.
>
> Placement note: dropped in `agent/guide/` because it concerns the agent, not the viewer. Move
> it next to `viewer/guide/*` if you'd rather keep all design docs together.

## Objective

Today the planner is effectively **memoryless across steps** for everything except the single
last action. Each step it re-derives intent from the screenshot + world state alone. That makes
it prone to re-emitting the same low-level sequence over and over (e.g. `move(...)` →
`use(direction=...)` to clear one weed) instead of noticing the pattern and minting a
higher-level skill (e.g. `clear_all_weeds_in_row(...)`).

We want two things:

1. **Feed a rolling action history into the prompt** — a compact, per-step record of the actions
   taken and any skill created, oldest-first, bounded to the last *N* steps.
2. **Prompt for abstraction** — explicitly ask the model to scan that history for repeated /
   predictable patterns and, when it finds one, create a higher-level skill that composes the
   existing ones, using its knowledge of Stardew Valley to generalize it.

This is additive and self-contained: history lives in memory on the agent for the duration of a
run, and the prompt change degrades gracefully (the history block simply doesn't render until
there's history to show).

## Background: what exists today

### The agent persists across the whole run

`StarDojoLLM` is constructed with a single long-lived agent, so any state we put on the agent
survives across every `run_planning` call:

```426:439:env/llm_env.py
    react_agent = StalleyAgent(
        llm_provider_config_path=llm_config_path,
        embed_provider_config_path=embed_config_path,
        task_description=task.llm_description,
    )
    atexit.register(exit_cleanup, react_agent)

    stardojo_env = StarDojoLLM(
        ...
        agent=react_agent,
```

### `run_planning` already computes everything a history entry needs

At the end of the step it holds the parsed reasoning, the generated program, and the executed
actions — we just don't keep them around:

```225:249:agent/stardojo/stardojo_stalley_agent.py
        program = self._normalize_program(processed_response.get("program", ""))
        if program:
            register_success, register_info = self.gm.add_new_skill(skill_code=program)
            if not register_success:
                logger.warn(f"Generated skill registration failed: {register_info}")
            else:
                self._refresh_skill_library()

        skill_steps = processed_response.get("actions", [])
        ...
        action_planning_reasoning = processed_response.get("reasoning", "")
        ...
        self._log_planning(step_num, obs, message_prompts, response,
                           action_planning_reasoning, program, skill_steps)

        return skill_steps
```

### The prompt only ever shows the *single* last action

`template_params` hardcodes the history-ish fields to empty strings; only `<$action$>` gets a
real value (via `obs["action"]`, the env's `last_action`). There is no cumulative history:

```190:206:agent/stardojo/stardojo_stalley_agent.py
        template_params = {
            "task_description": self.task_description,
            "skill_library": self.skill_library,
            "exec_info": {"errors": False, "errors_info": ""},
            "action": "",
            "action_planning_reasoning": "",
            "self_reflection_reasoning": "",
            "summarization": "",
            "subtask_description": "",
            "subtask_reasoning": "",
            **processed_params,
            **obs,
        }
```

### Empty placeholders disappear cleanly (so a new one is safe)

The tripartite assembler splits the template into paragraphs and **skips any paragraph whose
placeholder resolves to empty/`None`/`[]`** — and a placeholder name not present in `params`
resolves to `None`, so it's skipped silently (no crash, no stray `<$...$>` text):

```573:582:agent/stardojo/provider/llm/openai.py
                paragraph_input = params.get(placeholder_name, None)
                if paragraph_input is None or paragraph_input == "" or paragraph_input == []:
                    continue
                else:
                    if isinstance(paragraph_input, str):
                        paragraph_content = paragraph.replace(placeholder, paragraph_input)
                        user_messages_part1_contents.append(paragraph_content)
```

Two consequences we rely on:

- Pass `action_history` as a **list of dicts**. The assembler `json.dumps`'s lists/dicts into the
  prompt, and that's a feature here: the viewer's `Transcript` already detects embedded JSON and
  renders it as a collapsible tree — exactly how it treats `skill_library` (the "Valid action
  set"), which is *also* passed as a list. So the history shows up nicely structured in the
  viewer, and stays unambiguous for the model. An **empty list** (`[]`) → the whole "History of
  recent steps:" paragraph is dropped, which is what we want at step 0.
- Pass a real `list`, not the `deque`. The assembler branches on `isinstance(..., list)`; a
  `deque` fails that check and hits the `raise ValueError`. Use `list(self.history)`.
- Keep the heading and the placeholder in the **same paragraph** (no blank line between them) so
  the heading drops together with the empty value.

---

## Edit 1 — keep a rolling history on the agent

File: [`agent/stardojo/stardojo_stalley_agent.py`](../stardojo/stardojo_stalley_agent.py)

**(a) Initialize the store.** A bounded `deque` caps token cost automatically — older steps fall
off the left as new ones arrive. Add `from collections import deque` to the imports, then in
`__init__` (anywhere after `config.set_logger_dirs()`):

```python
        # Rolling per-step history fed back into the planner prompt. Bounded so the prompt
        # can't grow without limit over a long run. Lives only for this run.
        self.history_max_steps = getattr(config, "action_history_max_steps", 20)
        self.history = deque(maxlen=self.history_max_steps)
```

> `getattr(config, ...)` lets you later promote `action_history_max_steps` into the config files
> without touching this line; until then it defaults to 20.

**(b) Record one compact entry per step.** Add a helper:

```python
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
```

**(c) Expose the history as a JSON-serializable list** (oldest first). We return a plain `list`
(not the `deque`) so the assembler will `json.dumps` it and the viewer renders it as a tree.
Drop keys that are empty so each entry stays terse:

```python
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
```

**(d) Capture the created skill's name and append the entry.** The registry can already turn the
program code into its function name; reuse it. Update the `program` branch and add the
`_record_history` call right before the existing `_log_planning` / `return`:

```python
        created_skill = None
        program = self._normalize_program(processed_response.get("program", ""))
        if program:
            register_success, register_info = self.gm.add_new_skill(skill_code=program)
            if not register_success:
                logger.warn(f"Generated skill registration failed: {register_info}")
            else:
                created_skill, _ = self.skill_registry.convert_code_to_skill_info(program)
                self._refresh_skill_library()
        ...
        action_planning_reasoning = processed_response.get("reasoning", "")
        ...
        self._record_history(step_num, action_planning_reasoning, created_skill, skill_steps)
        self._log_planning(step_num, obs, message_prompts, response,
                           action_planning_reasoning, program, skill_steps)
        return skill_steps
```

> Append **after** parsing so the entry reflects what actually ran this step, and record the
> *registered* skill name (post-`lower_func_name`, post-`_generated` suffixing) rather than
> re-parsing the raw code — `convert_code_to_skill_info` is the same parser the registry uses.

---

## Edit 2 — feed the history into the prompt params

File: [`agent/stardojo/stardojo_stalley_agent.py`](../stardojo/stardojo_stalley_agent.py)

Add one key to `template_params` in `run_planning`. Put it **before** `**obs` (obs has no such
key, but this makes intent explicit), and build it from the history captured on *previous* steps:

```python
        template_params = {
            "task_description": self.task_description,
            "skill_library": self.skill_library,
            "action_history": self._action_history_payload(),   # <- new (list[dict])
            "exec_info": {"errors": False, "errors_info": ""},
            "action": "",
            ...
            **processed_params,
            **obs,
        }
```

At step 0 `self.history` is empty → `_action_history_payload()` returns `[]` → the history
paragraph is dropped by the assembler. From step 1 on, it carries the prior steps, and the
viewer renders the JSON as a collapsible tree (same as the action set).

---

## Edit 3 — prompt the model to use history and abstract

File: [`agent/res/stardew/prompts/templates/action_planning_open.prompt`](../res/stardew/prompts/templates/action_planning_open.prompt)

**(a) Add the history block.** Insert it in the context section, just before
`Valid action set in Python format...` (keep heading + placeholder on adjacent lines, with a
blank line before and after so it's its own paragraph):

```
History of recent steps (oldest first) - the actions you took and any skills you created:
<$action_history$>
```

**(b) Add a reasoning question.** Append to the numbered Reasoning list (it becomes the new last
question, which the template already says must be answered):

```
    8. Review the history of recent steps. Are you repeating the same or very similar sequence of low-level actions across steps, or doing something a single higher-level skill could capture in one call? Use your knowledge of Stardew Valley to judge whether a more abstract, reusable skill would let you accomplish more per step. If so, propose creating that higher-level skill in Program.
```

**(c) Add a program rule.** Append to the numbered Program rules:

```
    11. Use the history of recent steps to raise your level of abstraction over time. When the history shows a repeated or predictable pattern of lower-level skill calls, prefer composing them into a new, higher-level skill (built only from skills in the valid action set) instead of re-emitting the same low-level sequence again. Draw on your knowledge of Stardew Valley to generalize the new skill - parameterize things like the tool, crop, direction, tile offset, or repeat count - so it is reusable in future steps and across similar situations.
```

> These reinforce, rather than fight, the existing "programs should be as general as possible"
> framing and rule 8 ("don't duplicate an existing skill"). The new angle is *temporal*: look
> across steps, not just at the current frame.

---

## Verify it works

Run a short, repetitive task (the weed-clearing one is ideal — it's the pattern we want
abstracted):

```bash
cd env
uv run llm_env.py --new_game --llm_config_path ../agent/conf/openrouter_config.json --embed_config_path ../agent/conf/openrouter_config.json --task_name "farming_lite" --task_id 1
```

Then inspect the prompt that was actually sent on a later step. `planning.jsonl` stores the
assembled `messages` (text only), so the history shows up there:

```bash
RUN=$(ls -td agent/runs/*/ | head -1)
# The user message of a mid/late step should contain the history block:
python3 - "$RUN/planning.jsonl" <<'PY'
import json, sys
lines = open(sys.argv[1]).read().splitlines()
rec = json.loads(lines[-1])                       # last step
text = " ".join(p.get("text","") for m in rec["messages"]
                 for p in (m["content"] if isinstance(m["content"], list) else []))
i = text.find("History of recent steps")
print(text[i:i+800] if i >= 0 else "NO HISTORY BLOCK")
PY
```

Checks:

- **Step 0 has no history block**; later steps do, carrying a JSON array of prior steps
  oldest-first (rendered as a collapsible tree in the viewer).
- **Entries match reality** — each entry's `actions` equals that step's executed calls, and a
  step that generated a skill carries a `created_skill` field.
- **Bounded** — with `history_max_steps=20`, a long run never shows more than 20 entries.
- **Behavioral signal (the real goal):** on repetitive tasks you should see the model, after a
  few identical low-level steps, emit a `Program` that composes them into one higher-level skill,
  then call that skill — instead of repeating the raw sequence. Cross-check `program` /
  `created_skill` across consecutive `planning.jsonl` lines.

---

## Gotchas & notes

- **History is per-run, in memory.** A new run = a fresh agent = empty history. That's intended;
  it isn't persisted to disk (though `planning.jsonl` already records the same raw material if
  you ever want to reconstruct it).
- **Token cost grows with `history_max_steps`.** As JSON, each entry also repeats its keys
  (`step_num`, `actions`, ...), so it's a little heavier than prose — keep keys short, omit empty
  ones (Edit 1c does), keep `intent` truncated, and don't dump full reasoning. The `maxlen` bound
  is still the main cost lever.
- **Pass `list(self.history)`, not the `deque` or a string.** The assembler `json.dumps`'s lists
  (which the viewer renders as a tree) but rejects a non-`list` like `deque` with a `ValueError`.
  `_action_history_payload` returns a fresh `list`; an empty one drops the paragraph.
- **Don't double-count the last action.** `<$action$>` still shows the single previous action;
  the history block is the cumulative view. Keeping both is harmless, but if it feels redundant
  you can drop the `Last executed action:` paragraph from the template once history lands.
- **Abstraction is a request, not a guarantee.** The prompt nudges the model; pair this with the
  docstring-enforcement fix in `register_skill_from_code` so any higher-level skill it does
  create actually registers (and shows up in the action set) instead of silently becoming `null`.
- **One placeholder per paragraph.** The tripartite assembler only substitutes the first
  `<$...$>` it finds in a paragraph — keep the history heading + placeholder as their own
  two-line paragraph.

---

## Done when

- [ ] `StalleyAgent` keeps a bounded `self.history` and appends one compact entry per step
      (intent gist, executed actions, created-skill name).
- [ ] `run_planning` passes `action_history` (a formatted string) into `template_params`.
- [ ] The prompt template renders a "History of recent steps" block when history exists, and
      includes the new reasoning question + program rule about abstraction.
- [ ] A real run shows the history block growing (bounded) across steps, and on a repetitive
      task the model composes a recurring low-level pattern into a new higher-level skill.
