import importlib
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AGENT_ROOT = PROJECT_ROOT / "agent"

for path in (AGENT_ROOT, PROJECT_ROOT):
    path_str = str(path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)


stalley_agent = importlib.import_module("stardojo.stardojo_stalley_agent")


class FakeGameManager:
    def __init__(self):
        self.cleaned_up = False

    def cleanup_io(self):
        self.cleaned_up = True


def test_pipeline_shutdown_generates_task_markdown_log(tmp_path, monkeypatch):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    agent = stalley_agent.StalleyAgent.__new__(stalley_agent.StalleyAgent)
    agent.gm = FakeGameManager()
    agent.task_description = "Cultivate a parsnip"

    monkeypatch.setattr(stalley_agent.config, "work_dir", str(tmp_path))
    monkeypatch.setattr(
        stalley_agent,
        "process_log_messages",
        lambda work_dir: f"raw log from {Path(work_dir).name}",
        raising=False,
    )
    monkeypatch.setattr(
        stalley_agent,
        "replace_unsupported_chars",
        lambda log: log.replace("raw", "clean"),
        raising=False,
    )

    agent.pipeline_shutdown()

    assert agent.gm.cleaned_up is True
    markdown_path = logs_dir / "Cultivate a parsnip_log.md"
    assert markdown_path.read_text(encoding="utf-8") == f"clean log from {tmp_path.name}"
