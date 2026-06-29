# Plan: program return-value history + completion-mismatch feedback

## Goal

Give the planner a memory of **what its own programs reported as their outcome**, and use
it to correct the model when its self-assessment disagrees with the ground-truth task
checker.

Standardize the contract for a generated program's **return value** to a simple tuple:

```python
return (success: bool, reason: str)
```

- `(True, "")` — from the program's point of view, the task is **complete**.
- `(False, "<what went wrong / what remains>")` — the program did **not** finish; `reason`
  explains why, in the model's own words.

Each step's result is persisted to a per-run sidecar (`program_results.jsonl`)
and the history is fed back into the planner prompt on subsequent steps — the same
loop-closing pattern as `program_log.jsonl` (see `docs/log-primitive-plan.md`).

The novel piece is **mismatch handling**. The env already computes the authoritative
verdict every step via `task.evaluate(...)['completed']`. When a program returns
`success=True` but the checker reports the task is **not** complete, the program judged
wrong. We surface a pointed directive into the next prompt — roughly *"you claimed the task
was done, but it is not; refine the program to actually complete it (and reconsider how you
decide it's finished)."*

## Why this is the right shape

Two independent signals exist at the end of every `step()` and today **both are dropped**
before the next planning call:

1. **The program's own verdict.** `execute_skill` returns the program's value as
   `skill_response`, but `execute_actions` only uses it when `is_game is False` (the offline
   harness) and never stores it in `exec_info`:

   ```182:189:agent/stardojo/gameio/game_manager.py
                   skill_response = self.skill_registry.execute_skill(skill_name=skill_name, skill_params=skill_params, executer = executer)

                   if config.is_game is False:
                       skill = skill + " # " + f"""{str(skill_response)}""" if skill_response else skill

                   exec_info[constants.EXECUTED_SKILLS].append(skill)
                   exec_info[constants.LAST_SKILL] = skill
   ```

2. **The ground-truth checker.** `step()` computes it inline and returns it as `terminated`,
   but nothing records or feeds it back:

   ```352:352:env/llm_env.py
        return self.obs, 0, self.task.evaluate(self.obs, self.task_proxy)['completed'], False, info
   ```

And the next planning call hardcodes the only execution-feedback slot to empty, so even if
we populated `exec_info` it would be ignored:

```279:289:agent/stardojo/stardojo_stalley_agent.py
            "exec_info": {
                "errors": False,
                "errors_info": ""
            },
```

The prompt already *promises* this feedback exists ("this text will be fed back to you to
help you refine the program") but no wiring delivers it. This plan delivers it as
structured data plus a derived directive, rather than an unparsed free string.

## Design

### 1. The return contract

The template instructs the model to end every program with:

```python
return (success: bool, reason: str)
```

We **trust** that contract — no shape coercion, no normalizer. The model is capable of
following a two-element return, and the template makes it explicit (§6). The only two cases
we handle beyond a plain unpack are *structural*, not format-distrust:

- **The program raised** — there is no return value at all. The existing `exec_info[ERRORS]`
  / `ERRORS_INFO` already captures this; we record it as `(False, errors_info)` so execution
  errors finally reach the model.
- **No program ran** (nop / empty actions) — there is nothing to record; we skip.

### 2. Capture the return value

In `execute_actions`, store the **last** skill's response on `exec_info`, regardless of
`is_game`:

```python
# inside the per-skill loop, after execute_skill:
exec_info[constants.LAST_RESULT] = skill_response   # last action wins
```

- Add `LAST_RESULT = "last_result"` to `agent/stardojo/constants.py` (next to the other
  `exec_info` keys).
- "Last action wins" is intentional: when the model emits
  `[optional_setup(), task_skill()]`, the task-completing skill is last, so its return is
  the step's verdict. Documented limitation; revisit only if multi-result steps appear.

### 3. Record the result + the checker verdict (env side)

`step()` is the only place that holds **both** signals. Compute the checker verdict once
into a variable (instead of inline in the `return`), unpack the trusted tuple, and hand both
to the agent's writer:

```python
# replace the inline evaluate in the return with:
completed = self.task.evaluate(self.obs, self.task_proxy)['completed']

if exec_info.get(constants.ERRORS):
    self.agent._record_program_result(
        step_num, success=False, reason=exec_info.get(constants.ERRORS_INFO, ""),
        task_completed=completed,
    )
elif exec_info.get(constants.LAST_RESULT) is not None:
    success, reason = exec_info[constants.LAST_RESULT]      # trust the (bool, str) contract
    self.agent._record_program_result(
        step_num, success=success, reason=reason, task_completed=completed,
    )

return self.obs, 0, completed, False, info
```

Notes:
- A program that **raised** becomes an explicit `(False, traceback)` — the model finally
  sees execution errors it never got before.
- `step_num` here is the planning step whose program just ran (already captured as
  `step_num = self.step_num` earlier in `step()`), keeping attribution consistent with
  `planning.jsonl`/`program_log.jsonl`.

### 4. Writer + readers (agent side), mirroring `program_log`

Add to `StalleyAgent`, next to `_record_program_log` / `_program_log_payload`:

```python
def _record_program_result(self, step_num, success, reason, task_completed):
    """Persist one program outcome to runs/<run_id>/program_results.jsonl.

    success/reason: the program's returned (bool, str). task_completed: the authoritative
    checker verdict for this step. 'mismatch' is the actionable case: the program claimed
    success but the task is not done. Best-effort (via _append_jsonl); must never crash a run.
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
    """All program_results.jsonl records for this run, oldest first, for the prompt.
    Best-effort: a missing/half-written file yields [] (the paragraph is then dropped)."""
    path = os.path.join(config.work_dir, "program_results.jsonl")
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
    except FileNotFoundError:
        return []
    except Exception as e:
        logger.warn(f"reading program_results failed: {e}")
    return out


def _task_status_note(self):
    """Derive the corrective directive from the MOST RECENT result.

    Returns "" (paragraph dropped by the renderer) unless the last program claimed success
    while the checker reported the task incomplete."""
    results = self._program_results_payload()
    if not results:
        return ""
    last = results[-1]
    if last.get("mismatch"):
        return (
            "IMPORTANT: your previous program returned success=True, but the automated task "
            "checker reports the task is NOT yet complete. Your completion judgment was wrong. "
            "Refine the program to actually finish the task, and reconsider the condition you "
            "use to decide the task is done (it is currently too optimistic)."
        )
    return ""
```

File-as-channel is deliberate, exactly as in the `log()` plan: the result is written from
the **env** side (`step`) and read on the **agent** side (`run_planning`); they already
coordinate only through `config.work_dir`.

### 5. Feed both into the planner inputs

In `run_planning`'s `template_params`, add two keys next to `program_log`:

```python
            "action_history": self._action_history_payload(),
            "program_log": self._program_log_payload(),
            "program_results": self._program_results_payload(),
            "task_status_note": self._task_status_note(),
```

We leave the static `exec_info` stub untouched (same call as the `log()` plan): the real
execution signal now flows through `program_results` + `task_status_note`.

### 6. Template changes (`action_planning_open*.md`)

Apply to all live planning templates (`action_planning_open.md`,
`action_planning_open_one_shot.md`, `action_planning_open_clear_farm.md`) so behavior is
consistent whichever one a run selects. The renderer drops any paragraph whose placeholder
resolves to `None`/`""`/`[]`, so empty values cost nothing.

**(a) Results history paragraph** (near `<$program_log$>`):

```
Outcomes your programs reported (oldest first) — each is (success, reason) plus the automated checker's verdict for that step:
<$program_results$>
```

**(b) Corrective directive paragraph** (place it prominently, e.g. just under the task /
observation block so it isn't buried):

```
<$task_status_note$>
```

**(c) Rewrite the return-contract guidance.** Replace the current free-text promise:

```36:36:agent/res/stardew/prompts/templates/action_planning_open_clear_farm.md
- It should have safeguards so that failure to achieve the task will always return some kind of explanatory text explaining what went wrong. This text will be fed back to you to help you refine the program.
```

with the tuple contract:

> - Your program MUST end by returning a tuple `(success, reason)`. Return `(True, "")`
>   **only** when you are confident the task is fully complete. Otherwise return
>   `(False, "<concise explanation of what went wrong or what still remains>")`. This tuple
>   is recorded and fed back to you on later steps under "Outcomes your programs reported".
>   If you previously returned `(True, ...)` but are told the task is still not complete,
>   your completion check was wrong — fix it.

## Behavioral / edge cases

- **Loop interaction.** The run loop continues `while not terminated` and `terminated` is
  the checker verdict (`env/llm_env.py` run loop). So `(True, …)` + checker-incomplete
  rolls naturally into another planning step, where `task_status_note` is shown. `(True, …)`
  + checker-complete ends the run before any note is needed. No special control flow.
- **We trust the `(bool, str)` contract.** No normalizer. If a program returns a
  malformed value (wrong arity / not a tuple), the unpack `success, reason = ...` in `step()`
  raises — but `step()` already wraps planning/execution and must not crash the run, so the
  unpack should sit inside the same best-effort guard as the writer (a failed unpack → log a
  warning, record nothing for that step). We accept the model occasionally costs us one
  unrecorded step rather than carrying coercion logic for a contract we expect it to follow.
- **Exceptions become visible.** A raised program is recorded as `(False, traceback)` —
  strictly more signal than today (where it only set the ignored `exec_info`).
- **Repeated mismatches / thrashing.** The directive fires every step until the program
  stops over-claiming or the checker passes; with `max_turn_count` this is bounded but can
  burn steps. Optional escalation (open question): after *K* consecutive `mismatch` records,
  strengthen the directive or force a strategy change. The `mismatch` flag in each record
  makes the streak trivial to count later without schema changes.
- **Determinism / hashes.** `program_results` and `task_status_note` are planner *inputs*,
  so they participate in `render_hash` and are snapshotted in `observations.jsonl`'s stored
  `params` — re-rendering a historical step for the viewer reproduces them, like
  `program_log`.
- **Prompt growth.** Records are tiny (a bool, a short reason, a verdict). Full history is
  fine; if needed, cap `_program_results_payload` to the last *K* (the file stays the full
  source of truth).
- **Nop / no actions.** No `LAST_RESULT`, no exception → nothing recorded for that step.

## Test plan

1. **Capture (unit):** `execute_actions` over a fake registry whose skill returns
   `(False, "blocked")` sets `exec_info["last_result"] == (False, "blocked")`, for both
   `is_game` True and False.
2. **Writer/readers (unit, extend `specs/stalley_agent_planning_test.py`):**
   `_record_program_result(step, True, "", task_completed=False)` writes one line with
   `success`/`reason`/`task_completed`/`mismatch=True`; `_program_results_payload`
   round-trips order; missing file → `[]`.
3. **Mismatch directive (unit):** last record `success=True, task_completed=False` ⇒
   `_task_status_note()` returns the directive; `success=True, task_completed=True` ⇒ `""`;
   `success=False, …` ⇒ `""`; empty history ⇒ `""`.
4. **run_planning wiring (unit):** `template_params` includes `program_results` and
   `task_status_note`; with a mismatch present, the rendered prompt contains the directive;
   without one, the `<$task_status_note$>` paragraph is absent.
5. **step recording (unit, with fakes):** drive `StarDojoLLM.step` with a stub agent +
   stub `task.evaluate` returning `completed=False` and an `exec_info` whose `last_result`
   is `(True, "")`; assert a `program_results.jsonl` record with `mismatch=True`.
6. **Integration (manual):** run `clear_all_debris_in_farm`; have the program return
   `(True, "")` while debris remains; confirm the next step's prompt shows the history and
   the corrective directive, and that the model revises its completion check.

## Files touched

- `agent/stardojo/constants.py` — add `LAST_RESULT = "last_result"`.
- `agent/stardojo/gameio/game_manager.py` — store `skill_response` in `exec_info[LAST_RESULT]` (all modes).
- `env/llm_env.py` — `step()`: compute `completed` once, unpack the trusted result (or derive from errors), call `_record_program_result`, return `completed`.
- `agent/stardojo/stardojo_stalley_agent.py` — `_record_program_result`, `_program_results_payload`, `_task_status_note`; add `program_results` + `task_status_note` to `template_params`.
- `agent/res/stardew/prompts/templates/action_planning_open*.md` — results-history paragraph, `<$task_status_note$>` paragraph, rewritten return-contract guidance.
- Test additions to `specs/stalley_agent_planning_test.py` (writer/readers/directive) + a `step`-recording test.

## Open questions for you

- **Verdict source of truth.** Confirm `task.evaluate(self.obs, self.task_proxy)['completed']`
  is the right/only checker to compare against (any per-task quirks where it lags a step
  behind the action that satisfied it?).
- **History scope in prompt.** Feed back the **full** results history (recommended; tiny
  records), or only the latest result + the derived note?
- **Escalation.** Want the *K-consecutive-mismatch* escalation now (stronger directive /
  forced strategy change), or leave it to a follow-up?
- **`reason` on success.** Allow a non-empty `reason` when `success=True` (e.g. a short
  "what I did" summary), or force `""`? (Allowing it is cheap and can aid debugging.)
- **Malformed-return handling.** We trust the contract; a malformed return just costs one
  unrecorded step (guarded so it can't crash `step()`). Acceptable, or do you want it logged
  as an explicit `(False, "program returned a malformed result")` so the model is told?
- **Retire `exec_info` stub?** Leave the hardcoded `{"errors": False, ...}` as-is (this
  plan bypasses it), or remove it once `program_results` is the established channel?
