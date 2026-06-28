"""Modo terminal — REPL interativo de estudo (sem bot, sem token).

Espelha o fluxo do bot do Telegram, mas com I/O direto no terminal: o usuário
escolhe uma disciplina já indexada (ou indexa uma na hora com a sessão Moodle)
e gera os artefatos de estudo — resumo, P&R, flashcards, conteúdo e podcast —
imprimindo-os no console. O podcast grava o áudio em disco e mostra o caminho.

Reaproveita exatamente o mesmo grafo de dependências do bot (montado por
:func:`sinapse.app.montar_nucleo`) e a mesma fachada :class:`TutorService` —
troca-se apenas a camada de apresentação. A sessão Moodle é opcional: se o
cookie expirou, ainda dá para gerar a partir do material já indexado; só o
``sincronizar`` (harvest) fica indisponível até o relogin.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from loguru import logger

from .app import SinapseNucleo, montar_nucleo
from .config import settings
from .tutor.base import EmptyKnowledgeBaseError

if TYPE_CHECKING:  # pragma: no cover - apenas tipagem
    from .domain.models import Conteudo, Flashcards, Podcast, QA, Resumo


# --------------------------------------------------------------------------- #
# I/O auxiliar
# --------------------------------------------------------------------------- #


async def _perguntar(prompt: str) -> str:
    """Lê uma linha do stdin sem bloquear o event loop."""
    return (await asyncio.to_thread(input, prompt)).strip()


def _regua(titulo: str = "") -> None:
    print("─" * 64)
    if titulo:
        print(titulo)
        print("─" * 64)


# --------------------------------------------------------------------------- #
# Impressão dos artefatos
# --------------------------------------------------------------------------- #


def _imprimir_resumo(resumo: "Resumo") -> None:
    _regua(f"📄 {resumo.titulo}")
    print(resumo.markdown)


def _imprimir_qa(qa: "QA") -> None:
    _regua(f"❓ {qa.titulo}")
    for i, par in enumerate(qa.pares, start=1):
        print(f"\n[{i}] {par.pergunta}")
        print(f"    → {par.resposta}")
        if par.fonte:
            print(f"    (fonte: {par.fonte.material})")


def _imprimir_flashcards(fc: "Flashcards") -> None:
    _regua(f"🗂️  {fc.titulo}")
    for i, cartao in enumerate(fc.cartoes, start=1):
        print(f"\n[{i}] {cartao.frente}")
        print(f"    ⇢ {cartao.verso}")


def _imprimir_conteudo(conteudo: "Conteudo") -> None:
    _regua(f"📘 {conteudo.titulo}")
    if conteudo.introducao:
        print(conteudo.introducao)
    if conteudo.conceitos_chave:
        print("\nConceitos-chave:")
        for conceito in conteudo.conceitos_chave:
            print(f"  • {conceito}")
    for secao in conteudo.secoes:
        print(f"\n## {secao.titulo}")
        print(secao.corpo)


def _imprimir_podcast(podcast: "Podcast") -> None:
    _regua(f"🎙️  {podcast.titulo}")
    for fala in podcast.roteiro.falas:
        print(f"{fala.locutor}: {fala.texto}")
    print()
    if podcast.audio_path:
        print(f"🔊 Áudio salvo em: {podcast.audio_path}")
        if podcast.duracao_estimada_s:
            print(f"   (~{podcast.duracao_estimada_s:.0f}s)")
    else:
        print("⚠️  O roteiro foi gerado, mas o áudio não ficou disponível.")


# --------------------------------------------------------------------------- #
# Geração de um artefato a partir do menu
# --------------------------------------------------------------------------- #


async def _gerar(nucleo: SinapseNucleo, curso: str, acao: str) -> None:
    """Executa a ação escolhida do ``TutorService`` e imprime o resultado."""
    tutor = nucleo.tutor_service
    print("\n⏳ Gerando… pode levar até ~1 min.\n")
    try:
        if acao == "resumo":
            _imprimir_resumo(await tutor.resumo(curso))
        elif acao == "qa":
            _imprimir_qa(await tutor.qa(curso))
        elif acao == "flashcards":
            _imprimir_flashcards(await tutor.flashcards(curso))
        elif acao == "conteudo":
            _imprimir_conteudo(await tutor.conteudo(curso))
        elif acao == "podcast":
            _imprimir_podcast(await tutor.podcast(curso))
        else:
            print("Ação desconhecida.")
    except EmptyKnowledgeBaseError:
        print("📭 Nenhum material indexado para esta disciplina. Sincronize antes.")
    except Exception as exc:  # noqa: BLE001 - o REPL não pode morrer numa geração
        logger.exception("Falha ao gerar {} de {!r}", acao, curso)
        print(f"❌ Falhou ao gerar: {exc}")


_ACOES = {
    "1": "resumo",
    "2": "qa",
    "3": "flashcards",
    "4": "conteudo",
    "5": "podcast",
}


async def _menu_curso(nucleo: SinapseNucleo, curso: str) -> None:
    """Sub-menu de geração de artefatos para uma disciplina escolhida."""
    while True:
        _regua(f"🎓 {curso}")
        print("  [1] Resumo")
        print("  [2] Perguntas e respostas")
        print("  [3] Flashcards")
        print("  [4] Conteúdo (estilo NotebookLM)")
        print("  [5] Podcast (roteiro + áudio)")
        print("  [v] Voltar")
        escolha = (await _perguntar("> ")).lower()
        if escolha in ("v", "voltar", "q", ""):
            return
        acao = _ACOES.get(escolha)
        if acao is None:
            print("Opção inválida.")
            continue
        await _gerar(nucleo, curso, acao)


# --------------------------------------------------------------------------- #
# Sincronização (harvest) sob demanda
# --------------------------------------------------------------------------- #


async def _sincronizar(nucleo: SinapseNucleo, sessao_ok: bool) -> None:
    """Indexa os materiais de um curso pelo ``CourseHarvester``."""
    if not sessao_ok:
        print(
            "🔒 Sessão Moodle indisponível. Rode `python scripts/first_login.py` "
            "e reinicie para sincronizar disciplinas."
        )
        return

    curso_id = await _perguntar(
        "curso_id (da URL .../course/view.php?id=XXXX): "
    )
    if not curso_id:
        return

    print("\n⏳ Indexando os materiais… isso pode levar alguns minutos.\n")
    from .moodle.session import SessionExpiredError

    try:
        materiais = await nucleo.harvester.harvest(curso_id)
    except SessionExpiredError:
        print("🔒 A sessão expirou. Rode `python scripts/first_login.py`.")
        return
    except Exception as exc:  # noqa: BLE001
        logger.exception("Falha ao sincronizar o curso {}", curso_id)
        print(f"❌ Falhou ao sincronizar: {exc}")
        return

    salvos = 0
    for material in materiais:
        try:
            await nucleo.material_repo.upsert(material)
            salvos += 1
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao salvar material {}", material.titulo)

    if salvos:
        print(f"✅ {salvos} material(is) indexado(s).")
    else:
        print("⚠️  Nenhum material foi encontrado/extraído para esse curso_id.")


# --------------------------------------------------------------------------- #
# Boot da sessão (best-effort)
# --------------------------------------------------------------------------- #


async def _tentar_iniciar_sessao(nucleo: SinapseNucleo) -> bool:
    """Tenta abrir a sessão Moodle; retorna False (sem abortar) se expirou."""
    from .moodle.session import SessionExpiredError

    try:
        await nucleo.session.start()
        return True
    except SessionExpiredError as exc:
        print(f"⚠️  {exc}")
        print(
            "Você ainda pode gerar a partir do material já indexado; "
            "para sincronizar novas disciplinas, rode o first_login."
        )
        return False


# --------------------------------------------------------------------------- #
# REPL
# --------------------------------------------------------------------------- #


async def run_terminal() -> None:
    """Boot + laço interativo do modo terminal.

    Reaproveita ``post_init``/``post_shutdown`` do bot de forma enxuta: cria o
    schema, garante o diretório de mídia, abre a sessão (best-effort) e, ao
    final, encerra sessão + provedores + banco.
    """
    nucleo = montar_nucleo()
    await nucleo.db.init_schema()
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    sessao_ok = await _tentar_iniciar_sessao(nucleo)

    print()
    print("🧠 SINAPSE — modo terminal. Estudo ancorado no material da disciplina.")
    print("   Digite 'q' a qualquer momento para sair.")

    try:
        while True:
            cursos = await nucleo.tutor_service.cursos_disponiveis()
            print()
            _regua("📚 Disciplinas com material indexado")
            if cursos:
                for i, curso in enumerate(cursos, start=1):
                    print(f"  [{i}] {curso}")
            else:
                print("  (nenhuma ainda — use [s] para sincronizar)")
            print("\n  [s] Sincronizar uma disciplina")
            print("  [q] Sair")

            escolha = (await _perguntar("> ")).lower()
            if escolha in ("q", "sair"):
                print("Até logo! 👋")
                return
            if escolha in ("s", "sync", "sincronizar"):
                await _sincronizar(nucleo, sessao_ok)
                continue

            try:
                idx = int(escolha)
            except ValueError:
                print("Entrada inválida.")
                continue
            if not (1 <= idx <= len(cursos)):
                print("Número fora do intervalo.")
                continue

            await _menu_curso(nucleo, cursos[idx - 1])
    except (KeyboardInterrupt, EOFError):
        print("\nEncerrando…")
    finally:
        try:
            await nucleo.session.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao encerrar a sessão Moodle: {}", exc)
        await nucleo.aclose()
        logger.info("SINAPSE (terminal) encerrado")
