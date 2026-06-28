"""Configuração central do SINAPSE.

Lê variáveis de ambiente (com fallback no `.env`) via `pydantic-settings` e
expõe um singleton `settings` consumido por todas as camadas.

O ponto novo em relação ao agente anterior (moodlebot) é a *seleção de
provedor*: `LLM_PROVIDER` e `TTS_PROVIDER` escolhem, em tempo de execução, qual
implementação polimórfica será instanciada pela `ProviderFactory` — Gemini (na
nuvem) ou modelos locais (Ollama para texto, TTS local para áudio).
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class RunMode(StrEnum):
    TELEGRAM = "telegram"
    TERMINAL = "terminal"


class LLMProviderName(StrEnum):
    """Backends de geração de texto disponíveis (resolvidos por polimorfismo)."""

    GEMINI = "gemini"
    OLLAMA = "ollama"


class TTSProviderName(StrEnum):
    """Backends de síntese de voz para os podcasts."""

    GEMINI = "gemini"
    LOCAL = "local"


class Settings(BaseSettings):
    """Configuração tipada da aplicação (singleton via :func:`get_settings`)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # Execução
    # ------------------------------------------------------------------ #
    run_mode: RunMode = Field(
        default=RunMode.TELEGRAM,
        description="'telegram' (bot) ou 'terminal' (REPL interativo de estudo).",
    )
    log_level: str = Field(default="INFO")

    # ------------------------------------------------------------------ #
    # Moodle
    # ------------------------------------------------------------------ #
    moodle_base_url: str = Field(
        default="https://portalvirtual.unisc.br/moodle",
        description="URL base da instalação Moodle (sem barra no final).",
    )
    moodle_storage_state: Path = Field(
        default=Path("data/storage_state.json"),
        description="Arquivo onde o Playwright persiste cookies/localStorage.",
    )
    moodle_headless: bool = Field(default=True)
    moodle_request_timeout_ms: int = Field(default=30_000, ge=1_000)
    browser_channel: str = Field(
        default="chrome",
        description="Canal do Playwright: 'chrome', 'msedge', 'chromium' ou '' para o Chromium baixado.",
    )
    browser_executable_path: str = Field(default="")

    # ------------------------------------------------------------------ #
    # Telegram
    # ------------------------------------------------------------------ #
    telegram_bot_token: str = Field(default="", description="Token do BotFather.")
    telegram_allowed_user_ids: Annotated[list[int], NoDecode] = Field(
        default_factory=list,
        description="IDs de usuários autorizados a falar com o bot.",
    )

    # ------------------------------------------------------------------ #
    # Persistência + agendamento
    # ------------------------------------------------------------------ #
    database_path: Path = Field(default=Path("data/sinapse.db"))
    poll_interval_minutes: int = Field(default=15, ge=1, le=60 * 24)
    material_sync_interval_minutes: int = Field(
        default=360,
        ge=1,
        le=60 * 24 * 7,
        description=(
            "Intervalo (min) do sync automático dos materiais de TODAS as "
            "disciplinas matriculadas — capta materiais novos sem /sync manual."
        ),
    )

    # ------------------------------------------------------------------ #
    # Seleção de provedores (núcleo polimórfico)
    # ------------------------------------------------------------------ #
    llm_provider: LLMProviderName = Field(
        default=LLMProviderName.GEMINI,
        description="Backend de texto: 'gemini' (nuvem) ou 'ollama' (local).",
    )
    tts_provider: TTSProviderName = Field(
        default=TTSProviderName.GEMINI,
        description="Backend de voz: 'gemini' (nuvem) ou 'local' (offline).",
    )

    # --- Gemini (google-genai) ---
    google_api_key: str = Field(
        default="", description="Chave da API do Google AI Studio (Gemini)."
    )
    gemini_text_model: str = Field(
        default="gemini-2.5-flash",
        description="Modelo Gemini para geração de texto.",
    )
    gemini_tts_model: str = Field(
        default="gemini-2.5-flash-preview-tts",
        description="Modelo Gemini multi-locutor para podcasts (estilo NotebookLM).",
    )
    gemini_tts_voice_a: str = Field(
        default="Kore", description="Voz Gemini do apresentador A do podcast."
    )
    gemini_tts_voice_b: str = Field(
        default="Puck", description="Voz Gemini do apresentador B do podcast."
    )

    # --- Ollama (modelos locais) ---
    ollama_host: str = Field(
        default="http://localhost:11434",
        description="Endpoint HTTP do servidor Ollama local.",
    )
    ollama_text_model: str = Field(
        default="llama3.1",
        description="Modelo de texto servido pelo Ollama (ex.: llama3.1, qwen2.5).",
    )
    ollama_timeout_s: float = Field(default=120.0, ge=1.0)
    ollama_think: bool = Field(
        default=False,
        description=(
            "Mantém o 'thinking' de modelos de raciocínio (Gemma 3n, qwen3, "
            "deepseek-r1…). False (padrão) suprime o raciocínio e devolve só a "
            "resposta — recomendado para as gerações do SINAPSE."
        ),
    )

    # --- TTS local (offline) ---
    local_tts_engine: str = Field(
        default="pyttsx3",
        description="Engine de TTS local: 'pyttsx3' (zero-config) ou 'piper'.",
    )
    piper_model_path: str = Field(
        default="",
        description="Caminho do modelo .onnx do Piper (se local_tts_engine='piper').",
    )

    # ------------------------------------------------------------------ #
    # Geração + grounding
    # ------------------------------------------------------------------ #
    llm_temperature: float = Field(default=0.4, ge=0.0, le=2.0)
    llm_max_output_tokens: int = Field(default=8_192, ge=256)

    # Limites do loop agêntico (extração de contexto do Moodle).
    agent_max_iterations: int = Field(default=6, ge=1, le=30)
    agent_max_tool_calls: int = Field(default=12, ge=1, le=100)
    agent_tool_result_max_chars: int = Field(default=12_000, ge=500)

    # Extração/indexação de materiais.
    reader_max_download_bytes: int = Field(default=15_000_000, ge=1)
    reader_max_text_chars: int = Field(default=60_000, ge=1_000)

    # Base de conhecimento (grounding fiel aos PDFs).
    kb_chunk_chars: int = Field(default=1_800, ge=200)
    kb_chunk_overlap: int = Field(default=200, ge=0)
    kb_max_context_chars: int = Field(
        default=120_000,
        ge=1_000,
        description="Teto de contexto montado a partir dos materiais por geração.",
    )

    # Mídia gerada (áudio dos podcasts).
    media_dir: Path = Field(default=Path("data/podcasts"))

    # ------------------------------------------------------------------ #
    # Validadores
    # ------------------------------------------------------------------ #
    @field_validator("telegram_allowed_user_ids", mode="before")
    @classmethod
    def _parse_ids(cls, raw: object) -> list[int]:
        if raw is None or raw == "":
            return []
        if isinstance(raw, list):
            return [int(x) for x in raw if str(x).strip()]
        if isinstance(raw, str):
            return [int(p.strip()) for p in raw.split(",") if p.strip()]
        raise TypeError(f"TELEGRAM_ALLOWED_USER_IDS inválido: {raw!r}")

    @field_validator(
        "moodle_storage_state", "database_path", "media_dir", mode="after"
    )
    @classmethod
    def _resolve_relative(cls, p: Path) -> Path:
        return p if p.is_absolute() else PROJECT_ROOT / p

    # ------------------------------------------------------------------ #
    # URLs derivadas
    # ------------------------------------------------------------------ #
    @property
    def moodle_login_url(self) -> str:
        return f"{self.moodle_base_url.rstrip('/')}/login/index.php"

    @property
    def moodle_dashboard_url(self) -> str:
        return f"{self.moodle_base_url.rstrip('/')}/my/"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
