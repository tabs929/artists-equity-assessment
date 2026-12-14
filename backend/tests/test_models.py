import pytest
from pydantic import ValidationError

from app.models import CameraChange, Candidate, SourceBlock, SourceSpan, WorkspaceJob


def test_source_block_defaults_preserve_original_text():
    block = SourceBlock(block_id="p1-b1", order=0, page=1, original_text="ROOFTOP")

    assert block.model_dump(mode="json") == {
        "block_id": "p1-b1",
        "order": 0,
        "page": 1,
        "original_text": "ROOFTOP",
        "corrected_text": None,
        "revision": 0,
    }


@pytest.mark.parametrize("field", ["page", "order", "revision"])
def test_source_block_rejects_out_of_range_values(field):
    values = {"block_id": "p1-b1", "order": 0, "page": 1, "original_text": "ROOFTOP"}
    values[field] = 0 if field == "page" else -1

    with pytest.raises(ValidationError):
        SourceBlock.model_validate(values)


@pytest.mark.parametrize("start,end", [(-1, 1), (1, 1), (4, 2)])
def test_evidence_span_requires_ordered_nonempty_offsets(start, end):
    with pytest.raises(ValidationError):
        SourceSpan(block_id="p1-b1", text_revision=0, start=start, end=end)


def test_candidate_supports_multiple_source_spans_and_nullable_fields():
    candidate = Candidate(
        category="location_shift",
        description="The view follows the driver into the elevator.",
        cue="inferred",
        source_spans=[
            SourceSpan(block_id="p1-b2", text_revision=0, start=8, end=17),
            SourceSpan(block_id="p2-b1", text_revision=0, start=0, end=18),
        ],
    )

    payload = candidate.model_dump(mode="json")
    assert len(payload["source_spans"]) == 2
    assert payload["from_location"] is None
    assert payload["subject"] is None
    assert Candidate.model_validate_json(candidate.model_dump_json()) == candidate


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_spans": []},
        {"category": "invented_category"},
        {"cue": "manual"},
        {"provider_score": 10},
    ],
)
def test_candidate_rejects_unsupported_data(overrides):
    payload = {
        "category": "subject_change",
        "description": "The attendant enters.",
        "cue": "inferred",
        "source_spans": [{"block_id": "p1-b1", "text_revision": 0, "start": 0, "end": 3}],
    }

    with pytest.raises(ValidationError):
        Candidate.model_validate(payload | overrides)


def test_manual_row_can_lack_evidence_and_job_response_hides_session_owner():
    row = CameraChange(
        row_id="row-1", category="other", description="Review the opening.", cue="manual"
    )
    job = WorkspaceJob(job_id="job-1", status="queued", rows=[row])

    payload = job.model_dump(mode="json")
    assert payload["rows"][0]["original_excerpt"] is None
    assert payload["rows"][0]["reviewed_spans"] == []
    assert payload["error_summary"] is None
    assert "session_id" not in payload
    assert WorkspaceJob.model_validate_json(job.model_dump_json()) == job


def test_job_rejects_progress_that_exceeds_the_total():
    with pytest.raises(ValidationError):
        WorkspaceJob(job_id="job-1", status="detecting", total=1, completed=1, failed=1)


@pytest.mark.parametrize("cue", ["explicit", "inferred"])
def test_detected_row_requires_original_evidence(cue):
    fields = {
        "row_id": "row-1",
        "category": "location_shift",
        "description": "Nora enters the elevator.",
        "cue": cue,
    }
    with pytest.raises(ValidationError, match="original evidence"):
        CameraChange.model_validate(fields)

    row = CameraChange.model_validate(
        fields
        | {
            "original_spans": [
                {"block_id": "p1-b1", "text_revision": 0, "start": 0, "end": 25}
            ],
            "original_excerpt": "Nora enters the elevator.",
        }
    )
    assert row.original_spans[0].text_revision == 0
