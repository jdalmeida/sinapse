"""Grounding por contexto longo — a estratégia padrão do SINAPSE.

Concatena os materiais da disciplina, cada um com um cabeçalho de fonte, até o
teto de caracteres. Simples, fiel e ideal para a janela longa do Gemini: o
modelo enxerga o material inteiro e cita de onde tirou cada afirmação.

Quando há `query`, faz um leve ranqueamento por sobreposição de termos para
priorizar os materiais mais relevantes dentro do orçamento — sem embeddings.
"""

from __future__ import annotations

import re

from ..domain.models import Fonte, Material
from .base import GroundedContext, KnowledgeBase

_PALAVRA = re.compile(r"\w{3,}", re.UNICODE)


def _termos(texto: str) -> set[str]:
    return {t.lower() for t in _PALAVRA.findall(texto)}


class LongContextKnowledgeBase(KnowledgeBase):
    """Junta o material inteiro (ou o mais relevante) num único contexto."""

    def assemble_context(
        self, query: str | None = None, *, max_chars: int
    ) -> GroundedContext:
        materiais = self._ordenar(query)

        partes: list[str] = []
        fontes: list[Fonte] = []
        usados: list[str] = []
        restante = max_chars
        truncado = False

        for m in materiais:
            cabecalho = f"\n===== FONTE: {m.titulo} (curso: {m.curso}) =====\n"
            corpo = m.texto.strip()
            disponivel = restante - len(cabecalho)
            if disponivel <= 200:
                truncado = True
                break
            if len(corpo) > disponivel:
                corpo = corpo[:disponivel]
                truncado = True
            bloco = cabecalho + corpo
            partes.append(bloco)
            usados.append(m.titulo)
            fontes.append(Fonte(material=m.titulo))
            restante -= len(bloco)
            if m.truncado:
                truncado = True

        return GroundedContext(
            texto="".join(partes).strip(),
            fontes=fontes,
            materiais=usados,
            truncado=truncado,
        )

    def _ordenar(self, query: str | None) -> list[Material]:
        if not query:
            return self._materiais
        termos_q = _termos(query)
        if not termos_q:
            return self._materiais

        def score(m: Material) -> int:
            return len(termos_q & _termos(m.titulo + " " + m.texto[:4_000]))

        return sorted(self._materiais, key=score, reverse=True)
