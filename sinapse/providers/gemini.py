"""Provedores concretos baseados no Google Gemini (``google-genai``).

Duas implementações vivem aqui, cada uma traduzindo os tipos *neutros* de
:mod:`sinapse.providers.base` para o SDK da Google:

* :class:`GeminiLLMProvider` — geração de texto e *function-calling* manual.
* :class:`GeminiTTSProvider`  — síntese de voz mono e multi-locutor (NotebookLM).

O SDK (`from google import genai`) é importado de forma *lazy*, dentro dos
métodos, para que importar este módulo nunca puxe a biblioteca pesada nem toque
a rede. O cliente é criado no construtor (operação offline), mas só faz chamadas
de verdade dentro de :meth:`GeminiLLMProvider.generate` /
:meth:`GeminiTTSProvider.synthesize`.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from loguru import logger

from . import audio
from .base import (
    AudioResult,
    LLMProvider,
    LLMResponse,
    Message,
    ProviderError,
    Role,
    SpeakerTurn,
    Tool,
    ToolCall,
    TTSProvider,
)


# --------------------------------------------------------------------------- #
# LLM
# --------------------------------------------------------------------------- #


class GeminiLLMProvider(LLMProvider):
    """Geração de texto via Gemini na nuvem (Google AI Studio).

    O *function-calling* automático do SDK é desligado de propósito: o laço
    agêntico do SINAPSE (ver :mod:`sinapse.tutor.agent`) controla cada rodada
    manualmente, mantendo o mesmo contrato para Gemini e Ollama.
    """

    name = "gemini"

    def __init__(self, *, api_key: str, model: str) -> None:
        super().__init__(model)
        self._api_key = api_key
        # Criação do cliente é offline; nenhuma chamada de rede aqui.
        from google import genai  # import lazy do SDK pesado

        self._client = genai.Client(api_key=api_key)

    # -- Tradução de tipos neutros -> SDK ---------------------------------- #

    @staticmethod
    def _to_contents(messages: Sequence[Message], types_mod: Any) -> tuple[list[Any], list[str]]:
        """Converte ``Message``s neutras em ``types.Content`` do Gemini.

        Devolve também a lista de instruções de sistema encontradas, que o
        chamador funde com o argumento ``system`` em ``system_instruction``.
        """
        contents: list[Any] = []
        sistema: list[str] = []
        for msg in messages:
            if msg.role is Role.SYSTEM:
                if msg.content:
                    sistema.append(msg.content)
                continue

            if msg.role is Role.TOOL:
                # Resposta de uma ferramenta executada pelo agente.
                contents.append(
                    types_mod.Content(
                        role="user",
                        parts=[
                            types_mod.Part.from_function_response(
                                name=msg.tool_name or "ferramenta",
                                response={"result": msg.content},
                            )
                        ],
                    )
                )
                continue

            if msg.role is Role.ASSISTANT:
                parts: list[Any] = []
                if msg.content:
                    parts.append(types_mod.Part.from_text(text=msg.content))
                for tc in msg.tool_calls:
                    parts.append(
                        types_mod.Part.from_function_call(name=tc.name, args=tc.args or {})
                    )
                if not parts:
                    parts.append(types_mod.Part.from_text(text=""))
                contents.append(types_mod.Content(role="model", parts=parts))
                continue

            # role=USER
            contents.append(
                types_mod.Content(
                    role="user", parts=[types_mod.Part.from_text(text=msg.content)]
                )
            )
        return contents, sistema

    @staticmethod
    def _to_function_declarations(tools: Sequence[Tool], types_mod: Any) -> list[Any]:
        """Converte ``Tool``s neutras em ``FunctionDeclaration`` do Gemini.

        Usa ``parameters_json_schema`` (suportado pelo google-genai instalado),
        que aceita o JSON Schema bruto sem precisar reconstruir ``types.Schema``.
        """
        decls: list[Any] = []
        for t in tools:
            try:
                decl = types_mod.FunctionDeclaration(
                    name=t.name,
                    description=t.description,
                    parameters_json_schema=t.parameters,
                )
            except Exception:  # pragma: no cover - fallback p/ SDKs divergentes
                decl = types_mod.FunctionDeclaration(
                    name=t.name,
                    description=t.description,
                    parameters=types_mod.Schema(**(t.parameters or {})),
                )
            decls.append(decl)
        return decls

    # -- Contrato ----------------------------------------------------------- #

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
        from google.genai import types  # import lazy

        contents, sistema_msgs = self._to_contents(messages, types)

        instrucoes = [s for s in ([system] if system else []) + sistema_msgs if s]
        system_instruction = "\n\n".join(instrucoes) if instrucoes else None

        config_kwargs: dict[str, Any] = {}
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if temperature is not None:
            config_kwargs["temperature"] = temperature
        if max_output_tokens is not None:
            config_kwargs["max_output_tokens"] = max_output_tokens

        if tools:
            config_kwargs["tools"] = [
                types.Tool(function_declarations=self._to_function_declarations(tools, types))
            ]
            # Laço de ferramentas é manual (vive no agente) — desliga o automático.
            config_kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(
                disable=True
            )
        elif json_mode:
            # JSON nativo só quando não há ferramentas em jogo.
            config_kwargs["response_mime_type"] = "application/json"

        config = types.GenerateContentConfig(**config_kwargs)

        try:
            resp = await self._client.aio.models.generate_content(
                model=self.model, contents=contents, config=config
            )
        except Exception as exc:  # noqa: BLE001 - encapsula erro do SDK
            raise ProviderError(f"falha na geração Gemini ({self.model}): {exc}") from exc

        tool_calls = [
            ToolCall(name=fc.name, args=dict(fc.args or {}))
            for fc in (getattr(resp, "function_calls", None) or [])
        ]

        texto = getattr(resp, "text", None) or ""
        if not texto and not tool_calls:
            motivo = self._motivo_bloqueio(resp)
            raise ProviderError(f"Gemini retornou resposta vazia{motivo}.")

        return LLMResponse(
            text=texto,
            tool_calls=tool_calls,
            finish_reason=self._finish_reason(resp),
            raw=resp,
        )

    async def generate_json(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> Any:
        """Usa *structured output* nativo (``response_mime_type``) e parseia."""
        resp = await self.generate(
            [Message.user(prompt)],
            system=system,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            json_mode=True,
        )
        return self._parse_json(resp.text)

    async def aclose(self) -> None:
        """O cliente google-genai não precisa de fechamento explícito."""
        return None

    # -- Diagnóstico de respostas bloqueadas/vazias ------------------------ #

    @staticmethod
    def _finish_reason(resp: Any) -> str | None:
        try:
            cand = (resp.candidates or [None])[0]
            fr = getattr(cand, "finish_reason", None)
            return str(fr) if fr is not None else None
        except Exception:  # pragma: no cover - defensivo
            return None

    @staticmethod
    def _motivo_bloqueio(resp: Any) -> str:
        """Mensagem auxiliar quando o modelo não devolve texto."""
        try:
            feedback = getattr(resp, "prompt_feedback", None)
            if feedback is not None and getattr(feedback, "block_reason", None):
                return f" (bloqueada: {feedback.block_reason})"
            cand = (getattr(resp, "candidates", None) or [None])[0]
            fr = getattr(cand, "finish_reason", None)
            if fr is not None:
                return f" (finish_reason={fr})"
        except Exception:  # pragma: no cover - defensivo
            pass
        return ""


# --------------------------------------------------------------------------- #
# TTS
# --------------------------------------------------------------------------- #


class GeminiTTSProvider(TTSProvider):
    """Síntese de voz via Gemini TTS (PCM 24 kHz mono → WAV).

    Suporta diálogo multi-locutor *nativo* (uma única chamada produz as duas
    vozes), reproduzindo o efeito de podcast do NotebookLM.
    """

    name = "gemini"

    def __init__(
        self, *, api_key: str, model: str, voz_a: str = "Kore", voz_b: str = "Puck"
    ) -> None:
        self.model = model
        self.voz_a = voz_a
        self.voz_b = voz_b
        self._api_key = api_key
        from google import genai  # import lazy

        self._client = genai.Client(api_key=api_key)

    # -- Mono-locutor ------------------------------------------------------- #

    async def synthesize(
        self, text: str, *, voice: str | None, out_path: str
    ) -> AudioResult:
        from google.genai import types  # import lazy

        config = types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=voice or self.voz_a
                    )
                )
            ),
        )
        try:
            resp = await self._client.aio.models.generate_content(
                model=self.model, contents=text, config=config
            )
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"falha no TTS Gemini ({self.model}): {exc}") from exc

        pcm = self._extrair_pcm(resp)
        return audio.pcm_to_wav(pcm, out_path, sample_rate=24_000)

    # -- Multi-locutor nativo ---------------------------------------------- #

    async def synthesize_dialogue(
        self,
        turns: Sequence[SpeakerTurn],
        *,
        voices: Mapping[str, str],
        out_path: str,
    ) -> AudioResult:
        """Gera o diálogo inteiro em uma chamada (até 2 vozes distintas).

        Mapeia os dois primeiros locutores distintos para as vozes informadas
        (ou ``voz_a``/``voz_b``). Se o SDK instalado não tiver os tipos de
        múltiplos locutores, cai no método base (renderiza turno a turno).
        """
        from google.genai import types  # import lazy

        if not turns:
            raise ProviderError("roteiro de podcast vazio — nada para sintetizar.")

        if not hasattr(types, "MultiSpeakerVoiceConfig") or not hasattr(
            types, "SpeakerVoiceConfig"
        ):
            logger.warning(
                "SDK google-genai sem suporte multi-locutor; usando fallback por turno."
            )
            return await super().synthesize_dialogue(
                turns, voices=voices, out_path=out_path
            )

        # Os dois primeiros locutores distintos, na ordem de aparição.
        distintos: list[str] = []
        for t in turns:
            if t.speaker not in distintos:
                distintos.append(t.speaker)
            if len(distintos) == 2:
                break

        vozes_padrao = [self.voz_a, self.voz_b]
        speaker_configs = []
        for i, locutor in enumerate(distintos):
            voz = voices.get(locutor) or vozes_padrao[i % len(vozes_padrao)]
            speaker_configs.append(
                types.SpeakerVoiceConfig(
                    speaker=locutor,
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voz)
                    ),
                )
            )

        transcript = "\n".join(f"{t.speaker}: {t.text}" for t in turns)
        config = types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                multi_speaker_voice_config=types.MultiSpeakerVoiceConfig(
                    speaker_voice_configs=speaker_configs
                )
            ),
        )
        try:
            resp = await self._client.aio.models.generate_content(
                model=self.model, contents=transcript, config=config
            )
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"falha no TTS multi-locutor Gemini ({self.model}): {exc}"
            ) from exc

        pcm = self._extrair_pcm(resp)
        return audio.pcm_to_wav(pcm, out_path, sample_rate=24_000)

    async def aclose(self) -> None:
        return None

    # -- Extração do PCM da resposta --------------------------------------- #

    @staticmethod
    def _extrair_pcm(resp: Any) -> bytes:
        """Pega os bytes PCM de ``candidates[0].content.parts[0].inline_data``."""
        try:
            parts = resp.candidates[0].content.parts
            for part in parts:
                inline = getattr(part, "inline_data", None)
                if inline is not None and getattr(inline, "data", None):
                    return inline.data
        except (AttributeError, IndexError, TypeError) as exc:
            raise ProviderError(
                f"resposta de TTS Gemini sem áudio utilizável: {exc}"
            ) from exc
        raise ProviderError("resposta de TTS Gemini não trouxe dados de áudio (PCM).")
