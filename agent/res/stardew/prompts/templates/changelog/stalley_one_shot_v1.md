# Changelog — stalley_one_shot_v1

Template: `res/stardew/prompts/templates/stalley_one_shot_v1.md`
Selectable name (stem): `stalley_one_shot_v1`

All notable changes to this prompt template. Newest first. See
`./README.md` for the entry format and conventions.

---

## 2026-06-11 — commit `TBD` (untracked at time of writing)

**Change:** Initial one-shot planning template. The model writes a single
program that solves the task in one shot and refines it across steps using the
previous execution trace and return value. Notable design points baked in:
- Structured **Reflection** section: each hypothesis must cite trace/return
  evidence, say whether prior Stardew knowledge supports it, and state the
  modification and why it addresses the issue.
- **Idempotency + `(success, reason)` contract**: the program must not depend on
  initial state and must end by returning `(True, "")` only when fully complete.
- **Observation guidance** for `current_menu` (blocking menus) and
  `event_state` (`passing_out`, `fade_to_black`, `event_up`, `using_tool`).
- **Exhaustion safety**: track `energy`/`exhausted` via `observe()` and sleep at
  home rather than passing out.
- **Action primitive failure codes**: `"no_response"` and `"busy:<state>"`.
- Program/Actions block separation (definition only in Program; single
  invocation in Actions) and explicit infinite-loop guards.

**Rationale:** Establish the one-shot, self-refining paradigm as an alternative
to the multi-module `action_planning_open*` family, with enough structure
(evidence-based reflection, hard completion contract, exhaustion/menu/event
awareness) to converge on long-horizon tasks like clearing the farm.

**Effect:** TBD — baseline; fill in once run results are available.
