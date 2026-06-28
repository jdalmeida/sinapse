"""Modelos de domínio do SINAPSE (pydantic).

Dois eixos convivem aqui:

1. **Monitoramento de prazos** (herdado do agente anterior): `Curso`, `Tarefa`,
   `NotificacaoEnviada` — o que garante "0 prazo esquecido".
2. **Estudo contextualizado** (o coração do SINAPSE): `Material` (o conteúdo
   extraído da disciplina) e os *artefatos de estudo* gerados a partir dele,
   sempre com `Fonte`s para manter a fidelidade (grounding) ao material real.

Os modelos vivem isolados do schema SQLite — as camadas de LLM, Telegram e
persistência trocam objetos validados sem acoplar ao banco.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


# --------------------------------------------------------------------------- #
# Enums
# --------------------------------------------------------------------------- #


class TipoTarefa(StrEnum):
    """Módulo Moodle de origem da tarefa. OTHER é o catch-all defensivo."""

    ASSIGNMENT = "assignment"
    QUIZ = "quiz"
    FORUM = "forum"
    CHOICE = "choice"
    WORKSHOP = "workshop"
    OTHER = "other"


class StatusTarefa(StrEnum):
    PENDENTE = "pendente"
    ENTREGUE = "entregue"
    ARQUIVADA = "arquivada"


class TipoNotif(StrEnum):
    NOVA = "nova"
    LEMBRETE_24H = "lembrete_24h"
    LEMBRETE_2H = "lembrete_2h"


class TipoArquivo(StrEnum):
    """Formato de um material de aula extraído do Moodle."""

    PDF = "pdf"
    DOCX = "docx"
    PPTX = "pptx"
    HTML = "html"
    TEXT = "text"
    DESCONHECIDO = "desconhecido"


class TipoArtefato(StrEnum):
    """Os cinco formatos de estudo que o SINAPSE gera sob demanda."""

    RESUMO = "resumo"
    QA = "qa"
    FLASHCARDS = "flashcards"
    CONTEUDO = "conteudo"
    PODCAST = "podcast"


# --------------------------------------------------------------------------- #
# Monitoramento de prazos (herdado)
# --------------------------------------------------------------------------- #


class Curso(BaseModel):
    """Disciplina em que o aluno está matriculado."""

    model_config = ConfigDict(str_strip_whitespace=True)

    id: int | None = None
    moodle_id: str = Field(description="ID do curso no Moodle (course id). Único.")
    nome: str
    url: str
    atualizado_em: datetime | None = None


class Tarefa(BaseModel):
    """Tarefa/atividade pendente de um curso Moodle."""

    model_config = ConfigDict(str_strip_whitespace=True)

    id: int | None = None
    moodle_id: str = Field(description="cmid do Moodle. Único globalmente.")
    tipo: TipoTarefa = TipoTarefa.OTHER
    curso: str
    titulo: str
    url: HttpUrl
    prazo: datetime | None = Field(
        default=None, description="Datetime aware UTC; None se não houver prazo."
    )
    descricao: str | None = None
    status: StatusTarefa = StatusTarefa.PENDENTE
    primeira_visualizacao: datetime | None = None
    atualizado_em: datetime | None = None


class NotificacaoEnviada(BaseModel):
    id: int | None = None
    tarefa_id: int
    tipo_notif: TipoNotif
    enviado_em: datetime
    telegram_chat_id: int | None = None
    telegram_message_id: int | None = None


# --------------------------------------------------------------------------- #
# Material de estudo + grounding
# --------------------------------------------------------------------------- #


class Material(BaseModel):
    """Um material de aula extraído da disciplina (PDF, slides, doc...).

    É a unidade da base de conhecimento: tudo o que o SINAPSE gera deve ser
    ancorado em um ou mais `Material`.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    id: int | None = None
    curso: str
    titulo: str
    origem_url: str = Field(description="URL no Moodle (geralmente pluginfile.php).")
    tipo_arquivo: TipoArquivo = TipoArquivo.DESCONHECIDO
    texto: str = Field(default="", description="Texto extraído do material.")
    n_chars: int = 0
    truncado: bool = False
    indexado_em: datetime | None = None


class Fonte(BaseModel):
    """Citação de origem de um trecho gerado — fidelidade ao material."""

    material: str = Field(description="Nome/título do material citado.")
    pagina: int | None = None
    trecho: str | None = Field(
        default=None, description="Citação curta que sustenta a afirmação."
    )


# --------------------------------------------------------------------------- #
# Artefatos de estudo gerados pela IA
# --------------------------------------------------------------------------- #


class Artefato(BaseModel):
    """Base de todos os artefatos de estudo gerados.

    Subclasses concretas adicionam o conteúdo específico do formato. O campo
    `fontes` carrega o grounding comum a todos.
    """

    tipo: TipoArtefato
    titulo: str
    curso: str | None = None
    fontes: list[Fonte] = Field(default_factory=list)
    gerado_em: datetime | None = None


class Resumo(Artefato):
    tipo: TipoArtefato = TipoArtefato.RESUMO
    markdown: str = Field(description="Resumo em markdown, fiel ao material.")


class ParQA(BaseModel):
    pergunta: str
    resposta: str
    fonte: Fonte | None = None


class QA(Artefato):
    tipo: TipoArtefato = TipoArtefato.QA
    pares: list[ParQA] = Field(default_factory=list)


class Flashcard(BaseModel):
    frente: str = Field(description="Pergunta/termo (recall ativo).")
    verso: str = Field(description="Resposta/definição.")
    fonte: Fonte | None = None


class Flashcards(Artefato):
    tipo: TipoArtefato = TipoArtefato.FLASHCARDS
    cartoes: list[Flashcard] = Field(default_factory=list)


class SecaoConteudo(BaseModel):
    titulo: str
    corpo: str


class Conteudo(Artefato):
    """Documento de estudo estruturado, ao estilo NotebookLM (briefing doc)."""

    tipo: TipoArtefato = TipoArtefato.CONTEUDO
    introducao: str = ""
    secoes: list[SecaoConteudo] = Field(default_factory=list)
    conceitos_chave: list[str] = Field(default_factory=list)


class FalaPodcast(BaseModel):
    """Uma fala de um locutor no roteiro do podcast."""

    locutor: str = Field(description="Nome/rótulo do apresentador (ex.: 'Ana').")
    texto: str


class RoteiroPodcast(Artefato):
    """Roteiro multi-locutor do podcast (gerado por LLM, antes do TTS)."""

    tipo: TipoArtefato = TipoArtefato.PODCAST
    falas: list[FalaPodcast] = Field(default_factory=list)


class Podcast(Artefato):
    """Podcast finalizado: roteiro + áudio sintetizado."""

    tipo: TipoArtefato = TipoArtefato.PODCAST
    roteiro: RoteiroPodcast
    audio_path: str | None = None
    duracao_estimada_s: float | None = None
