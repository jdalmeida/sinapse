"""Contratos polimórficos dos provedores de IA.

Este módulo é o coração do design orientado a objetos do SINAPSE. Toda a
aplicação (geradores de estudo, agente de grounding, podcasts) depende APENAS
das classes abstratas aqui definidas — nunca de um SDK concreto. Trocar Gemini
por Ollama, ou TTS na nuvem por TTS local, é só instanciar outra subclasse
(ver :mod:`sinapse.providers.factory`).

Duas hierarquias:

* :class:`LLMProvider`  — geração de texto (e *function-calling* agêntico).
* :class:`TTSProvider`  — síntese de voz para os podcasts.

Os tipos de transporte (``Message``, ``Tool``, ``ToolCall``, ``LLMResponse``,
``SpeakerTurn``, ``AudioResult``) são *neutros*: cada provedor os traduz de/para
o formato do seu SDK. Assim o resto do código fala uma única língua.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping, Sequence


# --------------------------------------------------------------------------- #
# Erros
# --------------------------------------------------------------------------- #


class ProviderError(RuntimeError):
    """Falha em um provedor de IA (rede, autenticação, modelo indisponível)."""


class ProviderNotConfiguredError(ProviderError):
    """Provedor selecionado, mas sem as credenciais/serviço necessários."""


# --------------------------------------------------------------------------- #
# Tipos de transporte — LLM
# --------------------------------------------------------------------------- #


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass(slots=True)
class Message:
    """Mensagem neutra de uma conversa com o modelo."""

    role: Role
    content: str = ""
    # Para role=ASSISTANT que pediu ferramentas:
    tool_calls: list["ToolCall"] = field(default_factory=list)
    # Para role=TOOL (resposta de ferramenta):
    tool_name: str | None = None

    @classmethod
    def system(cls, content: str) -> "Message":
        return cls(Role.SYSTEM, content)

    @classmethod
    def user(cls, content: str) -> "Message":
        return cls(Role.USER, content)

    @classmethod
    def assistant(cls, content: str = "", tool_calls: list["ToolCall"] | None = None) -> "Message":
        return cls(Role.ASSISTANT, content, tool_calls=tool_calls or [])

    @classmethod
    def tool(cls, tool_name: str, content: str) -> "Message":
        return cls(Role.TOOL, content, tool_name=tool_name)


@dataclass(slots=True)
class Tool:
    """Declaração de ferramenta exposta ao modelo (function-calling).

    ``parameters`` é um JSON Schema (dict) — formato comum a Gemini e Ollama.
    """

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})


@dataclass(slots=True)
class ToolCall:
    """Pedido do modelo para executar uma ferramenta."""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class LLMResponse:
    """Resposta de uma chamada de geração."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    raw: Any = None

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


# --------------------------------------------------------------------------- #
# Tipos de transporte — TTS
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class SpeakerTurn:
    """Uma fala de um locutor no roteiro de áudio."""

    speaker: str
    text: str


@dataclass(slots=True)
class AudioResult:
    """Áudio sintetizado e gravado em disco."""

    path: str
    sample_rate: int
    duration_s: float
    fmt: str = "wav"


# --------------------------------------------------------------------------- #
# Hierarquia LLM
# --------------------------------------------------------------------------- #


class LLMProvider(ABC):
    """Provedor abstrato de geração de texto.

    Subclasses concretas (``GeminiLLMProvider``, ``OllamaLLMProvider``)
    implementam :meth:`generate`. Os métodos de mais alto nível
    (:meth:`complete`, :meth:`generate_json`) são *template methods* que valem
    para qualquer backend — eis o polimorfismo em ação.
    """

    #: Rótulo legível do provedor (preenchido pela subclasse).
    name: str = "llm"

    def __init__(self, model: str) -> None:
        self.model = model

    # -- Contrato a implementar -------------------------------------------- #

    @abstractmethod
    async def generate(
        self,
        messages: Sequence[Message],
        *,
        system: str | None = None,
        tools: Sequence[Tool] | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        """Uma rodada de geração. Retorna texto e/ou pedidos de ferramenta."""

    async def aclose(self) -> None:
        """Libera recursos (clientes HTTP etc.). Opcional para subclasses."""

    # -- Conveniências polimórficas ---------------------------------------- #

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> str:
        """Geração single-shot de texto puro."""
        resp = await self.generate(
            [Message.user(prompt)],
            system=system,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )
        return resp.text.strip()

    async def generate_json(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> Any:
        """Gera e devolve JSON já parseado.

        Implementação base, válida para qualquer provedor: pede modo JSON e
        extrai o primeiro objeto/array do texto. Subclasses podem sobrescrever
        para usar *structured output* nativo (Gemini ``response_schema``).
        """
        resp = await self.generate(
            [Message.user(prompt)],
            system=system,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            json_mode=True,
        )
        return self._parse_json(resp.text)

    @staticmethod
    def _parse_json(texto: str) -> Any:
        """Extrai JSON de uma resposta, tolerando cercas markdown e ruído."""
        if not texto:
            raise ProviderError("modelo retornou texto vazio onde se esperava JSON")
        limpo = texto.strip()
        # Remove cercas ```json ... ```
        fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", limpo, re.S)
        if fence:
            limpo = fence.group(1).strip()
        try:
            return json.loads(limpo)
        except json.JSONDecodeError:
            pass
        # Último recurso: recorta do primeiro { ou [ ao seu fechamento.
        inicio = min(
            (i for i in (limpo.find("{"), limpo.find("[")) if i != -1),
            default=-1,
        )
        if inicio != -1:
            for fim in range(len(limpo), inicio, -1):
                try:
                    return json.loads(limpo[inicio:fim])
                except json.JSONDecodeError:
                    continue
        raise ProviderError(f"resposta não continha JSON válido: {texto[:200]!r}")

    def __repr__(self) -> str:  # pragma: no cover - debug
        return f"<{type(self).__name__} name={self.name!r} model={self.model!r}>"


# --------------------------------------------------------------------------- #
# Hierarquia TTS
# --------------------------------------------------------------------------- #


class TTSProvider(ABC):
    """Provedor abstrato de síntese de voz.

    A geração multi-locutor (:meth:`synthesize_dialogue`) tem uma implementação
    base que renderiza cada fala individualmente e concatena os WAVs — assim um
    engine local mono-locutor já produz podcasts. Provedores com suporte nativo
    a múltiplas vozes (Gemini) sobrescrevem para uma única chamada.
    """

    name: str = "tts"

    @abstractmethod
    async def synthesize(
        self, text: str, *, voice: str | None, out_path: str
    ) -> AudioResult:
        """Sintetiza ``text`` com uma voz e grava em ``out_path`` (WAV)."""

    async def synthesize_dialogue(
        self,
        turns: Sequence[SpeakerTurn],
        *,
        voices: Mapping[str, str],
        out_path: str,
    ) -> AudioResult:
        """Sintetiza um diálogo multi-locutor.

        Implementação base (polimorfismo via :func:`concat_wavs`): renderiza
        cada turno com a voz do seu locutor e concatena. Funciona com qualquer
        :class:`TTSProvider` mono-locutor.
        """
        import os
        import tempfile

        from .audio import concat_wavs

        partes: list[str] = []
        try:
            for i, turn in enumerate(turns):
                fd, parcial = tempfile.mkstemp(prefix=f"sinapse_turn_{i}_", suffix=".wav")
                os.close(fd)
                await self.synthesize(
                    turn.text, voice=voices.get(turn.speaker), out_path=parcial
                )
                partes.append(parcial)
            return concat_wavs(partes, out_path)
        finally:
            for p in partes:
                try:
                    os.remove(p)
                except OSError:
                    pass

    async def aclose(self) -> None:
        """Libera recursos. Opcional para subclasses."""

    def __repr__(self) -> str:  # pragma: no cover - debug
        return f"<{type(self).__name__} name={self.name!r}>"
