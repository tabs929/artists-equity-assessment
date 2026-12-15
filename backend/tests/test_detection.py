import json
from hashlib import sha256

import pytest

from app import detection
from app.models import Candidate, SourceBlock, SourceSpan
from app.pdf_worker import extract_blocks


def test_sample_detections_follow_hand_labels_and_use_extracted_evidence():
    pdf = detection.SAMPLE_PDF.read_bytes()
    blocks = extract_blocks(pdf)
    by_id = {block.block_id: block for block in blocks}
    labels = json.loads(
        detection.SAMPLE_PDF.with_name("expected_camera_changes.json").read_text()
    )["screenplay"]["events"]
    candidates = detection.detect_demo(sha256(pdf).hexdigest(), list(reversed(blocks)))
    assert candidates is not None
    rows = detection.resolve_evidence(list(reversed(candidates)), blocks)

    assert [row.category for row in rows] == [event["category"] for event in labels]
    assert len({row.row_id for row in rows}) == len(rows)
    for row, event in zip(rows, labels, strict=True):
        assert row.primary_span == row.reviewed_anchor
        pieces = []
        for span in row.original_spans:
            block = by_id[span.block_id]
            assert span.text_revision == block.revision
            assert 0 <= span.start < span.end <= len(block.original_text)
            pieces.append(block.original_text[span.start : span.end])
        assert row.original_excerpt == "\n".join(pieces)
        assert row.reviewed_excerpt == row.original_excerpt
        assert row.reviewed_spans == row.original_spans
        assert " ".join(row.original_excerpt.split()) == " ".join(
            part["excerpt"] for part in event["spans"]
        )

    assert {row.original_spans[0].block_id for row in rows[1:4]} == {
        rows[1].original_spans[0].block_id
    }
    assert [by_id[span.block_id].page for span in rows[4].original_spans] == [1, 2]
    assert len(rows[6].original_spans) == 2
    assert rows[0].cue == rows[5].cue == "explicit"
    assert rows[4].cue == "inferred"


def test_primary_span_survives_earlier_supporting_evidence():
    blocks = [
        SourceBlock(block_id="p1-b1", order=0, page=1, original_text="Preparation."),
        SourceBlock(block_id="p2-b1", order=1, page=2, original_text="Reveal."),
    ]
    support = SourceSpan(block_id="p1-b1", text_revision=0, start=0, end=12)
    primary = SourceSpan(block_id="p2-b1", text_revision=0, start=0, end=7)
    change = Candidate(category="focus_change", description="Reveal.", cue="inferred", source_spans=[primary, support])
    earlier = change.model_copy(update={"source_spans": [support]})

    before, after = detection.resolve_evidence([change, earlier], blocks)

    assert before.primary_span == support
    assert after.original_spans == [support, primary]
    assert after.reviewed_anchor == after.primary_span == primary
    assert after.model_copy(update={"reviewed_spans": [support]}).reviewed_anchor == primary
    relocated = after.model_copy(update={"reviewed_spans": [support], "reviewed_primary_span": support})
    assert relocated.reviewed_anchor == support


def test_other_uploads_do_not_load_labels(tmp_path, monkeypatch):
    isolated_pdf = tmp_path / detection.SAMPLE_PDF.name
    isolated_pdf.write_bytes(detection.SAMPLE_PDF.read_bytes())
    holdout = detection.SAMPLE_PDF.with_name("holdout.pdf").read_bytes()
    monkeypatch.setattr(detection, "SAMPLE_PDF", isolated_pdf)

    assert detection.detect_demo(sha256(holdout).hexdigest(), []) is None


def test_matching_sample_is_rejected_if_extracted_evidence_has_drifted():
    pdf = detection.SAMPLE_PDF.read_bytes()
    blocks = extract_blocks(pdf)
    blocks[0] = blocks[0].model_copy(update={"original_text": "Unexpected scene"})

    with pytest.raises(ValueError, match="sample label"):
        detection.detect_demo(sha256(pdf).hexdigest(), blocks)


@pytest.mark.parametrize(
    "span",
    [
        SourceSpan(block_id="p1-b2", text_revision=0, start=0, end=1),
        SourceSpan(block_id="p1-b1", text_revision=1, start=0, end=1),
        SourceSpan(block_id="p1-b1", text_revision=0, start=0, end=10),
        SourceSpan(block_id="p1-b1", text_revision=0, start=1, end=2),
    ],
)
def test_resolution_rejects_missing_stale_out_of_bounds_or_empty_evidence(span):
    candidate = Candidate(
        category="focus_change", description="Focus shifts.", cue="inferred", source_spans=[span]
    )
    blocks = [SourceBlock(block_id="p1-b1", order=0, page=1, original_text="A B")]

    with pytest.raises(ValueError, match="evidence"):
        detection.resolve_evidence([candidate], blocks)
