"""Diagnóstico de extração de um curso do Moodle.

Mostra exatamente o que o SINAPSE enxerga numa disciplina: módulos por tipo,
arquivos soltos e o resultado da colheita (quantos materiais, quantos chars).
Salva também o HTML bruto da página do curso para inspeção de seletores.

Uso:
    python scripts/inspect_course.py <curso_id>

O <curso_id> aparece na URL do curso: .../course/view.php?id=<curso_id>.
Requer uma sessão válida (rode `python scripts/first_login.py` antes).
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter
from pathlib import Path

# Sem `pip install -e .`: garante o pacote `sinapse` importável.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sinapse.config import settings  # noqa: E402
from sinapse.logging_setup import setup_logging  # noqa: E402
from sinapse.moodle.harvester import CourseHarvester  # noqa: E402
from sinapse.moodle.reader import MoodleReader, _mod_name  # noqa: E402
from sinapse.moodle.session import MoodleSession, SessionExpiredError  # noqa: E402


async def _main(curso_id: str) -> None:
    setup_logging()
    session = MoodleSession()
    try:
        await session.start()
    except SessionExpiredError as exc:
        print(f"❌ {exc}")
        return

    reader = MoodleReader(session)
    try:
        # 1) Página do curso + inventário.
        base = settings.moodle_base_url.rstrip("/")
        url = f"{base}/course/view.php?id={curso_id}"
        page = await session.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded")
            html = await page.content()
            url_final = page.url
        finally:
            await page.close()

        if "login" in url_final.lower():
            print("❌ Redirecionado para login — sessão expirada. Rode first_login.py.")
            return

        destino = settings.database_path.parent / f"inspect_course_{curso_id}.html"
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(html, encoding="utf-8")

        inv = await reader.inventario_curso(curso_id)
        print(f"\n=== CURSO {curso_id}: {inv.nome!r} ===")
        print(f"URL final: {url_final}")
        print(f"HTML salvo em: {destino}  ({len(html):,} bytes)")

        tipos = Counter(_mod_name(m.url) or "?" for m in inv.modulos)
        print(f"\nMódulos encontrados: {len(inv.modulos)}")
        for tipo, n in sorted(tipos.items(), key=lambda kv: -kv[1]):
            print(f"  {tipo:12} {n}")
        print(f"Arquivos soltos na página: {len(inv.arquivos_diretos)}")

        print("\n-- Primeiros módulos --")
        for m in inv.modulos[:25]:
            print(f"  [{_mod_name(m.url)}] {m.nome[:60]!r} -> {m.url}")

        # 2) Colheita real (com teto baixo para diagnosticar rápido).
        print("\n=== COLHEITA (máx. 15 downloads) ===")
        harvester = CourseHarvester(reader)
        materiais = await harvester.harvest(curso_id, max_downloads=15)
        print(f"Materiais extraídos: {len(materiais)}")
        for mat in materiais:
            print(f"  [{mat.tipo_arquivo.value:5}] {mat.n_chars:>7} chars  {mat.titulo[:55]!r}")
        if not materiais:
            print("  ⚠️ Nada extraído. Veja o HTML salvo para ajustar os seletores,")
            print("     e confira se há módulos do tipo 'resource'/'folder' acima.")
    finally:
        await session.stop()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Uso: python scripts/inspect_course.py <curso_id>")
        raise SystemExit(2)
    asyncio.run(_main(sys.argv[1].strip()))
