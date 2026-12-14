"""Inspect and extract text in the resource-limited PDF worker process."""

from collections.abc import Iterator
from io import BytesIO

from pypdf import PageObject, PdfReader, apply_configuration
from pypdf.errors import FileNotDecryptedError, LimitReachedError, PyPdfError
from pypdf.generic import (
    ArrayObject,
    ContentStream,
    DictionaryObject,
    NameObject,
    NullObject,
    StreamObject,
)

from app.ingest_errors import IngestError
from app.models import SourceBlock

MAX_PAGES = 250
MAX_TEXT_CHARACTERS = 400_000
MAX_BLOCKS = 8_000
MAX_STREAM_BYTES = 8 * 1024 * 1024
MAX_DOCUMENT_STREAM_BYTES = 32 * 1024 * 1024
MAX_OBJECTS = 40_000
MAX_OBJECT_DEPTH = 64

_ACTIVE_KEYS = {
    "/AA", "/JavaScript", "/JS", "/EmbeddedFiles", "/EF", "/AF", "/XFA",
    "/RichMediaContent", "/RichMediaSettings",
}
_ACTIVE_TYPES = {"/Action", "/EmbeddedFile"}
_ACTIVE_SUBTYPES = {"/FileAttachment", "/RichMedia", "/Movie", "/Sound", "/Screen", "/3D"}
_ACTION_NAMES = {
    "/GoTo", "/GoToR", "/GoToE", "/GoToDp", "/Launch", "/Thread", "/URI", "/Sound",
    "/Movie", "/Hide", "/Named", "/SubmitForm", "/ResetForm", "/ImportData",
    "/JavaScript", "/SetOCGState", "/Rendition", "/Trans", "/GoTo3DView",
}
_PAGE_LINKS = frozenset({"/Parent", "/P", "/Pg", "/Dest"})
_PAINT_OPERATORS = {b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"sh"}
_TEXT_OPERATORS = {b"Tj", b"TJ", b"'", b'"'}


def _limit(page: int | None = None) -> IngestError:
    return IngestError(
        "PDF_LIMIT_EXCEEDED", "The screenplay exceeds the PDF processing limits.", page=page
    )


def _no_text(page: int | None = None) -> IngestError:
    return IngestError(
        "PDF_HAS_NO_TEXT",
        "The PDF has no usable screenplay text. Export a PDF with selectable text.",
        page=page,
    )


def _objects(
    root: DictionaryObject, *, skip: frozenset[str] = frozenset()
) -> Iterator[DictionaryObject]:
    """Traverse the reachable graph without walking cycles or resolving stream data."""
    pending = [(root, 0)]
    visited = set()
    remaining = MAX_OBJECTS
    while pending:
        reference, depth = pending.pop()
        remaining -= 1
        if remaining < 0 or depth > MAX_OBJECT_DEPTH:
            raise _limit()
        obj = reference.get_object()
        if isinstance(obj, (ArrayObject, DictionaryObject)):
            identity = id(obj)
            if identity in visited:
                continue
            visited.add(identity)
            if len(obj) + len(pending) > remaining:
                raise _limit()
        if isinstance(obj, DictionaryObject):
            yield obj
            pending.extend((child, depth + 1) for name, child in obj.items() if name not in skip)
        elif isinstance(obj, ArrayObject):
            pending.extend((child, depth + 1) for child in obj)


def _name(obj: DictionaryObject, key: str) -> NameObject | None:
    value = obj[key] if key in obj else None
    return value if isinstance(value, NameObject) else None


def _inspect_document(reader: PdfReader) -> None:
    for obj in _objects(reader.root_object):
        if (
            _ACTIVE_KEYS.intersection(obj)
            or _name(obj, "/Type") in _ACTIVE_TYPES
            or _name(obj, "/Subtype") in _ACTIVE_SUBTYPES
            or _name(obj, "/S") in _ACTION_NAMES
            or isinstance(obj.get("/OpenAction", NullObject()).get_object(), DictionaryObject)
        ):
            raise IngestError(
                "PDF_ACTIVE_CONTENT",
                "The PDF contains interactive content or attachments. Export a plain text PDF.",
            )


def _page_content(page: PageObject, reader: PdfReader) -> ContentStream:
    content = page.get("/Contents", NullObject()).get_object()
    if isinstance(content, NullObject):
        return ContentStream(None, reader)
    if isinstance(content, ArrayObject):
        if not all(isinstance(item.get_object(), (StreamObject, NullObject)) for item in content):
            raise ValueError("Page content array must contain streams")
    elif not isinstance(content, StreamObject):
        raise ValueError("Page content must be a stream")
    return ContentStream(content, reader)


def _check_stream(stream: ContentStream, page: int, remaining: int) -> int:
    length = len(stream.get_data())
    if length > MAX_STREAM_BYTES or length > remaining:
        raise _limit(page)
    if any(operator == b"INLINE IMAGE" for _, operator in stream.operations):
        raise _images(page)
    return remaining - length


def _images(page: int) -> IngestError:
    return IngestError(
        "PDF_CONTAINS_IMAGES",
        "The PDF contains raster images. Export a text-only PDF with selectable text.",
        page=page,
    )


def _has_paint_operations(stream: ContentStream) -> bool:
    return any(
        operator in _PAINT_OPERATORS
        or (operator in _TEXT_OPERATORS and operands and operands[-1])
        for operands, operator in stream.operations
    )


def _inspect_page(
    page: PageObject, reader: PdfReader, number: int, remaining: int
) -> tuple[int, bool, bool]:
    # Follow resource and appearance dictionaries, including unused image resources.
    form_has_marks = False
    for obj in _objects(page, skip=_PAGE_LINKS):
        subtype = _name(obj, "/Subtype")
        if subtype == "/Image":
            raise _images(number)
        if isinstance(obj, StreamObject) and (
            subtype == "/Form" or obj.get("/PatternType", NullObject()).get_object() == 1
        ):
            form = ContentStream(obj, reader)
            remaining = _check_stream(form, number, remaining)
            form_has_marks = form_has_marks or _has_paint_operations(form)
        if "/CharProcs" in obj:
            for glyph in obj["/CharProcs"].values():
                glyph = glyph.get_object()
                if not isinstance(glyph, StreamObject):
                    raise ValueError("Glyph content must be a stream")
                remaining = _check_stream(ContentStream(glyph, reader), number, remaining)

    stream = _page_content(page, reader)
    remaining = _check_stream(stream, number, remaining)
    uses_forms = any(operator == b"Do" for _, operator in stream.operations)
    has_marks = _has_paint_operations(stream) or (uses_forms and form_has_marks)
    return remaining, uses_forms, has_marks


def _extract(reader: PdfReader) -> list[SourceBlock]:
    if reader.is_encrypted:
        raise IngestError("PDF_ENCRYPTED", "Export the screenplay without password protection.")
    if len(reader.pages) > MAX_PAGES:
        raise _limit()
    _inspect_document(reader)

    remaining = MAX_DOCUMENT_STREAM_BYTES
    page_details = []
    for number, page in enumerate(reader.pages, start=1):
        remaining, uses_forms, has_marks = _inspect_page(page, reader, number, remaining)
        page_details.append((uses_forms, has_marks))

    blocks = []
    character_count = 0
    for number, (page, (uses_forms, has_marks)) in enumerate(
        zip(reader.pages, page_details, strict=True), start=1
    ):
        # pypdf's layout extractor does not emit text inside invoked forms.
        mode = "plain" if uses_forms else "layout"
        text = page.extract_text(extraction_mode=mode)
        if not text.strip() and not uses_forms and has_marks:
            text = page.extract_text()
        if not any(char.isprintable() and not char.isspace() and char != "\ufffd" for char in text):
            if has_marks:
                raise _no_text(number)
            continue

        character_count += len(text)
        if character_count > MAX_TEXT_CHARACTERS:
            raise _limit(number)
        lines = "\n".join(line.rstrip() for line in text.splitlines())
        paragraphs = [part.strip("\n") for part in lines.split("\n\n") if part.strip()]
        if len(blocks) + len(paragraphs) > MAX_BLOCKS:
            raise _limit(number)
        for position, paragraph in enumerate(paragraphs, start=1):
            blocks.append(
                SourceBlock(
                    block_id=f"p{number}-b{position}",
                    order=len(blocks),
                    page=number,
                    original_text=paragraph,
                )
            )
    if not blocks:
        raise _no_text()
    return blocks


def extract_blocks(pdf: bytes) -> list[SourceBlock]:
    """Validate the entire PDF before returning any extracted screenplay text."""
    try:
        with apply_configuration(
            array_based_stream_maximum_output_length=MAX_STREAM_BYTES,
            zlib_maximum_output_length=MAX_STREAM_BYTES,
            lzw_maximum_output_length=MAX_STREAM_BYTES,
            run_length_maximum_output_length=MAX_STREAM_BYTES,
            brotli_maximum_output_length=MAX_STREAM_BYTES,
            image_maximum_buffer_size=MAX_STREAM_BYTES,
            stream_decoding_work_maximum_length=MAX_DOCUMENT_STREAM_BYTES,
            stream_parsing_work_maximum_count=250_000,
            page_tree_maximum_entries=MAX_PAGES * 4,
            page_tree_maximum_depth=MAX_OBJECT_DEPTH,
            jbig2dec_binary=None,
            disable_legacy_handling=True,
        ):
            return _extract(PdfReader(BytesIO(pdf), strict=True))
    except FileNotDecryptedError:
        raise IngestError(
            "PDF_ENCRYPTED", "Export the screenplay without password protection."
        ) from None
    except (LimitReachedError, MemoryError, RecursionError):
        raise _limit() from None
    except (PyPdfError, ValueError, TypeError, KeyError, IndexError, AttributeError, OSError):
        raise IngestError("PDF_INVALID", "The PDF is malformed or could not be read.") from None
