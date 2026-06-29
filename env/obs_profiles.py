"""Task-type -> observation subset profiles.

Manual, fixed-subset filtering of the *prompt-facing* observation dict so the LLM
only receives fields relevant to the current task type. See
docs/task-observation-filtering-plan.md.

All key names are lowercase to match StarDojo.obs_preprocess (which lowercases
every key). By the time this filter runs, `surroundingsdata` has already been
replaced by `surroundings` and `action` has been added.

Filtering is whitelist-based and fails OPEN: a disabled flag, an unknown/None
task type, or a pass-through type returns the obs unchanged.
"""

# Always included, regardless of task type.
# NOTE: `inventory` and `image_paths` are dereferenced directly in the agent's
# run_planning(); dropping them would raise KeyError. They are mandatory.
CORE_KEYS = frozenset({
    "location", "map_size", "position", "facing_direction",
    "time", "day", "season",
    "health", "energy", "money", "exhausted", "event_state",
    "inventory", "chosen_item", "current_menu",
    "surroundings", "community_center_scrolls",
    "image_paths",   # mandatory: read directly in run_planning
    "action",
})

# Extra keys layered on top of CORE_KEYS per task type. Keys are the canonical
# task types, which match the lowercased task class names (Farming -> "farming").
TYPE_EXTRA_KEYS = {
    "farming": frozenset({
        "crops", "buildings", "furniture",
        "farm_animals", "farm_pets", "farm_buildings", "exits",
    }),
    "maximization": frozenset({
        "crops", "buildings", "furniture",
        "farm_animals", "farm_pets", "farm_buildings", "exits",
    }),
    "exploration": frozenset({"exits", "buildings", "npcs"}),
    "social": frozenset({"npcs", "exits", "buildings"}),
    "crafting": frozenset({"buildings", "furniture", "shop_counters", "exits"}),
    "combat": frozenset({"exits", "npcs"}),
}

# Types that opt out of filtering entirely (full obs passes through).
PASS_THROUGH_TYPES = frozenset({"open"})


def filter_obs_for_task(obs: dict, task_type: str | None, enabled: bool) -> dict:
    """Return a copy of obs trimmed to the whitelist for task_type.

    Fails open (returns obs unchanged) when disabled, when task_type is None /
    unknown, or when task_type is a pass-through type.
    """
    if not enabled or task_type is None or task_type in PASS_THROUGH_TYPES:
        return obs
    extra = TYPE_EXTRA_KEYS.get(task_type)
    if extra is None:
        # Unknown type: do not silently starve the agent.
        return obs
    allowed = CORE_KEYS | extra
    return {k: v for k, v in obs.items() if k in allowed}
