import asyncio
import json
from io import BytesIO
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from openpyxl import load_workbook
from reportlab.pdfgen.canvas import Canvas
from starlette.requests import Request

from app.detection import resolve_evidence
from app.detection_contracts import DetectionWindow, ProviderFailure, WindowSegment
from app.ingest_errors import IngestError
from app.models import CameraChange, Candidate, SourceBlock, SourceSpan, WorkspaceJob
from app.openrouter import OpenRouterClient
from app.pdf_worker import extract_blocks
from app.routes import MAX_REQUEST_BYTES, read_bounded_body
from app.workbook import build_workbook

_PROPERTY_SETTINGS = settings(max_examples=24, derandomize=True, deadline=None)
_FIXTURE = Path(__file__).parent / "fixtures" / "synthetic" / "screenplay.pdf"


@_PROPERTY_SETTINGS
@given(
    st.one_of(
        st.text(alphabet="ABCxyz+ -", min_size=1, max_size=12).map(
            lambda value: (value, "INVALID_UPLOAD")
        ),
        st.integers(min_value=MAX_REQUEST_BYTES + 1, max_value=10**13).map(
            lambda value: (str(value), "PDF_TOO_LARGE")
        ),
    )
)
def test_invalid_or_oversized_upload_metadata_is_rejected_before_reading_body(case):
    length, expected = case

    async def unread_body():
        pytest.fail("An invalid upload should be rejected before reading the request body.")

    request = Request(
        {"type": "http", "headers": [(b"content-length", length.encode("ascii"))]},
        receive=unread_body,
    )
    with pytest.raises(IngestError) as error:
        asyncio.run(read_bounded_body(request, MAX_REQUEST_BYTES, IngestError("PDF_TOO_LARGE", "Too large.")))
    assert error.value.code == expected


@_PROPERTY_SETTINGS
@given(st.data())
def test_truncated_synthetic_pdf_fails_with_a_controlled_error(data):
    pdf = _FIXTURE.read_bytes()
    before_footer = pdf.rindex(b"startxref")
    cutoff = data.draw(st.integers(min_value=8, max_value=before_footer), label="prefix length")

    with pytest.raises(IngestError) as error:
        extract_blocks(pdf[:cutoff])
    assert error.value.code == "PDF_INVALID"


@_PROPERTY_SETTINGS
@given(st.sets(st.integers(min_value=1, max_value=5), min_size=1))
def test_extraction_keeps_physical_page_numbers_when_pages_are_blank(text_pages):
    stream = BytesIO()
    pdf = Canvas(stream, invariant=True)
    for page in range(1, 6):
        if page in text_pages:
            pdf.drawString(72, 720, f"A porter enters room {page}.")
        pdf.showPage()
    pdf.save()

    blocks = extract_blocks(stream.getvalue())
    assert [(block.page, block.block_id, block.original_text) for block in blocks] == [
        (page, f"p{page}-b1", f"A porter enters room {page}.") for page in sorted(text_pages)
    ]
    assert [block.order for block in blocks] == list(range(len(text_pages)))


@_PROPERTY_SETTINGS
@given(st.text(alphabet="abcé猫🎬", min_size=1, max_size=70), st.integers(1, 100), st.data())
def test_unicode_evidence_offsets_round_trip_and_reject_stale_revisions(text, revision, data):
    start = data.draw(st.integers(0, len(text) - 1), label="start")
    end = data.draw(st.integers(start + 1, len(text)), label="end")
    block = SourceBlock(
        block_id="p7-b1", page=7, order=0, original_text="Before correction.",
        corrected_text=text, revision=revision,
    )
    anchor = SourceSpan(block_id=block.block_id, start=start, end=end, text_revision=revision)
    candidate = Candidate(
        category="focus_change", description="Focus changes.", cue="inferred", source_spans=[anchor],
    )

    [row] = resolve_evidence([candidate], [block])
    assert row.primary_span == anchor
    assert row.original_excerpt == text[start:end]

    stale = candidate.model_copy(update={"source_spans": [anchor.model_copy(update={"text_revision": revision - 1})]})
    with pytest.raises(ValueError, match="missing or stale"):
        resolve_evidence([stale], [block])


@_PROPERTY_SETTINGS
@given(
    st.one_of(
        st.text(alphabet="aé🎬", min_size=321, max_size=350).map(
            lambda quote: {"evidence": [{"block_id": "p1-b1", "quote": quote}]}
        ),
        st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=20).map(
            lambda name: {f"unexpected_{name}": "extra field"}
        ),
        st.integers(0, 8).map(lambda length: {"detail": " " * length}),
    )
)
def test_provider_response_rejects_invalid_required_values_or_extra_fields(fields):
    change = {
        "type": "subject_change", "detail": "A porter enters.",
        "evidence": [{"block_id": "p1-b1", "quote": "A porter enters."}],
    } | fields
    response = {
        "choices": [{
            "finish_reason": "stop", "message": {"content": json.dumps({"changes": [change]})},
        }],
        "usage": {"prompt_tokens": 40, "completion_tokens": 12},
    }
    client = OpenRouterClient(
        api_key="test-key", transport=lambda *_: (200, json.dumps(response).encode()),
    )
    window = DetectionWindow(
        index=0, primary=(WindowSegment("p1-b1", "p1-b1", 1, 0, 0, "A porter enters."),),
    )

    with pytest.raises(ProviderFailure) as error:
        client.detect_window(window)
    assert error.value.code == "OPENROUTER_INVALID_RESPONSE"
    assert error.value.usage is not None
    assert error.value.usage.input_tokens == 40


@_PROPERTY_SETTINGS
@given(st.sampled_from(("=", "+", "-", "@", "#REF!")), st.text(alphabet="ab é猫🎬\x00\uffff", max_size=30))
def test_formula_like_workbook_values_are_literal_after_xml_cleanup(prefix, suffix):
    value = prefix + suffix
    expected = value.replace("\x00", "\ufffd").replace("\uffff", "\ufffd")
    job = WorkspaceJob(
        job_id="property-test", status="completed",
        blocks=[SourceBlock(block_id="p1-b1", order=0, page=1, original_text=value)],
        rows=[CameraChange(row_id="manual", category="other", description=value, reviewed_excerpt=value, cue="manual")],
    )

    workbook = load_workbook(BytesIO(build_workbook(job)))
    for cell in (workbook.active["D2"], workbook.active["F2"]):
        assert cell.value == expected
        assert cell.data_type == "s"
        assert cell.hyperlink is None
