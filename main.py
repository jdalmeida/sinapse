"""Entry point do SINAPSE para execução sem instalação.

Uso:
    python main.py

O projeto não usa ``pip install -e .``; por isso adicionamos a raiz do repo ao
``sys.path`` para que o pacote ``sinapse`` seja importável (e seus imports
relativos ``from .config import ...`` funcionem). Depois é só delegar ao
:func:`sinapse.app.run`, que escolhe o modo (Telegram ou terminal).
"""

from __future__ import annotations

import sys
from pathlib import Path

# Raiz do repositório = diretório deste arquivo.
_REPO_ROOT = Path(__file__).resolve().parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sinapse.app import run  # noqa: E402  (após ajustar o sys.path)


if __name__ == "__main__":
    run()
