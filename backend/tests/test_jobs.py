import asyncio
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from app.detection_contracts import UsageSample, WindowResult
from app.ingest_errors import MAX_PDF_BYTES, IngestError
from app.jobs import JobService
from app.live_detection import LiveDetector
from app.main import create_app
from app.models import SourceBlock

PDF = (Path(__file__).parent / "fixtures/synthetic/screenplay.pdf").read_bytes()


def upload(client, content=PDF, name="screenplay.pdf", content_type="application/pdf"):
    return client.post("/api/jobs", files={"file": (name, content, content_type)})


def status(client, job_id):
    return client.get(f"/api/jobs/{job_id}")


def eventually_finished(client, job_id):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        response = status(client, job_id)
        assert response.status_code == 200
        job = response.json()
        if job["status"] in {"completed", "partial", "failed"}:
            return job
        sleep(0.01)
    pytest.fail("Upload job did not finish.")


def test_upload_scans_before_parsing_and_is_accessible_only_with_its_session(tmp_path):
    phases = []

    def scan(data):
        assert data == PDF
        phases.append("scan")

    def parse(data):
        assert data == PDF
        assert phases == ["scan"]
        phases.append("parse")
        return [SourceBlock(block_id="p1-b1", order=0, page=1, original_text="ROOFTOP")]

    service = JobService(scanner=scan, parser=parse)
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        response = upload(client)
        assert response.status_code == 202
        assert response.headers["cache-control"] == "no-store"
        assert "HttpOnly" in response.headers["set-cookie"]
        assert "SameSite=strict" in response.headers["set-cookie"]
        job_id = response.json()["job_id"]

        other = TestClient(client.app)
        assert status(other, job_id).status_code == 404
        assert other.delete(f"/api/jobs/{job_id}").status_code == 404
        job = eventually_finished(client, job_id)
        assert (job["status"], job["completed"], job["total"]) == ("completed", 2, 2)
        assert job["blocks"][0]["original_text"] == "ROOFTOP"
        assert job["rows"] == []
        assert phases == ["scan", "parse"]

        refreshed = TestClient(client.app, cookies=dict(client.cookies))
        assert status(refreshed, job_id).json() == job
        assert client.delete(f"/api/jobs/{job_id}").status_code == 204
        assert status(client, job_id).status_code == 404


@pytest.mark.parametrize(
    ("code", "page", "scanner_failure"),
    [
        ("SCANNER_UNAVAILABLE", None, True),
        ("MALWARE_DETECTED", None, True),
        ("PDF_CONTAINS_IMAGES", 2, False),
        ("PDF_HAS_NO_TEXT", 1, False),
    ],
)
def test_failure_is_reported_without_results(tmp_path, code, page, scanner_failure):
    phases = []

    def scan(data):
        phases.append("scan")
        if scanner_failure:
            raise IngestError(code, "Upload could not be processed.", page=page)

    def parse(data):
        phases.append("parse")
        raise IngestError(code, "Upload could not be processed.", page=page)

    service = JobService(scanner=scan, parser=parse)
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        job_id = upload(client).json()["job_id"]
        job = eventually_finished(client, job_id)
        assert job["status"] == "failed"
        assert (job["error_code"], job["error_page"]) == (code, page)
        assert job["failed"] == 1
        assert job["blocks"] == job["rows"] == []
        assert phases == (["scan"] if scanner_failure else ["scan", "parse"])


def test_invalid_foreign_and_oversized_uploads_never_reach_scanner(tmp_path):
    def unexpected(data):
        pytest.fail("Rejected input reached the job pipeline.")

    service = JobService(scanner=unexpected, parser=unexpected)
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        assert upload(client, b"\x89PNG\r\n\x1a\n", "image.png", "image/png").status_code == 415
        assert upload(client, b"%PDF-1.7\n" + b" " * MAX_PDF_BYTES).status_code == 413
        response = client.post(
            "/api/jobs", files={"file": ("screenplay.pdf", PDF)},
            headers={"Origin": "https://unrelated.example"},
        )
        assert response.status_code == 403
        response = client.post(
            "/api/jobs", files=[("file", ("first.pdf", PDF)), ("file", ("second.pdf", PDF))]
        )
        assert response.status_code == 400


def test_two_uploads_started_without_cookies_remain_accessible(tmp_path):
    service = JobService(scanner=lambda data: None, parser=lambda data: [])
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        first = upload(client)
        client.cookies.clear()
        second = upload(client)

        for cookie in first.cookies.jar:
            client.cookies.jar.set_cookie(cookie)
        assert status(client, first.json()["job_id"]).status_code == 200
        assert status(client, second.json()["job_id"]).status_code == 200


def test_oversized_stream_without_content_length_never_reaches_multipart(tmp_path):
    def unexpected(data):
        pytest.fail("Rejected input reached the scanner.")

    def chunks():
        small_chunk = b"x" * (1024 * 1024)
        for _ in range(11):
            yield small_chunk

    service = JobService(scanner=unexpected, parser=unexpected)
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        response = client.post(
            "/api/jobs", content=chunks(),
            headers={"Content-Type": "multipart/form-data; boundary=example"},
        )
        assert response.status_code == 413


def test_queue_and_upload_rate_limits(tmp_path):
    started, release = Event(), Event()

    def scan(data):
        started.set()
        release.wait(3)

    service = JobService(scanner=scan, parser=lambda data: [])
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        try:
            accepted = [upload(client) for _ in range(4)]
            assert [response.status_code for response in accepted] == [202] * 4
            assert started.wait(3)
            assert upload(client).json()["code"] == "UPLOAD_QUEUE_FULL"
        finally:
            release.set()
        for response in accepted:
            eventually_finished(client, response.json()["job_id"])

        # The rejected queue-full upload also consumes one attempt in the minute.
        assert upload(client).status_code == 202
        limited = upload(client)
        assert limited.status_code == 429
        assert limited.headers["retry-after"] == "60"


def test_clearing_in_flight_job_prevents_late_parser_result(tmp_path):
    started, release, parsed = Event(), Event(), Event()

    def parse(data):
        started.set()
        if not release.wait(3):
            raise RuntimeError("Test did not unblock parser.")
        parsed.set()
        return [SourceBlock(block_id="p1-b1", order=0, page=1, original_text="ROOFTOP")]

    service = JobService(scanner=lambda data: None, parser=parse)
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        job_id = upload(client).json()["job_id"]
        try:
            assert started.wait(3)
            assert status(client, job_id).json()["status"] == "extracting"
            assert client.delete(f"/api/jobs/{job_id}").status_code == 204
        finally:
            release.set()
        assert parsed.wait(3)
        assert status(client, job_id).status_code == 404


def test_expired_workspace_is_removed_even_when_parser_returns(tmp_path):
    now = [0.0]
    started, release = Event(), Event()

    def parse(data):
        started.set()
        release.wait(3)
        return []

    service = JobService(scanner=lambda data: None, parser=parse, idle_seconds=5, clock=lambda: now[0])
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        job_id = upload(client).json()["job_id"]
        try:
            assert started.wait(3)
            now[0] = 6.0
            assert status(client, job_id).status_code == 404
        finally:
            release.set()
        assert status(client, job_id).status_code == 404



def test_analyzing_workspace_expires_only_after_analysis_finishes(tmp_path):
    now = [0.0]
    started, release = Event(), Event()

    def call(window):
        started.set()
        assert release.wait(3)
        return WindowResult([], UsageSample())

    service = JobService(
        scanner=lambda data: None,
        parser=lambda data: [SourceBlock(block_id="p1-b1", order=0, page=1, original_text="A porter enters.")],
        live_detector=LiveDetector(call=call),
        idle_seconds=5,
        clock=lambda: now[0],
    )
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        client.headers["X-Analyze-Screenplay"] = "true"
        job_id = upload(client).json()["job_id"]
        try:
            assert started.wait(3)
            now[0] = 600.0
        finally:
            release.set()

        async def drain():
            await asyncio.wait_for(asyncio.gather(*tuple(service._tasks.values())), timeout=3)

        client.portal.call(drain)
        now[0] = 604.0
        assert status(client, job_id).json()["status"] == "completed"
        now[0] = 610.0
        assert status(client, job_id).status_code == 404
