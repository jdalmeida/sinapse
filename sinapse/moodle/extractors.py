"""Extração de texto de materiais — hierarquia polimórfica de extratores.

Cada formato de arquivo (PDF, DOCX, PPTX, HTML, TXT) tem uma subclasse de
:class:`DocumentExtractor`. O :class:`ExtractorRegistry` escolhe a implementação
certa por nome/`content-type` — adicionar um novo formato é criar uma subclasse
e registrá-la, sem tocar no resto do código (Open/Closed).

Imports dos parsers pesados são *lazy* (dentro de ``extract``) para não onerar o
import do módulo e degradar com graça se um parser não estiver instalado.
"""

from __future__ import annotations

import io
from abc import ABC, abstractmethod

from ..domain.models import TipoArquivo


class UnsupportedDocumentError(ValueError):
    """Nenhum extrator registrado sabe lidar com este arquivo."""


class DocumentExtractor(ABC):
    """Extrai texto puro do conteúdo binário de um material."""

    #: Formato canônico que esta subclasse produz.
    kind: TipoArquivo = TipoArquivo.DESCONHECIDO
    #: Sufixos de arquivo aceitos (minúsculos).
    suffixes: tuple[str, ...] = ()
    #: Fragmentos de content-type que indicam este formato.
    content_type_hints: tuple[str, ...] = ()

    def matches(self, nome: str, content_type: str) -> bool:
        nome_baixo = nome.lower()
        ct = (content_type or "").lower()
        if any(nome_baixo.endswith(s) for s in self.suffixes):
            return True
        return any(h in ct for h in self.content_type_hints)

    @abstractmethod
    def extract(self, body: bytes) -> str:
        """Devolve o texto extraído (já com whitespace razoável)."""


class PdfExtractor(DocumentExtractor):
    kind = TipoArquivo.PDF
    suffixes = (".pdf",)
    content_type_hints = ("application/pdf", "pdf")

    def extract(self, body: bytes) -> str:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(body))
        partes: list[str] = []
        for i, pagina in enumerate(reader.pages, start=1):
            try:
                texto = pagina.extract_text() or ""
            except Exception:  # noqa: BLE001 - PDFs corrompem páginas isoladas
                continue
            if texto.strip():
                partes.append(f"[página {i}]\n{texto}")
        return "\n\n".join(partes).strip()


class DocxExtractor(DocumentExtractor):
    kind = TipoArquivo.DOCX
    suffixes = (".docx",)
    content_type_hints = ("wordprocessingml",)

    def extract(self, body: bytes) -> str:
        import docx

        documento = docx.Document(io.BytesIO(body))
        return "\n".join(p.text for p in documento.paragraphs).strip()


class PptxExtractor(DocumentExtractor):
    kind = TipoArquivo.PPTX
    suffixes = (".pptx",)
    content_type_hints = ("presentationml",)

    def extract(self, body: bytes) -> str:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(body))
        partes: list[str] = []
        for i, slide in enumerate(prs.slides, start=1):
            partes.append(f"[slide {i}]")
            for shape in slide.shapes:
                if shape.has_text_frame and shape.text_frame.text.strip():
                    partes.append(shape.text_frame.text)
        return "\n".join(partes).strip()


class HtmlExtractor(DocumentExtractor):
    kind = TipoArquivo.HTML
    suffixes = (".html", ".htm")
    content_type_hints = ("text/html",)

    def extract(self, body: bytes) -> str:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(body, "lxml")
        for tag in soup.find_all(["script", "style"]):
            tag.decompose()
        return soup.get_text("\n", strip=True)


class TextExtractor(DocumentExtractor):
    kind = TipoArquivo.TEXT
    suffixes = (".txt", ".md", ".csv")
    content_type_hints = ("text/",)

    def extract(self, body: bytes) -> str:
        return body.decode("utf-8", errors="replace").strip()


class ExtractorRegistry:
    """Despacha o conteúdo para o extrator certo (polimorfismo em runtime)."""

    def __init__(self, extractors: list[DocumentExtractor] | None = None) -> None:
        self._extractors = extractors or [
            PdfExtractor(),
            DocxExtractor(),
            PptxExtractor(),
            HtmlExtractor(),
            TextExtractor(),
        ]

    def register(self, extractor: DocumentExtractor) -> None:
        self._extractors.insert(0, extractor)

    def select(self, nome: str, content_type: str = "") -> DocumentExtractor:
        for ext in self._extractors:
            if ext.matches(nome, content_type):
                return ext
        raise UnsupportedDocumentError(
            f"sem extrator para {nome!r} (content-type={content_type!r})"
        )

    def detect_kind(self, nome: str, content_type: str = "") -> TipoArquivo:
        try:
            return self.select(nome, content_type).kind
        except UnsupportedDocumentError:
            return TipoArquivo.DESCONHECIDO

    def extract(self, body: bytes, nome: str, content_type: str = "") -> str:
        return self.select(nome, content_type).extract(body)


#: Registro padrão compartilhado pela aplicação.
default_registry = ExtractorRegistry()
