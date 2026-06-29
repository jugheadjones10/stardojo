from .base import TaskBase


EGG_VARIANT_NAMES = {
    "Egg",
    "Brown Egg",
    "Large Egg",
    "Large Brown Egg",
    "Duck Egg",
    "Void Egg",
    "Golden Egg",
    "Ostrich Egg",
    "Dinosaur Egg",
}


def egg_inventory_count(inventory: list) -> int:
    total = 0
    for item in inventory:
        if item["name"] in EGG_VARIANT_NAMES:
            total += item["quantity"]
    return total


class Maximization(TaskBase):
    task_type = "maximization"

    def __init__(self, llm_description: str, object: str, quantity: int, tool: str, save: str, init_commands: list,
                 evaluator: str, difficulty: str, instructions: str = None, max_days: int = None):
        super().__init__(llm_description, object, quantity, tool, save, init_commands, evaluator, difficulty, instructions)
        self.max_days = max_days

    def evaluate(self, obs, proxy) -> dict:
        if self.last_obs is None:
            self.last_obs = obs
            self.start_day = int(obs["day"])
            return {
                "completed": False,
                "quantity": 0,
                "score": 0,
            }

        if self.evaluator == "eggmaxxing":
            current_quantity = egg_inventory_count(obs["inventory"])
            last_quantity = egg_inventory_count(self.last_obs["inventory"])
            self.quantity_change = max(current_quantity - last_quantity, 0)

        self.last_obs = obs
        self.current_quantity += self.quantity_change
        return {
            "completed": int(obs["day"]) >= self.start_day + self.max_days,
            "quantity": self.current_quantity,
            "score": self.current_quantity,
        }
