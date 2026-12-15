from io import BytesIO
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from reportlab.pdfgen.canvas import Canvas

from app.detection import SAMPLE_PDF, detect_demo
from app.jobs import JobService
from app.main import create_app
from app.pdf_worker import extract_blocks


@pytest.fixture()
def client(tmp_path):
    service = JobService(scanner=lambda data: None, parser=extract_blocks, detector=detect_demo)
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        yield client


def upload_and_poll(client, fixture: Path):
    response = client.post(
        "/api/jobs", files={"file": (fixture.name, fixture.read_bytes(), "application/pdf")}
    )
    assert response.status_code == 202, response.text
    path = "/api/jobs/" + response.json()["job_id"]
    deadline = monotonic() + 3
    while monotonic() < deadline:
        snapshot = client.get(path).json()
        if snapshot["status"] in {"completed", "partial", "failed"}:
            return path, snapshot
        sleep(0.01)
    pytest.fail("PDF review job did not finish.")


def test_sample_review_exports_saved_changes_and_original_screenplay(client):
    response = client.get("/api/sample.pdf")
    assert response.status_code == 200
    assert response.content == SAMPLE_PDF.read_bytes()

    path, snapshot = upload_and_poll(client, SAMPLE_PDF)
    assert snapshot["status"] == "completed"
    assert snapshot["detection_source"] == "sample"
    row = snapshot["rows"][0]
    assert row["original_excerpt"] == "INT. PARKED VAN - MORNING"
    edit_path = f"{path}/changes/{row['row_id']}"
    export_path = f"{path}/export.xlsx"

    another = TestClient(client.app)
    changes = {
        "expected_revision": snapshot["revision"],
        "description": "Reviewed opening",
        "reviewed_excerpt": "=1+1",
    }
    assert another.patch(edit_path, json=changes).status_code == 404
    assert another.get(export_path).status_code == 404
    assert client.patch(edit_path, json=changes, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    edited = client.patch(edit_path, json=changes)
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"] > snapshot["revision"]
    assert edited.json()["rows"][0]["original_spans"] == row["original_spans"]
    assert client.patch(edit_path, json=changes).status_code == 409
    assert client.get(path).json()["rows"][0]["description"] == "Reviewed opening"

    export = client.get(export_path)
    assert export.status_code == 200
    assert export.headers["cache-control"] == "no-store"
    assert export.headers["content-disposition"] == 'attachment; filename="screenplay.xlsx"'
    workbook = load_workbook(BytesIO(export.content))
    assert workbook.sheetnames == ["Camera Changes", "Screenplay"]
    header, *changes = list(workbook["Camera Changes"].values)
    assert len(changes) == len(snapshot["rows"])
    assert changes[0][header.index("Description")] == "Reviewed opening"
    excerpt_column = header.index("Reviewed excerpt") + 1
    cell = workbook["Camera Changes"].cell(row=2, column=excerpt_column)
    assert (cell.value, cell.data_type) == ("=1+1", "s")
    header, *rows = list(workbook["Screenplay"].values)
    assert header == ("S.No.", "PDF Page", "Script Line")
    expected = [(block["page"], line) for block in snapshot["blocks"] for line in block["original_text"].splitlines()]
    assert rows == [(index, page, line) for index, (page, line) in enumerate(expected, start=1)]

    assert client.delete(path).status_code == 204
    assert client.get(export_path).status_code == 404


def test_other_pdf_is_extracted_without_mock_changes(client):
    path, snapshot = upload_and_poll(client, SAMPLE_PDF.with_name("prose.pdf"))
    assert snapshot["status"] == "completed"
    assert snapshot["detection_source"] == "unavailable"
    assert snapshot["blocks"]
    assert snapshot["rows"] == []
    export = client.get(f"{path}/export.xlsx")
    assert export.status_code == 200
    sheet = load_workbook(BytesIO(export.content))["Screenplay"]
    assert (1, 1, "Morning light fills the parked van.") in sheet.values


def test_review_rejects_invalid_or_oversized_edits(client):
    path, snapshot = upload_and_poll(client, SAMPLE_PDF)
    row = snapshot["rows"][0]
    edit_path = f"{path}/changes/{row['row_id']}"
    changes = {
        "expected_revision": snapshot["revision"],
        "description": " ",
        "reviewed_excerpt": "",
    }
    assert client.patch(edit_path, json=changes).status_code == 422
    assert client.patch(edit_path, json=changes | {"description": "a" * 70_000}).status_code == 413
    assert client.get(path).json()["revision"] == snapshot["revision"]


def test_manual_change_can_be_added_reviewed_removed_and_restored(client):
    path, snapshot = upload_and_poll(client, SAMPLE_PDF)
    block = snapshot["blocks"][0]
    add = {
        "expected_revision": snapshot["revision"],
        "source_block_id": block["block_id"],
        "category": "subject_change",
        "description": "A new subject enters.",
        "reviewed_excerpt": "",
        "visual_beat": "arrival",
        "review_status": "confirmed",
        "from_location": "Hallway",
        "coverage": {"mode": "tandem", "setup": "=1+1", "timing": "At the doorway"},
    }
    another = TestClient(client.app)
    assert another.post(path + "/changes", json=add).status_code == 404
    assert client.post(path + "/changes", json=add | {"source_block_id": "unknown"}).status_code == 422
    response = client.post(path + "/changes", json=add)
    assert response.status_code == 200, response.text
    added = response.json()
    row = next(row for row in added["rows"] if row["cue"] == "manual")
    assert row["original_excerpt"] == block["original_text"][:4000]
    assert row["review_status"] == "confirmed"
    assert row["original_spans"][0]["block_id"] == block["block_id"]
    row_path = f"{path}/changes/{row['row_id']}"
    assert another.request("DELETE", row_path, json={"expected_revision": added["revision"]}).status_code == 404
    assert client.request("DELETE", row_path, json={"expected_revision": snapshot["revision"]}).status_code == 409
    removed = client.request("DELETE", row_path, json={"expected_revision": added["revision"]})
    assert removed.status_code == 200
    assert all(item["row_id"] != row["row_id"] for item in removed.json()["rows"])

    restored = client.post(
        row_path + "/restore", json={"expected_revision": removed.json()["revision"]}
    )
    assert restored.status_code == 200
    assert next(item for item in restored.json()["rows"] if item["row_id"] == row["row_id"]) == row


def test_block_corrections_and_reanchoring_preserve_original_evidence(client):
    path, snapshot = upload_and_poll(client, SAMPLE_PDF)
    first, unrelated = snapshot["rows"][:2]
    row_id = first["row_id"]
    row_path = f"{path}/changes/{row_id}"
    edit = {"description": first["description"], "reviewed_excerpt": first["reviewed_excerpt"]}
    confirmed = client.patch(row_path, json=edit | {
        "expected_revision": snapshot["revision"], "review_status": "confirmed",
    }).json()

    block = snapshot["blocks"][0]
    block_path = f"{path}/blocks/{block['block_id']}"
    correction = {"expected_revision": confirmed["revision"], "corrected_text": "🚐 An updated heading."}
    assert client.patch(block_path, json=correction | {"expected_revision": snapshot["revision"]}).status_code == 409
    result = client.patch(block_path, json=correction)
    assert result.status_code == 200, result.text
    corrected = result.json()
    linked = next(row for row in corrected["rows"] if row["row_id"] == row_id)
    assert linked["review_status"] == "needs_review"
    assert linked["reviewed_spans"] == []
    assert linked["original_spans"] == first["original_spans"]
    assert next(row for row in corrected["rows"] if row["row_id"] == unrelated["row_id"]) == unrelated

    anchor = {"block_id": block["block_id"], "text_revision": 1, "start": 2, "end": 12}
    move = edit | {"expected_revision": corrected["revision"], "reviewed_anchor": anchor}
    stale_move = move | {"reviewed_anchor": anchor | {"text_revision": 0}}
    assert client.patch(row_path, json=stale_move).status_code == 409
    assert client.patch(row_path, json=move | {"reviewed_anchor": anchor | {"end": 100}}).status_code == 422
    result = client.patch(row_path, json=move)
    assert result.status_code == 200, result.text
    moved = next(row for row in result.json()["rows"] if row["row_id"] == row_id)
    assert moved["reviewed_spans"] == [anchor]
    assert moved["reviewed_excerpt"] == "An updated"
    assert moved["original_excerpt"] == first["original_excerpt"]

    export = client.get(f"{path}/export.xlsx")
    workbook = load_workbook(BytesIO(export.content))
    assert workbook.sheetnames == ["Camera Changes", "Screenplay", "Script Corrections"]
    assert (block["page"], block["block_id"], block["original_text"], correction["corrected_text"]) in workbook["Script Corrections"].values
    header, *rows = workbook["Camera Changes"].values
    assert any(row[header.index("Reviewed excerpt")] == "An updated" for row in rows)


def test_non_sample_upload_keeps_local_cues_without_a_model(client, tmp_path):
    fixture = tmp_path / "short-scene.pdf"
    pdf = Canvas(str(fixture))
    pdf.drawString(72, 700, "INT.HOTEL - NIGHT")
    pdf.drawString(72, 680, "Mara crosses the lobby.")
    pdf.save()
    _, snapshot = upload_and_poll(client, fixture)
    assert snapshot["status"] == "completed"
    assert snapshot["detection_source"] == "local"
    assert snapshot["rows"]
    assert all(row["cue"] == "explicit" and row["coverage"] for row in snapshot["rows"])
