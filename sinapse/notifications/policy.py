"""Política de notificação de prazos.

Decide *quando* cada tipo de notificação deve disparar e devolve pares
``(Tarefa, TipoNotif)`` prontos para o :class:`TelegramNotifier` enviar.

A idempotência mora no repositório: as próprias queries fazem anti-join com
``notificacoes_enviadas``, de modo que esta política nunca devolve algo que já
foi notificado. Aqui ficam apenas as *janelas temporais* — a regra de negócio
de quando um lembrete é relevante.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from loguru import logger

from ..domain.models import Tarefa, TipoNotif

if TYPE_CHECKING:  # pragma: no cover - apenas para tipagem estática
    from ..persistence.repository import TarefaRepository


# Janelas largas de propósito: o poll roda a cada N minutos, então o instante
# exato do prazo dificilmente coincide com um tick. Capturamos a tarefa em
# qualquer tick que caia dentro da janela — mais robusto que mirar o segundo
# certo. Os limites são em horas relativas a "agora".
_JANELA_24H_INICIO_HORAS = 22
_JANELA_24H_FIM_HORAS = 26
_JANELA_2H_INICIO_HORAS = 1
_JANELA_2H_FIM_HORAS = 3


class NotificationPolicy:
    """Calcula as notificações pendentes a partir do estado do banco.

    Recebe o :class:`TarefaRepository` por injeção: toda a leitura idempotente
    (quem ainda não foi notificado) é delegada a ele.
    """

    def __init__(self, tarefa_repo: TarefaRepository) -> None:
        self._tarefa_repo = tarefa_repo

    async def pendentes(
        self, agora: datetime | None = None
    ) -> list[tuple[Tarefa, TipoNotif]]:
        """Retorna pares ``(tarefa, tipo)`` que ainda não foram notificados.

        Três famílias, todas já filtradas pelo repositório contra o histórico:

        * ``NOVA`` — tarefa pendente que nunca recebeu aviso de criação.
        * ``LEMBRETE_24H`` — prazo caindo em ``agora + 22h .. +26h``.
        * ``LEMBRETE_2H`` — prazo caindo em ``agora + 1h .. +3h``.

        O caller (sender) decide se envia tudo de uma vez ou em lote.
        """
        agora = agora or datetime.now(timezone.utc)
        if agora.tzinfo is None:
            raise ValueError("`agora` deve ser timezone-aware (UTC).")

        pendentes: list[tuple[Tarefa, TipoNotif]] = []

        # NOVA: tarefa pendente sem registro de notificação 'nova'.
        for tarefa in await self._tarefa_repo.pendentes_sem_notif(TipoNotif.NOVA):
            pendentes.append((tarefa, TipoNotif.NOVA))

        # LEMBRETE_24H.
        inicio_24h = agora + timedelta(hours=_JANELA_24H_INICIO_HORAS)
        fim_24h = agora + timedelta(hours=_JANELA_24H_FIM_HORAS)
        for tarefa in await self._tarefa_repo.precisando_lembrete(
            TipoNotif.LEMBRETE_24H, inicio_24h, fim_24h
        ):
            pendentes.append((tarefa, TipoNotif.LEMBRETE_24H))

        # LEMBRETE_2H.
        inicio_2h = agora + timedelta(hours=_JANELA_2H_INICIO_HORAS)
        fim_2h = agora + timedelta(hours=_JANELA_2H_FIM_HORAS)
        for tarefa in await self._tarefa_repo.precisando_lembrete(
            TipoNotif.LEMBRETE_2H, inicio_2h, fim_2h
        ):
            pendentes.append((tarefa, TipoNotif.LEMBRETE_2H))

        if pendentes:
            logger.info("{} notificação(ões) pendente(s) a enviar", len(pendentes))
        return pendentes
