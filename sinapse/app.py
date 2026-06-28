"""Wiring da aplicação — amarra provedores + Moodle + persistência + Telegram.

Este é o módulo de *composição*: ele instancia as peças concretas (escolhidas
por configuração) e as conecta. Nenhuma regra de negócio vive aqui — só a
montagem do grafo de dependências e o ciclo de vida (boot/shutdown).

Decisões herdadas do agente anterior (moodlebot):

- O modo Telegram usa *long polling* (``Application.run_polling``), que já
  administra o event loop. Em vez de criar um loop próprio para o APScheduler,
  plugamos o :class:`AsyncIOScheduler` (montado pelo :class:`PollScheduler`) no
  mesmo loop — zero threads, zero sincronização manual.
- Toda construção que precisa de ``await`` (abrir a sessão Playwright, criar o
  schema, iniciar o scheduler) acontece dentro do ``post_init``, garantindo que
  rode no loop do bot. O ``post_shutdown`` desfaz tudo na ordem inversa.
- Os objetos compartilhados com os handlers vão para ``application.bot_data``
  sob as chaves que os handlers esperam: ``'tutor_service'``, ``'material_repo'``,
  ``'tarefa_repo'``, ``'harvester'`` e ``'session'``.

O grafo "núcleo" (provedores, repositórios, sessão, leitor, harvester e o
:class:`TutorService`) é montado por :func:`montar_nucleo` e reaproveitado tanto
pelo bot quanto pelo REPL de terminal — uma única fonte de verdade do wiring.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from .config import RunMode, settings
from .logging_setup import setup_logging

if TYPE_CHECKING:  # pragma: no cover - apenas tipagem (evita imports pesados)
    from telegram.ext import Application

    from .moodle.harvester import CourseHarvester
    from .moodle.reader import MoodleReader
    from .moodle.scraper import DashboardScraper
    from .moodle.session import MoodleSession
    from .persistence.database import Database
    from .persistence.repository import (
        ArtefatoRepository,
        CursoRepository,
        MaterialRepository,
        TarefaRepository,
    )
    from .providers.base import LLMProvider, TTSProvider
    from .tutor.service import TutorService


# --------------------------------------------------------------------------- #
# Núcleo de dependências (grafo compartilhado bot ↔ terminal)
# --------------------------------------------------------------------------- #


@dataclass
class SinapseNucleo:
    """Conjunto de objetos já conectados que formam o coração do SINAPSE.

    Construído por :func:`montar_nucleo` de forma síncrona e barata (nada de
    I/O nem rede): provedores são criados pela fábrica, a sessão Moodle ainda
    não abriu o navegador e a conexão do banco é preguiçosa.
    """

    llm: "LLMProvider"
    tts: "TTSProvider"
    db: "Database"
    tarefa_repo: "TarefaRepository"
    material_repo: "MaterialRepository"
    artefato_repo: "ArtefatoRepository"
    curso_repo: "CursoRepository"
    session: "MoodleSession"
    reader: "MoodleReader"
    scraper: "DashboardScraper"
    harvester: "CourseHarvester"
    tutor_service: "TutorService"

    async def aclose(self) -> None:
        """Libera os recursos de longa duração (provedores + banco).

        A sessão Moodle é encerrada à parte pelos chamadores (``post_shutdown``
        / ``finally`` do terminal), pois seu ciclo de vida é mais visível ali.
        """
        for provedor in (self.llm, self.tts):
            try:
                await provedor.aclose()
            except Exception as exc:  # noqa: BLE001 - shutdown best-effort
                logger.warning("Falha ao fechar provedor {}: {}", provedor.name, exc)
        try:
            await self.db.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao fechar o banco: {}", exc)


def montar_nucleo() -> SinapseNucleo:
    """Instancia e conecta as peças concretas conforme a configuração atual.

    A seleção polimórfica (Gemini × Ollama, Gemini TTS × TTS local) é resolvida
    pela fábrica de provedores a partir de ``LLM_PROVIDER`` / ``TTS_PROVIDER``.
    Os imports ficam dentro da função para que importar ``sinapse.app`` não
    puxe Playwright, SDKs de IA nem o pacote ``telegram``.
    """
    from .moodle.harvester import CourseHarvester
    from .moodle.reader import MoodleReader
    from .moodle.scraper import DashboardScraper
    from .moodle.session import MoodleSession
    from .persistence.database import get_database
    from .persistence.repository import (
        ArtefatoRepository,
        CursoRepository,
        MaterialRepository,
        TarefaRepository,
    )
    from .providers.factory import build_llm_provider, build_tts_provider
    from .tutor.service import TutorService

    # Provedores de IA (texto + voz) escolhidos por configuração.
    llm = build_llm_provider()
    tts = build_tts_provider()
    logger.info("Provedores: LLM={} | TTS={}", llm.name, tts.name)

    # Persistência (conexão aberta sob demanda — nada de I/O aqui).
    db = get_database()
    tarefa_repo = TarefaRepository(db)
    material_repo = MaterialRepository(db)
    artefato_repo = ArtefatoRepository(db)
    curso_repo = CursoRepository(db)

    # Camada Moodle: uma sessão compartilhada serve leitor, scraper e harvester.
    session = MoodleSession()
    reader = MoodleReader(session)
    scraper = DashboardScraper(session)
    harvester = CourseHarvester(reader)

    # Fachada de tutoria usada por handlers e REPL.
    tutor_service = TutorService(llm, tts, material_repo, artefato_repo)

    return SinapseNucleo(
        llm=llm,
        tts=tts,
        db=db,
        tarefa_repo=tarefa_repo,
        material_repo=material_repo,
        artefato_repo=artefato_repo,
        curso_repo=curso_repo,
        session=session,
        reader=reader,
        scraper=scraper,
        harvester=harvester,
        tutor_service=tutor_service,
    )


# --------------------------------------------------------------------------- #
# Ganchos de ciclo de vida do bot (rodam no loop do python-telegram-bot)
# --------------------------------------------------------------------------- #


def _fazer_post_init(nucleo: SinapseNucleo):
    """Cria o ``post_init`` que inicia o que precisa de ``await`` no boot."""

    async def _post_init(app: "Application") -> None:
        # Banco: cria o schema (idempotente) antes de qualquer leitura/escrita.
        await nucleo.db.init_schema()

        # Garante o diretório onde os áudios dos podcasts serão gravados.
        settings.media_dir.mkdir(parents=True, exist_ok=True)

        # Sessão Moodle: best-effort. Se o cookie expirou, o bot ainda responde
        # com o material já indexado; a coleta/sync é que vai falhar até o
        # `first_login.py` ser rodado de novo.
        from .moodle.session import SessionExpiredError

        try:
            await nucleo.session.start()
        except SessionExpiredError as exc:
            logger.error("{}", exc)
            logger.error(
                "O bot continuará no ar, mas a extração do Moodle falhará até o "
                "relogin (rode `python scripts/first_login.py`)."
            )

        # Scheduler de coleta + notificação de prazos (mesmo loop do bot).
        from .notifications.sender import TelegramNotifier
        from .scheduler import PollScheduler

        notifier = TelegramNotifier(app.bot, nucleo.tarefa_repo)
        poll = PollScheduler(
            nucleo.session,
            nucleo.scraper,
            nucleo.reader,
            nucleo.tarefa_repo,
            notifier,
            harvester=nucleo.harvester,
            material_repo=nucleo.material_repo,
            curso_repo=nucleo.curso_repo,
        )
        scheduler = poll.build()
        scheduler.start()
        logger.info(
            "Scheduler iniciado (prazos: {} min | materiais: {} min)",
            settings.poll_interval_minutes,
            settings.material_sync_interval_minutes,
        )

        # Objetos compartilhados com os handlers (chaves exatas que eles leem).
        app.bot_data["tutor_service"] = nucleo.tutor_service
        app.bot_data["material_repo"] = nucleo.material_repo
        app.bot_data["tarefa_repo"] = nucleo.tarefa_repo
        app.bot_data["curso_repo"] = nucleo.curso_repo
        app.bot_data["harvester"] = nucleo.harvester
        app.bot_data["reader"] = nucleo.reader
        app.bot_data["session"] = nucleo.session
        # Guardado só para o shutdown limpo (não é consumido por handlers).
        app.bot_data["scheduler"] = scheduler

    return _post_init


def _fazer_post_shutdown(nucleo: SinapseNucleo):
    """Cria o ``post_shutdown`` que desfaz o boot na ordem inversa."""

    async def _post_shutdown(app: "Application") -> None:
        scheduler = app.bot_data.get("scheduler")
        if scheduler is not None:
            try:
                scheduler.shutdown(wait=False)
            except Exception as exc:  # noqa: BLE001 - shutdown best-effort
                logger.warning("Falha ao parar o scheduler: {}", exc)

        try:
            await nucleo.session.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao encerrar a sessão Moodle: {}", exc)

        await nucleo.aclose()
        logger.info("SINAPSE encerrado")

    return _post_shutdown


# --------------------------------------------------------------------------- #
# Ponto de entrada
# --------------------------------------------------------------------------- #


def run() -> None:
    """Ponto de entrada síncrono do SINAPSE.

    Configura o logging, decide o modo de execução e delega: ``terminal`` roda
    o REPL via :func:`asyncio.run`; ``telegram`` monta a ``Application`` e
    bloqueia em ``run_polling`` (que administra o loop e dispara os ganchos de
    ciclo de vida). A criação do schema acontece dentro dos ganchos async de
    cada modo, sempre no loop correto.
    """
    setup_logging()
    logger.info("Iniciando SINAPSE… (modo: {})", settings.run_mode.value)

    if settings.run_mode is RunMode.TERMINAL:
        # Import tardio: mantém o setup_logging à frente de qualquer import pesado.
        from .terminal import run_terminal

        asyncio.run(run_terminal())
        return

    # Modo Telegram. Importes tardios pela mesma razão acima.
    from .telegram.bot import build_application

    nucleo = montar_nucleo()
    app = build_application(
        post_init=_fazer_post_init(nucleo),
        post_shutdown=_fazer_post_shutdown(nucleo),
    )

    # Python 3.14 deixou de criar um event loop implícito fora de corrotina;
    # o PTB 21 ainda chama essa API em `run_polling`. Garantimos um loop na
    # thread principal (herdado do moodlebot).
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    # `run_polling` administra o loop, captura SIGINT/SIGTERM e chama os ganchos
    # post_init/post_shutdown registrados no builder.
    app.run_polling(close_loop=True)
