from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from app.models import CameraChange, SourceBlock, SourceSpan, WorkspaceJob
from app.workbook import build_workbook


def test_workbook_keeps_saved_changes_and_original_evidence_in_order():
    original = "She holds the doors while\na courier steps in."
    job = WorkspaceJob(
        job_id="script",
        status="completed",
        blocks=[
            SourceBlock(block_id="p1-b1", page=1, order=0, original_text="She holds the doors while"),
            SourceBlock(block_id="p2-b1", page=2, order=1, original_text="a courier steps in."),
        ],
        rows=[
            CameraChange(
                row_id="first",
                category="subject_change",
                description="Cut to the courier.",
                scene_label="Scene 2",
                scene_heading="INT. ELEVATOR - DAY",
                subject="The courier",
                from_location="Lobby",
                to_location="Elevator",
                time_cue="Day",
                cue="inferred",
                original_spans=[
                    SourceSpan(block_id="p1-b1", text_revision=0, start=0, end=25),
                    SourceSpan(block_id="p2-b1", text_revision=0, start=0, end=19),
                    SourceSpan(block_id="p2-b1", text_revision=0, start=2, end=9),
                ],
                original_excerpt=original,
                reviewed_excerpt="The courier joins her in the elevator.",
                review_status="confirmed",
                reviewer_notes="Show the blue crate.",
            ),
            CameraChange(
                row_id="second",
                category="focus_change",
                description="Hold on the empty corridor.",
                scene_label="Scene 1",
                cue="manual",
            ),
        ],
    )

    workbook = load_workbook(BytesIO(build_workbook(job)))
    assert workbook.sheetnames == ["Camera Changes"]
    sheet = workbook["Camera Changes"]
    header, first, second = list(sheet.values)

    assert dict(zip(header, first, strict=True)) == {
        "Change #": 1,
        "Original PDF pages": "1, 2",
        "Scene": "Scene 2",
        "Change type": "Subject change",
        "Description": "Cut to the courier.",
        "Reviewed excerpt": "The courier joins her in the elevator.",
        "Original excerpt": original,
        "Source block IDs": "p1-b1, p2-b1",
        "Scene heading": "INT. ELEVATOR - DAY",
        "From location": "Lobby",
        "To location": "Elevator",
        "Time cue": "Day",
        "Subject / focus": "The courier",
        "Cue": "Inferred",
        "Review status": "Confirmed",
        "Notes": "Show the blue crate.",
    }
    manual = dict(zip(header, second, strict=True))
    assert manual["Change #"] == 2
    assert manual["Scene"] == "Scene 1"
    assert manual["Original PDF pages"] is None
    assert manual["Source block IDs"] is None
    assert manual["To location"] is None
    assert manual["Review status"] == "Needs review"
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:P3"


def test_workbook_serializes_formula_like_values_as_literal_text():
    row = CameraChange(
        row_id="manual",
        category="other",
        description="=1+1",
        reviewed_excerpt="+2",
        subject="-2",
        reviewer_notes="@hello",
        scene_label="#REF!",
        cue="manual",
    )
    data = build_workbook(WorkspaceJob(job_id="script", status="completed", rows=[row]))

    sheet = load_workbook(BytesIO(data)).active
    cells = dict(zip((cell.value for cell in sheet[1]), sheet[2], strict=True))
    for column, value in {
        "Description": "=1+1",
        "Reviewed excerpt": "+2",
        "Subject / focus": "-2",
        "Notes": "@hello",
        "Scene": "#REF!",
    }.items():
        assert cells[column].data_type == "s"
        assert cells[column].value == value
        assert cells[column].hyperlink is None
    with ZipFile(BytesIO(data)) as package:
        assert not any(name.startswith("xl/externalLinks/") for name in package.namelist())


def test_workbook_bounds_unsupported_cell_contents_without_losing_the_other_fields():
    row = CameraChange(
        row_id="manual",
        category="other",
        description="Safe\x00text with an invalid code point\uffff.",
        reviewed_excerpt="🎬" * 20_000,
        reviewer_notes=("line\n" * 254) + "final",
        cue="manual",
    )
    data = build_workbook(WorkspaceJob(job_id="script", status="completed", rows=[row]))

    header, values = list(load_workbook(BytesIO(data)).active.values)
    cells = dict(zip(header, values, strict=True))
    assert cells["Description"] == "Safe\ufffdtext with an invalid code point\ufffd."
    assert cells["Reviewed excerpt"] == "🎬" * 16_383 + "…"
    assert cells["Notes"].count("\n") == 253
    assert cells["Notes"].endswith(" final")


def test_empty_workbook_has_filterable_column_headers():
    data = build_workbook(WorkspaceJob(job_id="script", status="completed"))

    sheet = load_workbook(BytesIO(data)).active
    assert sheet["A1"].value == "Change #"
    assert sheet.max_row == 1
    assert sheet.auto_filter.ref == "A1:P1"
