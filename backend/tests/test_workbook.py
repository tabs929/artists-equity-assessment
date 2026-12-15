from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from app.models import (
    CameraChange,
    CoverageSuggestion,
    SourceBlock,
    SourceSpan,
    WorkspaceJob,
)
from app.workbook import build_workbook


def test_workbook_serializes_source_excerpts_as_literal_text():
    text = "=1+1\n+2\n-2\n@hello\n#REF!"
    block = SourceBlock(block_id="source", page=1, order=0, original_text=text)
    change = CameraChange(
        row_id="manual", category="other", cue="manual", description="Cut to the letter.",
        original_spans=[SourceSpan(block_id=block.block_id, text_revision=0, start=0, end=4)],
    )
    data = build_workbook(WorkspaceJob(job_id="script", status="completed", blocks=[block], rows=[change]))

    cell = load_workbook(BytesIO(data)).active["E2"]
    assert cell.data_type == "s"
    assert cell.value == text
    assert cell.hyperlink is None and cell.alignment.wrap_text
    with ZipFile(BytesIO(data)) as package:
        assert not any(name.startswith("xl/externalLinks/") for name in package.namelist())


def test_oversized_excerpt_stays_on_one_row_with_ellipsis():
    text = "A" * 32_765 + "🎬 remainder"
    block = SourceBlock(block_id="source", page=1, order=0, original_text=text)
    change = CameraChange(
        row_id="manual", category="other", cue="manual", description="Hold on the letter.",
        original_spans=[SourceSpan(block_id=block.block_id, text_revision=0, start=0, end=5)],
    )
    data = build_workbook(WorkspaceJob(job_id="script", status="completed", blocks=[block], rows=[change]))
    sheet = load_workbook(BytesIO(data)).active
    assert sheet.max_row == 2
    assert sheet["E2"].value == "A" * 32_765 + "…"


def test_empty_workbook_has_filterable_column_headers():
    data = build_workbook(WorkspaceJob(job_id="script", status="completed"))

    workbook = load_workbook(BytesIO(data))
    assert workbook.sheetnames == ["Camera Changes"]
    assert workbook.active.max_row == 1
    assert workbook.active.auto_filter.ref == "A1:X1"


def test_saved_camera_changes_export_original_and_reviewed_provenance():
    blocks = [
        SourceBlock(block_id="p1-b1", page=1, order=0, original_text="The hall is quiet."),
        SourceBlock(block_id="p3-b1", page=3, order=2, original_text="The courier sets down a parcel."),
        SourceBlock(block_id="p2-b1", page=2, order=1, original_text="A courier steps in. The room falls quiet."),
    ]
    job = WorkspaceJob(
        job_id="script", status="completed", blocks=blocks,
        rows=[
            CameraChange(
                row_id="detected", category="subject_change", cue="inferred", description="=1+1",
                original_spans=[SourceSpan(block_id="p1-b1", text_revision=0, start=0, end=18)],
                reviewed_spans=[
                    SourceSpan(block_id="p3-b1", text_revision=0, start=0, end=11),
                    SourceSpan(block_id="p2-b1", text_revision=0, start=0, end=19),
                    SourceSpan(block_id="p2-b1", text_revision=0, start=20, end=23),
                ],
                reviewed_primary_span=SourceSpan(block_id="p2-b1", text_revision=0, start=0, end=19),
                original_excerpt="The hall is quiet.", reviewed_excerpt="A courier steps in.",
                review_status="confirmed", reviewer_notes="Show the parcel.", visual_beat="arrival",
                scene_label="Scene 4", scene_heading="INT. HALL - DAY", from_location="Lobby",
                to_location="Hall", time_cue="Day", subject="Courier",
                coverage=CoverageSuggestion(mode="cut", setup="+2", timing="At the doorway", rationale="Reveal the parcel"),
            ),
            CameraChange(row_id="manual", category="other", cue="manual", description="Hold.", scene_label="Scene 5"),
        ],
    )

    workbook = load_workbook(BytesIO(build_workbook(job)))
    assert workbook.sheetnames == ["Camera Changes"]
    camera = workbook["Camera Changes"]
    header, detected, manual = list(camera.values)
    assert header[:8] == (
        "Change #", "PDF Page(s)", "Change Type", "Reviewed Excerpt", "Complete Excerpt",
        "Description", "Scene", "Review Status",
    )
    assert [detected[:5], manual[:5]] == [
        (1, "2–3", "Subject change", "A courier steps in.",
         "A courier steps in. The room falls quiet.\n\nThe courier sets down a parcel."),
        (2, None, "Other", None, None),
    ]
    assert camera.freeze_panes == "A2"
    assert camera.auto_filter.ref == "A1:X3"
    assert dict(zip(header, detected, strict=True)) == {
        "Change #": 1, "Original PDF pages": "1", "Scene": "Scene 4",
        "PDF Page(s)": "2–3", "Change Type": "Subject change", "Reviewed Excerpt": "A courier steps in.",
        "Complete Excerpt": "A courier steps in. The room falls quiet.\n\nThe courier sets down a parcel.",
        "Description": "=1+1", "Original excerpt": "The hall is quiet.",
        "Scene heading": "INT. HALL - DAY", "From location": "Lobby", "To location": "Hall",
        "Time cue": "Day", "Subject / focus": "Courier", "Cue": "Inferred", "Review Status": "Confirmed",
        "Notes": "Show the parcel.", "Reviewed PDF pages": "2–3", "Visual beat": "Arrival",
        "Coverage mode": "Cut", "Coverage setup": "+2", "Coverage timing": "At the doorway", "Coverage rationale": "Reveal the parcel",
        "Event PDF page": 2,
    }
    manual_fields = dict(zip(header, manual, strict=True))
    assert manual_fields["Change #"] == 2
    assert manual_fields["Original PDF pages"] is None
    assert manual_fields["Reviewed PDF pages"] is None
    assert manual_fields["Cue"] == "Manual"
    for column in ("Description", "Coverage setup"):
        assert camera.cell(2, header.index(column) + 1).data_type == "s"
