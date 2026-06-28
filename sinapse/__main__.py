"""Permite executar o pacote com ``python -m sinapse``.

Delega ao :func:`sinapse.app.run`, que decide entre o bot do Telegram e o REPL
de terminal conforme ``RUN_MODE`` na configuração.
"""

from __future__ import annotations

from .app import run


def main() -> None:
    """Ponto de entrada do módulo executável."""
    run()


if __name__ == "__main__":
    main()
