"""Inicializa o schema SQLite do SINAPSE. Idempotente.

Uso:
    python scripts/init_db.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Sem `pip install -e .`: garante o pacote `sinapse` importável.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sinapse.config import settings  # noqa: E402
from sinapse.logging_setup import setup_logging  # noqa: E402
from sinapse.persistence.database import get_database, init_schema  # noqa: E402


async def _main() -> None:
    setup_logging()
    await init_schema()
    print(f"OK: banco em {settings.database_path}")
    await get_database().close()


if __name__ == "__main__":
    asyncio.run(_main())
