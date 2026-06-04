from .base import TaskBase


class Open(TaskBase):
    task_type = "open"

    def evaluate(self, obs, proxy) -> dict:
        return {
            'completed': False
        }
