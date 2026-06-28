"""Utilitários de parsing tolerante para saídas JSON dos modelos.

Modelos locais menores (via Ollama) e mesmo os da nuvem variam o formato: ora
devolvem um array puro, ora embrulham numa chave inesperada
(``{"estudo_material": [...]}``), ora mandam um objeto único, ora aninham a
lista mais fundo. Estas funções extraem o que importa sem casar com um formato
rígido — concentrando a robustez num lugar só, reutilizado pelos geradores de
P&R e flashcards.
"""

from __future__ import annotations

from typing import Any, Sequence

from ..domain.models import Fonte


def lista_de_registros(
    raw: Any,
    *,
    chaves: Sequence[str] = (),
    campos: Sequence[str] = (),
) -> list[dict]:
    """Encontra a lista de objetos-registro na resposta do modelo.

    Estratégia, em ordem de preferência:

    1. ``raw`` já é uma lista → devolve seus dicts.
    2. ``raw`` é dict e uma das ``chaves`` conhecidas aponta para uma lista.
    3. o próprio dict é um registro (tem algum dos ``campos``) → vira lista de 1.
    4. busca em profundidade: a melhor lista-de-dicts encontrada (a que mais
       casa com ``campos``).
    """
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if not isinstance(raw, dict):
        return []

    for chave in chaves:
        valor = raw.get(chave)
        if isinstance(valor, list):
            regs = [x for x in valor if isinstance(x, dict)]
            if regs:
                return regs

    if campos and any(c in raw for c in campos):
        return [raw]

    # Busca profunda: coleta toda lista-de-dicts e prefere a mais "casada".
    candidatos: list[tuple[int, int, list[dict]]] = []

    def _walk(v: Any) -> None:
        if isinstance(v, list):
            regs = [x for x in v if isinstance(x, dict)]
            if regs:
                casa = (
                    sum(1 for r in regs if any(c in r for c in campos))
                    if campos
                    else 0
                )
                candidatos.append((casa, len(regs), regs))
            for x in v:
                _walk(x)
        elif isinstance(v, dict):
            for x in v.values():
                _walk(x)

    _walk(raw)
    if candidatos:
        candidatos.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return candidatos[0][2]
    return []


def para_fonte(valor: Any) -> Fonte | None:
    """Normaliza o campo 'fonte' (string ou objeto) num :class:`Fonte`."""
    if not valor:
        return None
    if isinstance(valor, str):
        texto = valor.strip()
        return Fonte(material=texto) if texto else None
    if isinstance(valor, dict):
        material = str(
            valor.get("material") or valor.get("titulo") or valor.get("fonte") or ""
        ).strip()
        if not material:
            return None
        pagina = valor.get("pagina")
        trecho = valor.get("trecho")
        return Fonte(
            material=material,
            pagina=int(pagina)
            if isinstance(pagina, int)
            or (isinstance(pagina, str) and pagina.isdigit())
            else None,
            trecho=str(trecho).strip() if trecho else None,
        )
    return None
