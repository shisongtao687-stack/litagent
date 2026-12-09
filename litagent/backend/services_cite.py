import base64
from functools import partial, lru_cache
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from docx import Document
from docx.opc.exceptions import OpcError
from lxml.etree import XMLSyntaxError

from ..docx_cite import format_inline_numbers, format_reference, insert_citation_after, render_citations_docx
from ..storage import LibraryStore
from ..zotero import ZoteroClient
from .errors import BadRequestError, InternalServerError, NotFoundError, PayloadTooLargeError


class CitationBackendService:
    def __init__(self, store: LibraryStore, zotero_client: ZoteroClient | None = None):
        self.store = store
        self.client = zotero_client if zotero_client is not None else ZoteroClient()

    def _resolver(self):
        if isinstance(self.client, ZoteroClient):
            return self.client.resolution_snapshot(self.store)
        return lru_cache(maxsize=None)(partial(self.client.resolve_key, fallback_store=self.store))

    def format_entries(self, keys, style="gbt7714"):
        references = []
        missing = []
        resolve = self._resolver()
        for key in dict.fromkeys(keys):
            record = resolve(key)
            if record is None:
                missing.append(key)
                continue
            number = len(references) + 1
            references.append({"number": number, "key": key, "title": record.title,
                               "formatted": format_reference(number, record, style=style)})
        if not references:
            raise NotFoundError("No matching citation keys found")
        return {"style": style, "inline": format_inline_numbers([r["number"] for r in references]),
                "references": references, "missing_keys": missing}

    def render_docx(self, docx_bytes, style="gbt7714", heading="參考文獻"):
        return self._process(docx_bytes, render_citations_docx, style, heading)

    def insert_docx(self, docx_bytes, after, keys, style="gbt7714", heading="參考文獻"):
        insert = partial(insert_citation_after, after_text=after, keys=keys)
        return self._process(docx_bytes, insert, style, heading, keys)

    def _process(self, data, operation, style, heading, keys=None):
        invalid = (BadZipFile, OpcError, XMLSyntaxError, KeyError, RuntimeError,
                   CompressionError, AttributeError, ValueError, IndexError, EOFError, TypeError)
        try:
            with ZipFile(BytesIO(data)) as package:
                if sum(entry.file_size for entry in package.infolist()) > 64 * 1024 * 1024:
                    raise PayloadTooLargeError("Expanded Word document exceeds 64 MiB")
                if package.testzip():
                    raise BadZipFile()
            doc = Document(BytesIO(data))
            if doc.element.body is None:
                raise ValueError("Missing document body")
            doc.core_properties.comments
        except invalid:
            raise BadRequestError("Invalid Word .docx file") from None

        resolve = self._resolver()
        if keys and not any(resolve(key) for key in keys):
            raise NotFoundError("No matching citation keys found")
        try:
            with TemporaryDirectory() as directory:
                source = Path(directory) / "input.docx"
                output = Path(directory) / "output.docx"
                source.write_bytes(data)
                try:
                    result = operation(source, output_docx=output, resolver=resolve, style=style, heading=heading)
                except invalid as exc:
                    message = "Invalid Word .docx file"
                    text = str(exc)
                    if text.startswith("Anchor text not found in document:"):
                        message = "Anchor text not found in document"
                    elif text in (
                        "Document citation limit exceeded",
                        "Anchor text splits an existing citation",
                        "Anchor text splits an inline container",
                        "Citation placeholder crosses an inline container boundary",
                    ):
                        message = text
                    raise BadRequestError(message) from None
                encoded = base64.b64encode(output.read_bytes()).decode("ascii")
        except OSError:
            raise InternalServerError("Word document processing failed") from None
        return {"style": style, "citation_count": result.citation_count, "references": result.references,
                "missing_keys": result.missing_keys, "docx_base64": encoded}
