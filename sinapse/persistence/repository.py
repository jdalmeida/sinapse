"""Repositórios (DAOs) do SINAPSE sobre ``aiosqlite``.

Três repositórios, um por agregado relevante:

- :class:`TarefaRepository` — tarefas/prazos e o registro de notificações
  enviadas (anti-joins para "ainda não notificada"), herdado do moodlebot.
- :class:`MaterialRepository` — a base de conhecimento persistida (materiais
  extraídos da disciplina), upsert idempotente por ``origem_url``.
- :class:`ArtefatoRepository` — histórico/cache dos artefatos gerados (resumo,
  P&R, flashcards, conteúdo, podcast), serializados como JSON.

Cada repositório recebe a :class:`Database` por injeção (sem singleton global)
e converte datas na fronteira via :func:`_to_iso` / :func:`_from_iso`. SQL
sempre parametrizado; nada de ORM.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import aiosqlite

from ..domain.models import (
    Artefato,
    Curso,
    Material,
    StatusTarefa,
    Tarefa,
    TipoArquivo,
    TipoNotif,
    TipoTarefa,
)
from .database import Database, _from_iso, _to_iso

__all__ = [
    "TarefaRepository",
    "MaterialRepository",
    "ArtefatoRepository",
    "CursoRepository",
]


# --------------------------------------------------------------------------- #
# Mapeadores linha → modelo
# --------------------------------------------------------------------------- #


def _row_to_tarefa(row: aiosqlite.Row) -> Tarefa:
    return Tarefa(
        id=row["id"],
        moodle_id=row["moodle_id"],
        tipo=TipoTarefa(row["tipo"]),
        curso=row["curso"],
        titulo=row["titulo"],
        url=row["url"],
        prazo=_from_iso(row["prazo"]),
        descricao=row["descricao"],
        status=StatusTarefa(row["status"]),
        primeira_visualizacao=_from_iso(row["primeira_visualizacao"]),
        atualizado_em=_from_iso(row["atualizado_em"]),
    )


def _row_to_curso(row: aiosqlite.Row) -> Curso:
    return Curso(
        id=row["id"],
        moodle_id=row["moodle_id"],
        nome=row["nome"],
        url=row["url"],
        atualizado_em=_from_iso(row["atualizado_em"]),
    )


def _row_to_material(row: aiosqlite.Row) -> Material:
    return Material(
        id=row["id"],
        curso=row["curso"],
        titulo=row["titulo"],
        origem_url=row["origem_url"],
        tipo_arquivo=TipoArquivo(row["tipo_arquivo"]),
        texto=row["texto"],
        n_chars=row["n_chars"],
        truncado=bool(row["truncado"]),
        indexado_em=_from_iso(row["indexado_em"]),
    )


def _row_to_artefato_dict(row: aiosqlite.Row) -> dict[str, Any]:
    """Linha de ``artefatos`` → dict pronto para consumo (payload já desserializado)."""
    return {
        "id": row["id"],
        "tipo": row["tipo"],
        "curso": row["curso"],
        "titulo": row["titulo"],
        "chat_id": row["chat_id"],
        "payload": json.loads(row["payload_json"]),
        "audio_path": row["audio_path"],
        "criado_em": _from_iso(row["criado_em"]),
    }


# --------------------------------------------------------------------------- #
# Tarefas / notificações
# --------------------------------------------------------------------------- #


class TarefaRepository:
    """DAO de tarefas e do registro de notificações enviadas."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def upsert(self, t: Tarefa) -> tuple[int, bool]:
        """Insere ou atualiza por ``moodle_id``.

        Retorna ``(id_no_banco, recem_criada)``. ``recem_criada`` indica se este
        UPSERT inseriu uma linha nova — gatilho da notificação 'nova'. O truque
        ``primeira_visualizacao = atualizado_em``: na inserção ambos recebem
        ``now`` (logo, True); no update só ``atualizado_em`` muda (logo, False).
        """
        conn = await self._db.connect()
        now = _to_iso(datetime.now(timezone.utc))
        sql = """
            INSERT INTO tarefas
                (moodle_id, tipo, curso, titulo, url, prazo, descricao,
                 primeira_visualizacao, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(moodle_id) DO UPDATE SET
                tipo          = excluded.tipo,
                titulo        = excluded.titulo,
                curso         = excluded.curso,
                url           = excluded.url,
                prazo         = excluded.prazo,
                descricao     = COALESCE(excluded.descricao, tarefas.descricao),
                atualizado_em = excluded.atualizado_em
            RETURNING id, (primeira_visualizacao = atualizado_em) AS recem_criada
        """
        params = (
            t.moodle_id,
            t.tipo.value,
            t.curso,
            t.titulo,
            str(t.url),
            _to_iso(t.prazo),
            t.descricao,
            now,
            now,
        )
        async with conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        await conn.commit()
        assert row is not None
        return int(row["id"]), bool(row["recem_criada"])

    async def listar_pendentes(self) -> list[Tarefa]:
        """Tarefas pendentes ordenadas por prazo (sem prazo vai pro fim)."""
        conn = await self._db.connect()
        sql = """
            SELECT * FROM tarefas
            WHERE status = 'pendente'
            ORDER BY
                CASE WHEN prazo IS NULL THEN 1 ELSE 0 END,
                prazo ASC,
                atualizado_em DESC
        """
        async with conn.execute(sql) as cur:
            rows = await cur.fetchall()
        return [_row_to_tarefa(r) for r in rows]

    async def obter(self, tarefa_id: int) -> Tarefa | None:
        """Busca uma tarefa pelo id interno."""
        conn = await self._db.connect()
        async with conn.execute(
            "SELECT * FROM tarefas WHERE id = ?", (tarefa_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_tarefa(row) if row else None

    async def pendentes_sem_notif(self, tipo: TipoNotif) -> list[Tarefa]:
        """Tarefas pendentes que ainda não receberam a notificação ``tipo``.

        Anti-join contra ``notificacoes_enviadas``: a UNIQUE(tarefa_id,
        tipo_notif) garante a idempotência do envio. Usada para o tipo 'nova'.
        """
        conn = await self._db.connect()
        sql = """
            SELECT t.* FROM tarefas t
            LEFT JOIN notificacoes_enviadas n
                   ON n.tarefa_id = t.id AND n.tipo_notif = ?
            WHERE t.status = 'pendente'
              AND n.id IS NULL
            ORDER BY
                CASE WHEN t.prazo IS NULL THEN 1 ELSE 0 END,
                t.prazo ASC
        """
        async with conn.execute(sql, (tipo.value,)) as cur:
            rows = await cur.fetchall()
        return [_row_to_tarefa(r) for r in rows]

    async def precisando_lembrete(
        self,
        tipo: TipoNotif,
        inicio: datetime,
        fim: datetime,
    ) -> list[Tarefa]:
        """Tarefas pendentes com prazo em ``[inicio, fim)`` ainda sem o lembrete.

        Aplicável aos lembretes temporais (24h / 2h); um anti-join idêntico ao
        de :meth:`pendentes_sem_notif`, mas restrito à janela de prazo.
        """
        if tipo not in (TipoNotif.LEMBRETE_24H, TipoNotif.LEMBRETE_2H):
            raise ValueError(f"Tipo de lembrete inválido: {tipo}")
        conn = await self._db.connect()
        sql = """
            SELECT t.* FROM tarefas t
            LEFT JOIN notificacoes_enviadas n
                   ON n.tarefa_id = t.id AND n.tipo_notif = ?
            WHERE t.status = 'pendente'
              AND t.prazo IS NOT NULL
              AND t.prazo >= ?
              AND t.prazo <  ?
              AND n.id IS NULL
            ORDER BY t.prazo ASC
        """
        params = (tipo.value, _to_iso(inicio), _to_iso(fim))
        async with conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [_row_to_tarefa(r) for r in rows]

    async def marcar_notificacao(
        self,
        tarefa_id: int,
        tipo: TipoNotif,
        chat_id: int | None = None,
        msg_id: int | None = None,
    ) -> bool:
        """Registra o envio de uma notificação. False se já existia (UNIQUE)."""
        conn = await self._db.connect()
        now = _to_iso(datetime.now(timezone.utc))
        sql = """
            INSERT INTO notificacoes_enviadas
                (tarefa_id, tipo_notif, enviado_em,
                 telegram_chat_id, telegram_message_id)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(tarefa_id, tipo_notif) DO NOTHING
        """
        async with conn.execute(
            sql, (tarefa_id, tipo.value, now, chat_id, msg_id)
        ) as cur:
            inserido = cur.rowcount == 1
        await conn.commit()
        return inserido


# --------------------------------------------------------------------------- #
# Materiais (base de conhecimento)
# --------------------------------------------------------------------------- #


class MaterialRepository:
    """DAO dos materiais extraídos das disciplinas."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def upsert(self, m: Material) -> int:
        """Insere ou atualiza por ``origem_url`` (a URL é a identidade do material).

        Retorna o id no banco. Re-indexar um material já visto sobrescreve o
        texto/metadados — sem duplicar linha.
        """
        conn = await self._db.connect()
        indexado = _to_iso(m.indexado_em or datetime.now(timezone.utc))
        sql = """
            INSERT INTO materiais
                (curso, titulo, origem_url, tipo_arquivo, texto,
                 n_chars, truncado, indexado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(origem_url) DO UPDATE SET
                curso        = excluded.curso,
                titulo       = excluded.titulo,
                tipo_arquivo = excluded.tipo_arquivo,
                texto        = excluded.texto,
                n_chars      = excluded.n_chars,
                truncado     = excluded.truncado,
                indexado_em  = excluded.indexado_em
            RETURNING id
        """
        params = (
            m.curso,
            m.titulo,
            m.origem_url,
            m.tipo_arquivo.value,
            m.texto,
            m.n_chars,
            int(m.truncado),
            indexado,
        )
        async with conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        await conn.commit()
        assert row is not None
        return int(row["id"])

    async def por_curso(self, curso: str) -> list[Material]:
        """Materiais de um curso, ordenados por título."""
        conn = await self._db.connect()
        sql = "SELECT * FROM materiais WHERE curso = ? ORDER BY titulo ASC"
        async with conn.execute(sql, (curso,)) as cur:
            rows = await cur.fetchall()
        return [_row_to_material(r) for r in rows]

    async def cursos(self) -> list[str]:
        """Lista distinta de cursos que já possuem material indexado."""
        conn = await self._db.connect()
        sql = "SELECT DISTINCT curso FROM materiais ORDER BY curso ASC"
        async with conn.execute(sql) as cur:
            rows = await cur.fetchall()
        return [r["curso"] for r in rows]

    async def contar(self) -> int:
        """Total de materiais indexados."""
        conn = await self._db.connect()
        async with conn.execute("SELECT COUNT(*) AS n FROM materiais") as cur:
            row = await cur.fetchone()
        return int(row["n"]) if row else 0


# --------------------------------------------------------------------------- #
# Cursos (mapa id ↔ nome, alimentado pela colheita)
# --------------------------------------------------------------------------- #


class CursoRepository:
    """DAO das disciplinas conhecidas — mapeia o `course id` do Moodle ao nome.

    Preenchido pelo `/sync`: permite que os comandos de geração aceitem o
    `curso_id` numérico e descubram o nome legível sob o qual os materiais
    foram indexados (auto-sync).
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    async def upsert(self, c: Curso) -> int:
        """Insere/atualiza por ``moodle_id`` (o course id do Moodle)."""
        conn = await self._db.connect()
        now = _to_iso(datetime.now(timezone.utc))
        sql = """
            INSERT INTO cursos (moodle_id, nome, url, atualizado_em)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(moodle_id) DO UPDATE SET
                nome          = excluded.nome,
                url           = excluded.url,
                atualizado_em = excluded.atualizado_em
            RETURNING id
        """
        async with conn.execute(sql, (c.moodle_id, c.nome, c.url, now)) as cur:
            row = await cur.fetchone()
        await conn.commit()
        assert row is not None
        return int(row["id"])

    async def por_moodle_id(self, moodle_id: str) -> Curso | None:
        conn = await self._db.connect()
        async with conn.execute(
            "SELECT * FROM cursos WHERE moodle_id = ?", (str(moodle_id),)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_curso(row) if row else None

    async def nome_por_moodle_id(self, moodle_id: str) -> str | None:
        curso = await self.por_moodle_id(moodle_id)
        return curso.nome if curso else None

    async def listar(self) -> list[Curso]:
        conn = await self._db.connect()
        async with conn.execute("SELECT * FROM cursos ORDER BY nome ASC") as cur:
            rows = await cur.fetchall()
        return [_row_to_curso(r) for r in rows]


# --------------------------------------------------------------------------- #
# Artefatos gerados (histórico / cache)
# --------------------------------------------------------------------------- #


class ArtefatoRepository:
    """DAO do histórico de artefatos de estudo gerados pela IA."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def salvar(self, artefato: Artefato, *, chat_id: int | None = None) -> int:
        """Persiste um artefato gerado, serializando o modelo pydantic em JSON.

        O ``payload_json`` guarda o artefato inteiro (``model_dump(mode='json')``)
        para reconstrução posterior; ``audio_path`` é preenchido só quando o
        artefato é um podcast. Retorna o id da linha criada.
        """
        conn = await self._db.connect()
        payload = json.dumps(
            artefato.model_dump(mode="json"), ensure_ascii=False
        )
        audio_path = getattr(artefato, "audio_path", None)
        criado_em = _to_iso(artefato.gerado_em or datetime.now(timezone.utc))
        sql = """
            INSERT INTO artefatos
                (tipo, curso, titulo, chat_id, payload_json, audio_path, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            RETURNING id
        """
        params = (
            str(artefato.tipo),
            artefato.curso,
            artefato.titulo,
            chat_id,
            payload,
            audio_path,
            criado_em,
        )
        async with conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        await conn.commit()
        assert row is not None
        return int(row["id"])

    async def recentes(
        self, curso: str | None = None, limite: int = 10
    ) -> list[dict[str, Any]]:
        """Artefatos mais recentes (opcionalmente filtrados por curso).

        Devolve dicts com o ``payload`` já desserializado e ``criado_em`` como
        datetime aware — conveniente para o bot/terminal listarem o histórico.
        """
        conn = await self._db.connect()
        if curso is None:
            sql = "SELECT * FROM artefatos ORDER BY criado_em DESC LIMIT ?"
            params: tuple[Any, ...] = (limite,)
        else:
            sql = (
                "SELECT * FROM artefatos WHERE curso = ? "
                "ORDER BY criado_em DESC LIMIT ?"
            )
            params = (curso, limite)
        async with conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [_row_to_artefato_dict(r) for r in rows]
