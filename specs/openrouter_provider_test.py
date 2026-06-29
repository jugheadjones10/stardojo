import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stardojo.provider.llm.openrouter import OpenRouterProvider


@pytest.fixture
def anyio_backend():
    return "asyncio"


class _FakeUsage:
    prompt_tokens = 7
    completion_tokens = 11
    total_tokens = 18
    cost = 0.0042


class _FakeMessage:
    content = "planned action"


class _FakeChoice:
    message = _FakeMessage()


class _FakeResponse:
    choices = [_FakeChoice()]
    usage = _FakeUsage()
    system_fingerprint = "fp_test"
    model = "openai/gpt-4o-mini"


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


def test_parse_config_initializes_openrouter_client(monkeypatch):
    created_clients = []

    def fake_openai(**kwargs):
        created_clients.append(kwargs)
        return _FakeClient()

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr("stardojo.provider.llm.openrouter.OpenAI", fake_openai)

    provider = OpenRouterProvider()
    provider.init_provider(
        {
            "key_var": "OPENROUTER_API_KEY",
            "comp_model": "openai/gpt-4o-mini",
            "emb_model": "openai/text-embedding-3-small",
            "http_referer": "https://example.test",
            "x_openrouter_title": "StarDojo Tests",
        }
    )

    assert created_clients == [
        {
            "api_key": "test-key",
            "base_url": "https://openrouter.ai/api/v1",
        }
    ]
    assert provider.llm_model == "openai/gpt-4o-mini"
    assert provider.extra_headers == {
        "HTTP-Referer": "https://example.test",
        "X-OpenRouter-Title": "StarDojo Tests",
    }


def test_parse_config_sets_embedding_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr("stardojo.provider.llm.openrouter.OpenAI", lambda **kwargs: _FakeClient())

    provider = OpenRouterProvider()
    provider.init_provider(
        {
            "key_var": "OPENROUTER_API_KEY",
            "comp_model": "openai/gpt-4o-mini",
            "emb_model": "openai/text-embedding-3-small",
        }
    )

    assert provider.embedding_model == "openai/text-embedding-3-small"
    # Embedding params must not depend on provider_cfg["is_azure"] (absent for OpenRouter).
    assert provider._emb_invocation_params == {"model": "openai/text-embedding-3-small"}
    assert provider.get_embedding_dim() == 1536


def test_parse_config_requires_embedding_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr("stardojo.provider.llm.openrouter.OpenAI", lambda **kwargs: _FakeClient())

    provider = OpenRouterProvider()

    with pytest.raises(KeyError):
        provider.init_provider(
            {
                "key_var": "OPENROUTER_API_KEY",
                "comp_model": "openai/gpt-4o-mini",
            }
        )


def test_create_completion_uses_openrouter_chat_parameters():
    provider = OpenRouterProvider()
    provider.client = _FakeClient()
    provider.llm_model = "openai/gpt-4o-mini"
    provider.extra_headers = {"HTTP-Referer": "https://example.test"}

    message, info = provider.create_completion(
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.2,
        seed=42,
        max_tokens=64,
        stop_tokens=["END"],
    )

    assert message == "planned action"
    assert info == {
        "prompt_tokens": 7,
        "completion_tokens": 11,
        "total_tokens": 18,
        "cost": 0.0042,
        "system_fingerprint": "fp_test",
        "model": "openai/gpt-4o-mini",
    }
    assert provider.client.chat.completions.calls == [
        {
            "model": "openai/gpt-4o-mini",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.2,
            "seed": 42,
            "max_completion_tokens": 64,
            "stream": False,
            "extra_body": {"usage": {"include": True}},
            "extra_headers": {"HTTP-Referer": "https://example.test"},
            "stop": ["END"],
        }
    ]


class _ErrorPayloadResponse:
    """OpenRouter can surface an upstream failure as an error object inside an HTTP 200."""

    choices = None
    error = {"message": "upstream timed out", "code": 504}


class _ErrorPayloadCompletions:
    def create(self, **kwargs):
        return _ErrorPayloadResponse()


class _NoChoicesResponse:
    choices = []
    error = None


class _NoChoicesCompletions:
    def create(self, **kwargs):
        return _NoChoicesResponse()


class _EmptyContentMessage:
    content = None


# Empty content with a non-"length" finish (e.g. content filter): hits the empty-content guard.
class _EmptyContentChoice:
    message = _EmptyContentMessage()
    finish_reason = "content_filter"


class _EmptyContentResponse:
    choices = [_EmptyContentChoice()]
    error = None
    usage = _FakeUsage()
    system_fingerprint = "fp_test"
    model = "openai/gpt-5.5"


class _EmptyContentCompletions:
    def create(self, **kwargs):
        return _EmptyContentResponse()


# Truncated output: finish_reason == "length". Content may be empty OR a non-empty partial
# (the dangerous case that used to slip through and fail at parse time with a SyntaxError).
class _TruncatedPartialMessage:
    content = "def clear():\n    waypoints = [(0,0), (1,0), ("  # cut off mid-list


class _TruncatedChoice:
    message = _TruncatedPartialMessage()
    finish_reason = "length"


class _TruncatedResponse:
    choices = [_TruncatedChoice()]
    error = None
    usage = _FakeUsage()
    system_fingerprint = "fp_test"
    model = "openai/gpt-5.5"


class _TruncatedCompletions:
    def create(self, **kwargs):
        return _TruncatedResponse()


def _client_with_completions(completions):
    chat = _FakeChat()
    chat.completions = completions
    client = _FakeClient()
    client.chat = chat
    return client


def test_create_completion_raises_clear_error_on_openrouter_error_payload():
    provider = OpenRouterProvider()
    provider.client = _client_with_completions(_ErrorPayloadCompletions())
    provider.llm_model = "openai/gpt-5.5"
    provider.extra_headers = {}

    with pytest.raises(RuntimeError, match="upstream timed out"):
        provider.create_completion(messages=[{"role": "user", "content": "hi"}])


def test_create_completion_raises_clear_error_when_no_choices():
    provider = OpenRouterProvider()
    provider.client = _client_with_completions(_NoChoicesCompletions())
    provider.llm_model = "openai/gpt-5.5"
    provider.extra_headers = {}

    with pytest.raises(RuntimeError, match="no choices"):
        provider.create_completion(messages=[{"role": "user", "content": "hi"}])


def test_create_completion_raises_clear_error_on_empty_content():
    provider = OpenRouterProvider()
    provider.client = _client_with_completions(_EmptyContentCompletions())
    provider.llm_model = "openai/gpt-5.5"
    provider.extra_headers = {}

    with pytest.raises(RuntimeError, match="empty content.*finish_reason='content_filter'"):
        provider.create_completion(messages=[{"role": "user", "content": "hi"}])


def test_create_completion_raises_truncation_error_on_partial_content():
    # finish_reason == "length" with non-empty (partial) content is the real-world failure that
    # previously slipped through and blew up at ast.parse with "'[' was never closed". It must be
    # reported as a clear truncation error, not returned for parsing.
    provider = OpenRouterProvider()
    provider.client = _client_with_completions(_TruncatedCompletions())
    provider.llm_model = "openai/gpt-5.5"
    provider.extra_headers = {}

    with pytest.raises(RuntimeError, match="truncated.*max_completion_tokens"):
        provider.create_completion(messages=[{"role": "user", "content": "hi"}])


def test_create_completion_requires_initialization():
    provider = OpenRouterProvider()

    with pytest.raises(RuntimeError, match="not initialized"):
        provider.create_completion(messages=[], model="openai/gpt-4o-mini")


@pytest.mark.anyio
async def test_create_completion_async_uses_same_request_shape():
    provider = OpenRouterProvider()
    provider.client = _FakeClient()
    provider.llm_model = "openai/gpt-4o-mini"
    provider.extra_headers = {}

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
            "model": "openai/gpt-4o-mini",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.1,
            "seed": None,
            "max_completion_tokens": 32,
            "stream": False,
            "extra_body": {"usage": {"include": True}},
        }
    ]
