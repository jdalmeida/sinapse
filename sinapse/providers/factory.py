"""Fábrica de provedores — onde a seleção polimórfica acontece.

A aplicação chama :func:`build_llm_provider` / :func:`build_tts_provider` e
recebe uma instância de :class:`LLMProvider` / :class:`TTSProvider` sem nunca
saber qual subclasse concreta veio. Mudar de Gemini para Ollama é mudar uma
variável de ambiente (``LLM_PROVIDER``) — nenhum outro código muda.

Os imports das subclasses são *lazy* (dentro de cada ramo) para que importar a
fábrica não puxe SDKs que talvez nem sejam usados na configuração atual.
"""

from __future__ import annotations

from ..config import (
    LLMProviderName,
    Settings,
    TTSProviderName,
    settings as default_settings,
)
from .base import LLMProvider, ProviderNotConfiguredError, TTSProvider


def build_llm_provider(settings: Settings | None = None) -> LLMProvider:
    """Instancia o provedor de texto conforme ``LLM_PROVIDER``."""
    s = settings or default_settings

    if s.llm_provider is LLMProviderName.GEMINI:
        from .gemini import GeminiLLMProvider

        if not s.google_api_key:
            raise ProviderNotConfiguredError(
                "LLM_PROVIDER=gemini exige GOOGLE_API_KEY no .env."
            )
        return GeminiLLMProvider(
            api_key=s.google_api_key,
            model=s.gemini_text_model,
        )

    if s.llm_provider is LLMProviderName.OLLAMA:
        from .ollama import OllamaLLMProvider

        return OllamaLLMProvider(
            host=s.ollama_host,
            model=s.ollama_text_model,
            timeout_s=s.ollama_timeout_s,
            think=s.ollama_think,
        )

    raise ProviderNotConfiguredError(f"LLM_PROVIDER desconhecido: {s.llm_provider!r}")


def build_tts_provider(settings: Settings | None = None) -> TTSProvider:
    """Instancia o provedor de voz conforme ``TTS_PROVIDER``."""
    s = settings or default_settings

    if s.tts_provider is TTSProviderName.GEMINI:
        from .gemini import GeminiTTSProvider

        if not s.google_api_key:
            raise ProviderNotConfiguredError(
                "TTS_PROVIDER=gemini exige GOOGLE_API_KEY no .env."
            )
        return GeminiTTSProvider(
            api_key=s.google_api_key,
            model=s.gemini_tts_model,
            voz_a=s.gemini_tts_voice_a,
            voz_b=s.gemini_tts_voice_b,
        )

    if s.tts_provider is TTSProviderName.LOCAL:
        from .local_tts import build_local_tts

        return build_local_tts(
            engine=s.local_tts_engine,
            piper_model_path=s.piper_model_path,
        )

    raise ProviderNotConfiguredError(f"TTS_PROVIDER desconhecido: {s.tts_provider!r}")
