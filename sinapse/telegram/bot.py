"""Construção da ``Application`` do Telegram (factory do bot SINAPSE).

Decisão herdada do moodlebot: usamos *long polling* (``run_polling``) em vez de
webhook. Sem expor endpoint HTTP, o bot roda atrás de NAT em qualquer máquina —
inclusive no notebook da universidade.

Os handlers vivem em :mod:`handlers`; aqui só registramos comandos e callbacks.
Os objetos compartilhados (serviço, repositórios, harvester, sessão) são
injetados em ``application.bot_data`` pela camada de wiring (``sinapse.app``),
normalmente dentro do ``post_init``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from loguru import logger
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
)

from ..config import settings
from .handlers import (
    callback_estudar,
    callback_estudo,
    cmd_ajuda,
    cmd_conteudo,
    cmd_cursos,
    cmd_flashcards,
    cmd_materias,
    cmd_ping,
    cmd_podcast,
    cmd_qa,
    cmd_resumo,
    cmd_start,
    cmd_sync,
)

PostHook = Callable[[Application], Awaitable[None]]


def build_application(
    *,
    post_init: PostHook | None = None,
    post_shutdown: PostHook | None = None,
) -> Application:
    """Cria a ``Application`` pronta para ``run_polling()``.

    Levanta ``RuntimeError`` se o token não estiver configurado e avisa (sem
    abortar) quando a allowlist está vazia — nesse caso ninguém conseguiria
    interagir com o bot.
    """
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN não configurado no .env.")
    if not settings.telegram_allowed_user_ids:
        logger.warning(
            "TELEGRAM_ALLOWED_USER_IDS está vazio — ninguém poderá falar com o bot."
        )

    builder = ApplicationBuilder().token(settings.telegram_bot_token)
    if post_init is not None:
        builder = builder.post_init(post_init)
    if post_shutdown is not None:
        builder = builder.post_shutdown(post_shutdown)
    app = builder.build()

    # Comandos slash.
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("ajuda", cmd_ajuda))
    app.add_handler(CommandHandler("help", cmd_ajuda))
    app.add_handler(CommandHandler("ping", cmd_ping))
    app.add_handler(CommandHandler("cursos", cmd_cursos))
    app.add_handler(CommandHandler("materias", cmd_materias))
    app.add_handler(CommandHandler("sync", cmd_sync))
    app.add_handler(CommandHandler("resumo", cmd_resumo))
    app.add_handler(CommandHandler("qa", cmd_qa))
    app.add_handler(CommandHandler("flashcards", cmd_flashcards))
    app.add_handler(CommandHandler("conteudo", cmd_conteudo))
    app.add_handler(CommandHandler("podcast", cmd_podcast))

    # Callbacks do fluxo de estudo. Os patterns restritos bloqueiam
    # callback_data malformado e evitam colisão entre os dois verbos:
    #   estudar:<id>          → abre o menu de ações
    #   estudo:<acao>:<id>    → gera o artefato escolhido
    app.add_handler(
        CallbackQueryHandler(callback_estudar, pattern=r"^estudar:\d+$")
    )
    app.add_handler(
        CallbackQueryHandler(
            callback_estudo,
            pattern=r"^estudo:(resumo|qa|flash|conteudo|podcast):\d+$",
        )
    )

    return app
