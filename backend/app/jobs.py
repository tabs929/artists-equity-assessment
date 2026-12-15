import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic
from uuid import uuid4

from .detection import resolve_evidence
from .detection_windows import detect_explicit
from .ingest import validate_and_scan
from .ingest_errors import IngestError
from .live_detection import LiveDetector
from .models import (
    CameraChange,
    Candidate,
    DetectionSummary,
    ReviewAdd,
    ReviewBlockEdit,
    ReviewEdit,
    SourceBlock,
    SourceSpan,
    WorkspaceJob,
)
from .openrouter import PROMPT_VERSION, QWEN4_PROVIDER

MAX_PENDING = 4
MAX_STORED = 16
RATE_WINDOW_SECONDS = 60
MAX_UPLOADS_PER_WINDOW = 6
MAX_RATE_CLIENTS = 512
MAX_MANUAL_CHANGES = 2000
REVIEWABLE_STATUSES = {"completed", "partial"}
DETECTION_ERROR_MESSAGES = {
    "OPENROUTER_AUTH": "OpenRouter could not authenticate the request. Check the server key.",
    "OPENROUTER_CREDIT_LIMIT": "OpenRouter refused the request because the key or account reached a credit limit.",
    "DETECTION_BUDGET_EXCEEDED": "This screenplay reached its analysis budget. Available results are saved.",
    "DETECTION_DAILY_BUDGET_EXCEEDED": "Today's analysis allowance is used. Available results are saved.",
    "DETECTION_BUDGET_UNAVAILABLE": "The analysis allowance could not be checked. Available results are saved.",
    "DETECTION_DEADLINE": "Analysis reached its time limit. Review the remaining PDF pages before exporting.",
    "OPENROUTER_ROUTE": "The configured OpenRouter route could not serve this request under the privacy and format requirements.",
    "OPENROUTER_RATE_LIMIT": "OpenRouter rate limited part of the analysis. Review the coverage before exporting.",
    "OPENROUTER_TRUNCATED": "OpenRouter returned an incomplete response. Review the coverage before exporting.",
    "UNVERIFIED_EVIDENCE": "Some suggested passages could not be verified. Review the coverage before exporting.",
}


class ReviewConflict(Exception):
    """The job changed, or results are not ready to edit."""


@dataclass
class StoredJob:
    owner: str
    snapshot: WorkspaceJob
    last_used: float
    removed_row: tuple[int, CameraChange] | None = None
    analysis_key: tuple[str, str, str] | None = None


class JobService:
    """One event-loop-owned workspace store and a bounded queue."""

    def __init__(
        self,
        *,
        scanner: Callable[[bytes], None],
        parser: Callable[[bytes], list[SourceBlock]],
        detector: Callable[[str, list[SourceBlock]], list[Candidate] | None] | None = None,
        live_detector: LiveDetector | None = None,
        idle_seconds: float = 3600,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if idle_seconds <= 0:
            raise ValueError("Workspace idle expiry must be positive.")
        self._scanner = scanner
        self._parser = parser
        self._detector = detector
        self._live_detector = live_detector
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
        if self._uploading >= MAX_PENDING:
            raise IngestError("UPLOAD_QUEUE_FULL", "The upload queue is full. Try again shortly.")
        self._attempts.setdefault(client, deque()).append(self._clock())
        self._uploading += 1

    def release_upload(self) -> None:
        self._uploading -= 1

    def detection_config(self) -> dict[str, bool | str]:
        live = self._live_detector
        config: dict[str, bool | str] = {
            "live_enabled": live is not None,
            "live_ready": live is not None and live.configuration_error is None,
        }
        if live is not None:
            config["model"] = live.model
        return config

    def create_job(
        self, pdf: bytes, *, analyze_live: bool = False,
        analysis_session: str | None = None, force_analysis: bool = False,
    ) -> tuple[WorkspaceJob, str]:
        self._prune()
        live_detector = self._live_detector if analyze_live else None
        analysis_key = None
        if live_detector is not None and analysis_session is not None:
            version = f"{live_detector.model}:{QWEN4_PROVIDER}:{PROMPT_VERSION}"
            analysis_key = (analysis_session, sha256(pdf).hexdigest(), version)
            for job in reversed(self._jobs.values()):
                status = job.snapshot.status
                if job.analysis_key == analysis_key and status != "failed" and (
                    not force_analysis or status not in REVIEWABLE_STATUSES
                ):
                    job.last_used = self._clock()
                    return job.snapshot, job.owner
        if len(self._tasks) >= MAX_PENDING:
            raise IngestError("UPLOAD_QUEUE_FULL", "The upload queue is full. Try again shortly.")
        if len(self._jobs) >= MAX_STORED:
            raise IngestError("WORKSPACE_LIMIT", "Clear a previous script or try again later.")
        owner = token_urlsafe(32)
        job_id = token_urlsafe(24)
        detection_requested = self._detector is not None or live_detector is not None
        snapshot = WorkspaceJob(job_id=job_id, status="queued", total=3 if detection_requested else 2)
        self._jobs[job_id] = StoredJob(owner, snapshot, self._clock(), analysis_key=analysis_key)
        task = asyncio.create_task(self.run_job(job_id, pdf, live_detector=live_detector))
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
        job = self._review_job(job_id, owner, edit.expected_revision)
        if job is None:
            return None
        rows = list(job.snapshot.rows)
        row_position = next((i for i, row in enumerate(rows) if row.row_id == row_id), None)
        if row_position is None:
            return None
        changes = edit.model_dump(exclude={"expected_revision", "reviewed_anchor"}, exclude_unset=True)
        if edit.reviewed_anchor is not None:
            changes["reviewed_excerpt"] = self._extract_anchor(edit.reviewed_anchor, job.snapshot.blocks)
            changes["reviewed_spans"] = [edit.reviewed_anchor]
            changes["reviewed_primary_span"] = edit.reviewed_anchor
            changes.setdefault("review_status", "needs_review")
        rows[row_position] = CameraChange.model_validate(
            rows[row_position].model_dump() | changes
        )
        if edit.reviewed_anchor is not None:
            rows = self._source_order(rows, job.snapshot.blocks)
        return job.snapshot if self._update(job_id, rows=rows) else None

    @staticmethod
    def _extract_anchor(anchor: SourceSpan, blocks: list[SourceBlock]) -> str:
        block = next((block for block in blocks if block.block_id == anchor.block_id), None)
        if block is None:
            raise IngestError("INVALID_SOURCE", "Choose a passage from this script.")
        if anchor.text_revision != block.revision:
            raise ReviewConflict("This passage has changed. Reload it and select the evidence again.")
        text = block.original_text if block.corrected_text is None else block.corrected_text
        excerpt = text[anchor.start:anchor.end]
        if anchor.end > len(text) or len(excerpt) > 4000 or not excerpt.strip():
            raise IngestError("INVALID_SOURCE", "Choose a non-empty passage of up to 4,000 characters.")
        return excerpt

    def patch_block(
        self, job_id: str, owner: str | None, block_id: str, edit: ReviewBlockEdit
    ) -> WorkspaceJob | None:
        job = self._review_job(job_id, owner, edit.expected_revision)
        if job is None:
            return None
        blocks = list(job.snapshot.blocks)
        position = next((i for i, block in enumerate(blocks) if block.block_id == block_id), None)
        if position is None:
            raise IngestError("BLOCK_NOT_FOUND", "This script passage is unavailable.")
        block = blocks[position]
        corrected = edit.corrected_text
        if corrected is not None:
            # Textareas expose LF line endings when users pick evidence ranges.
            corrected = corrected.replace("\r\n", "\n").replace("\r", "\n")
            if corrected == block.original_text:
                corrected = None
        if corrected == block.corrected_text:
            return job.snapshot
        blocks[position] = block.model_copy(update={
            "corrected_text": corrected, "revision": block.revision + 1,
        })

        def invalidate(row: CameraChange) -> CameraChange:
            if any(span.block_id == block_id for span in (*row.original_spans, *row.reviewed_spans)):
                return row.model_copy(update={
                    "reviewed_spans": [span for span in row.reviewed_spans if span.block_id != block_id],
                    "reviewed_primary_span": (
                        row.reviewed_primary_span
                        if row.reviewed_primary_span and row.reviewed_primary_span.block_id != block_id else None
                    ),
                    "review_status": "needs_review",
                })
            return row

        rows = self._source_order([invalidate(row) for row in job.snapshot.rows], blocks)
        if not self._update(job_id, blocks=blocks, rows=rows):
            return None
        if job.removed_row is not None:
            index, row = job.removed_row
            job.removed_row = index, invalidate(row)
        return job.snapshot

    def add_change(self, job_id: str, owner: str | None, edit: ReviewAdd) -> WorkspaceJob | None:
        job = self._review_job(job_id, owner, edit.expected_revision)
        if job is None:
            return None
        if sum(row.cue == "manual" for row in job.snapshot.rows) >= MAX_MANUAL_CHANGES:
            raise IngestError("CHANGE_LIMIT", "The workspace has reached its manual change limit.")
        original_excerpt = None
        original_spans = []
        reviewed_excerpt = None
        reviewed_spans = []
        if edit.source_block_id is not None:
            source = next((b for b in job.snapshot.blocks if b.block_id == edit.source_block_id), None)
            if source is None:
                raise IngestError("INVALID_SOURCE", "Choose a passage from this script.")
            original_excerpt = source.original_text[:4000]
            original_spans = [SourceSpan(block_id=source.block_id, text_revision=0, start=0, end=len(original_excerpt))]
            text = source.original_text if source.corrected_text is None else source.corrected_text
            reviewed_excerpt = text[:4000]
            if reviewed_excerpt.strip():
                reviewed_spans = [SourceSpan(
                    block_id=source.block_id, text_revision=source.revision, start=0, end=len(reviewed_excerpt),
                )]
        values = edit.model_dump(exclude={"expected_revision", "source_block_id"}, exclude_unset=True)
        if not edit.reviewed_excerpt and reviewed_excerpt is not None:
            values["reviewed_excerpt"] = reviewed_excerpt
        row = CameraChange.model_validate(values | {
            "row_id": uuid4().hex, "cue": "manual", "original_spans": original_spans,
            "original_excerpt": original_excerpt, "reviewed_spans": reviewed_spans,
        })
        rows = self._source_order([*job.snapshot.rows, row], job.snapshot.blocks)
        return job.snapshot if self._update(job_id, rows=rows) else None

    def remove_change(
        self, job_id: str, owner: str | None, row_id: str, revision: int
    ) -> WorkspaceJob | None:
        job = self._review_job(job_id, owner, revision)
        if job is None:
            return None
        rows = list(job.snapshot.rows)
        index = next((i for i, row in enumerate(rows) if row.row_id == row_id), None)
        if index is None:
            return None
        removed = rows.pop(index)
        if not self._update(job_id, rows=rows):
            return None
        job.removed_row = index, removed
        return job.snapshot

    def restore_change(
        self, job_id: str, owner: str | None, row_id: str, revision: int
    ) -> WorkspaceJob | None:
        job = self._review_job(job_id, owner, revision)
        if job is None or job.removed_row is None:
            return None
        index, row = job.removed_row
        if row.row_id != row_id:
            return None
        rows = list(job.snapshot.rows)
        rows.insert(index, row)
        if not self._update(job_id, rows=self._source_order(rows, job.snapshot.blocks)):
            return None
        job.removed_row = None
        return job.snapshot

    def _review_job(self, job_id: str, owner: str | None, revision: int) -> StoredJob | None:
        snapshot = self.get_job_for_session(job_id, owner)
        if snapshot is None:
            return None
        if snapshot.status not in REVIEWABLE_STATUSES or snapshot.revision != revision:
            raise ReviewConflict("The script review changed. Reload the saved results and try again.")
        return self._jobs[job_id]

    @staticmethod
    def _source_order(rows: list[CameraChange], blocks: list[SourceBlock]) -> list[CameraChange]:
        order = {block.block_id: block.order for block in blocks}

        def position(row: CameraChange) -> tuple[int, int]:
            anchor = row.reviewed_anchor
            return (order.get(anchor.block_id, len(blocks)), anchor.start) if anchor else (len(blocks), 0)

        return sorted(rows, key=position)

    def _discard(self, job_id: str) -> None:
        job = self._jobs.pop(job_id)
        task = self._tasks.get(job_id)
        if job.snapshot.status == "queued" and task is not None and task is not asyncio.current_task():
            task.cancel()

    def _prune(self) -> None:
        now = self._clock()
        for job_id, job in tuple(self._jobs.items()):
            analyzing = job.snapshot.status == "detecting" and job_id in self._tasks
            if not analyzing and now - job.last_used >= self._idle_seconds:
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
            dict(job.snapshot) | changes | {"revision": job.snapshot.revision + 1}
        )
        if job.snapshot.status in REVIEWABLE_STATUSES or job.snapshot.status == "failed":
            job.last_used = self._clock()
        return True

    async def run_job(self, job_id: str, pdf: bytes, *, live_detector: LiveDetector | None = None) -> None:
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
                if self._detector is None and live_detector is None:
                    self._update(job_id, status="completed", completed=2, blocks=blocks)
                else:
                    digest = sha256(pdf).hexdigest()
                    del pdf
                    await self._detect_changes(job_id, digest, blocks, live_detector=live_detector)

    async def _detect_changes(
        self, job_id: str, digest: str, blocks: list[SourceBlock], *, live_detector: LiveDetector | None
    ) -> None:
        if not self._update(job_id, status="detecting", completed=2, blocks=blocks):
            return
        try:
            samples = await asyncio.to_thread(self._detector, digest, blocks) if self._detector else None
            if samples is not None:
                self._update(
                    job_id, status="completed", completed=3,
                    rows=resolve_evidence(samples, blocks), detection_source="sample",
                )
            elif live_detector is not None:
                await self._detect_live(job_id, blocks, live_detector)
            else:
                rows = resolve_evidence(detect_explicit(blocks), blocks)
                self._update(
                    job_id, status="completed", completed=3, rows=rows,
                    detection_source="local" if rows else "unavailable",
                )
        except Exception:
            self._update(
                job_id, status="partial", failed=1, error_code="DETECTION_FAILED",
                error_summary="The script is available, but suggestions could not be prepared.",
            )

    async def _detect_live(
        self, job_id: str, blocks: list[SourceBlock], detector: LiveDetector
    ) -> None:
        def publish(summary: DetectionSummary) -> bool:
            return self._update(job_id, detection_source="openrouter", detection_summary=summary)

        def is_active() -> bool:
            self._prune()
            return job_id in self._jobs

        result = await detector.detect(blocks, on_progress=publish, is_active=is_active)
        rows = resolve_evidence(result.candidates, blocks)
        if result.error_code is not None:
            message = detector.configuration_error or DETECTION_ERROR_MESSAGES.get(
                result.error_code, "Some script windows could not be analyzed. Review the coverage before exporting."
            )
            self._update(
                job_id, status="partial", failed=1, rows=rows, detection_summary=result.summary,
                error_code=result.error_code, error_summary=message,
            )
        else:
            self._update(
                job_id, status="completed", completed=3, rows=rows, detection_summary=result.summary,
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
