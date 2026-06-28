"""Gerador de resumos — markdown fiel ao material da disciplina.

O :class:`SummaryGenerator` produz um resumo estruturado em markdown (pt-BR)
ancorado SOMENTE nos materiais indexados do curso. Como a saída é texto livre
(``uses_json=False``), o ``_parse`` apenas embrulha o markdown no artefato
:class:`Resumo` — o grounding mora no prompt.
"""

from __future__ import annotations

from typing import Any

from ..domain.models import Resumo, TipoArtefato
from ..knowledge.base import GroundedContext
from .base import GenerationRequest, Generator

#: Instrução de sistema — define o papel e as regras de fidelidade ao material.
_SYSTEM = """\
Você é um TUTOR acadêmico fiel ao material da disciplina. Sua função é resumir \
o conteúdo de estudo do aluno em português brasileiro, em markdown.

REGRAS DE FIDELIDADE (grounding):
- Baseie-se EXCLUSIVAMENTE no MATERIAL fornecido. Não acrescente conhecimento \
externo, não invente fatos, números, autores ou datas que não estejam no texto.
- Cite as fontes: ao tratar de um ponto, indique de qual material/seção ele \
veio (use os títulos que aparecem nos cabeçalhos "===== FONTE: ... =====").
- Se o material for insuficiente ou não cobrir o foco pedido, diga isso \
explicitamente em vez de preencher com suposições.
- Preserve a terminologia técnica do material; não simplifique a ponto de \
distorcer o sentido.
"""


class SummaryGenerator(Generator[Resumo]):
    """Resume o material do curso em markdown estruturado e fiel."""

    tipo: TipoArtefato = TipoArtefato.RESUMO
    uses_json: bool = False

    def _system_prompt(self) -> str:
        return _SYSTEM

    def _build_prompt(
        self, context: GroundedContext, request: GenerationRequest
    ) -> str:
        partes: list[str] = [self._bloco_material(context)]
        if request.foco:
            partes.append(
                f"FOCO DO RESUMO: concentre-se em '{request.foco}'. Se o material "
                "não abordar esse foco, avise."
            )
        partes.append(
            "TAREFA: escreva um resumo de estudo em markdown, em português "
            "brasileiro, com esta estrutura:\n"
            "## Visão geral\n"
            "Um parágrafo situando o tema a partir do material.\n\n"
            "## Tópicos principais\n"
            "Subseções (###) para cada tópico relevante, com explicações fiéis "
            "ao material e indicação da fonte.\n\n"
            "## Pontos-chave\n"
            "Lista com marcadores dos fatos/definições mais importantes para "
            "revisar.\n\n"
            "Cite as fontes ao longo do texto e não saia do que está no material."
        )
        return "\n\n".join(partes)

    def _parse(
        self, raw: Any, context: GroundedContext, request: GenerationRequest
    ) -> Resumo:
        markdown = (raw or "").strip() if isinstance(raw, str) else str(raw)
        return Resumo(titulo=_titulo(request), markdown=markdown)


def _titulo(request: GenerationRequest) -> str:
    base = f"Resumo — {request.curso}"
    return f"{base}: {request.foco}" if request.foco else base
