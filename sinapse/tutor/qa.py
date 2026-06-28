"""Gerador de perguntas e respostas (P&R) — JSON estruturado e ancorado.

O :class:`QAGenerator` pede ao modelo um conjunto de pares pergunta/resposta no
formato JSON e os converte em :class:`QA`. Cada par carrega a ``fonte`` (título
do material) para manter o grounding rastreável.
"""

from __future__ import annotations

from typing import Any

from ..domain.models import ParQA, QA, TipoArtefato
from ..knowledge.base import GroundedContext
from ._jsonutil import lista_de_registros, para_fonte
from .base import GenerationRequest, Generator

_SYSTEM = """\
Você é um TUTOR acadêmico que elabora perguntas e respostas de estudo a partir \
do material da disciplina, em português brasileiro.

REGRAS DE FIDELIDADE (grounding):
- Use SOMENTE o MATERIAL fornecido. Cada resposta deve ser sustentável apenas \
pelo texto dado — nada de conhecimento externo ou suposições.
- Em cada par, preencha "fonte" com o título do material de onde a resposta foi \
extraída (os títulos aparecem em "===== FONTE: ... =====").
- Se o material não permitir gerar a quantidade pedida com fidelidade, gere \
menos pares — qualidade e fidelidade acima da quantidade.
- Responda APENAS com JSON válido, sem comentários nem cercas de markdown.
"""


class QAGenerator(Generator[QA]):
    """Gera pares pergunta/resposta fiéis ao material, em JSON."""

    tipo: TipoArtefato = TipoArtefato.QA
    uses_json: bool = True

    def _system_prompt(self) -> str:
        return _SYSTEM

    def _build_prompt(
        self, context: GroundedContext, request: GenerationRequest
    ) -> str:
        partes: list[str] = [self._bloco_material(context)]
        if request.foco:
            partes.append(f"FOCO: priorize perguntas sobre '{request.foco}'.")
        partes.append(
            f"TAREFA: gere até {request.n_itens} pares de pergunta e resposta de "
            "estudo, cobrindo os pontos mais importantes do material.\n"
            "Formato de saída — um ARRAY JSON de objetos:\n"
            '[{"pergunta": "...", "resposta": "...", "fonte": "<título do material>"}]\n'
            "As perguntas devem estimular o raciocínio; as respostas devem ser "
            "completas, porém fiéis ao material."
        )
        return "\n\n".join(partes)

    def _parse(
        self, raw: Any, context: GroundedContext, request: GenerationRequest
    ) -> QA:
        pares: list[ParQA] = []
        registros = lista_de_registros(
            raw,
            chaves=("pares", "qa", "perguntas", "itens", "items"),
            campos=("pergunta", "resposta", "question", "answer"),
        )
        for item in registros:
            pergunta = str(item.get("pergunta") or item.get("question") or "").strip()
            resposta = str(item.get("resposta") or item.get("answer") or "").strip()
            if not pergunta or not resposta:
                continue
            pares.append(
                ParQA(
                    pergunta=pergunta,
                    resposta=resposta,
                    fonte=para_fonte(item.get("fonte") or item.get("source")),
                )
            )
        return QA(titulo=_titulo(request), pares=pares)


# --------------------------------------------------------------------------- #
# Helpers de parsing (tolerantes ao formato do modelo)
# --------------------------------------------------------------------------- #


def _titulo(request: GenerationRequest) -> str:
    base = f"P&R — {request.curso}"
    return f"{base}: {request.foco}" if request.foco else base
