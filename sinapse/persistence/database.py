"""Conexão SQLite (aiosqlite) + carregamento do schema.

Decisões herdadas do agente anterior (moodlebot), agora encapsuladas numa
classe :class:`Database` para deixar a injeção de dependência explícita nos
repositórios (cada repo recebe a instância em vez de pescar um singleton de
módulo):

- Uma conexão por instância, aberta sob demanda e protegida por
  ``asyncio.Lock`` — SQLite serializa escritas internamente e, com WAL,
  múltiplos leitores convivem sem travar.
- ``schema.sql`` vive ao lado deste módulo (single source of truth); o caminho
  é resolvido relativo a ``__file__``, nunca ao diretório de trabalho.
- Datas trafegam como TEXT ISO-8601 UTC com sufixo 'Z'. A conversão acontece na
  fronteira (helpers :func:`_to_iso` / :func:`_from_iso`), exportados para os
  repositórios.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite
from loguru import logger

from ..config import settings

__all__ = [
    "Database",
    "get_database",
    "init_schema",
    "_to_iso",
    "_from_iso",
]

# `schema.sql` é irmão deste arquivo — resolvido relativo ao módulo.
_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


# --------------------------------------------------------------------------- #
# Helpers de serialização de datas (fronteira do banco)
# --------------------------------------------------------------------------- #


def _to_iso(dt: datetime | None) -> str | None:
    """Converte datetime *aware* para ISO-8601 UTC com sufixo 'Z'.

    Datetimes *naive* são rejeitados de propósito — força toda a aplicação a
    carregar timezone, evitando ambiguidade na hora de comparar prazos.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError(f"datetime sem timezone não é permitido: {dt!r}")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _from_iso(s: str | None) -> datetime | None:
    """Lê uma data do banco devolvendo sempre datetime *aware* em UTC.

    Aceita tanto o formato que escrevemos (``...THH:MM:SS.ffffffZ``) quanto o
    legado ``YYYY-MM-DD HH:MM:SS`` que o SQLite pode ter gravado via defaults
    antigos. Sem timezone explícito, assume UTC.
    """
    if not s:
        return None
    raw = s.strip().replace("Z", "+00:00")
    # Normaliza o separador ' ' (formato legado do SQLite) para 'T'.
    if "T" not in raw and " " in raw:
        raw = raw.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        # Último recurso: o formato cru sem offset nenhum.
        dt = datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# --------------------------------------------------------------------------- #
# Wrapper de conexão
# --------------------------------------------------------------------------- #


class Database:
    """Wrapper assíncrono sobre ``aiosqlite``.

    A conexão é aberta preguiçosamente em :meth:`connect` (nada de I/O no
    construtor) e reaproveitada nas chamadas seguintes. Configura
    ``foreign_keys=ON``, ``journal_mode=WAL`` e ``row_factory=aiosqlite.Row``,
    de modo que os repositórios leem colunas por nome.
    """

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path is not None else settings.database_path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def path(self) -> Path:
        return self._path

    async def connect(self) -> aiosqlite.Connection:
        """Retorna a conexão da instância, abrindo-a sob demanda (idempotente)."""
        async with self._lock:
            if self._conn is None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                conn = await aiosqlite.connect(self._path)
                conn.row_factory = aiosqlite.Row
                await conn.execute("PRAGMA foreign_keys = ON")
                await conn.execute("PRAGMA journal_mode = WAL")
                await conn.commit()
                self._conn = conn
                logger.debug("Conexão SQLite aberta em {}", self._path)
            return self._conn

    async def init_schema(self) -> None:
        """Cria as tabelas/índices se ainda não existirem. Idempotente.

        Executa ``schema.sql`` inteiro — o arquivo usa ``IF NOT EXISTS`` em
        tudo, então rodar duas vezes seguidas é seguro.
        """
        conn = await self.connect()
        schema_sql = _SCHEMA_PATH.read_text(encoding="utf-8")
        await conn.executescript(schema_sql)
        await conn.commit()
        logger.info("Schema SQLite inicializado em {}", self._path)

    async def close(self) -> None:
        """Fecha a conexão (se aberta). Seguro chamar mais de uma vez."""
        async with self._lock:
            if self._conn is not None:
                await self._conn.close()
                self._conn = None
                logger.debug("Conexão SQLite fechada ({})", self._path)


# --------------------------------------------------------------------------- #
# Instância compartilhada por processo (conveniência para o wiring)
# --------------------------------------------------------------------------- #


_shared: Database | None = None


def get_database() -> Database:
    """Retorna a instância :class:`Database` compartilhada do processo.

    Criada na primeira chamada com ``settings.database_path``. Os entrypoints
    podem injetar uma instância própria nos repositórios (ex.: banco temporário
    nos testes); este helper só serve ao caminho padrão.
    """
    global _shared
    if _shared is None:
        _shared = Database()
    return _shared


async def init_schema() -> None:
    """Inicializa o schema no banco compartilhado (atalho para scripts)."""
    await get_database().init_schema()
