"""Handlers do bot Telegram do SINAPSE — comandos + fluxo de estudo.

Os objetos compartilhados (serviço de tutoria, repositórios, harvester e a
sessão Moodle) são injetados pela camada de wiring em
``context.application.bot_data`` sob as chaves ``'tutor_service'``,
``'material_repo'``, ``'tarefa_repo'``, ``'harvester'`` e ``'session'``. Os
handlers só os consomem — nunca os constroem — mantendo o acoplamento baixo.

Operações longas (geração de artefatos, indexação, podcast) avisam o usuário
com uma mensagem "⏳ ..." antes de começar e degradam com mensagens amigáveis
diante de :class:`ProviderError` / :class:`EmptyKnowledgeBaseError`.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from loguru import logger
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from ..config import settings
from ..domain.models import Curso
from ..providers.base import ProviderError
from ..tutor.base import EmptyKnowledgeBaseError
from .auth import require_allowed_user
from .formatters import (
    render_conteudo,
    render_flashcards,
    render_lista_tarefas,
    render_qa,
    render_resumo,
)

if TYPE_CHECKING:  # pragma: no cover - só para tipagem (evita import pesado)
    from ..moodle.harvester import CourseHarvester
    from ..persistence.repository import (
        CursoRepository,
        MaterialRepository,
        TarefaRepository,
    )
    from ..tutor.service import TutorService


_START = time.monotonic()

# Telegram desativa preview de link via objeto dedicado (kwarg legado evitado).
_SEM_PREVIEW = LinkPreviewOptions(is_disabled=True)


# --------------------------------------------------------------------------- #
# Textos estáticos
# --------------------------------------------------------------------------- #

_TEXTO_START = (
    "👋 <b>SINAPSE</b> — seu tutor de estudos ancorado no material da disciplina.\n\n"
    "Eu extraio os PDFs e slides do seu Moodle e gero material de estudo "
    "<b>fiel à fonte</b>: resumos, perguntas e respostas, flashcards, conteúdo "
    "estilo NotebookLM e até podcasts com dois apresentadores.\n\n"
    "É só pedir com o <b>curso_id</b> que eu extraio o material na hora "
    "(não sabe o id? use /cursos para ver suas disciplinas):\n"
    "• <code>/resumo 1234</code> · <code>/qa 1234</code> · "
    "<code>/flashcards 1234</code> · <code>/conteudo 1234</code> · "
    "<code>/podcast 1234</code>\n\n"
    "A primeira chamada indexa a disciplina; as seguintes já reaproveitam o "
    "material. Use /ajuda para a lista completa."
)

_TEXTO_AJUDA = (
    "🧭 <b>Comandos do SINAPSE</b>\n\n"
    "• /start — apresentação\n"
    "• /ajuda — esta lista\n"
    "• /ping — verifica se estou no ar\n"
    "• /cursos — suas disciplinas matriculadas + o curso_id de cada uma\n"
    "• /materias — disciplinas com material indexado + tarefas pendentes\n"
    "• /sync &lt;curso_id&gt; — (re)indexa os materiais de uma disciplina\n"
    "• /resumo &lt;curso|id&gt; [foco] — resumo fiel ao material\n"
    "• /qa &lt;curso|id&gt; — perguntas e respostas para estudo\n"
    "• /flashcards &lt;curso|id&gt; — cartões de recall ativo\n"
    "• /conteudo &lt;curso|id&gt; — documento de estudo (estilo NotebookLM)\n"
    "• /podcast &lt;curso|id&gt; [foco] — podcast de dois apresentadores\n\n"
    "<i>Passe o curso_id numérico em qualquer comando — a indexação é "
    "automática na primeira vez.</i>\n\n"
    "<i>Tudo é gerado SOMENTE a partir do material da disciplina — eu oriento o "
    "estudo, não faço a tarefa por você.</i>"
)


# --------------------------------------------------------------------------- #
# Acesso aos objetos compartilhados
# --------------------------------------------------------------------------- #


def _shared(context: ContextTypes.DEFAULT_TYPE, chave: str) -> Any:
    """Lê um objeto injetado em ``application.bot_data`` (ou ``None``)."""
    return context.application.bot_data.get(chave)


def _servico(context: ContextTypes.DEFAULT_TYPE) -> "TutorService | None":
    return _shared(context, "tutor_service")


def _eh_sessao_expirada(exc: BaseException) -> bool:
    """True se ``exc`` é (ou herda de) ``SessionExpiredError`` do Moodle.

    Checamos pelo nome na MRO para não acoplar este módulo ao import de
    ``sinapse.moodle.session`` (que arrasta o Playwright).
    """
    return any(klass.__name__ == "SessionExpiredError" for klass in type(exc).__mro__)


def _eh_curso_inacessivel(exc: BaseException) -> bool:
    """True se ``exc`` é ``CursoInacessivelError`` (id errado / sem matrícula)."""
    return any(
        klass.__name__ == "CursoInacessivelError" for klass in type(exc).__mro__
    )


def _nome_curto(nome: str) -> str:
    """Encurta o nome de um curso do UNISC para exibição.

    Os cursos vêm rotulados como
    ``"2026/1 - (9873-40535) - (246935) - T1 - Sistemas Operacionais..."``;
    o que interessa ao usuário é o trecho final (o nome real da disciplina).
    """
    partes = [p.strip() for p in nome.split(" - ") if p.strip()]
    return partes[-1] if partes else nome


async def _cursos_matriculados(context: ContextTypes.DEFAULT_TYPE) -> list[Any]:
    """Lista os cursos matriculados via ``reader.listar_cursos`` (ou ``[]``).

    Propaga ``SessionExpiredError`` para o caller distinguir relogin de "sem
    cursos"; qualquer outra falha vira lista vazia (best-effort).
    """
    reader = _shared(context, "reader")
    if reader is None:
        return []
    return await reader.listar_cursos()


def _texto_lista_cursos(cursos: list[Any]) -> str:
    """Renderiza ``• <id> — <nome curto>`` para cada curso matriculado."""
    return "\n".join(
        f"• <code>{escape(str(c.id))}</code> — {escape(_nome_curto(c.nome))}"
        for c in cursos
    )


def _texto_curso_inacessivel(exc: BaseException, lista: str) -> str:
    """Mensagem clara para id errado / curso sem matrícula, com a lista de cursos."""
    cid = escape(str(getattr(exc, "curso_id", "") or ""))
    nome = getattr(exc, "nome", None)
    alvo = f" (<b>{escape(nome)}</b>)" if nome else ""
    base = (
        f"🚫 Você não tem acesso ao curso <code>{cid}</code>{alvo} — ele não está "
        "entre as suas disciplinas (o Moodle te mandou para a página de "
        "inscrição). Confira se digitou o id certo."
    )
    if lista:
        return base + "\n\n📚 <b>Suas disciplinas</b> (use o id ao lado):\n" + lista
    return base + (
        "\n\nVeja /cursos para a lista, ou pegue o id na URL do curso no Moodle: "
        "<code>.../course/view.php?id=<b>1234</b></code>."
    )


async def _responder_curso_inacessivel(
    context: ContextTypes.DEFAULT_TYPE, progresso: Message, exc: BaseException
) -> None:
    """Edita ``progresso`` com a mensagem de id errado + a lista de cursos."""
    try:
        cursos = await _cursos_matriculados(context)
    except Exception:  # noqa: BLE001 - lista é só um bônus; nunca derruba o erro
        cursos = []
    lista = _texto_lista_cursos(cursos) if cursos else ""
    await _editar(progresso, _texto_curso_inacessivel(exc, lista))


# --------------------------------------------------------------------------- #
# Helpers de envio
# --------------------------------------------------------------------------- #


async def _editar(message: Message, texto: str) -> None:
    """Edita a mensagem de progresso; cai para nova mensagem se não der."""
    try:
        await message.edit_text(
            texto, parse_mode=ParseMode.HTML, link_preview_options=_SEM_PREVIEW
        )
    except TelegramError:
        try:
            await message.reply_text(texto, parse_mode=ParseMode.HTML)
        except TelegramError:
            logger.opt(exception=True).debug("Falha ao editar/reenviar mensagem")


async def _enviar_chunks(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, chunks: list[str]
) -> None:
    """Envia cada chunk como uma mensagem HTML separada."""
    for chunk in chunks:
        if not chunk.strip():
            continue
        await context.bot.send_message(
            chat_id=chat_id,
            text=chunk,
            parse_mode=ParseMode.HTML,
            link_preview_options=_SEM_PREVIEW,
        )


async def _typing(context: ContextTypes.DEFAULT_TYPE, chat_id: int, acao: str) -> None:
    try:
        await context.bot.send_chat_action(chat_id=chat_id, action=acao)
    except TelegramError:
        pass


# --------------------------------------------------------------------------- #
# Comandos básicos
# --------------------------------------------------------------------------- #


@require_allowed_user
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    assert update.effective_chat is not None
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=_TEXTO_START,
        parse_mode=ParseMode.HTML,
        link_preview_options=_SEM_PREVIEW,
    )


@require_allowed_user
async def cmd_ajuda(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    assert update.effective_chat is not None
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=_TEXTO_AJUDA,
        parse_mode=ParseMode.HTML,
    )


@require_allowed_user
async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    assert update.effective_chat is not None
    uptime_s = int(time.monotonic() - _START)
    agora = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=f"🏓 pong\n⏱️ uptime: {uptime_s}s\n🕒 {agora}",
    )


@require_allowed_user
async def cmd_materias(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Lista disciplinas com material indexado + tarefas pendentes."""
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    tutor = _servico(context)
    cursos: list[str] = []
    if tutor is not None:
        try:
            cursos = await tutor.cursos_disponiveis()
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao listar disciplinas")

    linhas = ["📚 <b>Disciplinas com material indexado</b>"]
    if cursos:
        linhas += [f"• {escape(c)}" for c in cursos]
    else:
        linhas.append("<i>nenhuma ainda — use /sync &lt;curso_id&gt; para indexar.</i>")
    await context.bot.send_message(
        chat_id=chat_id, text="\n".join(linhas), parse_mode=ParseMode.HTML
    )

    tarefa_repo: "TarefaRepository | None" = _shared(context, "tarefa_repo")
    if tarefa_repo is None:
        return
    try:
        tarefas = await tarefa_repo.listar_pendentes()
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao listar tarefas pendentes")
        return
    await _enviar_chunks(context, chat_id, render_lista_tarefas(tarefas))


@require_allowed_user
async def cmd_cursos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Lista as disciplinas em que você está matriculado, com o ``curso_id``.

    É o atalho para descobrir o id certo a passar aos demais comandos — evita
    ter que garimpar a URL do curso no Moodle (e errar o id, como em 53038).
    """
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    if _shared(context, "reader") is None:
        await context.bot.send_message(
            chat_id=chat_id, text="⚠️ A listagem de disciplinas não está disponível."
        )
        return

    progresso = await context.bot.send_message(
        chat_id=chat_id, text="🔎 Buscando suas disciplinas no Moodle…"
    )
    await _typing(context, chat_id, ChatAction.TYPING)

    try:
        cursos = await _cursos_matriculados(context)
    except Exception as exc:  # noqa: BLE001
        if _eh_sessao_expirada(exc):
            await _editar(
                progresso,
                "🔒 A sessão do Moodle expirou. Rode "
                "<code>scripts/first_login.py</code> para reautenticar.",
            )
            return
        logger.exception("Falha ao listar cursos matriculados")
        await _editar(progresso, "❌ Não consegui buscar suas disciplinas agora.")
        return

    if not cursos:
        await _editar(
            progresso,
            "📭 Não encontrei disciplinas no seu dashboard do Moodle.",
        )
        return

    texto = (
        "📚 <b>Suas disciplinas</b> — passe o id ao comando:\n"
        f"{_texto_lista_cursos(cursos)}\n\n"
        f"<i>Ex.: /resumo {escape(str(cursos[0].id))}</i>"
    )
    await _editar(progresso, texto)


async def _indexar_curso(
    context: ContextTypes.DEFAULT_TYPE,
    curso_id: str,
    *,
    curso_nome: str | None = None,
) -> tuple[str | None, int, int]:
    """Colhe e persiste os materiais de um curso (compartilhado por /sync e auto-sync).

    Retorna ``(nome_curso, n_salvos, n_chars)``. Pode levantar
    ``SessionExpiredError`` (sessão expirada) — o caller decide como avisar.
    """
    harvester: "CourseHarvester | None" = _shared(context, "harvester")
    material_repo: "MaterialRepository | None" = _shared(context, "material_repo")
    curso_repo: "CursoRepository | None" = _shared(context, "curso_repo")
    if harvester is None or material_repo is None:
        return None, 0, 0

    materiais = await harvester.harvest(curso_id, curso_nome=curso_nome)
    salvos = 0
    for material in materiais:
        try:
            await material_repo.upsert(material)
            salvos += 1
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao salvar material {}", material.titulo)

    nome = (materiais[0].curso if materiais else None) or curso_nome
    if nome and curso_repo is not None:
        try:
            base = settings.moodle_base_url.rstrip("/")
            await curso_repo.upsert(
                Curso(
                    moodle_id=str(curso_id),
                    nome=nome,
                    url=f"{base}/course/view.php?id={curso_id}",
                )
            )
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao registrar o curso {}", curso_id)

    total_chars = sum(getattr(m, "n_chars", 0) for m in materiais)
    return nome, salvos, total_chars


@require_allowed_user
async def cmd_sync(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Extrai e indexa os materiais de uma disciplina via ``CourseHarvester``."""
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    if _shared(context, "harvester") is None or _shared(context, "material_repo") is None:
        await context.bot.send_message(
            chat_id=chat_id, text="⚠️ A extração de materiais não está disponível."
        )
        return

    args = context.args or []
    if not args:
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "Uso: <code>/sync &lt;curso_id&gt;</code>\n"
                "O <i>curso_id</i> aparece na URL do curso no Moodle "
                "(<code>.../course/view.php?id=<b>1234</b></code>)."
            ),
            parse_mode=ParseMode.HTML,
        )
        return

    curso_id = args[0].strip()
    curso_nome = " ".join(args[1:]).strip() or None

    progresso = await context.bot.send_message(
        chat_id=chat_id,
        text=f"⏳ Indexando os materiais do curso <code>{escape(curso_id)}</code>… "
        "isso pode levar alguns minutos.",
        parse_mode=ParseMode.HTML,
    )
    await _typing(context, chat_id, ChatAction.TYPING)

    try:
        nome, salvos, total_chars = await _indexar_curso(
            context, curso_id, curso_nome=curso_nome
        )
    except Exception as exc:  # noqa: BLE001
        if _eh_sessao_expirada(exc):
            logger.warning("Sessão do Moodle expirada durante /sync")
            await _editar(
                progresso,
                "🔒 A sessão do Moodle expirou. Rode "
                "<code>scripts/first_login.py</code> para reautenticar.",
            )
            return
        if _eh_curso_inacessivel(exc):
            logger.info("Curso inacessível no /sync: {}", exc)
            await _responder_curso_inacessivel(context, progresso, exc)
            return
        logger.exception("Falha ao indexar o curso {}", curso_id)
        await _editar(
            progresso,
            f"❌ Não consegui indexar o curso <code>{escape(curso_id)}</code>: "
            f"{escape(str(exc))}",
        )
        return

    if salvos:
        alvo = escape(nome or curso_id)
        await _editar(
            progresso,
            f"✅ <b>{alvo}</b> indexado: <b>{salvos}</b> materiais "
            f"(~{total_chars:,} caracteres).".replace(",", ".")
            + "\n\nAgora gere: /resumo, /qa, /flashcards, /conteudo, /podcast.",
        )
    else:
        await _editar(
            progresso,
            "⚠️ Nenhum material extraível foi encontrado para esse curso_id.\n"
            "Confira se o id está correto e se você tem acesso ao curso. "
            "Para diagnosticar: <code>python scripts/inspect_course.py "
            f"{escape(curso_id)}</code>.",
        )


# --------------------------------------------------------------------------- #
# Resolução de curso/foco a partir dos argumentos
# --------------------------------------------------------------------------- #


def _texto_escolha(cursos: list[str]) -> str:
    listagem = "\n".join(f"• {escape(c)}" for c in cursos)
    return (
        "📚 Escolha uma disciplina:\n"
        f"{listagem}\n\n"
        f"<i>Ex.: /resumo {escape(cursos[0])}</i>"
    )


async def _resolver_por_id(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    curso_id: str,
    foco: str | None,
) -> tuple[str, str | None] | None:
    """Resolve um curso por ``curso_id`` numérico, indexando-o se preciso (auto-sync)."""
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    curso_repo: "CursoRepository | None" = _shared(context, "curso_repo")
    material_repo: "MaterialRepository | None" = _shared(context, "material_repo")

    # Já indexado antes? Reusa sem nova colheita.
    if curso_repo is not None and material_repo is not None:
        try:
            nome = await curso_repo.nome_por_moodle_id(curso_id)
            if nome and await material_repo.por_curso(nome):
                return nome, foco
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao checar indexação do curso {}", curso_id)

    # Auto-sync: primeira vez com esse curso.
    progresso = await context.bot.send_message(
        chat_id=chat_id,
        text="⏳ Primeira vez com essa disciplina — extraindo os materiais do "
        "Moodle… isso pode levar alguns minutos.",
    )
    await _typing(context, chat_id, ChatAction.TYPING)
    try:
        nome, salvos, total_chars = await _indexar_curso(context, curso_id)
    except Exception as exc:  # noqa: BLE001
        if _eh_sessao_expirada(exc):
            await _editar(
                progresso,
                "🔒 A sessão do Moodle expirou. Rode "
                "<code>scripts/first_login.py</code> para reautenticar.",
            )
            return None
        if _eh_curso_inacessivel(exc):
            logger.info("Curso inacessível no auto-sync: {}", exc)
            await _responder_curso_inacessivel(context, progresso, exc)
            return None
        logger.exception("Falha no auto-sync do curso {}", curso_id)
        await _editar(
            progresso,
            f"❌ Não consegui indexar o curso <code>{escape(curso_id)}</code>: "
            f"{escape(str(exc))}",
        )
        return None

    if salvos and nome:
        await _editar(
            progresso,
            f"✅ <b>{escape(nome)}</b> indexado ({salvos} materiais, "
            f"~{total_chars:,} caracteres). Gerando…".replace(",", "."),
        )
        return nome, foco

    await _editar(
        progresso,
        "⚠️ Não encontrei material extraível nesse curso_id. Confira o id e seu "
        f"acesso; diagnostique com <code>python scripts/inspect_course.py "
        f"{escape(curso_id)}</code>.",
    )
    return None


async def _resolver_curso_foco(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> tuple[str, str | None] | None:
    """Deduz ``(curso, foco)`` dos argumentos do comando.

    Casa o início do texto contra as disciplinas indexadas (match mais longo).
    Quando não dá para decidir, envia uma mensagem de orientação e retorna
    ``None`` — o caller deve abortar silenciosamente.
    """
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    tutor = _servico(context)
    if tutor is None:
        await context.bot.send_message(
            chat_id=chat_id, text="⚠️ O serviço de tutoria não está disponível."
        )
        return None

    # Se o primeiro argumento é um curso_id numérico, garantimos a indexação
    # automaticamente (auto-sync) antes de gerar — sem exigir /sync manual.
    args = context.args or []
    if args and args[0].strip().isdigit():
        curso_id = args[0].strip()
        foco = " ".join(args[1:]).strip() or None
        return await _resolver_por_id(update, context, curso_id, foco)

    try:
        cursos = await tutor.cursos_disponiveis()
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao listar disciplinas para resolução de curso")
        cursos = []

    if not cursos:
        await context.bot.send_message(
            chat_id=chat_id,
            text="📭 Nenhuma disciplina indexada ainda. É só passar o "
            "<b>curso_id</b> direto que eu extraio na hora — ex.: "
            "<code>/resumo 1234</code>. Não sabe o id? Use /cursos para ver "
            "suas disciplinas.",
            parse_mode=ParseMode.HTML,
        )
        return None

    texto = " ".join(context.args or []).strip()
    if not texto:
        if len(cursos) == 1:
            return cursos[0], None
        await context.bot.send_message(
            chat_id=chat_id, text=_texto_escolha(cursos), parse_mode=ParseMode.HTML
        )
        return None

    baixo = texto.lower()
    melhor: str | None = None
    for curso in cursos:
        cl = curso.lower()
        if baixo == cl or baixo.startswith(cl + " "):
            if melhor is None or len(curso) > len(melhor):
                melhor = curso
    if melhor is not None:
        foco = texto[len(melhor):].strip() or None
        return melhor, foco

    if len(cursos) == 1:
        # Disciplina única: tudo o que veio é o foco do estudo.
        return cursos[0], texto

    await context.bot.send_message(
        chat_id=chat_id,
        text="🤔 Não reconheci essa disciplina.\n\n" + _texto_escolha(cursos),
        parse_mode=ParseMode.HTML,
    )
    return None


# --------------------------------------------------------------------------- #
# Núcleo de geração de artefatos (texto)
# --------------------------------------------------------------------------- #


async def _gerar_e_enviar(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    rotulo: str,
    coro_factory: Callable[[], Awaitable[Any]],
    render: Callable[[Any], list[str]],
) -> None:
    """Executa um gerador do ``TutorService`` e envia o artefato em chunks.

    Centraliza o padrão "⏳ avisa → gera → trata erro → envia" comum a
    resumo, P&R, flashcards e conteúdo.
    """
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    progresso = await context.bot.send_message(
        chat_id=chat_id, text=f"⏳ Gerando {rotulo}… pode levar até ~1 min."
    )
    await _typing(context, chat_id, ChatAction.TYPING)

    try:
        artefato = await coro_factory()
    except EmptyKnowledgeBaseError:
        await _editar(
            progresso,
            "📭 Não há material indexado para esta disciplina. Rode "
            "<code>/sync &lt;curso_id&gt;</code> antes.",
        )
        return
    except ProviderError as exc:
        logger.warning("Provedor de IA falhou ao gerar {}: {}", rotulo, exc)
        await _editar(
            progresso,
            f"⚠️ O provedor de IA falhou ({escape(str(exc))}). "
            "Tente de novo em instantes.",
        )
        return
    except Exception:  # noqa: BLE001
        logger.exception("Erro inesperado ao gerar {}", rotulo)
        await _editar(progresso, "❌ Erro inesperado ao gerar. Confira os logs.")
        return

    try:
        await progresso.delete()
    except TelegramError:
        pass
    await _enviar_chunks(context, chat_id, render(artefato))


@require_allowed_user
async def cmd_resumo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    alvo = await _resolver_curso_foco(update, context)
    if alvo is None:
        return
    curso, foco = alvo
    tutor = _servico(context)
    assert tutor is not None
    await _gerar_e_enviar(
        update,
        context,
        rotulo="o resumo",
        coro_factory=lambda: tutor.resumo(curso, foco=foco),
        render=render_resumo,
    )


@require_allowed_user
async def cmd_qa(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    alvo = await _resolver_curso_foco(update, context)
    if alvo is None:
        return
    curso, foco = alvo
    tutor = _servico(context)
    assert tutor is not None
    await _gerar_e_enviar(
        update,
        context,
        rotulo="as perguntas e respostas",
        coro_factory=lambda: tutor.qa(curso, foco=foco),
        render=render_qa,
    )


@require_allowed_user
async def cmd_flashcards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    alvo = await _resolver_curso_foco(update, context)
    if alvo is None:
        return
    curso, foco = alvo
    tutor = _servico(context)
    assert tutor is not None
    await _gerar_e_enviar(
        update,
        context,
        rotulo="os flashcards",
        coro_factory=lambda: tutor.flashcards(curso, foco=foco),
        render=render_flashcards,
    )


@require_allowed_user
async def cmd_conteudo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    alvo = await _resolver_curso_foco(update, context)
    if alvo is None:
        return
    curso, foco = alvo
    tutor = _servico(context)
    assert tutor is not None
    await _gerar_e_enviar(
        update,
        context,
        rotulo="o conteúdo de estudo",
        coro_factory=lambda: tutor.conteudo(curso, foco=foco),
        render=render_conteudo,
    )


# --------------------------------------------------------------------------- #
# Podcast (gera roteiro + áudio e envia o arquivo)
# --------------------------------------------------------------------------- #


async def _produzir_podcast(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    tutor: "TutorService",
    curso: str,
    foco: str | None,
) -> None:
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    progresso = await context.bot.send_message(
        chat_id=chat_id,
        text="⏳ Produzindo o podcast (roteiro + áudio)… pode levar alguns minutos.",
    )
    await _typing(context, chat_id, ChatAction.RECORD_VOICE)

    try:
        podcast = await tutor.podcast(curso, foco=foco)
    except EmptyKnowledgeBaseError:
        await _editar(
            progresso,
            "📭 Não há material indexado para esta disciplina. Rode "
            "<code>/sync &lt;curso_id&gt;</code> antes.",
        )
        return
    except ProviderError as exc:
        logger.warning("Provedor falhou ao produzir o podcast: {}", exc)
        await _editar(
            progresso, f"⚠️ O provedor de IA/voz falhou ({escape(str(exc))})."
        )
        return
    except Exception:  # noqa: BLE001
        logger.exception("Erro inesperado ao produzir o podcast")
        await _editar(progresso, "❌ Erro inesperado ao produzir o podcast.")
        return

    await _editar(progresso, f"🎙️ <b>{escape(podcast.titulo)}</b>\nEnviando o áudio…")

    caminho = podcast.audio_path
    if not caminho or not Path(caminho).exists():
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ O roteiro foi gerado, mas o áudio não ficou disponível.",
        )
        return

    await _typing(context, chat_id, ChatAction.UPLOAD_VOICE)
    try:
        with open(caminho, "rb") as fp:
            await context.bot.send_audio(
                chat_id=chat_id,
                audio=fp,
                title=podcast.titulo,
                performer="SINAPSE",
                caption=f"🎙️ {podcast.titulo}",
            )
    except TelegramError:
        logger.exception("Falha ao enviar o áudio do podcast")
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"⚠️ Não consegui enviar o áudio. Ele está salvo em "
            f"<code>{escape(str(caminho))}</code>.",
            parse_mode=ParseMode.HTML,
        )


@require_allowed_user
async def cmd_podcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    alvo = await _resolver_curso_foco(update, context)
    if alvo is None:
        return
    curso, foco = alvo
    tutor = _servico(context)
    assert tutor is not None
    await _produzir_podcast(update, context, tutor, curso, foco)


# --------------------------------------------------------------------------- #
# Callbacks — menu de estudo a partir de uma tarefa
# --------------------------------------------------------------------------- #


def _menu_estudo(tarefa_id: int) -> InlineKeyboardMarkup:
    """Teclado com as ações de estudo para uma tarefa (curso embutido no id)."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📄 Resumo", callback_data=f"estudo:resumo:{tarefa_id}"),
                InlineKeyboardButton("❓ P&R", callback_data=f"estudo:qa:{tarefa_id}"),
            ],
            [
                InlineKeyboardButton("🗂️ Flashcards", callback_data=f"estudo:flash:{tarefa_id}"),
                InlineKeyboardButton("📘 Conteúdo", callback_data=f"estudo:conteudo:{tarefa_id}"),
            ],
            [
                InlineKeyboardButton("🎙️ Podcast", callback_data=f"estudo:podcast:{tarefa_id}"),
            ],
        ]
    )


async def _obter_tarefa(
    context: ContextTypes.DEFAULT_TYPE, tarefa_id: int
) -> Any | None:
    tarefa_repo: "TarefaRepository | None" = _shared(context, "tarefa_repo")
    if tarefa_repo is None:
        return None
    try:
        return await tarefa_repo.obter(tarefa_id)
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao obter tarefa {}", tarefa_id)
        return None


async def _garantir_material_da_tarefa(
    update: Update, context: ContextTypes.DEFAULT_TYPE, tarefa: Any
) -> bool:
    """Garante que há material para estudar a ``tarefa``; puxa-o se faltar.

    Quando o curso da tarefa ainda não foi sincronizado, colhe o material direto
    da página da atividade (anexos + enunciado) — sem exigir /sync manual.
    Retorna ``True`` se há material disponível (já existia ou foi colhido agora);
    ``False`` se não há nada para estudar (já tendo avisado o usuário).
    """
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id

    material_repo: "MaterialRepository | None" = _shared(context, "material_repo")
    harvester: "CourseHarvester | None" = _shared(context, "harvester")

    # Sem repositório não dá para checar — deixa a geração seguir e falhar/avisar.
    if material_repo is None:
        return True

    try:
        if await material_repo.por_curso(tarefa.curso):
            return True
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao checar material do curso {}", tarefa.curso)
        return True  # na dúvida, deixa a geração tentar

    if harvester is None:
        return True  # sem harvester, a geração trata o "sem material"

    progresso = await context.bot.send_message(
        chat_id=chat_id,
        text="⏳ Essa disciplina ainda não foi sincronizada — puxando os "
        "materiais da própria tarefa…",
    )
    await _typing(context, chat_id, ChatAction.TYPING)

    try:
        materiais = await harvester.harvest_atividade(
            str(tarefa.url),
            tarefa.tipo,
            curso_nome=tarefa.curso,
            titulo=tarefa.titulo,
        )
    except Exception as exc:  # noqa: BLE001
        if _eh_sessao_expirada(exc):
            await _editar(
                progresso,
                "🔒 A sessão do Moodle expirou. Rode "
                "<code>scripts/first_login.py</code> para reautenticar.",
            )
            return False
        if _eh_curso_inacessivel(exc):
            await _responder_curso_inacessivel(context, progresso, exc)
            return False
        logger.exception("Falha ao puxar material da tarefa {}", tarefa.titulo)
        await _editar(
            progresso, "❌ Não consegui puxar os materiais desta tarefa."
        )
        return False

    salvos = 0
    for material in materiais:
        try:
            await material_repo.upsert(material)
            salvos += 1
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao salvar material {}", material.titulo)

    if salvos:
        await _editar(
            progresso,
            f"✅ {salvos} material(is) da tarefa indexado(s). Gerando…",
        )
        return True

    await _editar(
        progresso,
        "📭 Esta tarefa não tem material extraível anexado. Tente "
        "<code>/sync &lt;curso_id&gt;</code> para indexar a disciplina inteira.",
    )
    return False


@require_allowed_user
async def callback_estudar(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Trata ``estudar:<tarefa_id>`` — abre o menu de ações de estudo."""
    query = update.callback_query
    assert query is not None
    assert update.effective_chat is not None

    try:
        tarefa_id = int((query.data or "").rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("Botão inválido.", show_alert=True)
        return

    tarefa = await _obter_tarefa(context, tarefa_id)
    if tarefa is None:
        await query.answer("Tarefa não encontrada no banco.", show_alert=True)
        return

    await query.answer()
    texto = (
        "🧭 <b>Como você quer estudar para esta tarefa?</b>\n"
        f"🎓 {escape(tarefa.curso)}\n"
        f"📌 {escape(tarefa.titulo)}"
    )
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=texto,
        parse_mode=ParseMode.HTML,
        reply_markup=_menu_estudo(tarefa_id),
    )


@require_allowed_user
async def callback_estudo(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Trata ``estudo:<acao>:<tarefa_id>`` — gera o artefato do curso da tarefa."""
    query = update.callback_query
    assert query is not None

    partes = (query.data or "").split(":")
    if len(partes) != 3:
        await query.answer("Botão inválido.", show_alert=True)
        return
    _, acao, sid = partes
    try:
        tarefa_id = int(sid)
    except ValueError:
        await query.answer("Botão inválido.", show_alert=True)
        return

    tutor = _servico(context)
    tarefa = await _obter_tarefa(context, tarefa_id)
    if tutor is None or tarefa is None:
        await query.answer("Tarefa/serviço indisponível.", show_alert=True)
        return

    await query.answer(f"Gerando {acao}…")
    curso = tarefa.curso

    # Se a disciplina ainda não foi sincronizada, puxa o material da própria
    # tarefa antes de gerar — sem exigir /sync manual.
    if not await _garantir_material_da_tarefa(update, context, tarefa):
        return

    if acao == "podcast":
        await _produzir_podcast(update, context, tutor, curso, None)
        return

    mapa: dict[str, tuple[Callable[[], Awaitable[Any]], Callable[[Any], list[str]], str]] = {
        "resumo": (lambda: tutor.resumo(curso), render_resumo, "o resumo"),
        "qa": (lambda: tutor.qa(curso), render_qa, "as perguntas e respostas"),
        "flash": (lambda: tutor.flashcards(curso), render_flashcards, "os flashcards"),
        "conteudo": (lambda: tutor.conteudo(curso), render_conteudo, "o conteúdo de estudo"),
    }
    entrada = mapa.get(acao)
    if entrada is None:
        await query.answer("Ação desconhecida.", show_alert=True)
        return
    coro_factory, render, rotulo = entrada
    await _gerar_e_enviar(
        update, context, rotulo=rotulo, coro_factory=coro_factory, render=render
    )
