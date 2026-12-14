import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .detection import SAMPLE_PDF, detect_demo
from .ingest import scan_with_clamav
from .jobs import JobService
from .parser_transport import parse_pdf
from .routes import job_router, problem

FRONTEND_BUILD = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def create_app(frontend_dir: Path, *, job_service: JobService | None = None) -> FastAPI:
    service = job_service or JobService(
        scanner=scan_with_clamav,
        parser=parse_pdf,
        detector=detect_demo,
        idle_seconds=int(os.getenv("WORKSPACE_IDLE_SECONDS", "3600")),
    )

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
    app.include_router(job_router(service))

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
