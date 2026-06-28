"""Fachada de tutoria — orquestra geração e persistência dos artefatos.

O :class:`TutorService` é o ponto de entrada usado pelo bot do Telegram e pelo
REPL de terminal. Cada método:

1. monta uma :class:`LongContextKnowledgeBase` com os materiais já indexados do
   curso (via ``materiais_repo``), levantando :class:`EmptyKnowledgeBaseError`
   se não houver nada que ancore a geração;
2. roda o :class:`Generator` apropriado (polimórfico sobre o LLM injetado);
3. persiste o artefato (best-effort) e devolve o objeto tipado.

O serviço não conhece SDKs concretos: recebe um :class:`LLMProvider` e um
:class:`TTSProvider` já construídos pela fábrica de provedores.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ..config import settings
from ..domain.models import Artefato, Conteudo, Flashcards, Podcast, QA, Resumo
from ..knowledge.long_context import LongContextKnowledgeBase
from ..providers.base import LLMProvider, TTSProvider
from .base import EmptyKnowledgeBaseError, GenerationRequest
from .content import ContentGenerator
from .flashcards import FlashcardGenerator
from .podcast import PodcastProducer, PodcastScriptGenerator
from .qa import QAGenerator
from .summary import SummaryGenerator

if TYPE_CHECKING:  # repositórios definidos no módulo de persistência.
    from ..persistence.repository import ArtefatoRepository, MaterialRepository


class TutorService:
    """Orquestra a geração de artefatos de estudo a partir do material indexado."""

    def __init__(
        self,
        llm: LLMProvider,
        tts: TTSProvider,
        materiais_repo: "MaterialRepository",
        artefatos_repo: "ArtefatoRepository",
    ) -> None:
        self._llm = llm
        self._tts = tts
        self._materiais = materiais_repo
        self._artefatos = artefatos_repo

    # ------------------------------------------------------------------ #
    # Geração de artefatos
    # ------------------------------------------------------------------ #

    async def resumo(self, curso: str, foco: str | None = None) -> Resumo:
        kb = await self._kb_do_curso(curso)
        gerador = SummaryGenerator(self._llm, kb)
        artefato = await gerador.generate(GenerationRequest(curso=curso, foco=foco))
        await self._persistir(artefato)
        return artefato

    async def qa(self, curso: str, *, n: int = 10, foco: str | None = None) -> QA:
        kb = await self._kb_do_curso(curso)
        gerador = QAGenerator(self._llm, kb)
        artefato = await gerador.generate(
            GenerationRequest(curso=curso, foco=foco, n_itens=n)
        )
        await self._persistir(artefato)
        return artefato

    async def flashcards(
        self, curso: str, *, n: int = 12, foco: str | None = None
    ) -> Flashcards:
        kb = await self._kb_do_curso(curso)
        gerador = FlashcardGenerator(self._llm, kb)
        artefato = await gerador.generate(
            GenerationRequest(curso=curso, foco=foco, n_itens=n)
        )
        await self._persistir(artefato)
        return artefato

    async def conteudo(self, curso: str, foco: str | None = None) -> Conteudo:
        kb = await self._kb_do_curso(curso)
        gerador = ContentGenerator(self._llm, kb)
        artefato = await gerador.generate(GenerationRequest(curso=curso, foco=foco))
        await self._persistir(artefato)
        return artefato

    async def podcast(self, curso: str, foco: str | None = None) -> Podcast:
        kb = await self._kb_do_curso(curso)
        gerador = PodcastScriptGenerator(self._llm, kb)
        roteiro = await gerador.generate(GenerationRequest(curso=curso, foco=foco))

        out_path = self._caminho_audio(curso)
        vozes = self._vozes_para(roteiro)
        produtor = PodcastProducer(self._tts)
        podcast = await produtor.produce(roteiro, out_path=str(out_path), voices=vozes)
        if not podcast.curso:
            podcast.curso = curso

        await self._persistir(podcast)
        return podcast

    # ------------------------------------------------------------------ #
    # Consulta
    # ------------------------------------------------------------------ #

    async def cursos_disponiveis(self) -> list[str]:
        """Cursos distintos que já possuem material indexado."""
        return await self._materiais.cursos()

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    async def _kb_do_curso(self, curso: str) -> LongContextKnowledgeBase:
        """Monta a base de conhecimento do curso a partir do material persistido.

        Observação: assíncrono (diferente da assinatura ``def`` do esboço) porque
        o repositório de materiais é assíncrono — a leitura precisa ser aguardada.
        """
        materiais = await self._materiais.por_curso(curso)
        kb = LongContextKnowledgeBase()
        kb.add_materials(materiais)
        if kb.vazia:
            raise EmptyKnowledgeBaseError(
                f"nenhum material indexado para o curso '{curso}' — "
                "rode a extração (/sync) antes de gerar."
            )
        return kb

    async def _persistir(self, artefato: Artefato) -> None:
        """Persiste o artefato de forma best-effort (falha não derruba a geração)."""
        try:
            await self._artefatos.salvar(artefato)
        except Exception as exc:  # noqa: BLE001 - persistência é best-effort
            logger.warning(
                "Falha ao persistir artefato {} do curso '{}': {}",
                artefato.tipo,
                artefato.curso,
                exc,
            )

    @staticmethod
    def _caminho_audio(curso: str) -> Path:
        """Caminho de saída do áudio do podcast sob ``settings.media_dir``."""
        settings.media_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^\w]+", "_", curso.lower()).strip("_") or "curso"
        carimbo = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return settings.media_dir / f"podcast_{slug}_{carimbo}.wav"

    @staticmethod
    def _vozes_para(roteiro) -> dict[str, str]:
        """Mapeia os dois primeiros locutores distintos às vozes configuradas."""
        distintos: list[str] = []
        for fala in roteiro.falas:
            if fala.locutor not in distintos:
                distintos.append(fala.locutor)
        vozes = [settings.gemini_tts_voice_a, settings.gemini_tts_voice_b]
        return {loc: vozes[i] for i, loc in enumerate(distintos[:2])}
