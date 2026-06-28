"""Provedores de TTS locais (offline) para os podcasts do SINAPSE.

Dois engines, do mais simples ao mais sofisticado:

* :class:`Pyttsx3TTSProvider` — *zero-config*, usa as vozes do próprio sistema
  operacional (SAPI5/NSSpeech/eSpeak). É o padrão.
* :class:`PiperTTSProvider`   — vozes neurais do Piper via subprocesso; exige um
  modelo ``.onnx`` apontado por ``piper_model_path``.

Ambos são mono-locutor: o diálogo de podcast usa a implementação base de
:meth:`TTSProvider.synthesize_dialogue` (renderiza turno a turno e concatena).
Nada de rede ou engine é tocado em tempo de import/construção.
"""

from __future__ import annotations

import asyncio

from loguru import logger

from . import audio
from .base import (
    AudioResult,
    ProviderError,
    ProviderNotConfiguredError,
    TTSProvider,
)


class Pyttsx3TTSProvider(TTSProvider):
    """TTS offline via ``pyttsx3`` (vozes nativas do sistema operacional)."""

    name = "pyttsx3"

    def __init__(self) -> None:
        # Nada de inicializar engine aqui: pyttsx3.init() abre recursos do SO.
        pass

    async def synthesize(
        self, text: str, *, voice: str | None, out_path: str
    ) -> AudioResult:
        # O engine pyttsx3 é bloqueante — roda numa thread separada.
        return await asyncio.to_thread(self._synthesize_sync, text, voice, out_path)

    def _synthesize_sync(self, text: str, voice: str | None, out_path: str) -> AudioResult:
        try:
            import pyttsx3  # import lazy
        except ImportError as exc:
            raise ProviderNotConfiguredError(
                "TTS local 'pyttsx3' indisponível — instale com `pip install pyttsx3`."
            ) from exc

        from pathlib import Path

        Path(out_path).parent.mkdir(parents=True, exist_ok=True)

        try:
            engine = pyttsx3.init()
            if voice:
                self._aplicar_voz(engine, voice)
            engine.save_to_file(text, out_path)
            engine.runAndWait()
            try:
                engine.stop()
            except Exception:  # pragma: no cover - alguns drivers não têm stop
                pass
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"falha na síntese pyttsx3: {exc}") from exc

        # Tenta ler a duração; se o arquivo não for WAV legível, devolve 0.0.
        try:
            duracao = audio.wav_duration(out_path)
        except Exception:  # noqa: BLE001 - melhor-esforço
            duracao = 0.0
        return AudioResult(path=out_path, sample_rate=24_000, duration_s=duracao)

    @staticmethod
    def _aplicar_voz(engine: object, voice: str) -> None:
        """Seleciona uma voz por id ou nome, se houver correspondência."""
        try:
            vozes = engine.getProperty("voices")  # type: ignore[attr-defined]
        except Exception:  # pragma: no cover - driver sem listagem
            return
        alvo = voice.lower()
        for v in vozes or []:
            vid = getattr(v, "id", "") or ""
            nome = getattr(v, "name", "") or ""
            if alvo in vid.lower() or alvo in nome.lower():
                try:
                    engine.setProperty("voice", vid)  # type: ignore[attr-defined]
                except Exception:  # pragma: no cover
                    pass
                return


class PiperTTSProvider(TTSProvider):
    """TTS offline via Piper (modelo neural ``.onnx``) por subprocesso."""

    name = "piper"

    def __init__(self, *, model_path: str) -> None:
        self.model_path = model_path

    async def synthesize(
        self, text: str, *, voice: str | None, out_path: str
    ) -> AudioResult:
        from pathlib import Path

        if not self.model_path or not Path(self.model_path).is_file():
            raise ProviderNotConfiguredError(
                f"TTS local 'piper' exige PIPER_MODEL_PATH válido (recebi: {self.model_path!r})."
            )

        Path(out_path).parent.mkdir(parents=True, exist_ok=True)

        try:
            proc = await asyncio.create_subprocess_exec(
                "piper",
                "--model",
                self.model_path,
                "--output_file",
                out_path,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise ProviderNotConfiguredError(
                "Binário 'piper' não encontrado no PATH — instale o Piper TTS."
            ) from exc

        _, stderr = await proc.communicate(input=text.encode("utf-8"))
        if proc.returncode != 0:
            detalhe = (stderr or b"").decode("utf-8", "replace")[:300]
            raise ProviderError(f"piper falhou (rc={proc.returncode}): {detalhe}")

        try:
            duracao = audio.wav_duration(out_path)
        except Exception:  # noqa: BLE001 - melhor-esforço
            duracao = 0.0
        return AudioResult(path=out_path, sample_rate=22_050, duration_s=duracao)


def build_local_tts(*, engine: str, piper_model_path: str = "") -> TTSProvider:
    """Seleciona o engine de TTS local conforme a configuração.

    Retorna :class:`PiperTTSProvider` quando ``engine='piper'`` e há um caminho
    de modelo; caso contrário, recai no :class:`Pyttsx3TTSProvider` padrão.
    """
    if engine.lower() == "piper" and piper_model_path:
        return PiperTTSProvider(model_path=piper_model_path)
    if engine.lower() == "piper" and not piper_model_path:
        logger.warning(
            "TTS_PROVIDER local=piper sem PIPER_MODEL_PATH; usando pyttsx3 como fallback."
        )
    return Pyttsx3TTSProvider()
