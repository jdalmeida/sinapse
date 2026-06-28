"""Leitura de conteúdo do Moodle — cursos, atividades e arquivos.

Complementa o `scraper.py` (que só lê a timeline do dashboard). Aqui ficam os
métodos que o agente de grounding (`sinapse/tutor/agent.py`) e o
`CourseHarvester` usam para entender uma disciplina: abrir a página da
atividade, ler o enunciado completo, listar materiais anexos e baixar/extrair
o texto desses materiais.

Estratégia (igual ao resto do projeto): nada de Web Services REST (token
indisponível para usuário SSO). Tudo via a `MoodleSession` Playwright já
autenticada — scraping HTML das páginas e download via `context.request`
(os cookies de sessão carregam, inclusive em `pluginfile.php`).

Princípio defensivo herdado do scraper: vários seletores com fallback e
`logger.warning` em vez de explodir — o tema do UNISC pode divergir do Moodle
padrão. Ajustar seletores com `scripts/inspect_task.py` capturando o HTML real.

A extração de texto é DELEGADA ao :class:`ExtractorRegistry` (foundation) — o
reader não conhece os parsers concretos (PDF/DOCX/PPTX...), só o polimorfismo
do registro. Adicionar um formato novo é registrar outro extrator, sem tocar
aqui.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag
from loguru import logger
from pydantic import BaseModel

from ..config import settings
from ..domain.models import TipoArquivo, TipoTarefa
from .extractors import ExtractorRegistry, UnsupportedDocumentError, default_registry
from .scraper import _classify_tipo, _extract_cmid, _parse_prazo_ptbr
from .session import CursoInacessivelError, MoodleSession, SessionExpiredError


# Inverso de _MOD_NAME_TO_TIPO (scraper) — para montar /mod/<nome>/view.php.
_TIPO_TO_MOD: dict[TipoTarefa, str] = {
    TipoTarefa.ASSIGNMENT: "assign",
    TipoTarefa.QUIZ: "quiz",
    TipoTarefa.FORUM: "forum",
    TipoTarefa.CHOICE: "choice",
    TipoTarefa.WORKSHOP: "workshop",
}


# --------------------------------------------------------------------------- #
# Modelos auxiliares (estruturas de leitura, antes de virarem Material)
# --------------------------------------------------------------------------- #


class CursoMoodle(BaseModel):
    id: str
    nome: str
    url: str


class AtividadeResumo(BaseModel):
    cmid: str
    tipo: TipoTarefa
    nome: str
    url: str
    secao: str | None = None


class SecaoCurso(BaseModel):
    titulo: str
    resumo_texto: str | None = None
    atividades: list[AtividadeResumo] = []


class ArquivoAnexo(BaseModel):
    nome: str
    url: str
    mime_hint: str | None = None


class InventarioCurso(BaseModel):
    """Visão achatada de um curso para colheita: todos os módulos e arquivos.

    Diferente de :class:`SecaoCurso` (que organiza por seção), aqui o que importa
    é o que dá para extrair: a lista de módulos (atividades/recursos) e os
    arquivos soltos linkados direto na página do curso.
    """

    curso_id: str
    nome: str | None = None
    modulos: list[AtividadeResumo] = []
    arquivos_diretos: list[ArquivoAnexo] = []


class AtividadeDetalhe(BaseModel):
    cmid: str | None = None
    tipo: TipoTarefa = TipoTarefa.OTHER
    nome: str
    url: str
    enunciado_texto: str | None = None
    prazo: datetime | None = None
    status_envio: str | None = None
    anexos: list[ArquivoAnexo] = []
    links: list[str] = []


class ConteudoArquivo(BaseModel):
    url: str
    nome: str
    texto: str
    truncado: bool = False
    n_chars: int = 0
    content_type: str = ""
    tipo_arquivo: TipoArquivo = TipoArquivo.DESCONHECIDO


# --------------------------------------------------------------------------- #
# Helpers de parsing (puros, em nível de módulo — testáveis sem Playwright)
# --------------------------------------------------------------------------- #


def _html_para_texto(node: Tag | None) -> str:
    """Texto limpo de um nó BeautifulSoup, colapsando espaços/linhas."""
    if node is None:
        return ""
    # Remove scripts/styles que sujam o get_text.
    for tag in node.find_all(["script", "style"]):
        tag.decompose()
    texto = node.get_text("\n", strip=True)
    # Colapsa runs de linhas em branco e espaços horizontais excessivos.
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip()


def _absolutizar(href: str, base_url: str) -> str:
    return href if href.startswith("http") else urljoin(base_url, href)


def _eh_link_interno(url: str, base_url: str) -> bool:
    try:
        return urlparse(url).netloc == urlparse(base_url).netloc
    except Exception:  # noqa: BLE001
        return False


def _montar_url_atividade(url_ou_cmid: str, tipo: TipoTarefa | None) -> str:
    """Aceita uma URL completa ou um cmid puro (+ tipo) e devolve a URL."""
    s = url_ou_cmid.strip()
    if s.startswith("http"):
        return s
    if s.isdigit():
        mod = _TIPO_TO_MOD.get(tipo or TipoTarefa.OTHER)
        if mod is None:
            raise ValueError(
                f"cmid {s!r} sem tipo mapeável — passe a URL completa da atividade."
            )
        base = settings.moodle_base_url.rstrip("/")
        return f"{base}/mod/{mod}/view.php?id={s}"
    # Caminho relativo do Moodle.
    return _absolutizar(s, settings.moodle_base_url)


def _checar_login(page_url: str) -> None:
    if "login" in page_url.lower():
        raise SessionExpiredError(
            "Redirecionado para a página de login — sessão Moodle expirou. "
            "Rode `python scripts/first_login.py`."
        )


def _eh_pagina_de_inscricao(page_url: str) -> bool:
    """True se o Moodle redirecionou para a página de inscrição (sem matrícula).

    Abrir ``/course/view.php`` de um curso sem matrícula leva a
    ``/enrol/index.php`` ("Opções de inscrição"). Um curso acessível permanece
    em ``/course/view.php``.
    """
    return "/enrol/" in urlparse(page_url).path.lower()


# Seletores tentados em ordem para o enunciado/intro de uma atividade.
_SELETORES_ENUNCIADO = [
    "div.activity-description",
    "div[id^='intro']",
    "#intro",
    ".box.generalbox.boxaligncenter",
    ".box.py-3.generalbox",
    ".no-overflow",
]

# Seletor da tabela de status de envio (assignments).
_SELETOR_STATUS = "table.submissionstatustable"


def _extrair_enunciado(soup: BeautifulSoup) -> str:
    for sel in _SELETORES_ENUNCIADO:
        node = soup.select_one(sel)
        texto = _html_para_texto(node)
        if texto:
            return texto
    # Último recurso: o conteúdo principal da página, sem navegação.
    main = soup.select_one("div[role='main'], #region-main, section#region-main")
    return _html_para_texto(main)


def _extrair_prazo(soup: BeautifulSoup) -> datetime | None:
    """Procura uma data de entrega/encerramento no texto da página."""
    # Moodle pt-BR costuma rotular como "Data de entrega" / "Encerramento" /
    # "Disponível até". Varremos linhas que contenham esses rótulos.
    texto = soup.get_text("\n", strip=True)
    for linha in texto.splitlines():
        baixo = linha.lower()
        if any(
            rot in baixo
            for rot in (
                "data de entrega",
                "encerramento",
                "disponível até",
                "vencimento",
            )
        ):
            prazo = _parse_prazo_ptbr(linha)
            if prazo is not None:
                return prazo
    return None


def _extrair_status(soup: BeautifulSoup) -> str | None:
    tabela = soup.select_one(_SELETOR_STATUS)
    if tabela is None:
        return None
    # A coluna de status costuma ser a última célula da primeira linha de dados.
    celulas = [c.get_text(strip=True) for c in tabela.select("td")]
    celulas = [c for c in celulas if c]
    if not celulas:
        return None
    # Junta as primeiras células dando uma visão do status sem inflar.
    return " | ".join(celulas[:4])


# Extrai o nome do módulo (resource, folder, assign, page, url, book...) da URL.
_MOD_NAME_RE = re.compile(r"/mod/([a-z0-9]+)/view\.php")


def _mod_name(url: str) -> str | None:
    m = _MOD_NAME_RE.search(url)
    return m.group(1) if m else None


def _nome_de_url(url: str) -> str:
    """Nome legível a partir do último segmento de uma URL (sem querystring)."""
    from urllib.parse import unquote

    bruto = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    return unquote(bruto) or url


def _pluginfiles_em(scope: Tag, base_url: str) -> list[ArquivoAnexo]:
    """Coleta TODOS os links de arquivo (`pluginfile.php`) num escopo.

    Vai além de ``<a href>``: muitos materiais aparecem embutidos via
    ``<iframe>``/``<object>``/``<embed>``/``<source>`` (modo "embed" do Moodle).
    Dedupa por URL preservando a ordem de aparição.
    """
    anexos: dict[str, ArquivoAnexo] = {}
    candidatos: list[tuple[str, str]] = []  # (url, nome_sugerido)

    for a in scope.find_all("a", href=True):
        candidatos.append((a["href"], a.get_text(strip=True)))
    for tag, attr in (("iframe", "src"), ("object", "data"), ("embed", "src"), ("source", "src")):
        for node in scope.find_all(tag):
            val = node.get(attr)
            if val:
                candidatos.append((val, ""))

    for href, nome_txt in candidatos:
        url = _absolutizar(href, base_url)
        if "pluginfile.php" not in url or url in anexos:
            continue
        nome = nome_txt or _nome_de_url(url)
        anexos[url] = ArquivoAnexo(nome=nome, url=url)
    return list(anexos.values())


def _extrair_anexos_e_links(
    soup: BeautifulSoup, base_url: str
) -> tuple[list[ArquivoAnexo], list[str]]:
    main = soup.select_one("div[role='main'], #region-main") or soup
    anexos = _pluginfiles_em(main, base_url)
    links: list[str] = []
    vistos_links: set[str] = set()
    for a in main.find_all("a", href=True):
        url = _absolutizar(a["href"], base_url)
        if "pluginfile.php" in url:
            continue
        if url.startswith("http") and not _eh_link_interno(url, base_url):
            if url not in vistos_links:
                vistos_links.add(url)
                links.append(url)
    return anexos, links


_SECTION_RE = re.compile(r"[?&]section=(\d+)")


def _descobrir_secoes(soup: BeautifulSoup) -> set[int]:
    """Índices de seção referenciados na página (formatos paginados: tiles,
    grid, one-section-per-page). Vazio em formatos que mostram tudo de uma vez."""
    idxs: set[int] = set()
    for a in soup.find_all("a", href=True):
        m = _SECTION_RE.search(a["href"])
        if m:
            idxs.add(int(m.group(1)))
    return idxs


def _coletar_modulos(
    soup: BeautifulSoup,
    base_url: str,
    modulos: dict[str, "AtividadeResumo"],
    arquivos: dict[str, "ArquivoAnexo"],
) -> None:
    """Acumula módulos (por cmid) e arquivos soltos (por URL) de uma página de
    curso/seção em dicionários compartilhados (dedupe natural)."""
    main = soup.select_one("div[role='main'], #region-main") or soup
    for a in main.find_all("a", href=re.compile(r"/mod/[a-z0-9]+/view\.php")):
        act_url = _absolutizar(a.get("href") or "", base_url)
        cmid = _extract_cmid(act_url)
        if not cmid or cmid in modulos:
            continue
        nome_tag = a.find(class_="instancename")
        nome = (
            nome_tag.get_text(strip=True) if nome_tag else a.get_text(strip=True)
        ) or _mod_name(act_url) or "(módulo)"
        modulos[cmid] = AtividadeResumo(
            cmid=cmid, tipo=_classify_tipo(act_url), nome=nome, url=act_url
        )
    for anexo in _pluginfiles_em(main, base_url):
        arquivos.setdefault(anexo.url, anexo)


def _nome_atividade(soup: BeautifulSoup) -> str:
    for sel in (".page-header-headings h1", "h1", "h2.main", "h2"):
        node = soup.select_one(sel)
        if node and node.get_text(strip=True):
            return node.get_text(strip=True)
    if soup.title and soup.title.string:
        return soup.title.string.strip()
    return "(atividade)"


# --------------------------------------------------------------------------- #
# Reader
# --------------------------------------------------------------------------- #


class MoodleReader:
    """Lê cursos, atividades e materiais de uma sessão Moodle autenticada.

    A extração de texto é delegada a um :class:`ExtractorRegistry` (default
    compartilhado), mantendo o reader agnóstico aos parsers concretos.
    """

    def __init__(
        self,
        session: MoodleSession,
        registry: ExtractorRegistry = default_registry,
    ) -> None:
        self._session = session
        self.registry = registry

    # ------------------------------------------------------------------ #
    # Cursos
    # ------------------------------------------------------------------ #

    async def listar_cursos(self) -> list[CursoMoodle]:
        """Lista os cursos em que o usuário está matriculado.

        Faz scraping do dashboard (`/my/`): o bloco "Visão geral dos cursos"
        renderiza cards com links `/course/view.php?id=N`. Dedupa por id.
        """
        page = await self._session.new_page()
        try:
            await page.goto(
                settings.moodle_dashboard_url, wait_until="domcontentloaded"
            )
            _checar_login(page.url)
            # O bloco de cursos vem por AJAX — espera um link de curso aparecer.
            try:
                await page.wait_for_selector(
                    "a[href*='/course/view.php?id=']", timeout=8_000
                )
            except Exception:  # noqa: BLE001
                logger.info("Nenhum card de curso encontrado no dashboard.")
            html = await page.content()
        finally:
            await page.close()

        soup = BeautifulSoup(html, "lxml")
        vistos: dict[str, CursoMoodle] = {}
        for a in soup.select("a[href*='/course/view.php']"):
            href = a.get("href") or ""
            url = _absolutizar(href, settings.moodle_base_url)
            cid = _extract_cmid(url)
            if not cid or cid in vistos:
                continue
            nome = a.get_text(strip=True) or a.get("title") or f"Curso {cid}"
            vistos[cid] = CursoMoodle(id=cid, nome=nome, url=url)
        return list(vistos.values())

    async def obter_curso(self, curso_id: str) -> list[SecaoCurso]:
        """Lê a página do curso e devolve seções com suas atividades."""
        base = settings.moodle_base_url.rstrip("/")
        url = f"{base}/course/view.php?id={curso_id}"
        page = await self._session.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded")
            _checar_login(page.url)
            html = await page.content()
        finally:
            await page.close()

        soup = BeautifulSoup(html, "lxml")
        secoes: list[SecaoCurso] = []

        section_nodes = soup.select(
            "li.section, li[id^='section-'], .course-section"
        )
        for sec in section_nodes:
            titulo_tag = sec.find(class_=re.compile(r"sectionname|section-title"))
            titulo = titulo_tag.get_text(strip=True) if titulo_tag else "(sem título)"

            resumo_tag = sec.find(class_="summary")
            resumo = _html_para_texto(resumo_tag) or None

            atividades: list[AtividadeResumo] = []
            for act in sec.select("li.activity, .activity"):
                link = act.find("a", href=re.compile(r"/mod/[a-z0-9]+/view\.php"))
                if link is None:
                    continue
                href = link.get("href") or ""
                act_url = _absolutizar(href, settings.moodle_base_url)
                cmid = _extract_cmid(act_url)
                if not cmid:
                    continue
                nome_tag = act.find(class_="instancename")
                nome = (
                    nome_tag.get_text(strip=True)
                    if nome_tag
                    else link.get_text(strip=True)
                ) or "(sem nome)"
                atividades.append(
                    AtividadeResumo(
                        cmid=cmid,
                        tipo=_classify_tipo(act_url),
                        nome=nome,
                        url=act_url,
                        secao=titulo,
                    )
                )

            # Só registra seções que tenham conteúdo útil.
            if atividades or resumo:
                secoes.append(
                    SecaoCurso(
                        titulo=titulo, resumo_texto=resumo, atividades=atividades
                    )
                )

        return secoes

    # ------------------------------------------------------------------ #
    # Atividade (detalhe)
    # ------------------------------------------------------------------ #

    async def obter_atividade(
        self,
        url_ou_cmid: str,
        tipo: TipoTarefa | None = None,
    ) -> AtividadeDetalhe:
        """Abre a página de uma atividade e extrai enunciado, prazo, status,
        materiais anexos e links externos."""
        url = _montar_url_atividade(url_ou_cmid, tipo)
        page = await self._session.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded")
            _checar_login(page.url)
            url_final = page.url
            html = await page.content()
        finally:
            await page.close()

        soup = BeautifulSoup(html, "lxml")
        anexos, links = _extrair_anexos_e_links(soup, settings.moodle_base_url)

        return AtividadeDetalhe(
            cmid=_extract_cmid(url_final),
            tipo=tipo or _classify_tipo(url_final),
            nome=_nome_atividade(soup),
            url=url_final,
            enunciado_texto=_extrair_enunciado(soup) or None,
            prazo=_extrair_prazo(soup),
            status_envio=_extrair_status(soup),
            anexos=anexos,
            links=links,
        )

    # ------------------------------------------------------------------ #
    # Download + extração de texto
    # ------------------------------------------------------------------ #

    async def _baixar_bytes(
        self, url: str, max_bytes: int
    ) -> tuple[bytes, str, str]:
        """GET autenticado que segue redirecionamentos. Devolve (body, content_type, nome).

        O `request_context` compartilha os cookies da sessão e segue o 303 que o
        Moodle usa em `mod/resource` (download/abrir) — então baixar a própria
        URL de `view.php` já entrega o arquivo. `nome` vem da URL FINAL (após o
        redirect), preservando a extensão real do arquivo.
        """
        req = self._session.request_context()
        resp = await req.get(url)
        if not resp.ok:
            if "login" in resp.url.lower():
                raise SessionExpiredError(
                    "Download redirecionado para login — sessão expirou."
                )
            raise ValueError(f"download falhou ({resp.status}) para {url}")

        headers = resp.headers
        tamanho = headers.get("content-length")
        if tamanho is not None and tamanho.isdigit() and int(tamanho) > max_bytes:
            raise ValueError(
                f"arquivo grande demais ({tamanho} bytes > limite {max_bytes})"
            )
        body = await resp.body()
        if len(body) > max_bytes:
            raise ValueError(
                f"arquivo grande demais ({len(body)} bytes > limite {max_bytes})"
            )

        content_type = headers.get("content-type", "")
        # Preferimos o nome da URL final (após redirects) — traz a extensão real.
        nome = _nome_de_url(resp.url) or _nome_de_url(url) or "arquivo"
        return body, content_type, nome

    def _montar_conteudo(
        self, url: str, body: bytes, nome: str, content_type: str
    ) -> ConteudoArquivo:
        tipo_arquivo = self.registry.detect_kind(nome, content_type)
        try:
            texto = self.registry.extract(body, nome, content_type)
        except UnsupportedDocumentError:
            logger.warning(
                "Sem extrator para {!r} (content-type={!r}) — texto vazio.",
                nome,
                content_type,
            )
            texto = ""
        limite = settings.reader_max_text_chars
        truncado = len(texto) > limite
        if truncado:
            texto = texto[:limite]
        return ConteudoArquivo(
            url=url,
            nome=nome,
            texto=texto,
            truncado=truncado,
            n_chars=len(texto),
            content_type=content_type,
            tipo_arquivo=tipo_arquivo,
        )

    async def baixar_arquivo(
        self,
        url: str,
        max_bytes: int | None = None,
    ) -> ConteudoArquivo:
        """Baixa um arquivo do Moodle (autenticado) e extrai seu texto.

        A extração delega ao :class:`ExtractorRegistry`. Trunca em
        `settings.reader_max_text_chars`. Levanta `SessionExpiredError` se o
        download cair na página de login; `ValueError` para arquivos grandes
        demais. Formatos sem extrator registrado degradam para texto vazio.
        """
        max_bytes = max_bytes or settings.reader_max_download_bytes
        body, content_type, nome = await self._baixar_bytes(url, max_bytes)
        return self._montar_conteudo(url, body, nome, content_type)

    async def baixar_recurso(self, view_url: str) -> ConteudoArquivo | None:
        """Extrai o material de um módulo `resource`/`url` a partir do `view.php`.

        Moodle serve o arquivo de duas formas: (a) redireciona o `view.php`
        direto para o `pluginfile` (download/abrir) — aí o GET já traz o
        documento; (b) devolve uma página HTML com o arquivo embutido
        (iframe/object) — aí garimpamos o `pluginfile` e baixamos. Devolve
        ``None`` se nada extraível for encontrado (ex.: módulo `url` externo).
        """
        max_bytes = settings.reader_max_download_bytes
        try:
            body, content_type, nome = await self._baixar_bytes(view_url, max_bytes)
        except SessionExpiredError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("Falha ao acessar recurso {}: {}", view_url, e)
            return None

        # Caso (a): já veio o documento (não-HTML) — extrai direto.
        if "html" not in content_type.lower():
            return self._montar_conteudo(view_url, body, nome, content_type)

        # Caso (b): página HTML — procura o arquivo embutido e baixa-o.
        soup = BeautifulSoup(body, "lxml")
        main = soup.select_one("div[role='main'], #region-main") or soup
        embutidos = _pluginfiles_em(main, settings.moodle_base_url)
        if embutidos:
            try:
                return await self.baixar_arquivo(embutidos[0].url)
            except SessionExpiredError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Falha ao baixar arquivo embutido em {}: {}", view_url, e)
                return None

        # Sem arquivo: aproveita o texto da página, se houver algo substancial.
        texto = _html_para_texto(main)
        if len(texto) >= 200:
            limite = settings.reader_max_text_chars
            return ConteudoArquivo(
                url=view_url,
                nome=nome,
                texto=texto[:limite],
                truncado=len(texto) > limite,
                n_chars=min(len(texto), limite),
                content_type=content_type,
                tipo_arquivo=TipoArquivo.HTML,
            )
        return None

    async def listar_arquivos_pasta(self, folder_url: str) -> list[ArquivoAnexo]:
        """Abre uma `mod/folder` e devolve os `pluginfile` que ela contém."""
        page = await self._session.new_page()
        try:
            await page.goto(folder_url, wait_until="domcontentloaded")
            _checar_login(page.url)
            html = await page.content()
        finally:
            await page.close()
        soup = BeautifulSoup(html, "lxml")
        main = soup.select_one("div[role='main'], #region-main") or soup
        return _pluginfiles_em(main, settings.moodle_base_url)

    async def _abrir(self, url: str) -> tuple[str, str]:
        """GET via browser; devolve ``(html, url_final)`` e checa login.

        A URL final (após redirects) é o que distingue um curso acessível de um
        redirecionamento para a página de inscrição (`/enrol/`).
        """
        page = await self._session.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded")
            _checar_login(page.url)
            return await page.content(), page.url
        finally:
            await page.close()

    async def _carregar_html(self, url: str) -> str:
        """GET de uma página via browser (renderiza o HTML), checando login."""
        html, _ = await self._abrir(url)
        return html

    async def inventario_curso(
        self, curso_id: str, *, max_secoes: int = 60
    ) -> InventarioCurso:
        """Visão achatada do curso: todos os módulos + arquivos soltos.

        Crucial para o Moodle da UNISC, que usa o formato **Tiles**: a página
        principal só mostra a seção 0; as atividades de cada tile (PDFs etc.)
        ficam em `?section=N`. Então descobrimos os índices de seção na página
        principal e visitamos cada um, agregando os módulos (dedup por cmid).
        Formatos que mostram tudo de uma vez não têm links `&section=` e caem no
        caminho de uma página só.
        """
        base = settings.moodle_base_url.rstrip("/")
        html, url_final = await self._abrir(f"{base}/course/view.php?id={curso_id}")
        soup = BeautifulSoup(html, "lxml")
        nome = _nome_atividade(soup)

        # Sem matrícula, o Moodle manda para `/enrol/` mostrando o nome do curso
        # mas zero atividades. Falha cedo com erro específico — distinto de
        # "curso vazio" — para o caller orientar o usuário ao id correto.
        if _eh_pagina_de_inscricao(url_final):
            logger.info(
                "Curso {} sem matrícula ('{}') — redirecionou para inscrição: {}",
                curso_id, nome, url_final,
            )
            raise CursoInacessivelError(str(curso_id), nome)

        modulos: dict[str, AtividadeResumo] = {}
        arquivos: dict[str, ArquivoAnexo] = {}
        _coletar_modulos(soup, settings.moodle_base_url, modulos, arquivos)

        secoes = sorted(n for n in _descobrir_secoes(soup) if n > 0)[:max_secoes]
        if secoes:
            logger.debug("Curso {} é paginado: {} seções a visitar.", curso_id, len(secoes))
        for n in secoes:
            try:
                html_sec = await self._carregar_html(
                    f"{base}/course/view.php?id={curso_id}&section={n}"
                )
            except SessionExpiredError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Falha ao abrir seção {} do curso {}: {}", n, curso_id, e)
                continue
            _coletar_modulos(
                BeautifulSoup(html_sec, "lxml"),
                settings.moodle_base_url,
                modulos,
                arquivos,
            )

        return InventarioCurso(
            curso_id=str(curso_id),
            nome=nome,
            modulos=list(modulos.values()),
            arquivos_diretos=list(arquivos.values()),
        )
