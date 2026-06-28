"""Colheita determinística de materiais de um curso → base de conhecimento.

Enquanto o `GroundingAgent` (tutor) deixa o LLM *decidir* o que ler, o
:class:`CourseHarvester` percorre o curso inteiro de forma determinística e
cobre os formatos reais do Moodle, que vão muito além de "anexo dentro de uma
tarefa":

* **Arquivo** (`mod/resource`): o caso mais comum — a página `view.php` baixa o
  PDF direto (redirect) ou o embute; tratado por `reader.baixar_recurso`.
* **Pasta** (`mod/folder`): vários arquivos numa página só.
* **Página/Livro/Tarefa** (`mod/page`, `mod/book`, `mod/assign`...): o próprio
  texto vira material, mais quaisquer anexos.
* **Arquivos soltos** linkados direto na página do curso.

Defensivo por design: falhas isoladas viram `logger.warning` e seguem; só
`SessionExpiredError` é fatal. Há um teto de downloads para cursos gigantes, e
logs em cada etapa para diagnosticar o que foi (ou não) encontrado.
"""

from __future__ import annotations

from datetime import datetime, timezone

from loguru import logger

from ..config import settings
from ..domain.models import Material, TipoArquivo
from ..knowledge.base import KnowledgeBase
from .reader import ConteudoArquivo, MoodleReader, _mod_name
from .session import CursoInacessivelError, SessionExpiredError

#: Teto padrão de downloads por colheita — evita varrer cursos gigantes.
_MAX_DOWNLOADS_PADRAO = 60

#: Módulos sem material de estudo estático (dinâmicos ou links externos) —
#: pulados na colheita. `url` aponta para fora do Moodle (YouTube, Drive…) e
#: seguir o redirect é lento/instável, então é ignorado por padrão.
_MODULOS_IGNORADOS = {
    "forum", "quiz", "choice", "feedback", "chat", "survey", "lti",
    "attendance", "url",
}

#: Módulos cujo conteúdo é um único arquivo servido pelo próprio view.php.
_MODULOS_ARQUIVO = {"resource"}

#: Comprimento mínimo de texto de página para valer como material.
_MIN_TEXTO_PAGINA = 200


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


class CourseHarvester:
    """Percorre um curso e materializa todo conteúdo extraível como :class:`Material`."""

    def __init__(self, reader: MoodleReader) -> None:
        self._reader = reader

    # ------------------------------------------------------------------ #
    # Colheita
    # ------------------------------------------------------------------ #

    async def harvest(
        self,
        curso_id: str,
        *,
        curso_nome: str | None = None,
        max_downloads: int = _MAX_DOWNLOADS_PADRAO,
    ) -> list[Material]:
        """Colhe os materiais de `curso_id` e devolve `Material`s deduplicados."""
        try:
            inv = await self._reader.inventario_curso(curso_id)
        except (SessionExpiredError, CursoInacessivelError):
            # Sessão expirada ou curso sem matrícula: o caller dá a mensagem
            # certa (relogin × id errado). Não engolir como "curso vazio".
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("Falha ao abrir o curso {}: {}", curso_id, e)
            return []

        nome_curso = curso_nome or inv.nome or f"Curso {curso_id}"
        logger.info(
            "Curso {} ('{}'): {} módulo(s), {} arquivo(s) solto(s) na página.",
            curso_id, nome_curso, len(inv.modulos), len(inv.arquivos_diretos),
        )

        materiais: list[Material] = []
        vistos: set[str] = set()

        async def _tentar_baixar(url: str, titulo: str) -> None:
            if len(materiais) >= max_downloads or url in vistos:
                return
            vistos.add(url)
            try:
                conteudo = await self._reader.baixar_arquivo(url)
            except SessionExpiredError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Falha ao baixar {!r}: {}", titulo, e)
                return
            self._adicionar(materiais, conteudo, titulo, nome_curso, url)

        # 1) Arquivos soltos linkados direto na página do curso.
        for anexo in inv.arquivos_diretos:
            await _tentar_baixar(anexo.url, anexo.nome)

        # 2) Módulos, tratados conforme o tipo.
        for mod in inv.modulos:
            if len(materiais) >= max_downloads:
                break
            nome_mod = _mod_name(mod.url) or ""
            if nome_mod in _MODULOS_IGNORADOS:
                continue
            try:
                if nome_mod == "folder":
                    await self._colher_pasta(mod, materiais, vistos, nome_curso, max_downloads)
                elif nome_mod in _MODULOS_ARQUIVO:
                    await self._colher_recurso(mod, materiais, vistos, nome_curso)
                else:
                    await self._colher_atividade(mod, materiais, vistos, nome_curso, max_downloads)
            except SessionExpiredError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Falha no módulo {!r} ({}): {}", mod.nome, nome_mod, e)

        logger.info(
            "Colheita do curso {} concluída: {} material(is) extraído(s).",
            curso_id, len(materiais),
        )
        return materiais

    # ------------------------------------------------------------------ #
    # Estratégias por tipo de módulo
    # ------------------------------------------------------------------ #

    async def _colher_pasta(
        self, mod, materiais, vistos, nome_curso, max_downloads
    ) -> None:
        anexos = await self._reader.listar_arquivos_pasta(mod.url)
        logger.debug("Pasta {!r}: {} arquivo(s).", mod.nome, len(anexos))
        for anexo in anexos:
            if len(materiais) >= max_downloads or anexo.url in vistos:
                continue
            vistos.add(anexo.url)
            try:
                conteudo = await self._reader.baixar_arquivo(anexo.url)
            except SessionExpiredError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Falha ao baixar {!r} da pasta: {}", anexo.nome, e)
                continue
            self._adicionar(materiais, conteudo, anexo.nome, nome_curso, anexo.url)

    async def _colher_recurso(self, mod, materiais, vistos, nome_curso) -> None:
        if mod.url in vistos:
            return
        vistos.add(mod.url)
        conteudo = await self._reader.baixar_recurso(mod.url)
        if conteudo is not None:
            self._adicionar(materiais, conteudo, mod.nome, nome_curso, mod.url)

    async def _colher_atividade(
        self, mod, materiais, vistos, nome_curso, max_downloads
    ) -> None:
        await self._colher_atividade_url(
            mod.url,
            getattr(mod, "tipo", None),
            mod.nome,
            materiais,
            vistos,
            nome_curso,
            max_downloads,
        )

    async def _colher_atividade_url(
        self, url, tipo, nome_mod, materiais, vistos, nome_curso, max_downloads
    ) -> None:
        """Colhe anexos + enunciado de uma atividade a partir da sua URL/tipo.

        Núcleo compartilhado por :meth:`_colher_atividade` (varredura do curso) e
        :meth:`harvest_atividade` (estudo de uma tarefa avulsa).
        """
        detalhe = await self._reader.obter_atividade(url, tipo)

        # 2a) Anexos da atividade (intro/enunciado).
        for anexo in detalhe.anexos:
            if len(materiais) >= max_downloads or anexo.url in vistos:
                continue
            vistos.add(anexo.url)
            try:
                conteudo = await self._reader.baixar_arquivo(anexo.url)
            except SessionExpiredError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Falha ao baixar anexo {!r}: {}", anexo.nome, e)
                continue
            self._adicionar(materiais, conteudo, anexo.nome, nome_curso, anexo.url)

        # 2b) O próprio texto da atividade/página vira material, se substancial.
        texto = (detalhe.enunciado_texto or "").strip()
        chave_texto = f"{url}#texto"
        if len(texto) >= _MIN_TEXTO_PAGINA and chave_texto not in vistos:
            vistos.add(chave_texto)
            limite = settings.reader_max_text_chars
            truncado = len(texto) > limite
            materiais.append(
                Material(
                    curso=nome_curso,
                    titulo=detalhe.nome or nome_mod,
                    origem_url=chave_texto,
                    tipo_arquivo=TipoArquivo.HTML,
                    texto=texto[:limite],
                    n_chars=min(len(texto), limite),
                    truncado=truncado,
                    indexado_em=_agora_utc(),
                )
            )
            logger.debug("Texto da atividade {!r} indexado ({} chars).", nome_mod, len(texto))

    async def harvest_atividade(
        self,
        url: str,
        tipo,
        *,
        curso_nome: str,
        titulo: str | None = None,
        max_downloads: int = _MAX_DOWNLOADS_PADRAO,
    ) -> list[Material]:
        """Colhe os materiais de UMA atividade/tarefa (anexos + enunciado).

        Usado quando o usuário pede para estudar uma tarefa cujo curso ainda não
        foi sincronizado: em vez de varrer o curso inteiro, puxa o material direto
        da página da atividade. Propaga ``SessionExpiredError`` /
        ``CursoInacessivelError`` para o caller dar a mensagem certa; qualquer
        outra falha vira lista vazia (best-effort).
        """
        materiais: list[Material] = []
        vistos: set[str] = set()
        try:
            await self._colher_atividade_url(
                url,
                tipo,
                titulo or "Tarefa",
                materiais,
                vistos,
                curso_nome,
                max_downloads,
            )
        except (SessionExpiredError, CursoInacessivelError):
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("Falha ao colher a atividade {}: {}", url, e)
        logger.info(
            "Colheita da atividade concluída: {} material(is) de {!r}.",
            len(materiais),
            titulo or url,
        )
        return materiais

    # ------------------------------------------------------------------ #
    # Auxiliares
    # ------------------------------------------------------------------ #

    @staticmethod
    def _adicionar(
        materiais: list[Material],
        conteudo: ConteudoArquivo,
        titulo: str,
        nome_curso: str,
        url: str,
    ) -> None:
        """Constrói e acrescenta um :class:`Material` se houver texto útil."""
        if not conteudo.texto.strip():
            logger.debug("Material {!r} sem texto extraível — ignorado.", titulo)
            return
        materiais.append(
            Material(
                curso=nome_curso,
                titulo=titulo or conteudo.nome,
                origem_url=url,
                tipo_arquivo=conteudo.tipo_arquivo,
                texto=conteudo.texto,
                n_chars=conteudo.n_chars,
                truncado=conteudo.truncado,
                indexado_em=_agora_utc(),
            )
        )

    async def harvest_into(
        self,
        kb: KnowledgeBase,
        curso_id: str,
        *,
        curso_nome: str | None = None,
        max_downloads: int = _MAX_DOWNLOADS_PADRAO,
    ) -> list[Material]:
        """Conveniência: colhe e já injeta os materiais em `kb`."""
        materiais = await self.harvest(
            curso_id, curso_nome=curso_nome, max_downloads=max_downloads
        )
        kb.add_materials(materiais)
        return materiais
