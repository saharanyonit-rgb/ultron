"""Model layer package — exposes the provider factory."""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable

from ultron.config import SUPPORTED_PROVIDERS, Config, ConfigError
from ultron.llm.base import LLMProvider


def build_provider(config: Config) -> LLMProvider:
    """The single wiring point for the model layer.

    Builds the provider named by ``ULTRON_PROVIDER``. When
    ``ULTRON_PROVIDER_FALLBACK`` lists backups (``provider:model,...``), the
    result is a ``FailoverProvider`` that moves to the next one when a call
    fails, and carries the conversation across. Backups whose API key is not
    set are left out.
    """
    primary = _build_single(config)
    fallbacks = _fallback_configs(config)
    if not fallbacks:
        return primary

    from ultron.llm.failover import FailoverProvider

    built = [primary]

    def _primary_factory() -> LLMProvider:
        # The already-built instance first; a fresh one after a failure.
        return built.pop() if built else _build_single(config)

    slots: list[tuple[str, Callable[[], LLMProvider]]] = [
        (f"{config.provider}:{config.model}", _primary_factory)
    ]
    for fb in fallbacks:
        slots.append((f"{fb.provider}:{fb.model}", functools.partial(_build_single, fb)))
    return FailoverProvider(slots)


def available_fallbacks(config: Config) -> list[tuple[str, str]]:
    """``(provider, model)`` backups from ULTRON_PROVIDER_FALLBACK that can run.

    Unknown providers, the main provider/model itself and providers whose API
    key is not set are dropped.
    """
    from ultron.llm.failover import parse_fallback_spec

    llm = config.llm
    entries: list[tuple[str, str]] = []
    for provider, model in parse_fallback_spec(llm.provider_fallback):
        if provider not in SUPPORTED_PROVIDERS:
            continue
        if (provider, model) == (llm.provider, llm.model):
            continue
        key = getattr(llm, f"{provider}_api_key", None)
        if key is not None and not str(key).strip():
            continue  # backup needs a key that is not set
        entries.append((provider, model))
    return entries


def _fallback_configs(config: Config) -> list[Config]:
    return [
        Config(llm=dataclasses.replace(config.llm, provider=provider, model=model, api_base_url=""))
        for provider, model in available_fallbacks(config)
    ]


def _build_single(config: Config) -> LLMProvider:
    if config.provider == "gemini":
        from ultron.llm.gemini import GeminiProvider

        return GeminiProvider(
            api_key=config.gemini_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
        )

    if config.provider == "nvidia":
        # OpenAI-compatible endpoint; this client retries 429/5xx and reports
        # the server's error text, which the basic NVIDIAProvider did not.
        from ultron.llm.openai_ import OpenAIProvider

        base_url = config.api_base_url or "https://integrate.api.nvidia.com/v1"
        return OpenAIProvider(
            api_key=config.nvidia_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=base_url,
        )

    if config.provider == "openrouter":
        from ultron.llm.openrouter import OpenRouterProvider

        return OpenRouterProvider(
            api_key=config.openrouter_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
        )

    if config.provider == "grok":
        from ultron.llm.grok import GrokProvider

        return GrokProvider(
            api_key=config.grok_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
        )

    if config.provider == "groq":
        from ultron.llm.openai_ import OpenAIProvider

        base_url = config.api_base_url or "https://api.groq.com/openai/v1"
        return OpenAIProvider(
            api_key=config.groq_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=base_url,
        )

    if config.provider == "openai":
        from ultron.llm.openai_ import OpenAIProvider

        base_url = config.api_base_url or "https://api.openai.com/v1"
        return OpenAIProvider(
            api_key=config.openai_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=base_url,
        )

    if config.provider == "azure_openai":
        from ultron.llm.azure_openai import AzureOpenAIProvider

        return AzureOpenAIProvider(
            api_key=config.azure_openai_api_key,
            endpoint=config.azure_openai_endpoint,
            deployment=config.azure_openai_deployment,
            version=config.azure_openai_version,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
        )

    if config.provider == "anthropic":
        from ultron.llm.anthropic import AnthropicProvider

        base_url = config.api_base_url or "https://api.anthropic.com/v1"
        return AnthropicProvider(
            api_key=config.anthropic_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=base_url,
        )

    if config.provider == "cohere":
        from ultron.llm.cohere import CohereProvider

        base_url = config.api_base_url or "https://api.cohere.ai/v1"
        return CohereProvider(
            api_key=config.cohere_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=base_url,
        )

    if config.provider == "mistral":
        from ultron.llm.mistral import MistralProvider

        base_url = config.api_base_url or "https://api.mistral.ai/v1"
        return MistralProvider(
            api_key=config.mistral_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=base_url,
        )

    if config.provider == "perplexity":
        from ultron.llm.perplexity import PerplexityProvider

        base_url = config.api_base_url or "https://api.perplexity.ai"
        return PerplexityProvider(
            api_key=config.perplexity_api_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=base_url,
        )

    if config.provider == "ollama":
        from ultron.llm.ollama import OllamaProvider

        # Local server: no API key. ULTRON_API_BASE_URL wins, then OLLAMA_HOST.
        return OllamaProvider(
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            base_url=config.api_base_url or None,
        )

    if config.provider == "bedrock":
        from ultron.llm.bedrock import BedrockProvider

        return BedrockProvider(
            region=config.bedrock_region,
            access_key=config.bedrock_access_key,
            secret_key=config.bedrock_secret_key,
            model=config.model,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
        )

    raise ConfigError(
        f"ULTRON_PROVIDER={config.provider!r} is not supported. "
        f"Supported: {', '.join(SUPPORTED_PROVIDERS)}."
    )


__all__ = ["LLMProvider", "available_fallbacks", "build_provider", "ConfigError"]
