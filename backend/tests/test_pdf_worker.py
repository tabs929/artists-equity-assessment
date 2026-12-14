import json
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from app import pdf_worker
from app.ingest_errors import IngestError

FIXTURES = Path(__file__).parent / "fixtures" / "synthetic"


@pytest.mark.parametrize("name", ["screenplay", "prose", "holdout"])
def test_extracts_fixture_blocks_in_stable_page_and_paragraph_order(name):
    pdf = (FIXTURES / f"{name}.pdf").read_bytes()
    blocks = pdf_worker.extract_blocks(pdf)
    labels = json.loads((FIXTURES / "expected_camera_changes.json").read_text())[name]

    assert blocks == pdf_worker.extract_blocks(pdf)
    assert [block.order for block in blocks] == list(range(len(blocks)))
    assert [block.page for block in blocks] == sorted(block.page for block in blocks)
    assert len({block.block_id for block in blocks}) == len(blocks)
    assert all(block.revision == 0 for block in blocks)
    assert len([block for block in blocks if block.page == 1]) >= 2
    for page in (1, 2):
        writing = " ".join(block.original_text for block in blocks if block.page == page)
        writing = " ".join(writing.split())
        spans = [
            span
            for event in labels["events"]
            for span in event["spans"]
            if span["page"] == page
        ]
        assert all(writing[span["start"] : span["end"]] == span["excerpt"] for span in spans)


def test_allows_a_blank_page_without_changing_physical_page_numbers():
    buffer = BytesIO()
    canvas = Canvas(buffer)
    canvas.drawString(40, 700, "First action.")
    canvas.showPage()
    canvas.showPage()
    canvas.drawString(40, 700, "Next action.")
    canvas.save()

    blocks = pdf_worker.extract_blocks(buffer.getvalue())
    assert [(block.page, block.original_text) for block in blocks] == [
        (1, "First action."),
        (3, "Next action."),
    ]


def test_allows_a_blank_page_containing_an_empty_form():
    buffer = BytesIO()
    canvas = Canvas(buffer)
    canvas.beginForm("empty_background")
    canvas.setFillColorRGB(0, 0, 0)
    canvas.endForm()
    canvas.doForm("empty_background")
    canvas.showPage()
    canvas.drawString(40, 700, "Screenplay text.")
    canvas.save()

    blocks = pdf_worker.extract_blocks(buffer.getvalue())
    assert [(block.page, block.original_text) for block in blocks] == [(2, "Screenplay text.")]


def test_preserves_text_in_a_form_alongside_native_page_text():
    buffer = BytesIO()
    canvas = Canvas(buffer)
    canvas.drawString(40, 700, "First action.")
    canvas.beginForm("native_text")
    canvas.drawString(40, 680, "Second action.")
    canvas.endForm()
    canvas.doForm("native_text")
    canvas.save()

    blocks = pdf_worker.extract_blocks(buffer.getvalue())
    assert " ".join(" ".join(block.original_text for block in blocks).split()) == (
        "First action. Second action."
    )


@pytest.mark.parametrize("mode", ["image_only", "mixed", "inline", "nested_form", "inline_form"])
def test_rejects_raster_images_even_when_native_text_is_present(mode):
    buffer = BytesIO()
    canvas = Canvas(buffer)
    pixels = Image.new("RGB", (10, 10), "blue")
    if mode != "image_only":
        canvas.drawString(40, 700, "Selectable text.")
    if mode in {"mixed", "image_only"}:
        canvas.drawImage(ImageReader(pixels), 40, 660)
    elif mode == "inline":
        canvas.drawInlineImage(pixels, 40, 660)
    else:
        canvas.beginForm("illustration")
        if mode == "inline_form":
            canvas.drawInlineImage(pixels, 40, 660)
        else:
            canvas.drawImage(ImageReader(pixels), 40, 660)
        canvas.endForm()
        canvas.beginForm("frame")
        canvas.doForm("illustration")
        canvas.endForm()
        canvas.showPage()
        canvas.doForm("frame")
    canvas.save()

    with pytest.raises(IngestError) as rejected:
        pdf_worker.extract_blocks(buffer.getvalue())

    assert rejected.value.code == "PDF_CONTAINS_IMAGES"
    assert rejected.value.page == (2 if mode.endswith("_form") else 1)


def test_rejects_empty_text_document():
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    buffer = BytesIO()
    writer.write(buffer)

    with pytest.raises(IngestError) as rejected:
        pdf_worker.extract_blocks(buffer.getvalue())

    assert rejected.value.code == "PDF_HAS_NO_TEXT"


def test_reports_a_nonblank_page_without_extractable_text():
    buffer = BytesIO()
    canvas = Canvas(buffer)
    canvas.drawString(40, 700, "A normal screenplay page.")
    canvas.showPage()
    canvas.rect(40, 650, 100, 50)
    canvas.save()

    with pytest.raises(IngestError) as rejected:
        pdf_worker.extract_blocks(buffer.getvalue())

    assert rejected.value.code == "PDF_HAS_NO_TEXT"
    assert rejected.value.page == 2


@pytest.mark.parametrize(
    ("feature", "code"),
    [
        ("encryption", "PDF_ENCRYPTED"),
        ("attachment", "PDF_ACTIVE_CONTENT"),
        ("link", "PDF_ACTIVE_CONTENT"),
    ],
)
def test_rejects_unsupported_document_features(feature, code):
    writer = PdfWriter(clone_from=FIXTURES / "screenplay.pdf")
    if feature == "encryption":
        writer.encrypt("example-password")
    elif feature == "attachment":
        writer.add_attachment("notes.txt", b"Example notes")
    else:
        writer.add_uri(0, "https://example.com", (20, 20, 100, 60))
    buffer = BytesIO()
    writer.write(buffer)

    with pytest.raises(IngestError) as rejected:
        pdf_worker.extract_blocks(buffer.getvalue())

    assert rejected.value.code == code


def test_reports_a_malformed_pdf_without_leaking_parser_exceptions():
    with pytest.raises(IngestError) as rejected:
        pdf_worker.extract_blocks(b"%PDF-1.7\nInvalid test document.\n")

    assert rejected.value.code == "PDF_INVALID"


@pytest.mark.parametrize("limit", ["MAX_PAGES", "MAX_TEXT_CHARACTERS", "MAX_STREAM_BYTES"])
def test_rejects_documents_exceeding_parser_limits(monkeypatch, limit):
    monkeypatch.setattr(pdf_worker, limit, 1)

    with pytest.raises(IngestError) as rejected:
        pdf_worker.extract_blocks((FIXTURES / "screenplay.pdf").read_bytes())

    assert rejected.value.code == "PDF_LIMIT_EXCEEDED"
