import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stardojo.provider.llm.openai import OpenAIProvider


class _FakeUsage:
    prompt_tokens = 7
    completion_tokens = 11
    total_tokens = 18


class _FakeMessage:
    content = "planned action"


class _FakeChoice:
    message = _FakeMessage()


class _FakeResponse:
    choices = [_FakeChoice()]
    usage = _FakeUsage()
    system_fingerprint = "fp_test"


class _FakeCompletions:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeResponse()


class _FakeChat:
    def __init__(self):
        self.completions = _FakeCompletions()


class _FakeClient:
    def __init__(self):
        self.chat = _FakeChat()


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _provider_for_model(model):
    provider = OpenAIProvider()
    provider.client = _FakeClient()
    provider.llm_model = model
    provider.provider_cfg = {"is_azure": False}
    return provider


def test_create_completion_uses_max_completion_tokens_for_gpt5_models():
    provider = _provider_for_model("gpt-5.5")

    message, info = provider.create_completion(
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.2,
        seed=42,
        max_tokens=64,
    )

    assert message == "planned action"
    assert info["total_tokens"] == 18
    assert provider.client.chat.completions.calls == [
        {
            "model": "gpt-5.5",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.2,
            "seed": 42,
            "max_completion_tokens": 64,
        }
    ]


@pytest.mark.anyio
async def test_create_completion_async_uses_max_completion_tokens_for_gpt5_models():
    provider = _provider_for_model("gpt-5.5")

    message, info = await provider.create_completion_async(
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.1,
        seed=None,
        max_tokens=32,
    )

    assert message == "planned action"
    assert info["total_tokens"] == 18
    assert provider.client.chat.completions.calls == [
        {
            "model": "gpt-5.5",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.1,
            "seed": None,
            "max_completion_tokens": 32,
        }
    ]
