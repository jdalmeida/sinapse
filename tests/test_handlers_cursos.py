"""Testes das funções puras dos handlers ligadas à resolução de curso por id.

Cobrem o comportamento que destrava o erro de "id errado / sem matrícula"
(ex.: 53038 em vez de 53078): detecção da exceção, encurtamento do nome do
curso do UNISC e a montagem da mensagem de orientação. Sem Telegram nem rede.
"""

from __future__ import annotations

from sinapse.moodle.session import CursoInacessivelError, SessionExpiredError
from sinapse.telegram.handlers import (
    _eh_curso_inacessivel,
    _nome_curto,
    _texto_curso_inacessivel,
    _texto_lista_cursos,
)


class _CursoFake:
    def __init__(self, id: str, nome: str) -> None:
        self.id = id
        self.nome = nome


def test_eh_curso_inacessivel_discrimina():
    assert _eh_curso_inacessivel(CursoInacessivelError("53038", "Bio")) is True
    # Não confundir com sessão expirada nem erros genéricos.
    assert _eh_curso_inacessivel(SessionExpiredError("x")) is False
    assert _eh_curso_inacessivel(ValueError("x")) is False


def test_nome_curto_extrai_disciplina_do_rotulo_unisc():
    rotulo = "2026/1 - (9873-40535) - (246935) - T1 - Sistemas Operacionais e Distribuídos"
    assert _nome_curto(rotulo) == "Sistemas Operacionais e Distribuídos"


def test_nome_curto_preserva_nome_simples():
    assert _nome_curto("Programa de Nivelamento Acadêmico em Lógica") == (
        "Programa de Nivelamento Acadêmico em Lógica"
    )


def test_texto_lista_cursos_usa_id_e_nome_curto():
    cursos = [
        _CursoFake("53078", "2026/1 - (9873-40535) - T1 - Sistemas Operacionais"),
        _CursoFake("53076", "2026/1 - (9873-31520) - T1 - Fábrica de Software"),
    ]
    texto = _texto_lista_cursos(cursos)
    assert "<code>53078</code>" in texto
    assert "Sistemas Operacionais" in texto
    assert "Fábrica de Software" in texto
    # Os códigos administrativos não vazam para o usuário.
    assert "9873-40535" not in texto


def test_texto_curso_inacessivel_com_lista():
    exc = CursoInacessivelError("53038", "Bioquímica Agrícola")
    lista = "• <code>53078</code> — Sistemas Operacionais"
    msg = _texto_curso_inacessivel(exc, lista)
    assert "53038" in msg
    assert "Bioquímica Agrícola" in msg
    assert "Suas disciplinas" in msg
    assert "53078" in msg


def test_texto_curso_inacessivel_sem_lista_aponta_para_cursos():
    exc = CursoInacessivelError("53038", "Bioquímica Agrícola")
    msg = _texto_curso_inacessivel(exc, "")
    assert "/cursos" in msg
