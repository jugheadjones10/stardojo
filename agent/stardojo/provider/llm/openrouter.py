import asyncio
import os
from typing import Any, Dict, List, Optional, Tuple

import backoff
from openai import APIError, APITimeoutError, OpenAI, RateLimitError

from stardojo.config import Config
from stardojo.log import Logger
from stardojo.provider.llm.openai import OpenAIProvider
from stardojo.utils.file_utils import assemble_project_path
from stardojo.utils.json_utils import load_json

config = Config()
logger = Logger()

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

PROVIDER_SETTING_KEY_VAR = "key_var"
PROVIDER_SETTING_COMP_MODEL = "comp_model"
PROVIDER_SETTING_EMB_MODEL = "emb_model"
PROVIDER_SETTING_HTTP_REFERER = "http_referer"
PROVIDER_SETTING_SITE_URL = "site_url"
PROVIDER_SETTING_OPENROUTER_TITLE = "x_openrouter_title"
PROVIDER_SETTING_APP_TITLE = "app_title"
PROVIDER_SETTING_SITE_NAME = "site_name"


class OpenRouterProvider(OpenAIProvider):
    """OpenRouter chat completion and embedding provider.

    OpenRouter exposes OpenAI-compatible chat completions and embeddings endpoints, so the
    embedding methods inherited from OpenAIProvider work as-is once ``embedding_model`` is set.
    Source: https://openrouter.ai/docs/quickstart#using-the-openai-sdk
    """

    client: Any = None
    llm_model: str = ""
    embedding_model: str = ""

    def __init__(self) -> None:
        self.retries = 5
        self.extra_headers: Dict[str, str] = {}

    def init_provider(self, provider_cfg) -> None:
        self.provider_cfg = self._parse_config(provider_cfg)

    def _parse_config(self, provider_cfg) -> dict:
        if isinstance(provider_cfg, dict):
            conf_dict = provider_cfg
        else:
            path = assemble_project_path(provider_cfg)
            conf_dict = load_json(path)

        key_var_name = conf_dict[PROVIDER_SETTING_KEY_VAR]
        key = os.getenv(key_var_name)
        if not key:
            raise ValueError(f"Environment variable {key_var_name} is not set.")

        self.client = OpenAI(
            api_key=key,
            base_url=OPENROUTER_BASE_URL,
        )
        self.llm_model = conf_dict[PROVIDER_SETTING_COMP_MODEL]
        self.embedding_model = conf_dict[PROVIDER_SETTING_EMB_MODEL]
        self.extra_headers = self._build_extra_headers(conf_dict)

        return conf_dict

    @property
    def _emb_invocation_params(self) -> Dict[str, Any]:
        # OpenRouter is never Azure, so (unlike OpenAIProvider) we don't consult
        # provider_cfg["is_azure"]; the OpenRouter config has no such key.
        return {"model": self.embedding_model}

    def _build_extra_headers(self, conf_dict: Dict[str, Any]) -> Dict[str, str]:
        headers = {}

        http_referer = conf_dict.get(PROVIDER_SETTING_HTTP_REFERER) or conf_dict.get(PROVIDER_SETTING_SITE_URL)
        if http_referer:
            headers["HTTP-Referer"] = http_referer

        app_title = (
            conf_dict.get(PROVIDER_SETTING_OPENROUTER_TITLE)
            or conf_dict.get(PROVIDER_SETTING_APP_TITLE)
            or conf_dict.get(PROVIDER_SETTING_SITE_NAME)
        )
        if app_title:
            headers["X-OpenRouter-Title"] = app_title

        return headers

    def _completion_kwargs(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        temperature: float,
        seed: Optional[int],
        max_tokens: int,
        stop_tokens: Optional[List[str]],
    ) -> Dict[str, Any]:
        # OpenRouter's current API prefers max_completion_tokens over max_tokens.
        # Source: https://openrouter.ai/docs/api/api-reference/chat/send-chat-completion-request.mdx
        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "seed": seed,
            "max_completion_tokens": max_tokens,
            "stream": False,
            # Ask OpenRouter to attach the native cost to response.usage.
            # Source: https://openrouter.ai/docs/use-cases/usage-accounting
            "extra_body": {"usage": {"include": True}},
        }

        if self.extra_headers:
            kwargs["extra_headers"] = self.extra_headers

        if stop_tokens:
            kwargs["stop"] = stop_tokens

        return kwargs

    def _message_from_response(self, response: Any, model: str) -> str:
        """Extract the assistant message, raising a *clear* error when the response is unusable.

        OpenRouter returns HTTP 200 even when the upstream provider fails or the answer is
        incomplete:
          * the failure is carried as a top-level ``error`` object (``choices`` absent/empty);
          * the response is *truncated* (``finish_reason == "length"``) because the model hit
            ``max_completion_tokens`` mid-output. Whatever content came back is cut off, often
            mid-token/mid-bracket, so it will not parse as a program/actions block and would
            otherwise surface downstream as a cryptic ``SyntaxError`` (e.g. "'[' was never
            closed"). We fail fast here with an actionable message instead;
          * the content is empty for some other reason (content filter, etc.).

        Reading ``response.choices[0]`` blindly turns these into an opaque
        ``'NoneType' is not subscriptable``, so we detect them here and surface what happened.
        """
        error = getattr(response, "error", None)
        if error:
            raise RuntimeError(f"OpenRouter returned an error for {model}: {error}")

        choices = getattr(response, "choices", None)
        if not choices:
            raise RuntimeError(
                f"OpenRouter returned no choices for {model} (response={response!r})."
            )

        choice = choices[0]
        finish_reason = getattr(choice, "finish_reason", None)
        message = getattr(getattr(choice, "message", None), "content", None)

        if finish_reason == "length":
            raise RuntimeError(
                f"OpenRouter response from {model} was truncated (finish_reason='length'): the "
                "model hit max_completion_tokens before finishing. Raise MAX_TOKENS, or have the "
                "model emit shorter output (e.g. generate waypoints programmatically instead of "
                "hardcoding long coordinate lists)."
            )
        if not message:
            raise RuntimeError(
                f"OpenRouter returned empty content for {model} (finish_reason={finish_reason!r})."
            )
        return message

    def _response_info(self, response: Any, model: str) -> Dict[str, Any]:
        usage = response.usage
        return {
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens,
            # cost is the only nullable/optional usage field: present only when
            # usage accounting is on and the upstream provider reports it.
            "cost": getattr(usage, "cost", None),
            "system_fingerprint": response.system_fingerprint,
            "model": response.model,
        }

    def create_completion(
        self,
        messages: List[Dict[str, Any]],
        model: str | None = None,
        temperature: float = config.temperature,
        seed: int | None = config.seed,
        max_tokens: int = config.max_tokens,
        stop_tokens: Optional[List[str]] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        if self.client is None:
            raise RuntimeError("OpenRouterProvider is not initialized. Call init_provider first.")

        if model is None:
            model = self.llm_model

        if config.debug_mode:
            logger.debug(f"Creating OpenRouter completion with model {model}, temperature {temperature}, max_tokens {max_tokens}")
        else:
            logger.write(f"Requesting {model} completion via OpenRouter...")

        @backoff.on_exception(
            backoff.constant,
            (APIError, RateLimitError, APITimeoutError),
            max_tries=self.retries,
            interval=10,
        )
        def _generate_response_with_retry() -> Tuple[str, Dict[str, Any]]:
            response = self.client.chat.completions.create(
                **self._completion_kwargs(messages, model, temperature, seed, max_tokens, stop_tokens)
            )

            if response is None:
                logger.error("Failed to get a response from OpenRouter. Try again.")
                logger.double_check()

            message = self._message_from_response(response, model)
            info = self._response_info(response, model)

            logger.write(f"Response received from {model} via OpenRouter.")
            return message, info

        return _generate_response_with_retry()

    async def create_completion_async(
        self,
        messages: List[Dict[str, Any]],
        model: str | None = None,
        temperature: float = config.temperature,
        seed: int | None = config.seed,
        max_tokens: int = config.max_tokens,
        stop_tokens: Optional[List[str]] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        if self.client is None:
            raise RuntimeError("OpenRouterProvider is not initialized. Call init_provider first.")

        if model is None:
            model = self.llm_model

        if config.debug_mode:
            logger.debug(f"Creating OpenRouter completion with model {model}, temperature {temperature}, max_tokens {max_tokens}")
        else:
            logger.write(f"Requesting {model} completion via OpenRouter...")

        @backoff.on_exception(
            backoff.constant,
            (APIError, RateLimitError, APITimeoutError),
            max_tries=self.retries,
            interval=10,
        )
        async def _generate_response_with_retry_async() -> Tuple[str, Dict[str, Any]]:
            response = await asyncio.to_thread(
                self.client.chat.completions.create,
                **self._completion_kwargs(messages, model, temperature, seed, max_tokens, stop_tokens),
            )

            if response is None:
                logger.error("Failed to get a response from OpenRouter. Try again.")
                logger.double_check()

            message = self._message_from_response(response, model)
            info = self._response_info(response, model)

            logger.write(f"Response received from {model} via OpenRouter.")
            return message, info

        return await _generate_response_with_retry_async()
