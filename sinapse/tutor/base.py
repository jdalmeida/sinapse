"""Geradores de artefatos de estudo — hierarquia *template method*.

Cada formato (resumo, P&R, flashcards, conteúdo, podcast) é uma subclasse de
:class:`Generator`. A subclasse só descreve **o que** quer do modelo
(``_system_prompt``, ``_build_prompt``, ``_parse``); o **como** — montar o
contexto de grounding, chamar o LLM, anexar fontes e timestamp — vive uma única
vez no método-template :meth:`generate`. Trocar o provedor de LLM não muda nada
aqui: os geradores dependem só da abstração :class:`LLMProvider`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Generic, TypeVar

from ..config import settings
from ..domain.models import Artefato, TipoArtefato
from ..knowledge.base import GroundedContext, KnowledgeBase
from ..providers.base import LLMProvider

TArtefato = TypeVar("TArtefato", bound=Artefato)


class EmptyKnowledgeBaseError(RuntimeError):
    """Tentou gerar sem nenhum material indexado — não há o que ancorar."""


@dataclass(slots=True)
class GenerationRequest:
    """Parâmetros de uma geração de estudo."""

    curso: str
    foco: str | None = None  # tópico/assunto específico, se houver
    n_itens: int = 10  # usado por flashcards e P&R
    idioma: str = "pt-BR"
    extra: dict[str, Any] = field(default_factory=dict)


class Generator(ABC, Generic[TArtefato]):
    """Base polimórfica de todos os geradores de artefatos."""

    #: Tipo de artefato produzido (preenchido pela subclasse).
    tipo: TipoArtefato
    #: Se True, a resposta do modelo é JSON estruturado; senão, markdown.
    uses_json: bool = False

    def __init__(self, llm: LLMProvider, kb: KnowledgeBase) -> None:
        self._llm = llm
        self._kb = kb

    # -- Contrato das subclasses ------------------------------------------ #

    @abstractmethod
    def _system_prompt(self) -> str:
        """Instrução de sistema específica do formato."""

    @abstractmethod
    def _build_prompt(self, context: GroundedContext, request: GenerationRequest) -> str:
        """Monta o prompt do usuário a partir do contexto e do pedido."""

    @abstractmethod
    def _parse(
        self, raw: Any, context: GroundedContext, request: GenerationRequest
    ) -> TArtefato:
        """Converte a resposta do modelo no artefato tipado."""

    # -- Template method --------------------------------------------------- #

    async def generate(self, request: GenerationRequest) -> TArtefato:
        if self._kb.vazia:
            raise EmptyKnowledgeBaseError(
                "nenhum material indexado para o curso — rode a extração antes."
            )

        context = self._kb.assemble_context(
            request.foco, max_chars=settings.kb_max_context_chars
        )
        prompt = self._build_prompt(context, request)
        system = self._system_prompt()

        if self.uses_json:
            raw = await self._llm.generate_json(
                prompt,
                system=system,
                temperature=settings.llm_temperature,
                max_output_tokens=settings.llm_max_output_tokens,
            )
        else:
            raw = await self._llm.complete(
                prompt,
                system=system,
                temperature=settings.llm_temperature,
                max_output_tokens=settings.llm_max_output_tokens,
            )

        artefato = self._parse(raw, context, request)
        self._finalizar(artefato, context, request)
        return artefato

    # -- Pós-processamento comum ------------------------------------------ #

    def _finalizar(
        self, artefato: TArtefato, context: GroundedContext, request: GenerationRequest
    ) -> None:
        if not artefato.curso:
            artefato.curso = request.curso
        if not artefato.fontes:
            artefato.fontes = list(context.fontes)
        if artefato.gerado_em is None:
            artefato.gerado_em = datetime.now(timezone.utc)

    # -- Helper de prompt -------------------------------------------------- #

    @staticmethod
    def _bloco_material(context: GroundedContext) -> str:
        """Cabeçalho padrão com o material — reforça o grounding em todo prompt."""
        return (
            "MATERIAL DA DISCIPLINA (baseie-se SOMENTE nisto; cite as fontes):\n"
            f"{context.texto}\n"
        )
