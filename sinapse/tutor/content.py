"""Gerador de conteúdo de estudo — documento estruturado ao estilo NotebookLM.

O :class:`ContentGenerator` produz um *briefing doc*: introdução, conceitos-chave
e seções temáticas, tudo em JSON e ancorado no material. O ``_parse`` constrói o
:class:`Conteudo` com suas :class:`SecaoConteudo`s.
"""

from __future__ import annotations

from typing import Any

from ..domain.models import Conteudo, SecaoConteudo, TipoArtefato
from ..knowledge.base import GroundedContext
from .base import GenerationRequest, Generator

_SYSTEM = """\
Você é um TUTOR acadêmico que elabora um documento de estudo estruturado \
(briefing doc, ao estilo NotebookLM) a partir do material da disciplina, em \
português brasileiro.

REGRAS DE FIDELIDADE (grounding):
- Use SOMENTE o MATERIAL fornecido; não acrescente conhecimento externo nem \
invente fatos, números ou referências.
- Organize e explique o conteúdo de forma didática, mas sempre fiel ao texto, \
citando os materiais de origem ("===== FONTE: ... =====") nas seções.
- Se o material for insuficiente para alguma parte, registre isso em vez de \
preencher com suposições.
- Responda APENAS com JSON válido, sem comentários nem cercas de markdown.
"""


class ContentGenerator(Generator[Conteudo]):
    """Gera um documento de estudo estruturado (briefing doc) em JSON."""

    tipo: TipoArtefato = TipoArtefato.CONTEUDO
    uses_json: bool = True

    def _system_prompt(self) -> str:
        return _SYSTEM

    def _build_prompt(
        self, context: GroundedContext, request: GenerationRequest
    ) -> str:
        partes: list[str] = [self._bloco_material(context)]
        if request.foco:
            partes.append(
                f"FOCO: organize o documento em torno de '{request.foco}'."
            )
        partes.append(
            "TAREFA: produza um documento de estudo estruturado.\n"
            "Formato de saída — um OBJETO JSON:\n"
            "{\n"
            '  "titulo": "<título do documento>",\n'
            '  "introducao": "<parágrafo de contextualização, fiel ao material>",\n'
            '  "conceitos_chave": ["<conceito 1>", "<conceito 2>", ...],\n'
            '  "secoes": [{"titulo": "<título da seção>", "corpo": "<texto da seção, '
            'em markdown, citando as fontes>"}]\n'
            "}\n"
            "Cubra os tópicos centrais do material com profundidade didática, "
            "sem sair do que está escrito."
        )
        return "\n\n".join(partes)

    def _parse(
        self, raw: Any, context: GroundedContext, request: GenerationRequest
    ) -> Conteudo:
        obj = _desembrulhar(raw if isinstance(raw, dict) else {})
        titulo = str(obj.get("titulo") or obj.get("title") or "").strip() or _titulo(
            request
        )
        introducao = str(obj.get("introducao") or obj.get("introduction") or "").strip()
        conceitos = [
            str(c).strip()
            for c in _como_lista(obj.get("conceitos_chave") or obj.get("conceitos"))
            if str(c).strip()
        ]
        secoes: list[SecaoConteudo] = []
        for item in _como_lista(obj.get("secoes") or obj.get("sections")):
            if not isinstance(item, dict):
                continue
            sec_titulo = str(item.get("titulo") or item.get("title") or "").strip()
            corpo = str(item.get("corpo") or item.get("body") or "").strip()
            if not corpo and not sec_titulo:
                continue
            secoes.append(SecaoConteudo(titulo=sec_titulo or "Seção", corpo=corpo))
        return Conteudo(
            titulo=titulo,
            introducao=introducao,
            conceitos_chave=conceitos,
            secoes=secoes,
        )


# --------------------------------------------------------------------------- #
# Helpers de parsing
# --------------------------------------------------------------------------- #


def _titulo(request: GenerationRequest) -> str:
    base = f"Conteúdo — {request.curso}"
    return f"{base}: {request.foco}" if request.foco else base


def _como_lista(valor: Any) -> list[Any]:
    return valor if isinstance(valor, list) else []


# Chaves que identificam o objeto de conteúdo no nível certo.
_CHAVES_CONTEUDO = ("titulo", "title", "introducao", "secoes", "sections", "conceitos_chave")


def _desembrulhar(obj: dict) -> dict:
    """Se o modelo embrulhou o documento (ex.: ``{"documento": {...}}``),
    desce um nível até achar o dict que tem as chaves esperadas."""
    if any(c in obj for c in _CHAVES_CONTEUDO):
        return obj
    for valor in obj.values():
        if isinstance(valor, dict) and any(c in valor for c in _CHAVES_CONTEUDO):
            return valor
    return obj
