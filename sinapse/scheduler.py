"""Scheduler — orquestra o tick periódico de coleta + notificação.

O :class:`PollScheduler` é o coração do monitoramento de prazos herdado do
moodlebot, agora em forma de objeto com dependências injetadas (sessão, scraper,
reader, repositório e notifier). Cada *tick*:

1. garante o login no Moodle;
2. raspa o dashboard em busca de tarefas pendentes;
3. faz upsert de cada uma;
4. enriquece as recém-criadas que não têm enunciado (abrindo a atividade);
5. calcula a política de notificação e dispara os avisos.

Um :class:`asyncio.Lock` garante que dois ticks não se sobreponham mesmo que o
anterior demore mais que o intervalo de poll — defesa em profundidade somada ao
``max_instances=1`` do APScheduler.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from loguru import logger

from .config import settings
from .domain.models import Curso, Tarefa
from .moodle.session import SessionExpiredError
from .notifications.policy import NotificationPolicy

if TYPE_CHECKING:  # pragma: no cover - apenas para tipagem estática
    from .moodle.harvester import CourseHarvester
    from .moodle.reader import MoodleReader
    from .moodle.scraper import DashboardScraper
    from .moodle.session import MoodleSession
    from .notifications.sender import TelegramNotifier
    from .persistence.repository import (
        CursoRepository,
        MaterialRepository,
        TarefaRepository,
    )


class PollScheduler:
    """Agenda e executa o ciclo de coleta + notificação do Moodle."""

    def __init__(
        self,
        session: MoodleSession,
        scraper: DashboardScraper,
        reader: MoodleReader,
        tarefa_repo: TarefaRepository,
        notifier: TelegramNotifier,
        harvester: "CourseHarvester | None" = None,
        material_repo: "MaterialRepository | None" = None,
        curso_repo: "CursoRepository | None" = None,
    ) -> None:
        self._session = session
        self._scraper = scraper
        self._reader = reader
        self._tarefa_repo = tarefa_repo
        self._notifier = notifier
        self._harvester = harvester
        self._material_repo = material_repo
        self._curso_repo = curso_repo
        self._policy = NotificationPolicy(tarefa_repo)

        # Lock de instância: impede que dois ticks rodem em paralelo.
        self._lock = asyncio.Lock()
        # Lock separado para o sync de materiais (job próprio, mais lento).
        self._material_lock = asyncio.Lock()
        # Evita spam do aviso de sessão expirada a cada tick.
        self._aviso_sessao_enviado = False

    # ------------------------------------------------------------------ #
    # Ciclo principal
    # ------------------------------------------------------------------ #
    async def tick(self) -> None:
        """Um ciclo completo: coleta tarefas, faz upsert e notifica pendências."""
        if self._lock.locked():
            logger.debug("Tick anterior ainda em execução — pulando este.")
            return

        async with self._lock:
            logger.info("=== Tick iniciado ===")
            try:
                await self._session.ensure_logged_in()
            except SessionExpiredError as e:
                logger.error("Sessão Moodle expirada: {}", e)
                await self._avisar_sessao_expirada()
                return

            # Relogin OK depois de um aviso anterior: rearma o aviso.
            self._aviso_sessao_enviado = False

            try:
                tarefas = await self._scraper.coletar_tarefas_pendentes()
            except SessionExpiredError as e:
                logger.error("Sessão Moodle expirada durante a coleta: {}", e)
                await self._avisar_sessao_expirada()
                return
            except Exception as e:  # noqa: BLE001 - tick não pode derrubar o app
                logger.exception("Falha ao coletar tarefas: {}", e)
                return

            logger.info("Coletadas {} tarefa(s) do dashboard", len(tarefas))

            recem_criadas: list[Tarefa] = []
            for t in tarefas:
                try:
                    tarefa_id, recem_criada = await self._tarefa_repo.upsert(t)
                    t.id = tarefa_id
                    if recem_criada:
                        recem_criadas.append(t)
                except Exception as e:  # noqa: BLE001
                    logger.error("Falha ao salvar tarefa {!r}: {}", t.moodle_id, e)

            logger.info("UPSERT concluído ({} nova(s))", len(recem_criadas))

            # Coleta híbrida: para as tarefas novas sem enunciado, abre a página
            # da atividade e grava o enunciado completo. Sem baixar anexos — o
            # download pesado fica para a geração de artefatos sob demanda.
            await self._enriquecer_enunciados(recem_criadas)

            try:
                agora = datetime.now(timezone.utc)
                pendentes = await self._policy.pendentes(agora)
                await self._notifier.enviar(pendentes)
            except Exception as e:  # noqa: BLE001
                logger.exception("Falha ao calcular/enviar notificações: {}", e)

    async def _enriquecer_enunciados(self, tarefas: list[Tarefa]) -> None:
        """Lê o enunciado de cada tarefa nova sem descrição e persiste.

        Best-effort: qualquer falha apenas loga e segue para a próxima tarefa.
        """
        for t in tarefas:
            if t.descricao:
                continue
            try:
                det = await self._reader.obter_atividade(str(t.url), t.tipo)
            except SessionExpiredError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Não consegui ler enunciado de {!r}: {}", t.titulo, e)
                continue

            if det.enunciado_texto:
                t.descricao = det.enunciado_texto
                try:
                    await self._tarefa_repo.upsert(t)
                except Exception as e:  # noqa: BLE001
                    logger.error(
                        "Falha ao gravar enunciado de {!r}: {}", t.moodle_id, e
                    )

    # ------------------------------------------------------------------ #
    # Sync periódico de materiais (capta material novo sem /sync manual)
    # ------------------------------------------------------------------ #
    async def sincronizar_materiais(self) -> None:
        """Re-colhe os materiais de todas as disciplinas matriculadas e persiste.

        Job próprio (intervalo ``material_sync_interval_minutes``), separado do
        :meth:`tick` de prazos porque a colheita é bem mais lenta. Best-effort
        por curso: falha em um não impede os demais. O ``upsert`` dedupa por
        ``origem_url``, então recolher é idempotente — só capta o que é novo.
        """
        if self._harvester is None or self._material_repo is None:
            logger.debug("Sync de materiais indisponível (sem harvester/repo).")
            return
        if self._material_lock.locked():
            logger.debug("Sync de materiais anterior ainda em execução — pulando.")
            return

        async with self._material_lock:
            logger.info("=== Sync de materiais iniciado ===")
            try:
                await self._session.ensure_logged_in()
            except SessionExpiredError as e:
                logger.error("Sessão Moodle expirada (sync de materiais): {}", e)
                await self._avisar_sessao_expirada()
                return
            self._aviso_sessao_enviado = False

            try:
                cursos = await self._reader.listar_cursos()
            except SessionExpiredError as e:
                logger.error("Sessão expirada ao listar cursos: {}", e)
                await self._avisar_sessao_expirada()
                return
            except Exception as e:  # noqa: BLE001 - job não pode derrubar o app
                logger.exception("Falha ao listar cursos para sync de materiais: {}", e)
                return

            total = 0
            for c in cursos:
                try:
                    total += await self._indexar_curso(str(c.id), c.nome)
                except SessionExpiredError as e:
                    logger.error("Sessão expirada no sync do curso {}: {}", c.id, e)
                    await self._avisar_sessao_expirada()
                    return
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        "Falha ao sincronizar materiais do curso {}: {}", c.id, e
                    )

            logger.info(
                "Sync de materiais concluído: {} material(is) em {} curso(s).",
                total,
                len(cursos),
            )

    async def _indexar_curso(self, curso_id: str, curso_nome: str | None) -> int:
        """Colhe e persiste os materiais de um curso. Retorna quantos salvou.

        Pode levantar ``SessionExpiredError`` — o caller decide como avisar.
        """
        assert self._harvester is not None and self._material_repo is not None
        materiais = await self._harvester.harvest(curso_id, curso_nome=curso_nome)
        salvos = 0
        for m in materiais:
            try:
                await self._material_repo.upsert(m)
                salvos += 1
            except Exception as e:  # noqa: BLE001
                logger.error("Falha ao salvar material {!r}: {}", m.titulo, e)

        nome = (materiais[0].curso if materiais else None) or curso_nome
        if nome and self._curso_repo is not None:
            try:
                base = settings.moodle_base_url.rstrip("/")
                await self._curso_repo.upsert(
                    Curso(
                        moodle_id=str(curso_id),
                        nome=nome,
                        url=f"{base}/course/view.php?id={curso_id}",
                    )
                )
            except Exception as e:  # noqa: BLE001
                logger.error("Falha ao registrar o curso {}: {}", curso_id, e)
        return salvos

    # ------------------------------------------------------------------ #
    # Avisos administrativos
    # ------------------------------------------------------------------ #
    async def _avisar_sessao_expirada(self) -> None:
        """Avisa os admins (uma vez) que a sessão do Moodle precisa de relogin."""
        if self._aviso_sessao_enviado:
            return
        texto = (
            "⚠️ <b>Sessão Moodle expirou</b>\n\n"
            "Rode novamente:\n"
            "<code>python scripts/first_login.py</code>"
        )
        try:
            await self._notifier.avisar_admins(texto)
        except Exception as e:  # noqa: BLE001
            logger.error("Falha ao avisar sobre sessão expirada: {}", e)
        self._aviso_sessao_enviado = True

    # ------------------------------------------------------------------ #
    # Construção do agendador
    # ------------------------------------------------------------------ #
    def build(self) -> AsyncIOScheduler:
        """Monta o ``AsyncIOScheduler`` que dispara :meth:`tick` periodicamente.

        ``next_run_time=agora`` faz o primeiro tick rodar imediatamente no boot;
        ``coalesce=True`` colapsa execuções atrasadas em uma só; e
        ``max_instances=1`` reforça a não-sobreposição (junto ao lock interno).
        """
        scheduler = AsyncIOScheduler(timezone="UTC")
        scheduler.add_job(
            self.tick,
            trigger=IntervalTrigger(minutes=settings.poll_interval_minutes),
            id="sinapse-tick",
            name="Coleta + notificações",
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc),
        )

        # Sync de materiais: job separado, mais espaçado e mais lento. A primeira
        # execução é adiada ~2 min para não disputar a sessão Moodle com o tick
        # de prazos no boot (o tick é mais leve e prioritário).
        if self._harvester is not None and self._material_repo is not None:
            scheduler.add_job(
                self.sincronizar_materiais,
                trigger=IntervalTrigger(
                    minutes=settings.material_sync_interval_minutes
                ),
                id="sinapse-materiais",
                name="Sync de materiais",
                max_instances=1,
                coalesce=True,
                next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2),
            )
        return scheduler
