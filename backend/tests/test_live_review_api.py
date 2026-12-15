import asyncio
import json
from decimal import Decimal
from io import BytesIO
from threading import Event

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from reportlab.pdfgen.canvas import Canvas
from test_jobs import eventually_finished
from test_review_api import upload_and_poll

from app.budget import request_reservation
from app.detection import SAMPLE_PDF, detect_demo
from app.detection_contracts import (
    ProviderFailure,
    UsageSample,
    WindowChange,
    WindowEvidence,
    WindowResult,
)
from app.detection_windows import build_windows
from app.jobs import JobService
from app.live_detection import LiveDetector
from app.main import create_app
from app.openrouter import QWEN4_MODEL, QWEN4_PROVIDER, detection_request_bytes
from app.pdf_worker import extract_blocks
from app.routes import ANALYSIS_COOKIE

ACCESS_CODE = "test-only-review-access-code"
LIVE_HEADERS = {"X-Analyze-Screenplay": "true", "X-Analysis-Access-Code": ACCESS_CODE}
PROSE = SAMPLE_PDF.with_name("prose.pdf")


def live_app(
    tmp_path, monkeypatch, transport, *, access_code=ACCESS_CODE, local_only=False, daily_limit="1.00",
):
    monkeypatch.setenv("DETECTION_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_PRIVACY_CONFIRMED", "true")
    monkeypatch.setenv("LIVE_ANALYSIS_ACCESS_CODE", access_code)
    monkeypatch.setenv("LIVE_ANALYSIS_LOCAL_ONLY", str(local_only).lower())
    monkeypatch.setenv("LIVE_ANALYSIS_SPEND_DB", str(tmp_path / "spend.sqlite3"))
    monkeypatch.setenv("LIVE_ANALYSIS_RUN_LIMIT_USD", "0.30")
    monkeypatch.setenv("LIVE_ANALYSIS_DAILY_LIMIT_USD", daily_limit)
    monkeypatch.delenv("APP_ORIGIN", raising=False)
    monkeypatch.setattr("app.openrouter._send_https", transport)
    monkeypatch.setattr("app.main.scan_with_clamav", lambda data: None)
    monkeypatch.setattr("app.main.parse_pdf", extract_blocks)
    return create_app(tmp_path)


def submit_analysis(client, *, headers=LIVE_HEADERS):
    return client.post(
        "/api/jobs", headers=headers,
        files={"file": (PROSE.name, PROSE.read_bytes(), "application/pdf")},
    )


def empty_completion():
    return 200, json.dumps({
        "choices": [{"finish_reason": "stop", "message": {"content": '{"changes":[]}'}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "cost": 0.0001},
    }).encode()


def test_live_config_does_not_send_text_without_per_upload_opt_in(tmp_path):
    calls = []

    def fake_call(window):
        calls.append(window)
        return WindowResult([], UsageSample(25, 3, Decimal("0.001")))

    service = JobService(
        scanner=lambda data: None, parser=extract_blocks, detector=detect_demo,
        live_detector=LiveDetector(call=fake_call),
    )
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        assert client.get("/api/detection-config").json() == {
            "live_enabled": True, "live_ready": True, "model": QWEN4_MODEL,
        }
        _, extracted = upload_and_poll(client, SAMPLE_PDF.with_name("prose.pdf"))
        assert extracted["detection_source"] == "unavailable"
        assert not calls

        client.headers["X-Analyze-Screenplay"] = "true"
        _, sample = upload_and_poll(client, SAMPLE_PDF)
        assert sample["detection_source"] == "sample"
        assert not calls

        _, live = upload_and_poll(client, SAMPLE_PDF.with_name("prose.pdf"))
        assert live["detection_source"] == "openrouter"
        assert live["status"] == "completed"
        assert live["detection_summary"]["reported_cost_usd"] == "0.001"
        assert live["detection_summary"]["completed_windows"] == len(calls) == 1


def test_live_qwen4_route_requires_private_session_and_access_code(tmp_path, monkeypatch):
    requests = []

    def fake_transport(body, _api_key):
        requests.append(json.loads(body))
        return empty_completion()

    # Legacy settings must not select another model or expose a model picker.
    monkeypatch.setenv("OPENROUTER_COMPARISON_ENABLED", "true")
    monkeypatch.setenv("OPENROUTER_MODEL", "anthropic/claude-sonnet-4.6")
    monkeypatch.setenv("OPENROUTER_PROVIDER", "amazon-bedrock/global")
    app = live_app(tmp_path, monkeypatch, fake_transport)

    with TestClient(app, base_url="https://review.example") as client:
        missing_session = submit_analysis(client)
        assert missing_session.status_code == 409
        assert missing_session.json()["code"] == "ANALYSIS_SESSION_REQUIRED"
        config = client.get("/api/detection-config")
        assert config.json() == {
            "live_enabled": True, "live_ready": True, "model": QWEN4_MODEL, "access_code_required": True,
        }
        assert ANALYSIS_COOKIE in client.cookies
        assert all(value in config.headers["set-cookie"] for value in ("HttpOnly", "SameSite=strict", "Secure"))
        for headers in (
            {"X-Analyze-Screenplay": "true"},
            {**LIVE_HEADERS, "X-Analysis-Access-Code": "incorrect"},
        ):
            denied = submit_analysis(client, headers=headers)
            assert denied.status_code == 403
            assert denied.json()["code"] == "ANALYSIS_ACCESS_REQUIRED"
        unsupported = submit_analysis(client, headers={**LIVE_HEADERS, "X-Detection-Profile": "qwen"})
        assert unsupported.status_code == 422
        assert unsupported.json()["code"] == "INVALID_DETECTION_PROFILE"
        assert requests == []

        client.headers.update(LIVE_HEADERS)
        _, finished = upload_and_poll(client, PROSE)

    [request] = requests
    assert request["model"] == QWEN4_MODEL
    assert request["provider"]["only"] == [QWEN4_PROVIDER]
    assert request["provider"]["zdr"] and not request["provider"]["allow_fallbacks"]
    assert request["temperature"] == 0
    assert request["reasoning"] == {"effort": "none"}
    assert finished["status"] == "completed"


def test_analysis_reuses_jobs_within_session_and_only_refreshes_finished_jobs(tmp_path, monkeypatch):
    started, release = Event(), Event()
    requests = []

    def fake_transport(body, _api_key):
        requests.append(json.loads(body))
        started.set()
        assert release.wait(3)
        return empty_completion()

    app = live_app(tmp_path, monkeypatch, fake_transport)
    with TestClient(app) as client:
        client.get("/api/detection-config")
        first = submit_analysis(client)
        assert first.status_code == 202
        first_id = first.json()["job_id"]
        try:
            assert started.wait(3)
            for headers in (LIVE_HEADERS, {**LIVE_HEADERS, "X-Refresh-Analysis": "true"}):
                duplicate = submit_analysis(client, headers=headers)
                assert duplicate.status_code == 202
                assert duplicate.json()["job_id"] == first_id
                assert duplicate.json()["status"] == "detecting"
        finally:
            release.set()

        finished = eventually_finished(client, first_id)
        assert finished["status"] == "completed"
        duplicate = submit_analysis(client)
        assert duplicate.status_code == 202
        assert duplicate.json() == finished
        assert len(requests) == 1

        refresh = submit_analysis(client, headers={**LIVE_HEADERS, "X-Refresh-Analysis": "true"})
        assert refresh.status_code == 202
        refresh_id = refresh.json()["job_id"]
        assert refresh_id != first_id
        assert eventually_finished(client, refresh_id)["status"] == "completed"
        assert len(requests) == 2


def test_identical_uploads_from_distinct_sessions_remain_isolated(tmp_path, monkeypatch):
    requests = []

    def fake_transport(body, _api_key):
        requests.append(json.loads(body))
        return empty_completion()

    app = live_app(tmp_path, monkeypatch, fake_transport)
    with TestClient(app) as client:
        client.get("/api/detection-config")
        first_session = client.cookies[ANALYSIS_COOKIE]
        first = submit_analysis(client)
        assert first.status_code == 202
        first_id = first.json()["job_id"]
        assert eventually_finished(client, first_id)["status"] == "completed"
        first_cookies = list(client.cookies.jar)

        # Use a fresh browser cookie jar without restarting the application's job store.
        client.cookies.clear()
        client.get("/api/detection-config")
        assert client.cookies[ANALYSIS_COOKIE] != first_session
        second = submit_analysis(client)
        assert second.status_code == 202
        second_id = second.json()["job_id"]
        assert first_id != second_id
        assert eventually_finished(client, second_id)["status"] == "completed"
        assert client.get(f"/api/jobs/{first_id}").status_code == 404
        client.cookies.clear()
        for cookie in first_cookies:
            client.cookies.jar.set_cookie(cookie)
        assert client.get(f"/api/jobs/{second_id}").status_code == 404
        assert client.get(f"/api/jobs/{first_id}").status_code == 200
        assert len(requests) == 2


def test_public_live_app_without_access_code_leaves_sample_available(tmp_path, monkeypatch):
    def unexpected_transport(*_):
        raise AssertionError("An unauthenticated request must not reach the provider.")

    app = live_app(tmp_path, monkeypatch, unexpected_transport, access_code="")
    with TestClient(app, base_url="https://review.example") as client:
        assert not client.get("/api/detection-config").json()["live_ready"]
        assert ANALYSIS_COOKIE not in client.cookies
        assert submit_analysis(client).status_code == 403
        response = client.post("/api/jobs/sample")
        assert response.status_code == 202
        sample = eventually_finished(client, response.json()["job_id"])
        assert sample["detection_source"] == "sample"


def test_hosted_sample_only_processes_the_bundled_pdf(tmp_path, monkeypatch):
    scanned = []
    monkeypatch.setenv("APP_ORIGIN", "https://review.example")
    monkeypatch.setenv("DETECTION_PROVIDER", "mock")
    monkeypatch.setenv("LIVE_ANALYSIS_ACCESS_CODE", ACCESS_CODE)
    monkeypatch.setattr("app.main.scan_with_clamav", scanned.append)
    monkeypatch.setattr("app.main.parse_pdf", extract_blocks)
    with TestClient(create_app(tmp_path), base_url="https://review.example") as client:
        assert submit_analysis(client, headers={}).status_code == 403
        assert submit_analysis(client, headers={"X-Analysis-Access-Code": "incorrect"}).status_code == 403
        assert scanned == []
        response = client.post(
            "/api/jobs/sample", headers={"X-Analyze-Screenplay": "true"},
            files={"file": (PROSE.name, PROSE.read_bytes(), "application/pdf")},
        )
        assert response.status_code == 202
        assert eventually_finished(client, response.json()["job_id"])["detection_source"] == "sample"
        assert scanned == [SAMPLE_PDF.read_bytes()]
        response = submit_analysis(client, headers={"X-Analysis-Access-Code": ACCESS_CODE})
        assert response.status_code == 202
        assert eventually_finished(client, response.json()["job_id"])["status"] == "completed"
        assert scanned[-1] == PROSE.read_bytes()


def test_explicit_local_only_mode_accepts_loopback_and_rejects_remote_connections(tmp_path, monkeypatch):
    requests = []

    def fake_transport(body, _api_key):
        requests.append(json.loads(body))
        return empty_completion()

    app = live_app(tmp_path, monkeypatch, fake_transport, access_code="", local_only=True)
    headers = {"X-Analyze-Screenplay": "true"}
    with TestClient(app, client=("203.0.113.7", 50000), base_url="https://review.example") as remote:
        assert not remote.get("/api/detection-config").json()["live_ready"]
        assert submit_analysis(remote, headers=headers).status_code == 403
        assert requests == []
    with TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1") as local:
        assert local.get("/api/detection-config").json()["live_ready"]
        response = submit_analysis(local, headers=headers)
        assert response.status_code == 202
        assert eventually_finished(local, response.json()["job_id"])["status"] == "completed"
    assert len(requests) == 1


def test_unknown_provider_usage_still_uses_daily_allowance_after_app_restart(tmp_path, monkeypatch):
    [window] = build_windows(extract_blocks(PROSE.read_bytes()), pack_short_scenes=True)
    reservation = request_reservation(detection_request_bytes(window))
    daily_limit = str(reservation + Decimal("0.00000001"))
    requests = []

    def fake_transport(body, _api_key):
        requests.append(body)
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": '{"changes":[]}'}}],
        }).encode()

    with TestClient(live_app(tmp_path, monkeypatch, fake_transport, daily_limit=daily_limit)) as client:
        client.get("/api/detection-config")
        client.headers.update(LIVE_HEADERS)
        _, first = upload_and_poll(client, PROSE)
        assert first["status"] == "completed"
        summary = first["detection_summary"]
        assert summary["reported_cost_usd"] is None
        assert Decimal(summary["accounted_cost_usd"]) == reservation
        assert summary["unreported_attempts"] == 1

    with TestClient(live_app(tmp_path, monkeypatch, fake_transport, daily_limit=daily_limit)) as client:
        client.get("/api/detection-config")
        client.headers.update(LIVE_HEADERS)
        _, second = upload_and_poll(client, PROSE)
        assert second["status"] == "partial"
        assert second["error_code"] == "DETECTION_DAILY_BUDGET_EXCEEDED"
        assert second["detection_summary"]["skipped_windows"] == 1
        assert second["blocks"]
    assert len(requests) == 1


def test_analyze_pdf_recovers_bad_quotes_through_page_164_and_exports(tmp_path, monkeypatch):
    pages = 164
    fixture = tmp_path / "long-screenplay.pdf"
    pdf = Canvas(str(fixture), pagesize=(612, 792))
    for page in range(1, pages + 1):
        pdf.drawString(72, 720, f"INT. STUDIO {page} - DAY")
        pdf.drawString(72, 684, f"A porter enters studio {page}.")
        pdf.showPage()
    pdf.save()

    analyzed_pages = set()
    pages_with_bad_quotes = {21, 90, 164}
    recovered_pages = set()

    def fake_transport(body, _api_key):
        request = json.loads(body)
        assert request["model"] == QWEN4_MODEL
        segments = json.loads(request["messages"][-1]["content"])["primary"]
        action = [segment for segment in segments if segment["text"].startswith("A porter enters")]
        action_pages = {segment["page"] for segment in action}
        analyzed_pages.update(action_pages)
        recovering = "This is a recovery pass" in request["messages"][0]["content"]
        if recovering:
            recovered_pages.update(action_pages & pages_with_bad_quotes)
        changes = [
            {
                "type": "subject_change",
                "detail": "The porter enters the studio.",
                "evidence": [{
                    "block_id": segment["block_id"],
                    "quote": (
                        "This quote is missing from the script."
                        if not recovering and segment["page"] in pages_with_bad_quotes
                        else segment["text"]
                    ),
                }],
            }
            for segment in action
        ]
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"changes": changes})}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "cost": 0.00015},
        }).encode()

    with TestClient(live_app(tmp_path, monkeypatch, fake_transport)) as client:
        client.get("/api/detection-config")
        client.headers.update(LIVE_HEADERS)
        path, job = upload_and_poll(client, fixture)
        assert job["status"] == "completed", job.get("error_summary")
        summary = job["detection_summary"]
        assert summary["total_windows"] == summary["completed_windows"]
        assert summary["unreviewed_pages"] == []
        assert summary["skipped_windows"] == 0
        assert Decimal("0") < Decimal(summary["reported_cost_usd"]) <= Decimal("0.30")
        assert sorted(analyzed_pages) == list(range(1, pages + 1))
        assert recovered_pages == pages_with_bad_quotes
        assert summary["rejected_changes"] == len(pages_with_bad_quotes)
        assert summary["retries"] > 0
        assert any(
            row["original_excerpt"] == "A porter enters studio 164." and row["cue"] == "inferred"
            for row in job["rows"]
        )

        response = client.get(f"{path}/export.xlsx")
        assert response.status_code == 200
        sheet = load_workbook(BytesIO(response.content))["Camera Changes"]
        assert sheet.max_row == len(job["rows"]) + 1
        assert any(row[1] == "164" and "A porter enters studio 164." in (row[4] or "")
                   for row in sheet.iter_rows(min_row=2, values_only=True))


def test_partial_analysis_keeps_verified_rows_in_app_and_export(tmp_path):
    def fake_call(window):
        segment = window.primary[0]
        payload = {
            "category": "focus_change",
            "cue": "inferred",
            "description": "The morning light becomes the focus.",
            "subject": None, "from_location": None, "to_location": None, "time_cue": None,
        }
        return WindowResult(
            [
                WindowChange(
                    evidence=[WindowEvidence(block_id=segment.ref, quote="Morning light fills the parked van.")],
                    **payload,
                ),
                WindowChange(evidence=[WindowEvidence(block_id=segment.ref, quote="Fabricated.")], **payload),
            ],
            UsageSample(),
        )

    service = JobService(
        scanner=lambda data: None, parser=extract_blocks, detector=detect_demo,
        live_detector=LiveDetector(call=fake_call),
    )
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        client.headers["X-Analyze-Screenplay"] = "true"
        path, job = upload_and_poll(client, SAMPLE_PDF.with_name("prose.pdf"))
        assert job["status"] == "partial"
        assert job["detection_summary"]["rejected_changes"] > 1
        assert job["rows"][0]["original_excerpt"] == "Morning light fills the parked van."
        response = client.get(f"{path}/export.xlsx")
        assert response.status_code == 200
        workbook = load_workbook(BytesIO(response.content))
        assert workbook.sheetnames == ["Camera Changes"]
        header, *rows = workbook.active.values
        assert len(rows) == len(job["rows"])
        assert "Morning light fills the parked van." in rows[0][header.index("Complete Excerpt")]
        assert job["detection_summary"]["unreviewed_pages"] == [1, 2]


def test_clearing_a_running_live_job_prevents_another_paid_attempt(tmp_path):
    started, release = Event(), Event()
    attempts = []

    def fake_call(window):
        attempts.append(window.index)
        started.set()
        assert release.wait(3)
        raise ProviderFailure("OPENROUTER_RATE_LIMIT", retryable=True)

    service = JobService(
        scanner=lambda data: None, parser=extract_blocks, detector=detect_demo,
        live_detector=LiveDetector(call=fake_call, retry_delay=0),
    )
    with TestClient(create_app(tmp_path, job_service=service)) as client:
        fixture = SAMPLE_PDF.with_name("prose.pdf")
        response = client.post(
            "/api/jobs",
            files={"file": (fixture.name, fixture.read_bytes(), "application/pdf")},
            headers={"X-Analyze-Screenplay": "true"},
        )
        assert response.status_code == 202
        path = "/api/jobs/" + response.json()["job_id"]
        try:
            assert started.wait(3)
            assert client.delete(path).status_code == 204
        finally:
            release.set()

        async def drain():
            await asyncio.wait_for(asyncio.gather(*tuple(service._tasks.values())), timeout=3)

        client.portal.call(drain)
        assert attempts == [0]
        assert client.get(path).status_code == 404
