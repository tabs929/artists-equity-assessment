from io import BytesIO
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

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


def test_sample_review_saves_edits_and_exports_original_evidence(client):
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
    assert export.headers["content-disposition"] == 'attachment; filename="camera-changes.xlsx"'
    sheet = load_workbook(BytesIO(export.content))["Camera Changes"]
    values = dict(zip((cell.value for cell in sheet[1]), sheet[2], strict=True))
    assert values["Original excerpt"].value == row["original_excerpt"]
    assert values["Description"].value == "Reviewed opening"
    assert values["Reviewed excerpt"].value == "=1+1"
    assert values["Reviewed excerpt"].data_type == "s"

    assert client.delete(path).status_code == 204
    assert client.get(export_path).status_code == 404


def test_other_pdf_is_extracted_without_mock_changes(client):
    _, snapshot = upload_and_poll(client, SAMPLE_PDF.with_name("prose.pdf"))
    assert snapshot["status"] == "completed"
    assert snapshot["detection_source"] == "unavailable"
    assert snapshot["blocks"]
    assert snapshot["rows"] == []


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
