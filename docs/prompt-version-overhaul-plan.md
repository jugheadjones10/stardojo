# Overhaul plan: drop the `prompt_versions` registry, use template filenames directly

## Goal

Remove the name→file indirection in `agent/stardojo/planner/prompt_versions.py`. Instead of a
hand-maintained registry that maps a *version name* (`open_v1`) to a *template file*
(`res/stardew/prompts/templates/action_planning_open.md`), identify a prompt by the template's
own filename. The `prompt_version` field recorded in observations/fixtures/trials becomes the
template name itself (e.g. `action_planning_open_one_shot`).

## Why this is safe (and what we give up)

The registry's stated purpose was *immutability*: "to change a prompt, add a new file rather than
editing in place, so a recorded `prompt_version` keeps pointing at exactly the bytes used." But:

- Every record already stores `prompt_hash` (sha256 of the template bytes) and `render_hash`
  (sha256 of the rendered text), and the viewer already computes `render_drift` by comparing the
  recomputed hash to the stored one. **The exact-bytes guarantee lives in the hashes, not in the
  name.**
- So we can let the name == filename and rely on the hashes + drift detection for provenance. The
  one thing we lose: editing a template in place no longer forces a new identifier, so two trials
  with the same `prompt_version` could have been run against different bytes. The `render_drift`
  flag surfaces that, but the convention "rev the filename when you meaningfully change a prompt"
  becomes a soft guideline rather than something the registry enforced.

Decision to confirm with reviewer: we accept the weaker guarantee in exchange for not maintaining
the registry. (If we want it back later, a `*_v2.md` filename convention restores it without code.)

## Bug this also fixes

`env_config_stardew.json` wires the live planner template to
`action_planning_open_clear_farm.md`, but the agent hardcodes
`prompt_version = prompt_versions.DEFAULT_VERSION` (`open_v1` → `action_planning_open.md`). **The
recorded version currently does not match the template actually used.** After this change the
agent will derive the recorded name from the template path it actually loaded, so the two can
never drift apart.

## Key design decisions (please confirm)

1. **Identifier format**: use the filename **stem without `.md`** (e.g.
   `action_planning_open_one_shot`) as the canonical `prompt_version`.
   - Rationale: `trial_id` is `"<model-slug>__<prompt_version>__<short-hash>"` and is also used as
     a filename, so keeping `.md` would embed a dot/extension in trial filenames. Stem is cleaner.
   - Alternative: keep the full `action_planning_open_one_shot.md`. Pick one; the resolver below
     tolerates either by normalizing.
2. **Resolution root**: a single templates dir
   `agent/res/stardew/prompts/templates/`. A name resolves to `<dir>/<name>.md`. No per-name dict.
3. **Safety**: the name now flows in from stored JSON and is turned into a path, so the resolver
   must reject path separators and `..` (path-traversal hardening) before touching disk.
4. **Module name**: rename `prompt_versions.py` → `prompt_templates.py` to reflect the new model
   (optional but recommended). Touches 3 imports. If we'd rather minimize churn, keep the filename
   `prompt_versions.py` and just change its internals + function names.

## New module API (replaces `prompt_versions.py`)

Keep it import-light (stdlib only) so the viewer backend can still use it.

```python
# agent/stardojo/planner/prompt_templates.py  (was prompt_versions.py)
TEMPLATES_DIR = _AGENT_ROOT / "res/stardew/prompts/templates"
DEFAULT_TEMPLATE = "action_planning_open"  # stem

def _safe_name(name: str) -> str:
    """Strip a trailing .md, reject path separators / '..'. Raise on anything unsafe."""

def template_path(name: str) -> Path:        # <dir>/<name>.md, validated
def load_template(name: str) -> str:
def template_hash(name: str) -> str:         # "sha256:" + sha256(bytes), unchanged
def list_templates() -> list[str]:           # scan TEMPLATES_DIR for action_planning_open*.md
```

- Drop `PROMPT_VERSIONS`, `DEFAULT_VERSION`, `list_versions()`.
- `list_templates()` replaces the registry by globbing the dir. Decide a filter: probably only
  `action_planning_open*.md` (the other templates like `success_detection.md` are not planning
  prompts and shouldn't show up as selectable prompt versions).
- `template_hash` / `load_template` keep the same signatures (now keyed by name, not registry key)
  so call sites barely change.

## File-by-file changes

### Agent (live runs)
- `agent/stardojo/stardojo_stalley_agent.py`
  - `__init__`: it already loads `self.template` from
    `config.planner_params["prompt_paths"]["templates"]["action_planning_open"]`. Capture and store
    the resolved name too, e.g. `self.prompt_version = Path(template_path).stem`.
  - `run_planning`: replace
    `prompt_version = prompt_versions.DEFAULT_VERSION` with `prompt_version = self.prompt_version`,
    and `prompt_hash = prompt_versions.template_hash(prompt_version)` with a hash of the *actual*
    template bytes already in `self.template` (e.g. a `hash_text()` helper, or
    `prompt_templates.template_hash(self.prompt_version)`). This removes the config/registry
    mismatch.

### Fixture-eval CLI
- `cli/run_fixture_eval.py`
  - `import prompt_versions` → `prompt_templates`.
  - `--prompts` default `[prompt_templates.DEFAULT_TEMPLATE]`; help text uses
    `list_templates()`.
  - `templates = {v: prompt_templates.load_template(v) ...}` and `hashes = {...}` unchanged in
    shape.
  - `"prompt_path": prompt_versions.PROMPT_VERSIONS.get(version)` →
    `str(prompt_templates.template_path(version))` (or relative).
  - `_trial_id(...)` already interpolates `version` into the id; with stems this stays filename-safe.

### Viewer backend (read + lazy render)
- `viewer/backend/agent_bridge.py`
  - `import prompt_versions` → `prompt_templates`; `DEFAULT_VERSION = prompt_templates.DEFAULT_TEMPLATE`.
  - `render_text_messages`: `prompt_versions.load_template(version)` → `prompt_templates.load_template(version)`.
    Keep the `except KeyError` (now also catch the resolver's `ValueError`/`FileNotFoundError`) →
    return `([], None)` so unknown/legacy names still degrade to "not reconstructable".
- `viewer/backend/parser.py`, `viewer/backend/fixtures.py`, `viewer/backend/fixture_capture.py`:
  no logic change — they pass `prompt_version` through as an opaque string. Just confirm nothing
  imports the dropped symbols.

### Frontend (display only)
- `TrialDetail.tsx`, `TrialsTable.tsx`, `LlmInput.tsx`, `FixtureDetail.tsx`: `prompt_version` is
  rendered as a badge/label string. Longer names (e.g. `action_planning_open_one_shot`) still
  render fine; optionally strip a common `action_planning_` prefix for compactness. No functional
  change.

## Backward compatibility with existing fixtures/trials

Existing records on disk use old names: `open_v1`, `open_one_shot_v3`, `open_clear_farm_v1`
(see `fixtures/.../fixture.json` and `fixtures/.../trials/*.json`). After the registry is gone,
`load_template("open_v1")` would fail and the viewer would show those trials as
"not reconstructable". Two options:

- **Option A (recommended): one-time migration script.** Rewrite `prompt_version` in every
  `fixtures/**/fixture.json` and `fixtures/**/trials/*.json` from old name → new stem using the
  final mapping below. Trial *filenames* embed the old version, so either leave filenames as-is
  (the `trial_id` inside can be updated or left) or also rename files. Simplest: update the
  in-file fields and the `trial_id` value, leave filenames untouched.
- **Option B: tiny legacy-alias fallback** kept inside `prompt_templates.py`
  (`_LEGACY_ALIASES = {"open_v1": "action_planning_open", "open_one_shot_v3":
  "action_planning_open_one_shot", "open_clear_farm_v1": "action_planning_open_clear_farm"}`)
  consulted only inside `_safe_name`. Keeps old fixtures rendering with zero data migration, at the
  cost of a small residual map (a much smaller thing than the registry).

Final old→new mapping:

| old `prompt_version` | new name (stem) |
| --- | --- |
| `open_v1` | `action_planning_open` |
| `open_one_shot_v3` | `action_planning_open_one_shot` |
| `open_clear_farm_v1` | `action_planning_open_clear_farm` |

## Tests

- `specs/` — add/adjust a test for the new resolver: `_safe_name` rejects `../x` and `a/b`;
  `template_path` resolves a known stem; `list_templates()` returns the planning templates;
  `template_hash` is stable. (Mirror whatever existing coverage `prompt_versions` had.)
- If Option B is chosen, a test that a legacy alias still loads.

## Docs to update

- `docs/fixture-eval-system-implementation.md` and `docs/fixture-eval-system-plan.md` describe the
  registry (`open_v1` → file) as the provenance mechanism. Update those sections to state that the
  name == template filename and that exact-bytes provenance is carried by `prompt_hash` /
  `render_hash` + `render_drift`.

## Suggested order of work

1. Write `prompt_templates.py` (new resolver) + tests.
2. Update the agent (`stardojo_stalley_agent.py`) to record the real template name/hash.
3. Update `cli/run_fixture_eval.py` and `viewer/backend/agent_bridge.py`.
4. Migrate existing fixtures/trials (Option A) or add the alias fallback (Option B).
5. Delete `prompt_versions.py`; grep for stragglers (`PROMPT_VERSIONS`, `DEFAULT_VERSION`,
   `list_versions`).
6. Update docs.

## Open questions for you

- Stem vs full `.md` filename as the identifier? (Recommend stem.)
- Migrate existing fixtures (A) or keep a small legacy-alias map (B)?
- Rename the module to `prompt_templates.py`, or keep the `prompt_versions.py` filename?
