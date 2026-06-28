"""Gerador de flashcards — recall ativo, JSON ancorado no material.

O :class:`FlashcardGenerator` produz cartões frente/verso (estilo *active
recall*) a partir do material indexado, em JSON, e os converte em
:class:`Flashcards`. Cada cartão preserva a ``fonte`` para manter o grounding.
"""

from __future__ import annotations

from typing import Any

from ..domain.models import Flashcard, Flashcards, TipoArtefato
from ..knowledge.base import GroundedContext
from ._jsonutil import lista_de_registros, para_fonte
from .base import GenerationRequest, Generator

_SYSTEM = """\
Você é um TUTOR acadêmico que cria flashcards de estudo (recall ativo) a partir \
do material da disciplina, em português brasileiro.

REGRAS DE FIDELIDADE (grounding):
- Use SOMENTE o MATERIAL fornecido; não traga conhecimento externo nem invente.
- "frente" é uma pergunta/termo curto que força a lembrança; "verso" é a \
resposta/definição precisa, fiel ao material.
- Preencha "fonte" com o título do material de origem (cabeçalhos \
"===== FONTE: ... =====").
- Se o material não sustentar a quantidade pedida, gere menos cartões.
- Responda APENAS com JSON válido, sem comentários nem cercas de markdown.
"""


class FlashcardGenerator(Generator[Flashcards]):
    """Gera flashcards de recall ativo, fiéis ao material, em JSON."""

    tipo: TipoArtefato = TipoArtefato.FLASHCARDS
    uses_json: bool = True

    def _system_prompt(self) -> str:
        return _SYSTEM

    def _build_prompt(
        self, context: GroundedContext, request: GenerationRequest
    ) -> str:
        partes: list[str] = [self._bloco_material(context)]
        if request.foco:
            partes.append(f"FOCO: priorize cartões sobre '{request.foco}'.")
        partes.append(
            f"TAREFA: gere até {request.n_itens} flashcards de recall ativo "
            "cobrindo os conceitos, definições e fatos mais importantes.\n"
            "Formato de saída — um ARRAY JSON de objetos:\n"
            '[{"frente": "<pergunta/termo>", "verso": "<resposta/definição>", '
            '"fonte": "<título do material>"}]\n'
            "Cada frente deve ter uma única ideia testável; cada verso deve ser "
            "conciso e fiel ao material."
        )
        return "\n\n".join(partes)

    def _parse(
        self, raw: Any, context: GroundedContext, request: GenerationRequest
    ) -> Flashcards:
        cartoes: list[Flashcard] = []
        registros = lista_de_registros(
            raw,
            chaves=("cartoes", "flashcards", "cards", "itens", "items"),
            campos=("frente", "verso", "front", "back"),
        )
        for item in registros:
            frente = str(item.get("frente") or item.get("front") or "").strip()
            verso = str(item.get("verso") or item.get("back") or "").strip()
            if not frente or not verso:
                continue
            cartoes.append(
                Flashcard(
                    frente=frente,
                    verso=verso,
                    fonte=para_fonte(item.get("fonte") or item.get("source")),
                )
            )
        return Flashcards(titulo=_titulo(request), cartoes=cartoes)


# --------------------------------------------------------------------------- #
# Helpers de parsing (tolerantes ao formato do modelo)
# --------------------------------------------------------------------------- #


def _titulo(request: GenerationRequest) -> str:
    base = f"Flashcards — {request.curso}"
    return f"{base}: {request.foco}" if request.foco else base
