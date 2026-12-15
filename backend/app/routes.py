import asyncio
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from pydantic import ValidationError
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from .detection import SAMPLE_PDF
from .ingest import validate_pdf_upload
from .ingest_errors import MAX_PDF_BYTES, IngestError
from .jobs import REVIEWABLE_STATUSES, JobService, ReviewConflict
from .models import ReviewAdd, ReviewBlockEdit, ReviewEdit, ReviewRevision, WorkspaceJob
from .workbook import build_workbook

SESSION_COOKIE = "artists_equity_session"
ANALYSIS_COOKIE = "artists_equity_analysis"
_ANALYSIS_SESSION = re.compile(r"[A-Za-z0-9_-]{43}")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
MAX_REQUEST_BYTES = MAX_PDF_BYTES + 64 * 1024
MAX_EDIT_BYTES = 64 * 1024
NO_STORE = {"Cache-Control": "no-store"}

ERROR_STATUS = {
    "BLOCK_NOT_FOUND": 404,
    "PDF_TOO_LARGE": 413,
    "EDIT_TOO_LARGE": 413,
    "PDF_INVALID_SIGNATURE": 415,
    "UNSUPPORTED_UPLOAD": 415,
    "UPLOAD_TIMEOUT": 408,
    "UPLOAD_RATE_LIMIT": 429,
    "UPLOAD_QUEUE_FULL": 503,
    "WORKSPACE_LIMIT": 503,
}


@dataclass(frozen=True)
class LiveAccess:
    code: bytes = b""
    local_only: bool = False

    @classmethod
    def from_env(cls) -> "LiveAccess":
        code = os.getenv("LIVE_ANALYSIS_ACCESS_CODE", "").strip().encode()
        if code and not re.fullmatch(rb"[!-~]{24,256}", code):
            raise ValueError("LIVE_ANALYSIS_ACCESS_CODE must use 24 to 256 printable ASCII characters without spaces.")
        local_only = os.getenv("LIVE_ANALYSIS_LOCAL_ONLY", "").strip().lower() == "true"
        return cls(code, local_only)

    def local_allowed(self, request: Request, app_origin: str | None) -> bool:
        return (
            self.local_only and request.client is not None and request.client.host in _LOCAL_HOSTS
            and request.url.hostname in _LOCAL_HOSTS
            and (not app_origin or urlsplit(app_origin).hostname in _LOCAL_HOSTS)
        )

    def permits(self, request: Request, app_origin: str | None) -> bool:
        if not self.code:
            return self.local_allowed(request, app_origin)
        supplied = request.headers.get("x-analysis-access-code", "").encode()
        return len(supplied) <= 256 and compare_digest(supplied, self.code)


def analysis_session(request: Request) -> str | None:
    token = request.cookies.get(ANALYSIS_COOKIE, "")
    return token if _ANALYSIS_SESSION.fullmatch(token) else None


def set_analysis_session(response: Response, *, secure: bool) -> None:
    response.set_cookie(ANALYSIS_COOKIE, token_urlsafe(32), path="/api", secure=secure, httponly=True, samesite="strict")


def problem(code: str, message: str, status: int) -> JSONResponse:
    headers = NO_STORE | ({"Retry-After": "60"} if status == 429 else {})
    return JSONResponse({"code": code, "message": message}, status_code=status, headers=headers)


def job_not_found() -> JSONResponse:
    return problem("JOB_NOT_FOUND", "This script workspace is unavailable.", 404)


async def read_bounded_body(request: Request, limit: int, too_large: IngestError) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isascii() or not declared.isdecimal():
            raise IngestError("INVALID_UPLOAD", "The upload length is invalid.")
        if len(declared) > 10 or int(declared) > limit:
            raise too_large

    body = bytearray()
    try:
        async with asyncio.timeout(15):
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    raise too_large
                body.extend(chunk)
    except ClientDisconnect:
        raise IngestError("INVALID_UPLOAD", "The upload did not finish.") from None
    except TimeoutError:
        raise IngestError("UPLOAD_TIMEOUT", "The upload took too long. Try again.") from None

    return bytes(body)


def media_type(request: Request) -> str:
    return request.headers.get("content-type", "").partition(";")[0].strip().lower()


async def read_pdf(request: Request) -> bytes:
    if media_type(request) != "multipart/form-data":
        raise IngestError("UNSUPPORTED_UPLOAD", "Upload one PDF as a multipart file.")
    buffered_body = await read_bounded_body(
        request, MAX_REQUEST_BYTES, IngestError("PDF_TOO_LARGE", "Upload a PDF no larger than 10 MiB.")
    )

    async def receive():
        return {"type": "http.request", "body": buffered_body, "more_body": False}

    # The transport is bounded above before the multipart decoder sees any bytes.
    bounded_request = Request(request.scope, receive=receive)
    try:
        async with bounded_request.form(max_files=1, max_fields=0) as form:
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                raise IngestError("INVALID_UPLOAD", "Upload one PDF in the file field.")
            pdf = await upload.read(MAX_PDF_BYTES + 1)
    except (StarletteHTTPException, MultipartParseError):
        raise IngestError("INVALID_UPLOAD", "Upload one PDF in the file field.") from None
    validate_pdf_upload(pdf)
    return pdf


async def read_review[Edit: ReviewRevision](request: Request, schema: type[Edit]) -> Edit:
    if media_type(request) != "application/json":
        raise IngestError("UNSUPPORTED_EDIT", "Send changes as JSON.")
    body = await read_bounded_body(
        request, MAX_EDIT_BYTES, IngestError("EDIT_TOO_LARGE", "The edit is too large.")
    )
    return schema.model_validate_json(body)


def job_router(service: JobService, access: LiveAccess | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/jobs")
    app_origin = os.getenv("APP_ORIGIN")

    def origin_allowed(request: Request) -> bool:
        expected = app_origin or f"{request.url.scheme}://{request.url.netloc}"
        origin = request.headers.get("origin")
        return request.headers.get("sec-fetch-site") != "cross-site" and (
            origin is None or origin == expected
        )

    async def start_job(request: Request, *, sample: bool) -> Response:
        if not origin_allowed(request):
            return problem("INVALID_ORIGIN", "Upload from this review workspace.", 403)
        try:
            service.reserve_upload(request.client.host if request.client else "")
            try:
                live = not sample and request.headers.get("x-analyze-screenplay") == "true"
                session = analysis_session(request)
                if live and "x-detection-profile" in request.headers:
                    return problem(
                        "INVALID_DETECTION_PROFILE",
                        "Qwen4 is the only available model. Reload the app and try again.",
                        422,
                    )
                if not sample and access is not None:
                    if not access.permits(request, app_origin):
                        return problem(
                            "ANALYSIS_ACCESS_REQUIRED",
                            "Enter the live-analysis access code, or try the sample.",
                            403,
                        )
                    if live and session is None:
                        return problem(
                            "ANALYSIS_SESSION_REQUIRED",
                            "Reload the app to start a private analysis session.",
                            409,
                        )
                if sample:
                    try:
                        pdf = SAMPLE_PDF.read_bytes()
                    except FileNotFoundError:
                        return problem("SAMPLE_UNAVAILABLE", "The sample screenplay is unavailable.", 404)
                else:
                    pdf = await read_pdf(request)
                snapshot, owner = service.create_job(
                    pdf,
                    analyze_live=live,
                    analysis_session=session,
                    force_analysis=request.headers.get("x-refresh-analysis") == "true",
                )
            finally:
                service.release_upload()
        except IngestError as error:
            return problem(error.code, error.message, ERROR_STATUS.get(error.code, 400))
        response = JSONResponse(snapshot.model_dump(mode="json"), status_code=202, headers=NO_STORE)
        response.set_cookie(
            SESSION_COOKIE,
            owner,
            httponly=True,
            samesite="strict",
            path=f"/api/jobs/{snapshot.job_id}",
            secure=request.url.scheme == "https" or bool(app_origin and app_origin.startswith("https://")),
        )
        return response

    @router.post("", status_code=202, response_model=WorkspaceJob)
    async def create_job(request: Request) -> Response:
        return await start_job(request, sample=False)

    @router.post("/sample", status_code=202, response_model=WorkspaceJob)
    async def create_sample_job(request: Request) -> Response:
        return await start_job(request, sample=True)

    @router.get("/{job_id}", response_model=WorkspaceJob)
    async def get_job(job_id: str, request: Request) -> Response:
        job = service.get_job_for_session(job_id, request.cookies.get(SESSION_COOKIE))
        if job is None:
            return job_not_found()
        return JSONResponse(job.model_dump(mode="json"), headers=NO_STORE)

    async def mutate_review[Edit: ReviewRevision](
        job_id: str, request: Request, schema: type[Edit],
        apply: Callable[[str | None, Edit], WorkspaceJob | None],
    ) -> Response:
        if not origin_allowed(request):
            return problem("INVALID_ORIGIN", "Make changes from this review workspace.", 403)
        owner = request.cookies.get(SESSION_COOKIE)
        if service.get_job_for_session(job_id, owner) is None:
            return job_not_found()
        try:
            edit = await read_review(request, schema)
            updated = apply(owner, edit)
        except IngestError as error:
            if error.code == "UNSUPPORTED_EDIT":
                return problem("INVALID_EDIT", error.message, 415)
            return problem(error.code, error.message, ERROR_STATUS.get(error.code, 422))
        except ValidationError:
            return problem(
                "INVALID_EDIT", "Check the supplied review fields and text lengths.", 422
            )
        except ReviewConflict as error:
            return problem("EDIT_CONFLICT", str(error), 409)
        if updated is None:
            return problem("CHANGE_NOT_FOUND", "This camera change is unavailable.", 404)
        return JSONResponse(updated.model_dump(mode="json"), headers=NO_STORE)

    @router.patch("/{job_id}/changes/{row_id}", response_model=WorkspaceJob)
    async def patch_change(job_id: str, row_id: str, request: Request) -> Response:
        return await mutate_review(
            job_id, request, ReviewEdit, lambda owner, edit: service.patch_change(job_id, owner, row_id, edit)
        )

    @router.patch("/{job_id}/blocks/{block_id}", response_model=WorkspaceJob)
    async def patch_block(job_id: str, block_id: str, request: Request) -> Response:
        return await mutate_review(
            job_id, request, ReviewBlockEdit, lambda owner, edit: service.patch_block(job_id, owner, block_id, edit)
        )

    @router.post("/{job_id}/changes", response_model=WorkspaceJob)
    async def add_change(job_id: str, request: Request) -> Response:
        return await mutate_review(
            job_id, request, ReviewAdd, lambda owner, edit: service.add_change(job_id, owner, edit)
        )

    @router.delete("/{job_id}/changes/{row_id}", response_model=WorkspaceJob)
    async def remove_change(job_id: str, row_id: str, request: Request) -> Response:
        return await mutate_review(
            job_id, request, ReviewRevision,
            lambda owner, edit: service.remove_change(job_id, owner, row_id, edit.expected_revision),
        )

    @router.post("/{job_id}/changes/{row_id}/restore", response_model=WorkspaceJob)
    async def restore_change(job_id: str, row_id: str, request: Request) -> Response:
        return await mutate_review(
            job_id, request, ReviewRevision,
            lambda owner, edit: service.restore_change(job_id, owner, row_id, edit.expected_revision),
        )

    @router.get("/{job_id}/export.xlsx")
    async def export_job(job_id: str, request: Request) -> Response:
        job = service.get_job_for_session(job_id, request.cookies.get(SESSION_COOKIE))
        if job is None:
            return job_not_found()
        if job.status not in REVIEWABLE_STATUSES:
            return problem("JOB_NOT_READY", "Wait for the script to finish processing.", 409)
        workbook = await asyncio.to_thread(build_workbook, job)
        return Response(
            workbook,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=NO_STORE | {"Content-Disposition": 'attachment; filename="screenplay.xlsx"'},
        )

    @router.delete("/{job_id}", status_code=204)
    async def clear_job(job_id: str, request: Request) -> Response:
        if not origin_allowed(request):
            return problem("INVALID_ORIGIN", "Clear the script from this review workspace.", 403)
        if not service.clear_job(job_id, request.cookies.get(SESSION_COOKIE)):
            return job_not_found()
        response = Response(status_code=204, headers=NO_STORE)
        response.delete_cookie(SESSION_COOKIE, path=f"/api/jobs/{job_id}")
        return response

    return router
