"""Captura HTML + screenshot + metadados de uma tela do Moodle (debug).

Uso:
    python scripts/inspect_task.py <url> [--slug etiqueta]

Abre o navegador com a sessão persistida, navega até a ``url`` e, a cada Enter,
salva o estado atual da página em ``data/inspect/<timestamp>_<slug>/``:

- ``page.html``  — HTML completo
- ``page.png``   — screenshot full page
- ``meta.json``  — url, título, mod/cmid detectados

Serve para ajustar os seletores do ``scraper.py`` / ``reader.py`` contra o tema
real do Moodle UNISC sem chutar a estrutura do HTML. NUNCA clica em nada por
conta própria — a navegação é manual.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Sem `pip install -e .`: garante o pacote `sinapse` importável.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from playwright.async_api import Page, async_playwright  # noqa: E402

from sinapse.config import settings  # noqa: E402
from sinapse.logging_setup import setup_logging  # noqa: E402


def _detect_mod(url: str) -> str | None:
    m = re.search(r"/mod/([a-z0-9]+)/", url)
    return m.group(1) if m else None


def _detect_cmid(url: str) -> str | None:
    return parse_qs(urlparse(url).query).get("id", [None])[0]


async def _ainput(prompt: str) -> str:
    return await asyncio.to_thread(input, prompt)


async def _capturar(page: Page, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "page.html").write_text(await page.content(), encoding="utf-8")
    await page.screenshot(path=str(out_dir / "page.png"), full_page=True)
    meta = {
        "url": page.url,
        "title": await page.title(),
        "mod": _detect_mod(page.url),
        "cmid": _detect_cmid(page.url),
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    (out_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"  ✓ {out_dir}  (mod={meta['mod']}, cmid={meta['cmid']})")


async def _main(url: str, slug: str | None) -> int:
    setup_logging()

    storage_path = settings.moodle_storage_state
    if not storage_path.exists():
        print(
            f"ERRO: storage_state não encontrado em {storage_path}.\n"
            "Rode `python scripts/first_login.py` antes.",
            file=sys.stderr,
        )
        return 2

    base_out = _REPO_ROOT / "data" / "inspect"
    base_out.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("Inspetor de tela do Moodle — SINAPSE")
    print("=" * 70)
    print(f"URL inicial: {url}")
    print(f"Output:      {base_out}/<timestamp>_<slug>/")
    print()
    print("Navegue MANUALMENTE até a tela desejada. Enter captura a tela atual;")
    print("'q' + Enter encerra.")
    print()

    async with async_playwright() as pw:
        launch_kwargs: dict[str, object] = {"headless": False}
        if settings.browser_executable_path:
            launch_kwargs["executable_path"] = settings.browser_executable_path
        elif settings.browser_channel:
            launch_kwargs["channel"] = settings.browser_channel
        browser = await pw.chromium.launch(**launch_kwargs)
        try:
            context = await browser.new_context(storage_state=str(storage_path))
            context.set_default_timeout(settings.moodle_request_timeout_ms)
            page = await context.new_page()
            await page.goto(url, wait_until="domcontentloaded")

            if "login" in page.url.lower():
                print(
                    "AVISO: caiu na página de login — a sessão pode ter expirado.",
                    file=sys.stderr,
                )

            i = 0
            while True:
                ans = await _ainput(
                    f">>> [captura {i + 1}] Enter para capturar, 'q' para sair: "
                )
                if ans.strip().lower() == "q":
                    print("Saindo.")
                    return 0
                i += 1
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                mod = _detect_mod(page.url) or "nomod"
                cmid = _detect_cmid(page.url) or "nocmid"
                tag = slug or f"{mod}-{cmid}"
                try:
                    await _capturar(page, base_out / f"{ts}_{tag}")
                except Exception as e:  # noqa: BLE001
                    print(f"ERRO ao capturar: {e}", file=sys.stderr)
        finally:
            await browser.close()


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Inspetor de telas do Moodle (debug).")
    p.add_argument("url", help="URL inicial da atividade no Moodle.")
    p.add_argument(
        "--slug",
        default=None,
        help="Etiqueta curta para as pastas de captura (default: <mod>-<cmid>).",
    )
    return p.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    raise SystemExit(asyncio.run(_main(args.url, args.slug)))
