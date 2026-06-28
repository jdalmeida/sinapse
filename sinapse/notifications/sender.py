"""Envio de notificações via Telegram + persistência idempotente.

O :class:`TelegramNotifier` recebe um ``Bot`` e o :class:`TarefaRepository` por
injeção, renderiza cada notificação (delegando aos formatters do bot) e anexa o
botão inline "🧭 Estudar" — o gancho que leva o aluno do *aviso de prazo* para o
*estudo contextualizado* (geração de resumo/flashcards/etc. sobre aquela tarefa).

A renderização é injetável (``formatter``) para facilitar testes; por padrão,
resolve preguiçosamente ``..telegram.formatters.render_notificacao`` para não
acoplar este módulo ao bot em tempo de import.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import TelegramError

from ..config import settings
from ..domain.models import Tarefa, TipoNotif

if TYPE_CHECKING:  # pragma: no cover - apenas para tipagem estática
    from collections.abc import Callable

    from ..persistence.repository import TarefaRepository

    Formatter = Callable[[Tarefa, TipoNotif], str]


class TelegramNotifier:
    """Envia notificações de prazo e marca o envio no banco (idempotente)."""

    def __init__(
        self,
        bot: Bot,
        tarefa_repo: TarefaRepository,
        formatter: "Formatter | None" = None,
    ) -> None:
        self._bot = bot
        self._tarefa_repo = tarefa_repo
        self._formatter = formatter

    # ------------------------------------------------------------------ #
    # Renderização
    # ------------------------------------------------------------------ #
    def _render(self, tarefa: Tarefa, tipo: TipoNotif) -> str:
        """Renderiza o texto HTML da notificação.

        Usa o ``formatter`` injetado quando houver; caso contrário importa, de
        forma preguiçosa, ``render_notificacao`` do módulo de formatters do bot
        (evita acoplamento de import com o pacote ``telegram`` do projeto).
        """
        if self._formatter is not None:
            return self._formatter(tarefa, tipo)
        from ..telegram.formatters import render_notificacao

        return render_notificacao(tarefa, tipo)

    @staticmethod
    def _teclado_estudar(tarefa: Tarefa) -> InlineKeyboardMarkup:
        """Botão inline que dispara o fluxo de estudo para esta tarefa."""
        assert tarefa.id is not None
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("🧭 Estudar", callback_data=f"estudar:{tarefa.id}")]]
        )

    # ------------------------------------------------------------------ #
    # Envio
    # ------------------------------------------------------------------ #
    async def enviar(self, pendentes: list[tuple[Tarefa, TipoNotif]]) -> int:
        """Envia cada notificação para todos os usuários da allowlist.

        Persistimos UMA linha por ``(tarefa, tipo)`` — não por destinatário. Se
        o envio para um chat falhar, os demais ainda são feitos, mas a
        notificação é considerada "enviada" globalmente. Trade-off intencional:
        simplicidade > entrega garantida por usuário.

        Retorna o número de pares ``(tarefa, tipo)`` efetivamente marcados como
        enviados nesta chamada. Best-effort: nenhuma exceção de envio sobe.
        """
        destinos = settings.telegram_allowed_user_ids
        if not destinos:
            logger.warning("Sem destinatários (TELEGRAM_ALLOWED_USER_IDS vazio).")
            return 0

        enviados = 0
        for tarefa, tipo in pendentes:
            if tarefa.id is None:
                logger.error(
                    "Tarefa sem id no banco — não pode notificar: {!r}", tarefa.titulo
                )
                continue

            texto = self._render(tarefa, tipo)
            teclado = self._teclado_estudar(tarefa)
            primeiro_msg_id: int | None = None
            primeiro_chat_id: int | None = None
            sucesso_em_algum = False

            for chat_id in destinos:
                try:
                    msg = await self._bot.send_message(
                        chat_id=chat_id,
                        text=texto,
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                        reply_markup=teclado,
                    )
                    sucesso_em_algum = True
                    if primeiro_msg_id is None:
                        primeiro_msg_id = msg.message_id
                        primeiro_chat_id = chat_id
                except TelegramError as e:
                    logger.error("Falha ao enviar para {}: {}", chat_id, e)

            if not sucesso_em_algum:
                continue

            try:
                ok = await self._tarefa_repo.marcar_notificacao(
                    tarefa.id, tipo, primeiro_chat_id, primeiro_msg_id
                )
            except Exception as e:  # noqa: BLE001 - persistência best-effort
                logger.error(
                    "Falha ao marcar notificação (tarefa_id={}, tipo={}): {}",
                    tarefa.id,
                    tipo.value,
                    e,
                )
                continue

            if ok:
                enviados += 1
                logger.info(
                    "Notificação enviada: tipo={} tarefa={!r}", tipo.value, tarefa.titulo
                )
            else:
                logger.debug(
                    "Notificação já marcada antes (race): tipo={} tarefa_id={}",
                    tipo.value,
                    tarefa.id,
                )

        return enviados

    async def avisar_admins(self, texto: str) -> None:
        """Envia um aviso administrativo (HTML) a todos os usuários da allowlist.

        Usado, por exemplo, pelo scheduler quando a sessão do Moodle expira.
        Best-effort: falhas apenas logam.
        """
        for chat_id in settings.telegram_allowed_user_ids:
            try:
                await self._bot.send_message(
                    chat_id=chat_id, text=texto, parse_mode=ParseMode.HTML
                )
            except TelegramError as e:
                logger.error("Não consegui avisar o admin {}: {}", chat_id, e)
