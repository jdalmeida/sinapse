"""Provedores polimórficos de IA (LLM e TTS)."""

from .base import (  # noqa: F401
    AudioResult,
    LLMProvider,
    LLMResponse,
    Message,
    ProviderError,
    ProviderNotConfiguredError,
    Role,
    SpeakerTurn,
    Tool,
    ToolCall,
    TTSProvider,
)
from .factory import build_llm_provider, build_tts_provider  # noqa: F401
