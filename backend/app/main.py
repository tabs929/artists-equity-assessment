import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .detection import SAMPLE_PDF, detect_demo
from .ingest import scan_with_clamav
from .jobs import JobService
from .live_detection import make_live_detector
from .parser_transport import parse_pdf
from .routes import (
    NO_STORE,
    LiveAccess,
    analysis_session,
    job_router,
    problem,
    set_analysis_session,
)

FRONTEND_BUILD = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def create_app(
    frontend_dir: Path, *, job_service: JobService | None = None, live_access: LiveAccess | None = None,
) -> FastAPI:
    app_origin = os.getenv("APP_ORIGIN")
    if job_service is None:
        mode = os.getenv("DETECTION_PROVIDER", "mock")
        if mode not in {"mock", "openrouter"}:
            raise ValueError("DETECTION_PROVIDER must be mock or openrouter.")
        if live_access is None and (mode == "openrouter" or (app_origin or "").startswith("https://")):
            live_access = LiveAccess.from_env()
        service = JobService(
            scanner=scan_with_clamav, parser=parse_pdf, detector=detect_demo,
            live_detector=make_live_detector() if mode == "openrouter" else None,
            idle_seconds=int(os.getenv("WORKSPACE_IDLE_SECONDS", "3600")),
        )
    else:
        service = job_service

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        sweeper = asyncio.create_task(service.sweep())
        try:
            yield
        finally:
            sweeper.cancel()
            await asyncio.gather(sweeper, return_exceptions=True)
            await service.close()

    app = FastAPI(title="Artists Equity", lifespan=lifespan)
    app.include_router(job_router(service, live_access))

    @app.get("/api/detection-config")
    def detection_config(request: Request) -> JSONResponse:
        config = service.detection_config()
        if live_access is not None:
            if live_access.code:
                config["access_code_required"] = True
            elif not live_access.local_allowed(request, app_origin):
                config["live_ready"] = False
        response = JSONResponse(config, headers=NO_STORE)
        if config["live_ready"] and analysis_session(request) is None:
            secure = request.url.scheme == "https" or bool(app_origin and app_origin.startswith("https://"))
            set_analysis_session(response, secure=secure)
        return response

    @app.get("/api/sample.pdf", response_class=FileResponse)
    def sample_script():
        if not SAMPLE_PDF.is_file():
            return problem("SAMPLE_UNAVAILABLE", "The sample screenplay is unavailable.", 404)
        return FileResponse(SAMPLE_PDF, media_type="application/pdf", filename="screenplay.pdf")

    @app.get("/api/health")
    @app.get("/healthz")
    def health() -> dict[str, Literal["ok"]]:
        return {"status": "ok"}

    if (frontend_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")

    return app


app = create_app(FRONTEND_BUILD)
