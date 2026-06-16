# Prompt template changelogs

Detailed, rationale-first change history for the planning prompt templates in
`../` (`res/stardew/prompts/templates/`).

## Why this lives here

- **One file per template**, named after the template's stem:
  `changelog/<template_stem>.md` (e.g. `changelog/stalley_one_shot_v1.md`).
  This scales as templates/families are added and keeps each history focused.
- It is a **subdirectory** on purpose. Selectable templates are discovered by
  the non-recursive globs `action_planning_open*.md` and `stalley_*.md` in
  `prompt_templates.py`. A loose `*.md` file next to the templates would be
  picked up as a fake selectable template; files under `changelog/` are not.

## What an entry is for

The git diff already records *what* changed line-by-line. A changelog entry's
value-add is the **rationale** (why) and the **observed effect** (did it help).
Anchor each entry to the commit that made the change so the exact diff is one
click away — don't paste the diff here.

## Entry format

Newest first. Each entry:

```markdown
## <YYYY-MM-DD> — commit `<short-sha>`
**Change:** one-line summary of what changed.
**Rationale:** the problem/observation that motivated it.
**Effect:** observed impact once runs are available (fill in later, or `TBD`).
```

## Adding a new template

Create `changelog/<new_stem>.md` with the header block (template path +
selectable name) and a first entry. That's the only step.
