"""Ferramentas agênticas (function-calling) sobre o Moodle — neutras de SDK.

`MoodleToolset` é o adaptador fino entre QUALQUER `LLMProvider` (Gemini, Ollama
ou outro) e o :class:`MoodleReader`. Diferente do moodlebot — que falava direto
com `google.genai.types.Tool` — aqui expomos a abstração neutra
:class:`sinapse.providers.base.Tool` (JSON Schema puro). É o que prova que o
mesmo loop agêntico roda na nuvem e localmente, sem reescrever ferramenta.

Todas as ferramentas são SOMENTE-LEITURA. Nenhuma escreve no Moodle.

Controles herdados do moodlebot:
- budget global de chamadas (`settings.agent_max_tool_calls`);
- cache por (nome, args) para não rebaixar o mesmo arquivo;
- acúmulo dos `Material` baixados, para montar a base de conhecimento depois;
- erros viram `{"error": ...}` (o modelo se recupera); `SessionExpiredError`
  é re-levantado (fatal).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from loguru import logger

from ..config import settings
from ..domain.models import Material, TipoTarefa
from ..providers.base import Tool
from .reader import MoodleReader
from .session import SessionExpiredError


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_tipo(valor: object) -> TipoTarefa | None:
    if not valor:
        return None
    try:
        return TipoTarefa(str(valor).strip().lower())
    except ValueError:
        return None


class MoodleToolset:
    """Conjunto de ferramentas vivas para uma execução do agente de grounding."""

    def __init__(self, reader: MoodleReader, *, curso: str | None = None) -> None:
        self._reader = reader
        #: Rótulo de curso aplicado aos `Material` coletados (grounding).
        self._curso = curso
        self.calls_usadas = 0
        self._cache: dict[str, dict | list] = {}
        self._materiais: list[Material] = []

    # ------------------------------------------------------------------ #
    # Schema neutro exposto ao modelo
    # ------------------------------------------------------------------ #

    def tools(self) -> list[Tool]:
        """Declarações neutras (JSON Schema) entendidas por Gemini e Ollama."""
        return [
            Tool(
                name="listar_cursos",
                description=(
                    "Lista os cursos/disciplinas em que o aluno está "
                    "matriculado. Use para descobrir o contexto da disciplina "
                    "quando precisar navegar além da tarefa."
                ),
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            Tool(
                name="obter_curso",
                description=(
                    "Lista as seções e atividades de um curso (use o 'id' vindo "
                    "de listar_cursos). Útil para achar materiais de aula "
                    "relacionados à tarefa."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "curso_id": {
                            "type": "string",
                            "description": "ID numérico do curso.",
                        }
                    },
                    "required": ["curso_id"],
                },
            ),
            Tool(
                name="obter_atividade",
                description=(
                    "Abre a página de uma atividade e devolve o enunciado "
                    "completo, prazo, status de envio, arquivos anexos e links "
                    "externos. COMECE por aqui, passando a URL da tarefa."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "url_ou_cmid": {
                            "type": "string",
                            "description": (
                                "URL completa da atividade no Moodle, ou o cmid "
                                "numérico (neste caso informe também o tipo)."
                            ),
                        },
                        "tipo": {
                            "type": "string",
                            "description": (
                                "Opcional. Tipo do módulo: assignment, quiz, "
                                "forum, choice ou workshop."
                            ),
                        },
                    },
                    "required": ["url_ou_cmid"],
                },
            ),
            Tool(
                name="baixar_arquivo",
                description=(
                    "Baixa um material anexo e devolve seu texto (PDF, DOCX, "
                    "PPTX, HTML ou TXT). Use APENAS com URLs vindas do campo "
                    "'anexos' de obter_atividade/obter_curso."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": (
                                "URL do arquivo (geralmente pluginfile.php)."
                            ),
                        }
                    },
                    "required": ["url"],
                },
            ),
        ]

    # ------------------------------------------------------------------ #
    # Despacho
    # ------------------------------------------------------------------ #

    async def dispatch(self, name: str, args: dict) -> dict | list:
        """Executa a ferramenta `name`. Erros viram `{"error": ...}` para o
        modelo se recuperar; `SessionExpiredError` é re-levantado (fatal)."""
        if self.calls_usadas >= settings.agent_max_tool_calls:
            return {"error": "limite global de chamadas de ferramenta atingido"}

        args = args or {}
        chave = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        if chave in self._cache:
            return self._cache[chave]

        self.calls_usadas += 1
        try:
            resultado = await self._executar(name, args)
        except SessionExpiredError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("Ferramenta {} falhou: {}", name, e)
            return {"error": str(e)}

        self._cache[chave] = resultado
        return resultado

    async def _executar(self, name: str, args: dict) -> dict | list:
        if name == "listar_cursos":
            cursos = await self._reader.listar_cursos()
            return [c.model_dump(mode="json") for c in cursos]

        if name == "obter_curso":
            secoes = await self._reader.obter_curso(str(args["curso_id"]))
            return [s.model_dump(mode="json") for s in secoes]

        if name == "obter_atividade":
            tipo = _parse_tipo(args.get("tipo"))
            det = await self._reader.obter_atividade(str(args["url_ou_cmid"]), tipo)
            return det.model_dump(mode="json")

        if name == "baixar_arquivo":
            conteudo = await self._reader.baixar_arquivo(str(args["url"]))
            if conteudo.texto.strip():
                self._materiais.append(
                    Material(
                        curso=self._curso or "(coletado pelo agente)",
                        titulo=conteudo.nome,
                        origem_url=conteudo.url,
                        tipo_arquivo=conteudo.tipo_arquivo,
                        texto=conteudo.texto,
                        n_chars=conteudo.n_chars,
                        truncado=conteudo.truncado,
                        indexado_em=_agora_utc(),
                    )
                )
            return conteudo.model_dump(mode="json")

        return {"error": f"ferramenta desconhecida: {name}"}

    # ------------------------------------------------------------------ #
    # Materiais coletados
    # ------------------------------------------------------------------ #

    def materiais_coletados(self) -> list[Material]:
        """Os `Material` baixados nesta execução (para montar a KnowledgeBase)."""
        return list(self._materiais)
