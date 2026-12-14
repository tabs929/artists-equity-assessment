import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic

from .detection import resolve_evidence
from .ingest import validate_and_scan
from .ingest_errors import IngestError
from .models import Candidate, ReviewEdit, SourceBlock, WorkspaceJob

MAX_PENDING = 4
MAX_STORED = 16
RATE_WINDOW_SECONDS = 60
MAX_UPLOADS_PER_WINDOW = 6
MAX_RATE_CLIENTS = 512
REVIEWABLE_STATUSES = {"completed", "partial"}


class ReviewConflict(Exception):
    """The job changed, or results are not ready to edit."""


@dataclass
class StoredJob:
    owner: str
    snapshot: WorkspaceJob
    last_used: float


class JobService:
    """One event-loop-owned workspace store and a bounded queue."""

    def __init__(
        self,
        *,
        scanner: Callable[[bytes], None],
        parser: Callable[[bytes], list[SourceBlock]],
        detector: Callable[[str, list[SourceBlock]], list[Candidate] | None] | None = None,
        idle_seconds: float = 3600,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if idle_seconds <= 0:
            raise ValueError("Workspace idle expiry must be positive.")
        self._scanner = scanner
        self._parser = parser
        self._detector = detector
        self._idle_seconds = idle_seconds
        self._clock = clock
        self._jobs: dict[str, StoredJob] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._uploading = 0
        self._worker = asyncio.Semaphore(1)
        self._attempts: dict[str, deque[float]] = {}

    def reserve_upload(self, client: str) -> None:
        self._prune()
        attempts = self._attempts.get(client)
        if attempts is None and len(self._attempts) >= MAX_RATE_CLIENTS:
            raise IngestError("UPLOAD_RATE_LIMIT", "Try uploading again in a minute.")
        if attempts is not None and len(attempts) >= MAX_UPLOADS_PER_WINDOW:
            raise IngestError("UPLOAD_RATE_LIMIT", "Try uploading again in a minute.")
        if len(self._tasks) + self._uploading >= MAX_PENDING:
            raise IngestError("UPLOAD_QUEUE_FULL", "The upload queue is full. Try again shortly.")
        if len(self._jobs) + self._uploading >= MAX_STORED:
            raise IngestError("WORKSPACE_LIMIT", "Clear a previous script or try again later.")
        self._attempts.setdefault(client, deque()).append(self._clock())
        self._uploading += 1

    def release_upload(self) -> None:
        self._uploading -= 1

    def create_job(self, pdf: bytes) -> tuple[WorkspaceJob, str]:
        owner = token_urlsafe(32)
        job_id = token_urlsafe(24)
        snapshot = WorkspaceJob(job_id=job_id, status="queued", total=3 if self._detector else 2)
        self._jobs[job_id] = StoredJob(owner, snapshot, self._clock())
        task = asyncio.create_task(self.run_job(job_id, pdf))
        self._tasks[job_id] = task
        task.add_done_callback(lambda finished: self._tasks.pop(job_id, None))
        return snapshot, owner

    def get_job_for_session(self, job_id: str, owner: str | None) -> WorkspaceJob | None:
        self._prune()
        job = self._jobs.get(job_id)
        if job is None or job.owner != owner:
            return None
        job.last_used = self._clock()
        return job.snapshot

    def clear_job(self, job_id: str, owner: str | None) -> bool:
        if self.get_job_for_session(job_id, owner) is None:
            return False
        self._discard(job_id)
        return True

    def patch_change(
        self, job_id: str, owner: str | None, row_id: str, edit: ReviewEdit
    ) -> WorkspaceJob | None:
        snapshot = self.get_job_for_session(job_id, owner)
        if snapshot is None:
            return None
        row_position = next((i for i, row in enumerate(snapshot.rows) if row.row_id == row_id), None)
        if row_position is None:
            return None
        if snapshot.status not in REVIEWABLE_STATUSES or snapshot.revision != edit.expected_revision:
            raise ReviewConflict("The script review changed. Reload the saved row before editing.")

        rows = list(snapshot.rows)
        rows[row_position] = rows[row_position].model_copy(
            update={
                "description": edit.description,
                "reviewed_excerpt": edit.reviewed_excerpt,
            }
        )
        if not self._update(job_id, rows=rows):
            return None
        return self._jobs[job_id].snapshot

    def _discard(self, job_id: str) -> None:
        job = self._jobs.pop(job_id)
        task = self._tasks.get(job_id)
        if job.snapshot.status == "queued" and task is not None and task is not asyncio.current_task():
            task.cancel()

    def _prune(self) -> None:
        now = self._clock()
        for job_id, job in tuple(self._jobs.items()):
            if now - job.last_used >= self._idle_seconds:
                self._discard(job_id)
        for client, attempts in tuple(self._attempts.items()):
            while attempts and now - attempts[0] >= RATE_WINDOW_SECONDS:
                attempts.popleft()
            if not attempts:
                del self._attempts[client]

    def _update(self, job_id: str, **changes: object) -> bool:
        self._prune()
        job = self._jobs.get(job_id)
        if job is None:
            return False
        job.snapshot = WorkspaceJob.model_validate(
            job.snapshot.model_dump() | changes | {"revision": job.snapshot.revision + 1}
        )
        return True

    async def run_job(self, job_id: str, pdf: bytes) -> None:
        async with self._worker:
            if not self._update(job_id, status="scanning"):
                return
            try:
                await asyncio.to_thread(validate_and_scan, pdf, self._scanner)
                if not self._update(job_id, status="extracting", completed=1):
                    return
                blocks = await asyncio.to_thread(self._parser, pdf)
            except IngestError as error:
                self._update(
                    job_id, status="failed", failed=1, error_code=error.code,
                    error_summary=error.message, error_page=error.page,
                )
            except Exception:
                self._update(
                    job_id, status="failed", failed=1, error_code="INGESTION_FAILED",
                    error_summary="The PDF could not be processed. Try again.",
                )
            else:
                if self._detector is None:
                    self._update(job_id, status="completed", completed=2, blocks=blocks)
                else:
                    await self._detect_changes(job_id, sha256(pdf).hexdigest(), blocks)

    async def _detect_changes(
        self, job_id: str, digest: str, blocks: list[SourceBlock]
    ) -> None:
        detector = self._detector
        if detector is None or not self._update(
            job_id, status="detecting", completed=2, blocks=blocks
        ):
            return
        try:
            candidates = await asyncio.to_thread(detector, digest, blocks)
            rows = resolve_evidence(candidates, blocks) if candidates is not None else []
        except Exception:
            self._update(
                job_id, status="partial", failed=1, error_code="DEMO_DETECTION_FAILED",
                error_summary="The script is available, but sample suggestions could not be loaded.",
            )
        else:
            self._update(
                job_id, status="completed", completed=3, rows=rows,
                detection_source="sample" if candidates is not None else "unavailable",
            )

    async def sweep(self) -> None:
        while True:
            await asyncio.sleep(min(30, self._idle_seconds))
            self._prune()

    async def close(self) -> None:
        tasks = tuple(self._tasks.values())
        self._jobs.clear()
        self._attempts.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
