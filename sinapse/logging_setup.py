"""Configuração de logging com loguru (um único ponto de setup)."""

from __future__ import annotations

import sys

from loguru import logger

from .config import settings

_configurado = False


def setup_logging() -> None:
    """Configura o sink padrão do loguru. Idempotente."""
    global _configurado
    if _configurado:
        return
    logger.remove()
    logger.add(
        sys.stderr,
        level=settings.log_level.upper(),
        format=(
            "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan> - <level>{message}</level>"
        ),
        colorize=True,
    )
    _configurado = True
