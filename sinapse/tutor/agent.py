"""Agente de grounding — coleta material do Moodle por function-calling.

O :class:`GroundingAgent` roda um loop MANUAL de chamadas de ferramenta (como o
``Orientador`` do moodlebot), mas falando a língua NEUTRA de
:mod:`sinapse.providers.base`: o mesmo loop funciona com Gemini OU Ollama, pois
depende apenas da abstração :class:`LLMProvider` e do :class:`MoodleToolset`.

O modelo decide quais cursos abrir, quais atividades ler e quais arquivos
baixar; cada resultado de ferramenta volta truncado (orçamento de contexto) como
mensagem ``tool``. Ao fim, os materiais que o toolset acumulou viram uma
:class:`LongContextKnowledgeBase` pronta para alimentar os geradores.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from loguru import logger

from ..config import settings
from ..knowledge.base import KnowledgeBase
from ..knowledge.long_context import LongContextKnowledgeBase
from ..providers.base import LLMProvider, Message

if TYPE_CHECKING:  # evita importar o módulo do Moodle em tempo de carga.
    from ..moodle.toolset import MoodleToolset

_SYSTEM = """\
Você é um agente de pesquisa acadêmica. Sua missão é VARRER o Moodle do aluno e \
reunir os materiais de aula relevantes para um curso e um foco de estudo — você \
NÃO escreve resumos nem respostas, apenas coleta o material para outra etapa.

Você dispõe de ferramentas somente-leitura: listar_cursos (descobrir os cursos), \
obter_curso (ver seções e atividades de um curso), obter_atividade (abrir uma \
atividade e ver seus anexos) e baixar_arquivo (baixar e ler um material anexo).

ESTRATÉGIA:
- Comece localizando o curso pedido (listar_cursos) e explore suas seções \
(obter_curso).
- Baixe (baixar_arquivo) os materiais que tratam do foco de estudo — priorize \
PDFs, slides e documentos de aula.
- Não baixe o mesmo arquivo duas vezes nem fuja do curso/foco pedidos.
- Quando tiver reunido material suficiente sobre o foco, responda em uma frase \
curta que a coleta terminou (sem resumir o conteúdo).
"""


class GroundingAgent:
    """Reúne materiais do Moodle e devolve uma base de conhecimento ancorada."""

    def __init__(self, llm: LLMProvider, toolset: "MoodleToolset") -> None:
        self._llm = llm
        self._toolset = toolset

    async def gather(self, curso: str, foco: str) -> KnowledgeBase:
        """Executa o loop agêntico e devolve a KB com o material coletado."""
        tools = self._toolset.tools()
        teto = settings.agent_tool_result_max_chars
        mensagens: list[Message] = [Message.user(self._prompt_inicial(curso, foco))]

        for iteracao in range(settings.agent_max_iterations):
            resposta = await self._llm.generate(
                mensagens,
                system=_SYSTEM,
                tools=tools,
                temperature=settings.llm_temperature,
            )
            if not resposta.wants_tools:
                logger.debug(
                    "GroundingAgent encerrou na iteração {} sem novas ferramentas.",
                    iteracao,
                )
                break

            # Preserva o pedido do modelo no histórico antes de responder.
            mensagens.append(
                Message.assistant(resposta.text, tool_calls=resposta.tool_calls)
            )
            for chamada in resposta.tool_calls:
                resultado = await self._toolset.dispatch(chamada.name, chamada.args)
                payload = _clamp_json(resultado, teto)
                mensagens.append(
                    Message.tool(
                        chamada.name,
                        json.dumps(payload, ensure_ascii=False),
                    )
                )
                logger.debug(
                    "GroundingAgent: {}({}) -> {}",
                    chamada.name,
                    chamada.args,
                    _resumo_resultado(resultado),
                )
        else:
            logger.warning(
                "GroundingAgent atingiu agent_max_iterations ({}) — encerrando coleta.",
                settings.agent_max_iterations,
            )

        materiais = self._toolset.materiais_coletados()
        logger.info(
            "GroundingAgent coletou {} material(is) para curso='{}', foco='{}'.",
            len(materiais),
            curso,
            foco,
        )
        kb = LongContextKnowledgeBase()
        kb.add_materials(materiais)
        return kb

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    @staticmethod
    def _prompt_inicial(curso: str, foco: str) -> str:
        partes = [
            "Reúna os materiais de aula relevantes para estudo.",
            f"CURSO: {curso}",
        ]
        if foco:
            partes.append(f"FOCO DE ESTUDO: {foco}")
        partes.append(
            "Use as ferramentas para localizar o curso, explorar suas seções e "
            "baixar os materiais que tratam do foco."
        )
        return "\n".join(partes)


# --------------------------------------------------------------------------- #
# Helpers de orçamento de contexto
# --------------------------------------------------------------------------- #


def _clamp_json(valor: Any, max_chars: int) -> Any:
    """Trunca recursivamente strings grandes para caber no contexto do modelo."""
    if isinstance(valor, str):
        return valor[:max_chars] + "…[truncado]" if len(valor) > max_chars else valor
    if isinstance(valor, list):
        return [_clamp_json(v, max_chars) for v in valor]
    if isinstance(valor, dict):
        return {k: _clamp_json(v, max_chars) for k, v in valor.items()}
    return valor


def _resumo_resultado(resultado: Any) -> str:
    """Linha curta para o log de depuração da coleta."""
    if isinstance(resultado, dict) and "error" in resultado:
        return f"erro: {resultado['error']}"
    if isinstance(resultado, list):
        return f"{len(resultado)} item(ns)"
    if isinstance(resultado, dict):
        chaves = ", ".join(list(resultado.keys())[:6])
        return f"{{{chaves}}}"
    return str(resultado)[:80]
