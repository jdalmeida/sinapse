"""Podcast de estudo em dois estágios: roteiro (LLM) → áudio (TTS).

A produção é deliberadamente dividida em duas responsabilidades polimórficas:

* :class:`PodcastScriptGenerator` — um :class:`Generator` que pede ao LLM um
  roteiro de diálogo entre dois apresentadores (estilo NotebookLM), em JSON, e o
  converte em :class:`RoteiroPodcast`.
* :class:`PodcastProducer` — recebe um :class:`TTSProvider` qualquer e sintetiza
  o áudio do roteiro, devolvendo um :class:`Podcast` finalizado.

Separar roteiro de síntese deixa o texto auditável (e fiel ao material) antes de
gastar uma chamada de TTS, e permite trocar a voz (Gemini ou local) sem mexer no
gerador de roteiro.
"""

from __future__ import annotations

from typing import Any

from ..domain.models import (
    FalaPodcast,
    Podcast,
    RoteiroPodcast,
    TipoArtefato,
)
from ..knowledge.base import GroundedContext
from ..providers.base import SpeakerTurn, TTSProvider
from .base import GenerationRequest, Generator

#: Apresentadores padrão do diálogo (estilo NotebookLM, dois locutores).
LOCUTOR_A = "Ana"
LOCUTOR_B = "Bruno"

_SYSTEM = """\
Você é o roteirista de um PODCAST de estudo no estilo NotebookLM: dois \
apresentadores conversam de forma leve e envolvente sobre o material da \
disciplina, em português brasileiro.

REGRAS DE FIDELIDADE (grounding):
- O conteúdo da conversa deve vir SOMENTE do MATERIAL fornecido. Pode haver \
naturalidade e bom humor na forma, mas nada de fatos inventados ou \
conhecimento externo.
- Os apresentadores devem, ao longo da conversa, referenciar de onde vêm as \
informações (os materiais nos cabeçalhos "===== FONTE: ... =====").
- Se o material for limitado, mantenha o roteiro curto e honesto sobre os \
limites, sem encher de suposições.
- Responda APENAS com JSON válido, sem comentários nem cercas de markdown.
"""


class PodcastScriptGenerator(Generator[RoteiroPodcast]):
    """Gera o roteiro de diálogo de dois apresentadores (JSON), fiel ao material."""

    tipo: TipoArtefato = TipoArtefato.PODCAST
    uses_json: bool = True

    def _system_prompt(self) -> str:
        return _SYSTEM

    def _build_prompt(
        self, context: GroundedContext, request: GenerationRequest
    ) -> str:
        partes: list[str] = [self._bloco_material(context)]
        if request.foco:
            partes.append(f"FOCO: conduza a conversa em torno de '{request.foco}'.")
        partes.append(
            f"TAREFA: escreva um roteiro de podcast em que os apresentadores "
            f"'{LOCUTOR_A}' e '{LOCUTOR_B}' explicam o material conversando, com "
            "entre 12 e 20 falas alternadas.\n"
            "Formato de saída — um OBJETO JSON:\n"
            "{\n"
            '  "titulo": "<título do episódio>",\n'
            '  "falas": [{"locutor": "Ana", "texto": "..."}, '
            '{"locutor": "Bruno", "texto": "..."}]\n'
            "}\n"
            "Comece com uma breve abertura, desenvolva os pontos centrais do "
            "material em diálogo natural e encerre com uma síntese. Linguagem "
            "falada (será convertida em áudio), porém fiel ao conteúdo."
        )
        return "\n\n".join(partes)

    def _parse(
        self, raw: Any, context: GroundedContext, request: GenerationRequest
    ) -> RoteiroPodcast:
        obj = raw if isinstance(raw, dict) else {}
        titulo = str(obj.get("titulo") or obj.get("title") or "").strip() or _titulo(
            request
        )
        bruto = obj.get("falas") or obj.get("dialogo") or obj.get("turns")
        if not isinstance(bruto, list) and isinstance(raw, list):
            bruto = raw
        falas: list[FalaPodcast] = []
        for item in bruto if isinstance(bruto, list) else []:
            if not isinstance(item, dict):
                continue
            locutor = str(
                item.get("locutor") or item.get("speaker") or item.get("nome") or ""
            ).strip()
            texto = str(item.get("texto") or item.get("text") or "").strip()
            if not texto:
                continue
            falas.append(FalaPodcast(locutor=locutor or LOCUTOR_A, texto=texto))
        return RoteiroPodcast(titulo=titulo, falas=falas)


class PodcastProducer:
    """Sintetiza o áudio de um :class:`RoteiroPodcast` com qualquer TTS."""

    def __init__(self, tts: TTSProvider) -> None:
        self._tts = tts

    async def produce(
        self,
        roteiro: RoteiroPodcast,
        *,
        out_path: str,
        voices: dict[str, str] | None = None,
    ) -> Podcast:
        """Renderiza o diálogo em áudio e devolve o :class:`Podcast` finalizado.

        Os dois primeiros locutores distintos do roteiro são mapeados para as
        vozes disponíveis (``voices``); locutores sem voz explícita caem no
        padrão do provedor de TTS.
        """
        distintos = _locutores_distintos(roteiro)
        mapa = _mapear_vozes(distintos, voices)

        turns = [SpeakerTurn(speaker=f.locutor, text=f.texto) for f in roteiro.falas]
        resultado = await self._tts.synthesize_dialogue(
            turns, voices=mapa, out_path=out_path
        )

        podcast = Podcast(
            titulo=roteiro.titulo,
            roteiro=roteiro,
            audio_path=resultado.path,
            duracao_estimada_s=resultado.duration_s,
            fontes=list(roteiro.fontes),
            curso=roteiro.curso,
        )
        return podcast


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _titulo(request: GenerationRequest) -> str:
    base = f"Podcast — {request.curso}"
    return f"{base}: {request.foco}" if request.foco else base


def _locutores_distintos(roteiro: RoteiroPodcast) -> list[str]:
    distintos: list[str] = []
    for fala in roteiro.falas:
        if fala.locutor not in distintos:
            distintos.append(fala.locutor)
    return distintos


def _mapear_vozes(
    distintos: list[str], voices: dict[str, str] | None
) -> dict[str, str]:
    """Constrói o mapa locutor→voz para os dois primeiros locutores distintos.

    Aceita ``voices`` já indexado por locutor (usado direto) ou um dicionário
    qualquer de vozes, distribuídas por ordem de aparição.
    """
    if not voices:
        return {}
    if any(loc in voices for loc in distintos):
        return dict(voices)
    nomes_voz = list(voices.values())
    return {
        loc: nomes_voz[i] for i, loc in enumerate(distintos[: len(nomes_voz)])
    }
