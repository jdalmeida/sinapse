"""Utilitários de áudio WAV usando só a biblioteca padrão (``wave``).

Mantém o SINAPSE sem dependência de FFmpeg/pydub para o caminho básico:
provedores de TTS escrevem PCM 16-bit mono e estes helpers empacotam/concatenam
em WAV. Mídia mais elaborada (música de fundo, mp3) fica como evolução futura.
"""

from __future__ import annotations

import wave
from pathlib import Path

from .base import AudioResult


def pcm_to_wav(
    pcm: bytes,
    out_path: str,
    *,
    sample_rate: int = 24_000,
    channels: int = 1,
    sample_width: int = 2,
) -> AudioResult:
    """Empacota PCM bruto em um arquivo WAV e devolve seus metadados."""
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    frames = len(pcm) / (channels * sample_width)
    return AudioResult(
        path=out_path,
        sample_rate=sample_rate,
        duration_s=frames / sample_rate if sample_rate else 0.0,
    )


def concat_wavs(paths: list[str], out_path: str) -> AudioResult:
    """Concatena vários WAVs (mesmos parâmetros) em um só.

    Insere ~250 ms de silêncio entre as falas para um ritmo natural de podcast.
    """
    if not paths:
        raise ValueError("nenhum WAV para concatenar")

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(paths[0], "rb") as primeiro:
        params = primeiro.getparams()
        sample_rate = primeiro.getframerate()

    silencio = b"\x00" * int(sample_rate * 0.25) * params.sampwidth * params.nchannels
    total_frames = 0
    with wave.open(out_path, "wb") as saida:
        saida.setparams(params)
        for i, p in enumerate(paths):
            with wave.open(p, "rb") as wf:
                dados = wf.readframes(wf.getnframes())
            if i > 0:
                saida.writeframes(silencio)
                total_frames += len(silencio) // (params.sampwidth * params.nchannels)
            saida.writeframes(dados)
            total_frames += len(dados) // (params.sampwidth * params.nchannels)

    return AudioResult(
        path=out_path,
        sample_rate=sample_rate,
        duration_s=total_frames / sample_rate if sample_rate else 0.0,
    )


def wav_duration(path: str) -> float:
    """Duração em segundos de um WAV."""
    with wave.open(path, "rb") as wf:
        rate = wf.getframerate()
        return wf.getnframes() / rate if rate else 0.0
