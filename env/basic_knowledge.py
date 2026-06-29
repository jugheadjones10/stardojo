"""Stardew Valley mechanics hints for planner prompts (not part of observe())."""

BASIC_KNOWLEDGE_LINES = [
    "1. Hoe is used to till the soil, Watering Can is used to water the soil, Pickaxe is used to break rocks, Axe is used to chop trees, Scythe is used to harvest crops.",
    "2. When you want to go through a door, move in front of it by 1 tile, and interact towards it.",
    "3. To leave a building or change scene, read the top-level \"exits\" list (each entry has a target map and tile position) and move onto that tile - exits are warps you step onto, not objects you interact with.",
    "4. Please go to bed at night (after 18:00) even if your task is not yet complete!",
    "5. Call interact(direction) with a box, a shipping bin or anything else. Call use(direction) to use an item or tool in your inventory.",
]


def format_basic_knowledge() -> str:
    return "\n".join(BASIC_KNOWLEDGE_LINES)
