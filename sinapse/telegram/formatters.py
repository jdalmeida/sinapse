"""Renderização do domínio para texto do Telegram (``parse_mode=HTML``).

O Telegram aceita apenas um subconjunto de HTML (``<b>``, ``<i>``, ``<code>``,
``<a>``, ``<tg-spoiler>``...) e limita cada mensagem a 4096 caracteres. Estas
funções traduzem tarefas e artefatos de estudo para esse HTML restrito e
quebram o resultado em *chunks* — preferindo fronteiras de parágrafo — para o
caller enviar uma mensagem de cada vez.

Convenção: artefatos longos (resumo, P&R, flashcards, conteúdo) viram
``list[str]`` já fatiada; tarefas curtas viram ``str``.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from html import escape

from ..domain.models import (
    Conteudo,
    Flashcards,
    Fonte,
    QA,
    Resumo,
    Tarefa,
    TipoNotif,
)

# Limite do Telegram é 4096; deixamos folga para bordas e cabeçalhos.
_MAX_CHARS = 3900
_MAX_CHARS_LISTA = 3800


# --------------------------------------------------------------------------- #
# Utilidades de texto
# --------------------------------------------------------------------------- #


def chunk_text(texto: str, max: int = _MAX_CHARS) -> list[str]:
    """Quebra ``texto`` em pedaços de até ``max`` caracteres.

    Prefere cortar em fronteira de parágrafo (``\\n\\n``); cai para quebra de
    linha, depois espaço e, em último caso, corte cru. Strings curtas voltam
    intactas; vazias retornam lista vazia (nada a enviar).
    """
    texto = texto.strip("\n")
    if not texto:
        return []
    if len(texto) <= max:
        return [texto]

    chunks: list[str] = []
    restante = texto
    while len(restante) > max:
        corte = restante.rfind("\n\n", 0, max)
        if corte <= 0:
            corte = restante.rfind("\n", 0, max)
        if corte <= 0:
            corte = restante.rfind(" ", 0, max)
        if corte <= 0:
            corte = max
        pedaco = restante[:corte].rstrip()
        if pedaco:
            chunks.append(pedaco)
        restante = restante[corte:].lstrip("\n ")
    if restante.strip():
        chunks.append(restante.strip())
    return chunks


def _inline_md(texto: str) -> str:
    """Converte marcação inline simples para o HTML do Telegram.

    Escapa primeiro os caracteres especiais (``& < >``) e só então troca
    ``**negrito**`` e `` `código` `` por tags. Marcadores soltos ficam como
    texto literal — nunca geramos tags desbalanceadas.
    """
    s = escape(texto)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"__(.+?)__", r"<b>\1</b>", s)
    s = re.sub(r"`([^`]+?)`", r"<code>\1</code>", s)
    return s


def _md_para_html(md: str) -> str:
    """Converte markdown leve (títulos, listas, negrito, código) para HTML.

    Mantém a conversão conservadora: títulos viram ``<b>`` em linha própria e
    bullets viram ``•``. Evita itálico de ``*`` único para não arriscar tags
    abertas no meio de um corte de mensagem.
    """
    linhas: list[str] = []
    for bruta in md.splitlines():
        s = bruta.rstrip()
        cabecalho = re.match(r"^\s{0,3}(#{1,6})\s+(.*)$", s)
        if cabecalho:
            linhas.append(f"<b>{escape(cabecalho.group(2).strip())}</b>")
            continue
        item = re.match(r"^(\s*)[-*+]\s+(.*)$", s)
        if item:
            recuo = "  " * (len(item.group(1)) // 2)
            linhas.append(f"{recuo}• {_inline_md(item.group(2))}")
            continue
        linhas.append(_inline_md(s))
    return "\n".join(linhas)


def _bloco_fontes(fontes: list[Fonte]) -> str:
    """Rodapé com as fontes citadas (deduplicadas por nome do material)."""
    if not fontes:
        return ""
    nomes: list[str] = []
    vistos: set[str] = set()
    for f in fontes:
        if f.material and f.material not in vistos:
            vistos.add(f.material)
            nomes.append(f.material)
    if not nomes:
        return ""
    linhas = "\n".join(f"• {escape(n)}" for n in nomes)
    return f"\n\n<b>📎 Fontes</b>\n{linhas}"


def _fmt_prazo(prazo: datetime | None) -> str:
    if prazo is None:
        return "sem prazo"
    # Converte para o horário local de quem lê (o domínio guarda em UTC aware).
    local = prazo.astimezone(timezone.utc).astimezone()
    return local.strftime("%d/%m/%Y %H:%M")


# --------------------------------------------------------------------------- #
# Tarefas (monitoramento de prazos)
# --------------------------------------------------------------------------- #


def render_tarefa(t: Tarefa) -> str:
    """Bloco curto de uma tarefa, em HTML do Telegram."""
    titulo = escape(t.titulo)
    curso = escape(t.curso)
    prazo = escape(_fmt_prazo(t.prazo))
    tipo = escape(t.tipo.value)
    return (
        f"📚 <b>{titulo}</b>\n"
        f"🎓 {curso}\n"
        f"🏷️ {tipo} • ⏰ {prazo}\n"
        f'🔗 <a href="{escape(str(t.url))}">abrir no Moodle</a>'
    )


def render_lista_tarefas(tarefas: list[Tarefa]) -> list[str]:
    """Lista de tarefas pendentes, já fatiada em mensagens ≤ 3800 chars."""
    if not tarefas:
        return ["✅ Nenhuma tarefa pendente conhecida no momento."]
    header = f"<b>Tarefas pendentes ({len(tarefas)})</b>\n\n"
    corpo = "\n\n".join(render_tarefa(t) for t in tarefas)
    return chunk_text(header + corpo, max=_MAX_CHARS_LISTA)


def render_notificacao(t: Tarefa, tipo: TipoNotif) -> str:
    """Mensagem de notificação proativa (nova tarefa / lembrete de prazo)."""
    if tipo is TipoNotif.NOVA:
        cab = "🆕 <b>Nova tarefa detectada</b>"
    elif tipo is TipoNotif.LEMBRETE_24H:
        cab = "⏳ <b>Prazo em ~24h</b>"
    elif tipo is TipoNotif.LEMBRETE_2H:
        cab = "🚨 <b>Prazo em ~2h</b>"
    else:  # pragma: no cover - defensivo
        cab = "🔔 <b>Lembrete</b>"
    return f"{cab}\n\n{render_tarefa(t)}"


# --------------------------------------------------------------------------- #
# Artefatos de estudo
# --------------------------------------------------------------------------- #


def render_resumo(r: Resumo) -> list[str]:
    """Resumo em markdown → HTML do Telegram, fatiado por parágrafo."""
    cab = f"📄 <b>{escape(r.titulo)}</b>"
    corpo = _md_para_html(r.markdown)
    texto = f"{cab}\n\n{corpo}{_bloco_fontes(r.fontes)}"
    return chunk_text(texto)


def render_qa(qa: QA) -> list[str]:
    """Lista de pares pergunta/resposta, com a fonte de cada par."""
    cab = f"❓ <b>{escape(qa.titulo)}</b> — {len(qa.pares)} perguntas"
    partes = [cab]
    for i, par in enumerate(qa.pares, 1):
        bloco = f"<b>{i}. {escape(par.pergunta)}</b>\n{escape(par.resposta)}"
        if par.fonte and par.fonte.material:
            bloco += f"\n<i>📎 {escape(par.fonte.material)}</i>"
        partes.append(bloco)
    return chunk_text("\n\n".join(partes))


def render_flashcards(fc: Flashcards) -> list[str]:
    """Flashcards de recall ativo — verso escondido em ``<tg-spoiler>``."""
    cab = f"🗂️ <b>{escape(fc.titulo)}</b> — {len(fc.cartoes)} flashcards"
    partes = [cab, "<i>Toque no borrão para revelar a resposta.</i>"]
    for i, cartao in enumerate(fc.cartoes, 1):
        partes.append(
            f"<b>{i}.</b> {escape(cartao.frente)}\n"
            f"<tg-spoiler>{escape(cartao.verso)}</tg-spoiler>"
        )
    return chunk_text("\n\n".join(partes))


def render_conteudo(c: Conteudo) -> list[str]:
    """Documento de estudo estruturado (estilo NotebookLM)."""
    partes = [f"📘 <b>{escape(c.titulo)}</b>"]
    if c.introducao:
        partes.append(_md_para_html(c.introducao))
    if c.conceitos_chave:
        itens = "\n".join(f"• {escape(k)}" for k in c.conceitos_chave)
        partes.append(f"<b>🔑 Conceitos-chave</b>\n{itens}")
    for sec in c.secoes:
        partes.append(f"<b>{escape(sec.titulo)}</b>\n{_md_para_html(sec.corpo)}")
    texto = "\n\n".join(partes) + _bloco_fontes(c.fontes)
    return chunk_text(texto)
