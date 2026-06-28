"""Testes das funções puras de extração do Moodle (`sinapse.moodle.reader`).

Cobrem a lógica que destravou a extração na UNISC (formato Tiles, com seções
paginadas) e a captura de arquivos embutidos — tudo sobre HTML sintético, sem
Playwright nem rede.
"""

from __future__ import annotations

import asyncio

from bs4 import BeautifulSoup

from sinapse.domain.models import TipoArquivo
from sinapse.moodle.harvester import CourseHarvester
from sinapse.moodle.reader import (
    ArquivoAnexo,
    AtividadeDetalhe,
    AtividadeResumo,
    ConteudoArquivo,
    _coletar_modulos,
    _descobrir_secoes,
    _eh_pagina_de_inscricao,
    _mod_name,
    _pluginfiles_em,
)

BASE = "https://portalvirtual.unisc.br/moodle"


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def test_mod_name():
    assert _mod_name(f"{BASE}/mod/resource/view.php?id=1") == "resource"
    assert _mod_name(f"{BASE}/mod/folder/view.php?id=9") == "folder"
    assert _mod_name(f"{BASE}/course/view.php?id=1") is None


def test_pluginfiles_em_varios_elementos():
    html = """
    <div id="region-main">
      <a href="/pluginfile.php/1/mod_resource/content/0/aula.pdf">Aula 1</a>
      <iframe src="/pluginfile.php/1/mod_page/content/slides.pptx"></iframe>
      <object data="/pluginfile.php/1/mod_x/doc.docx"></object>
      <a href="/mod/forum/view.php?id=3">Fórum (não é arquivo)</a>
    </div>
    """
    anexos = _pluginfiles_em(_soup(html).select_one("#region-main"), BASE)
    urls = {a.url for a in anexos}
    assert any("aula.pdf" in u for u in urls)
    assert any("slides.pptx" in u for u in urls)
    assert any("doc.docx" in u for u in urls)
    assert all("pluginfile.php" in u for u in urls)
    assert len(anexos) == 3  # o link de fórum não entra


def test_pluginfiles_dedup():
    html = """<div id="region-main">
      <a href="/pluginfile.php/1/a/x.pdf">x</a>
      <a href="/pluginfile.php/1/a/x.pdf">x de novo</a>
    </div>"""
    anexos = _pluginfiles_em(_soup(html).select_one("#region-main"), BASE)
    assert len(anexos) == 1


def test_descobrir_secoes():
    # Formato Tiles/paginado: links com ?section=N.
    html = """
    <ul>
      <li><a href="/course/view.php?id=53078&section=1">Tile 1</a></li>
      <li><a href="/course/view.php?id=53078&section=2">Tile 2</a></li>
      <li><a href="/course/view.php?id=53078&section=10">Tile 10</a></li>
      <li><a href="/course/view.php?id=53078">Curso</a></li>
    </ul>
    """
    assert _descobrir_secoes(_soup(html)) == {1, 2, 10}


def test_descobrir_secoes_vazio_em_formato_plano():
    # Formato topics/weeks (tudo numa página) — sem links &section=.
    html = '<div><a href="/mod/resource/view.php?id=1">Aula</a></div>'
    assert _descobrir_secoes(_soup(html)) == set()


def test_eh_pagina_de_inscricao():
    # Curso sem matrícula: Moodle redireciona p/ /enrol/index.php.
    assert _eh_pagina_de_inscricao(f"{BASE}/enrol/index.php?id=53038") is True
    # Curso acessível: permanece em /course/view.php.
    assert _eh_pagina_de_inscricao(f"{BASE}/course/view.php?id=53078") is False
    # Seção de um curso acessível também não é inscrição.
    assert _eh_pagina_de_inscricao(f"{BASE}/course/view.php?id=53078&section=3") is False


def test_coletar_modulos_acumula_e_dedup():
    html_sec1 = """
    <div id="region-main">
      <a class="aalink" href="/mod/resource/view.php?id=100">
        <span class="instancename">Aula 1 - Intro<span class="accesshide"> Arquivo</span></span>
      </a>
      <a href="/mod/assign/view.php?id=101"><span class="instancename">Trabalho</span></a>
    </div>"""
    html_sec2 = """
    <div id="region-main">
      <a href="/mod/resource/view.php?id=100"><span class="instancename">Aula 1 dup</span></a>
      <a href="/mod/folder/view.php?id=200"><span class="instancename">Materiais</span></a>
      <a href="/pluginfile.php/1/mod_label/intro/0/anexo.pdf">Anexo solto</a>
    </div>"""

    modulos: dict[str, AtividadeResumo] = {}
    arquivos: dict[str, ArquivoAnexo] = {}
    _coletar_modulos(_soup(html_sec1), BASE, modulos, arquivos)
    _coletar_modulos(_soup(html_sec2), BASE, modulos, arquivos)

    # 3 módulos distintos por cmid (100 não duplica), 1 arquivo solto.
    assert set(modulos.keys()) == {"100", "101", "200"}
    assert modulos["100"].nome.startswith("Aula 1 - Intro")
    assert _mod_name(modulos["200"].url) == "folder"
    assert len(arquivos) == 1
    assert any("anexo.pdf" in u for u in arquivos)


class _FakeReader:
    """Reader mínimo para exercitar ``CourseHarvester.harvest_atividade``."""

    def __init__(self, detalhe: AtividadeDetalhe, arquivos: dict[str, str]) -> None:
        self._detalhe = detalhe
        self._arquivos = arquivos

    async def obter_atividade(self, url, tipo=None) -> AtividadeDetalhe:
        return self._detalhe

    async def baixar_arquivo(self, url: str) -> ConteudoArquivo:
        texto = self._arquivos[url]
        return ConteudoArquivo(
            url=url,
            nome=url.rsplit("/", 1)[-1],
            texto=texto,
            n_chars=len(texto),
            tipo_arquivo=TipoArquivo.PDF,
        )


def test_harvest_atividade_colhe_anexos_e_enunciado():
    anexo_url = f"{BASE}/pluginfile.php/1/mod_assign/intro/0/enunciado.pdf"
    detalhe = AtividadeDetalhe(
        nome="Trabalho 1",
        url=f"{BASE}/mod/assign/view.php?id=101",
        enunciado_texto="Descreva o algoritmo de escalonamento. " * 20,
        anexos=[ArquivoAnexo(nome="enunciado.pdf", url=anexo_url)],
    )
    reader = _FakeReader(detalhe, {anexo_url: "Conteúdo do PDF do enunciado."})
    harvester = CourseHarvester(reader)  # type: ignore[arg-type]

    materiais = asyncio.run(
        harvester.harvest_atividade(
            detalhe.url,
            None,
            curso_nome="Sistemas Operacionais",
            titulo="Trabalho 1",
        )
    )

    # 1 do anexo (PDF) + 1 do enunciado da página (HTML).
    assert {m.tipo_arquivo for m in materiais} == {TipoArquivo.PDF, TipoArquivo.HTML}
    assert all(m.curso == "Sistemas Operacionais" for m in materiais)
    anexo = next(m for m in materiais if m.tipo_arquivo is TipoArquivo.PDF)
    assert anexo.origem_url == anexo_url
    assert "PDF do enunciado" in anexo.texto


def test_harvest_atividade_sem_material_retorna_vazio():
    detalhe = AtividadeDetalhe(
        nome="Tarefa sem anexo",
        url=f"{BASE}/mod/assign/view.php?id=102",
        enunciado_texto="ok",  # curto demais para virar material
        anexos=[],
    )
    harvester = CourseHarvester(_FakeReader(detalhe, {}))  # type: ignore[arg-type]
    materiais = asyncio.run(
        harvester.harvest_atividade(
            detalhe.url, None, curso_nome="Curso X", titulo="Tarefa"
        )
    )
    assert materiais == []
