-- Schema do SINAPSE (SQLite). Idempotente: tudo com IF NOT EXISTS.
-- Datas em TEXT ISO-8601 UTC (sufixo 'Z'). Sem ORM — acesso via aiosqlite.

PRAGMA foreign_keys = ON;

-- --------------------------------------------------------------------------
-- Disciplinas
-- --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cursos (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    moodle_id     TEXT NOT NULL UNIQUE,
    nome          TEXT NOT NULL,
    url           TEXT NOT NULL,
    atualizado_em TEXT
);

-- --------------------------------------------------------------------------
-- Tarefas / prazos (monitoramento herdado)
-- --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tarefas (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    moodle_id              TEXT NOT NULL UNIQUE,
    tipo                   TEXT NOT NULL DEFAULT 'other',
    curso                  TEXT NOT NULL,
    titulo                 TEXT NOT NULL,
    url                    TEXT NOT NULL,
    prazo                  TEXT,
    descricao              TEXT,
    status                 TEXT NOT NULL DEFAULT 'pendente',
    primeira_visualizacao  TEXT,
    atualizado_em          TEXT
);
CREATE INDEX IF NOT EXISTS idx_tarefas_status ON tarefas(status);
CREATE INDEX IF NOT EXISTS idx_tarefas_prazo  ON tarefas(prazo);

CREATE TABLE IF NOT EXISTS notificacoes_enviadas (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    tarefa_id           INTEGER NOT NULL REFERENCES tarefas(id) ON DELETE CASCADE,
    tipo_notif          TEXT NOT NULL,
    enviado_em          TEXT NOT NULL,
    telegram_chat_id    INTEGER,
    telegram_message_id INTEGER,
    UNIQUE(tarefa_id, tipo_notif)
);

-- --------------------------------------------------------------------------
-- Materiais de estudo (base de conhecimento)
-- --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS materiais (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    curso        TEXT NOT NULL,
    titulo       TEXT NOT NULL,
    origem_url   TEXT NOT NULL UNIQUE,
    tipo_arquivo TEXT NOT NULL DEFAULT 'desconhecido',
    texto        TEXT NOT NULL DEFAULT '',
    n_chars      INTEGER NOT NULL DEFAULT 0,
    truncado     INTEGER NOT NULL DEFAULT 0,
    indexado_em  TEXT
);
CREATE INDEX IF NOT EXISTS idx_materiais_curso ON materiais(curso);

-- --------------------------------------------------------------------------
-- Artefatos gerados (histórico/cache: resumo, P&R, flashcards, conteúdo, podcast)
-- --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS artefatos (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo         TEXT NOT NULL,
    curso        TEXT,
    titulo       TEXT NOT NULL,
    chat_id      INTEGER,
    payload_json TEXT NOT NULL,
    audio_path   TEXT,
    criado_em    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artefatos_curso ON artefatos(curso);
CREATE INDEX IF NOT EXISTS idx_artefatos_tipo  ON artefatos(tipo);
