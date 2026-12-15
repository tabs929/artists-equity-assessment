from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from app.models import CameraChange, CoverageSuggestion, DetectionSummary, SourceBlock, SourceSpan, WorkspaceJob
from app.workbook import build_workbook


def test_workbook_exports_all_extracted_lines_in_order():
    job = WorkspaceJob(
        job_id="script",
        status="completed",
        blocks=[
            SourceBlock(block_id="p4-b1", page=4, order=2, original_text="A courier steps in."),
            SourceBlock(block_id="p2-b2", page=2, order=1, original_text="MARA\nI'm holding the door."),
            SourceBlock(
                block_id="p2-b1", page=2, order=0,
                original_text="INT. ELEVATOR - DAY", corrected_text="Edited scene heading",
            ),
        ],
        rows=[
            CameraChange(
                row_id="manual", category="subject_change",
                description="Cut to the courier.", cue="manual",
            ),
        ],
    )

    workbook = load_workbook(BytesIO(build_workbook(job)))
    assert workbook.sheetnames == ["Camera Changes", "Screenplay", "Script Corrections"]
    sheet = workbook["Screenplay"]
    assert list(sheet.values) == [
        ("S.No.", "PDF Page", "Script Line"),
        (1, 2, "INT. ELEVATOR - DAY"),
        (2, 2, "MARA"),
        (3, 2, "I'm holding the door."),
        (4, 4, "A courier steps in."),
    ]
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:C5"
    assert sheet["C2"].alignment.wrap_text
    assert list(workbook["Script Corrections"].values) == [
        ("PDF Page", "Source block ID", "Original text", "Corrected text"),
        (2, "p2-b1", "INT. ELEVATOR - DAY", "Edited scene heading"),
    ]


def test_workbook_serializes_formula_like_script_lines_as_literal_text():
    values = ["=1+1", "+2", "-2", "@hello", "#REF!"]
    block = SourceBlock(block_id="p1-b1", page=1, order=0, original_text="\n".join(values))
    data = build_workbook(WorkspaceJob(job_id="script", status="completed", blocks=[block]))

    sheet = load_workbook(BytesIO(data))["Screenplay"]
    for cell, value in zip(sheet["C"][1:], values, strict=True):
        assert cell.data_type == "s"
        assert cell.value == value
        assert cell.hyperlink is None
    with ZipFile(BytesIO(data)) as package:
        assert not any(name.startswith("xl/externalLinks/") for name in package.namelist())


def test_workbook_preserves_oversized_lines_with_the_same_serial_number():
    text = "A" * 32_766 + "🎬" + " remainder"
    block = SourceBlock(block_id="p1-b1", page=1, order=0, original_text=f"{text}\nSafe\x00text\uffff.")
    data = build_workbook(WorkspaceJob(job_id="script", status="completed", blocks=[block]))

    _, first, continuation, last = list(load_workbook(BytesIO(data))["Screenplay"].values)
    assert first == (1, 1, "A" * 32_766)
    assert continuation == (1, 1, "🎬 remainder")
    assert first[2] + continuation[2] == text
    assert last == (2, 1, "Safe\ufffdtext\ufffd.")


def test_empty_workbook_has_filterable_column_headers():
    data = build_workbook(WorkspaceJob(job_id="script", status="completed"))

    workbook = load_workbook(BytesIO(data))
    sheet = workbook["Screenplay"]
    assert list(sheet.values) == [("S.No.", "PDF Page", "Script Line")]
    assert sheet.auto_filter.ref == "A1:C1"
    assert workbook.active.title == "Camera Changes"
    assert workbook.active.max_row == 1
    assert workbook.active.auto_filter.ref == "A1:X1"


def test_saved_camera_changes_export_original_and_reviewed_provenance():
    blocks = [
        SourceBlock(block_id="p1-b1", page=1, order=0, original_text="The hall is quiet."),
        SourceBlock(block_id="p2-b1", page=2, order=1, original_text="A courier steps in."),
    ]
    job = WorkspaceJob(
        job_id="script", status="completed", blocks=blocks,
        rows=[
            CameraChange(
                row_id="detected", category="subject_change", cue="inferred", description="=1+1",
                original_spans=[SourceSpan(block_id="p1-b1", text_revision=0, start=0, end=18)],
                reviewed_spans=[SourceSpan(block_id="p2-b1", text_revision=0, start=0, end=19)],
                original_excerpt="The hall is quiet.", reviewed_excerpt="A courier steps in.",
                review_status="confirmed", reviewer_notes="Show the parcel.", visual_beat="arrival",
                scene_label="Scene 4", scene_heading="INT. HALL - DAY", from_location="Lobby",
                to_location="Hall", time_cue="Day", subject="Courier",
                coverage=CoverageSuggestion(mode="cut", setup="+2", timing="At the doorway", rationale="Reveal the parcel"),
            ),
            CameraChange(row_id="manual", category="other", cue="manual", description="Hold.", scene_label="Scene 5"),
        ],
    )

    sheet = load_workbook(BytesIO(build_workbook(job)))["Camera Changes"]
    header, detected, manual = list(sheet.values)
    assert dict(zip(header, detected, strict=True)) == {
        "Change #": 1, "Original PDF pages": "1", "Scene": "Scene 4", "Change type": "Subject change",
        "Description": "=1+1", "Reviewed excerpt": "A courier steps in.", "Original excerpt": "The hall is quiet.",
        "Source block IDs": "p1-b1", "Scene heading": "INT. HALL - DAY", "From location": "Lobby", "To location": "Hall",
        "Time cue": "Day", "Subject / focus": "Courier", "Cue": "Inferred", "Review status": "Confirmed",
        "Notes": "Show the parcel.", "Reviewed PDF pages": "2", "Reviewed source block IDs": "p2-b1", "Visual beat": "Arrival",
        "Coverage mode": "Cut", "Coverage setup": "+2", "Coverage timing": "At the doorway", "Coverage rationale": "Reveal the parcel",
        "Event PDF page": 2,
    }
    manual_fields = dict(zip(header, manual, strict=True))
    assert manual_fields["Change #"] == 2
    assert manual_fields["Original PDF pages"] is None
    assert manual_fields["Reviewed PDF pages"] is None
    assert manual_fields["Cue"] == "Manual"
    for column in ("Description", "Coverage setup"):
        assert sheet.cell(2, header.index(column) + 1).data_type == "s"
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:X3"


def test_partial_export_includes_available_coverage():
    job = WorkspaceJob(
        job_id="script", status="partial", error_summary="Check the passages below.",
        detection_summary=DetectionSummary(
            model="model", provider="endpoint", total_windows=5, completed_windows=2,
            failed_windows=1, skipped_windows=2, unreviewed_pages=[2, 3],
        ),
    )
    workbook = load_workbook(BytesIO(build_workbook(job)))
    assert workbook.sheetnames == ["Camera Changes", "Screenplay", "Analysis Coverage"]
    header, *metrics = workbook["Analysis Coverage"].values
    assert header == ("Metric", "Value")
    assert dict(metrics) == {
        "Status": "Partial", "Review note": "Check the passages below.",
        "PDF pages needing review": "2, 3", "Total analysis windows": 5,
        "Completed windows": 2, "Failed windows": 1, "Skipped windows": 2,
    }


def test_large_corrections_preserve_text_and_literal_types_across_cells():
    original = ("line\n" * 254) + ("🎬" * 20_000)
    corrected = "=1+1"
    block = SourceBlock(block_id="p1-b1", page=1, order=0, original_text=original, corrected_text=corrected)
    job = WorkspaceJob(job_id="script", status="completed", blocks=[block])

    sheet = load_workbook(BytesIO(build_workbook(job)))["Script Corrections"]

    assert "".join(cell.value or "" for cell in sheet["C"][1:]) == original
    assert "".join(cell.value or "" for cell in sheet["D"][1:]) == corrected
    assert sheet["D2"].data_type == "s"
