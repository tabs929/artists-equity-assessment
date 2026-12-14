import asyncio
import os

from fastapi import APIRouter, Request, Response
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from .ingest import validate_pdf_upload
from .ingest_errors import MAX_PDF_BYTES, IngestError
from .jobs import JobService
from .models import WorkspaceJob

SESSION_COOKIE = "artists_equity_session"
MAX_REQUEST_BYTES = MAX_PDF_BYTES + 64 * 1024
NO_STORE = {"Cache-Control": "no-store"}

ERROR_STATUS = {
    "PDF_TOO_LARGE": 413,
    "PDF_INVALID_SIGNATURE": 415,
    "UNSUPPORTED_UPLOAD": 415,
    "UPLOAD_TIMEOUT": 408,
    "UPLOAD_RATE_LIMIT": 429,
    "UPLOAD_QUEUE_FULL": 503,
    "WORKSPACE_LIMIT": 503,
}


def problem(code: str, message: str, status: int) -> JSONResponse:
    headers = NO_STORE | ({"Retry-After": "60"} if status == 429 else {})
    return JSONResponse({"code": code, "message": message}, status_code=status, headers=headers)


def job_not_found() -> JSONResponse:
    return problem("JOB_NOT_FOUND", "This script workspace is unavailable.", 404)


async def read_pdf(request: Request) -> bytes:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type != "multipart/form-data":
        raise IngestError("UNSUPPORTED_UPLOAD", "Upload one PDF as a multipart file.")
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isascii() or not declared.isdecimal():
            raise IngestError("INVALID_UPLOAD", "The upload length is invalid.")
        if len(declared) > 10 or int(declared) > MAX_REQUEST_BYTES:
            raise IngestError("PDF_TOO_LARGE", "Upload a PDF no larger than 10 MiB.")

    body = bytearray()
    try:
        async with asyncio.timeout(15):
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                    raise IngestError("PDF_TOO_LARGE", "Upload a PDF no larger than 10 MiB.")
                body.extend(chunk)
    except ClientDisconnect:
        raise IngestError("INVALID_UPLOAD", "The upload did not finish.") from None
    except TimeoutError:
        raise IngestError("UPLOAD_TIMEOUT", "The upload took too long. Try again.") from None

    buffered_body = bytes(body)
    del body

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


def job_router(service: JobService) -> APIRouter:
    router = APIRouter(prefix="/api/jobs")
    app_origin = os.getenv("APP_ORIGIN")

    def origin_allowed(request: Request) -> bool:
        expected = app_origin or f"{request.url.scheme}://{request.url.netloc}"
        origin = request.headers.get("origin")
        return request.headers.get("sec-fetch-site") != "cross-site" and (
            origin is None or origin == expected
        )

    @router.post("", status_code=202, response_model=WorkspaceJob)
    async def create_job(request: Request) -> Response:
        if not origin_allowed(request):
            return problem("INVALID_ORIGIN", "Upload from this review workspace.", 403)
        try:
            service.reserve_upload(request.client.host if request.client else "")
            try:
                pdf = await read_pdf(request)
                snapshot, owner = service.create_job(pdf)
            finally:
                service.release_upload()
        except IngestError as error:
            return problem(error.code, error.message, ERROR_STATUS.get(error.code, 400))
        response = JSONResponse(snapshot.model_dump(mode="json"), status_code=202, headers=NO_STORE)
        response.set_cookie(
            SESSION_COOKIE, owner, httponly=True, samesite="strict",
            path=f"/api/jobs/{snapshot.job_id}",
            secure=request.url.scheme == "https" or bool(app_origin and app_origin.startswith("https://")),
        )
        return response

    @router.get("/{job_id}", response_model=WorkspaceJob)
    async def get_job(job_id: str, request: Request) -> Response:
        job = service.get_job_for_session(job_id, request.cookies.get(SESSION_COOKIE))
        if job is None:
            return job_not_found()
        return JSONResponse(job.model_dump(mode="json"), headers=NO_STORE)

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
