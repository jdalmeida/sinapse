"""Base de conhecimento — o grounding fiel ao material da disciplina.

O pitch do SINAPSE é claro: nada de IA genérica. Tudo o que se gera deve estar
*ancorado* nos PDFs/slides reais da matéria, com fonte rastreável. A
:class:`KnowledgeBase` é a abstração que acumula `Material`s e monta o contexto
que alimenta os geradores.

A implementação padrão é :class:`LongContextKnowledgeBase` (em
``long_context.py``): aproveita a janela longa do Gemini concatenando os
materiais com cabeçalhos de fonte. Uma estratégia de RAG por recuperação pode
ser plugada no futuro como outra subclasse — sem mudar os geradores.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..domain.models import Fonte, Material


@dataclass(slots=True)
class GroundedContext:
    """Contexto montado a partir dos materiais, pronto para o prompt."""

    texto: str
    fontes: list[Fonte] = field(default_factory=list)
    materiais: list[str] = field(default_factory=list)
    truncado: bool = False

    @property
    def vazio(self) -> bool:
        return not self.texto.strip()


class KnowledgeBase(ABC):
    """Acumula materiais e monta o contexto de grounding para os geradores."""

    def __init__(self) -> None:
        self._materiais: list[Material] = []

    def add_material(self, material: Material) -> None:
        if material.texto.strip():
            self._materiais.append(material)

    def add_materials(self, materiais: list[Material]) -> None:
        for m in materiais:
            self.add_material(m)

    @property
    def materiais(self) -> list[Material]:
        return list(self._materiais)

    @property
    def vazia(self) -> bool:
        return not self._materiais

    def titulos(self) -> list[str]:
        return [m.titulo for m in self._materiais]

    @abstractmethod
    def assemble_context(
        self, query: str | None = None, *, max_chars: int
    ) -> GroundedContext:
        """Monta o contexto (texto + fontes) respeitando ``max_chars``."""
