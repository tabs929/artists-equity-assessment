"""Analyze screenplay windows with bounded concurrency and request recovery."""

import asyncio
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from math import isfinite
from time import monotonic

from .budget import (
    DEFAULT_DAILY_LIMIT_USD,
    DEFAULT_RUN_LIMIT_USD,
    DailyReservation,
    DailySpend,
    RunMeter,
    request_reservation,
    validate_limit,
)
from .detection_contracts import (
    ContextOnlyEvidence,
    DetectionWindow,
    ProviderFailure,
    UsageSample,
    WindowResult,
)
from .detection_windows import (
    build_windows,
    detect_explicit,
    ground_change,
    merge_candidates,
)
from .models import Candidate, DetectionSummary, SourceBlock
from .openrouter import (
    QWEN4_MODEL,
    QWEN4_PROVIDER,
    OpenRouterClient,
    detection_request_bytes,
)

DEFAULT_MODEL = QWEN4_MODEL
DEFAULT_PROVIDER = QWEN4_PROVIDER
_RECOVERABLE_WINDOW_ERRORS = {
    "UNVERIFIED_EVIDENCE", "OPENROUTER_TRUNCATED", "OPENROUTER_INVALID_RESPONSE",
    "OPENROUTER_REQUEST_TOO_LARGE",
}
_BUDGET_ERRORS = {
    "DETECTION_BUDGET_EXCEEDED", "DETECTION_DAILY_BUDGET_EXCEEDED", "DETECTION_BUDGET_UNAVAILABLE",
}
type ProgressCallback = Callable[[DetectionSummary], bool | None]
type ActivityCheck = Callable[[], bool]
type WindowCall = Callable[[DetectionWindow], WindowResult]
type RequestSize = Callable[[DetectionWindow, bool], int]


@dataclass(frozen=True)
class WindowReview:
    candidates: list[Candidate]
    failure: ProviderFailure | None = None
    incomplete_pages: frozenset[int] = frozenset()
    attempted: bool = True
    recovered_candidates: tuple[Candidate, ...] = ()


@dataclass(frozen=True)
class DetectionRun:
    candidates: list[Candidate]
    summary: DetectionSummary
    error_code: str | None = None


class _RunState:
    def __init__(
        self, meter: RunMeter, run_limit: Decimal | None, daily: DailySpend | None,
        timeout: float | None, is_active: ActivityCheck | None,
    ) -> None:
        self.meter = meter
        self.daily = daily
        self.is_active = is_active
        self.deadline = meter.started + timeout if timeout is not None else float("inf")
        self.stopped = False
        self.stop_reason: str | None = None
        meter.run_limit_usd = run_limit
        meter.daily_limit_usd = daily.limit if daily else None
        if run_limit is not None or daily is not None:
            meter.accounted_cost_usd = Decimal(0)

    def stop(self, reason: str | None = None) -> None:
        self.stopped = True
        if self.stop_reason is None:
            self.stop_reason = reason

    def can_start(self) -> bool:
        if not self.stopped:
            if self.is_active is not None and not self.is_active():
                self.stop()
            elif monotonic() >= self.deadline:
                self.stop("DETECTION_DEADLINE")
        return not self.stopped

    def reserve(self, amount: Decimal) -> DailyReservation | None:
        accounted = self.meter.accounted_cost_usd
        limit = self.meter.run_limit_usd
        if accounted is not None and limit is not None and accounted + amount > limit:
            raise ProviderFailure("DETECTION_BUDGET_EXCEEDED", abort=True)
        reservation = None
        if self.daily is not None:
            try:
                reservation = self.daily.reserve(amount)
            except sqlite3.Error:
                raise ProviderFailure("DETECTION_BUDGET_UNAVAILABLE", abort=True) from None
            if reservation is None:
                raise ProviderFailure("DETECTION_DAILY_BUDGET_EXCEEDED", abort=True)
        if accounted is not None:
            self.meter.accounted_cost_usd = accounted + amount
        return reservation

    def settle(
        self, amount: Decimal, reservation: DailyReservation | None, usage: UsageSample | None,
    ) -> None:
        self.meter.record_usage(usage)
        if usage is None or usage.cost_usd is None:
            # The provider may have charged for this request. Keep the reservation.
            return
        if self.meter.accounted_cost_usd is not None:
            self.meter.accounted_cost_usd += usage.cost_usd - amount
        if reservation is not None and self.daily is not None:
            try:
                self.daily.settle(reservation, usage.cost_usd)
            except sqlite3.Error:
                self.stop("DETECTION_BUDGET_UNAVAILABLE")


def _recovery_ranges(window: DetectionWindow) -> tuple[DetectionWindow, ...]:
    if len(window.primary) < 2:
        return (window,)
    midpoint = len(window.primary) // 2
    left, right = window.primary[:midpoint], window.primary[midpoint:]
    return (
        replace(window, primary=left, after=(right + window.after)[:2]),
        replace(window, primary=right, before=(window.before + left)[-2:]),
    )


class LiveDetector:
    def __init__(
        self, *, call: WindowCall | None,
        model: str = DEFAULT_MODEL, provider: str = DEFAULT_PROVIDER,
        concurrency: int = 2, retry_delay: float = 1.0,
        configuration_error: str | None = None,
        pack_windows: bool = False,
        recovery_call: WindowCall | None = None,
        request_size: RequestSize | None = None,
        run_limit: Decimal | None = None,
        spending: DailySpend | None = None,
        timeout: float | None = None,
    ) -> None:
        if concurrency < 1:
            raise ValueError("Analysis concurrency must be positive.")
        self._call = call
        self._model = model
        self._provider = provider
        self._concurrency = concurrency
        self._retry_delay = retry_delay
        self._pack_windows = pack_windows
        self._recovery_call = recovery_call or call
        self._request_size = request_size
        self._run_limit = validate_limit(run_limit) if run_limit is not None else None
        self._spending = spending
        self._timeout = timeout
        self.configuration_error = configuration_error

    @property
    def model(self) -> str:
        return self._model

    async def _analyze_window(self, window: DetectionWindow, state: _RunState) -> WindowReview | None:
        call, recovery_call = self._call, self._recovery_call
        if call is None or recovery_call is None or not state.can_start():
            return None
        review = await self._check_window(call, window, state)
        failure = review.failure
        if failure is not None and failure.retryable and not failure.abort and state.can_start():
            retry_after = failure.retry_after
            delay = max(self._retry_delay, retry_after or 0)
            if monotonic() + delay < state.deadline:
                await asyncio.sleep(delay)
                if state.can_start():
                    retried = await self._check_window(call, window, state, retry=True)
                    review = replace(retried, attempted=review.attempted or retried.attempted)
                    failure = review.failure

        if failure is None:
            return review
        if failure.abort or failure.code not in _RECOVERABLE_WINDOW_ERRORS or not state.can_start():
            return review

        candidates = list(review.candidates)
        recovered_candidates = []
        remaining_pages: set[int] = set()
        remaining_failure = None
        for part in _recovery_ranges(window):
            if not any(segment.can_anchor_event for segment in part.primary):
                continue
            if not state.can_start():
                remaining_failure = remaining_failure or failure
                remaining_pages.update(segment.page for segment in part.primary)
                continue
            recovered = await self._check_window(recovery_call, part, state, recovery=True)
            recovered_candidates.extend(recovered.candidates)
            remaining_pages.update(recovered.incomplete_pages)
            if recovered.failure is not None and (remaining_failure is None or recovered.failure.abort):
                remaining_failure = recovered.failure
        candidates.extend(recovered_candidates)
        return WindowReview(
            candidates, remaining_failure, frozenset(remaining_pages),
            attempted=review.attempted, recovered_candidates=tuple(recovered_candidates),
        )

    async def _check_window(
        self, call: WindowCall, window: DetectionWindow, state: _RunState, *,
        retry: bool = False, recovery: bool = False,
    ) -> WindowReview:
        outcome = await self._attempt(call, window, state, retry=retry, recovery=recovery)
        if isinstance(outcome, ProviderFailure):
            return WindowReview(
                [], outcome, frozenset(segment.page for segment in window.primary),
                attempted=outcome.code not in _BUDGET_ERRORS,
            )

        meter = state.meter
        rejected_before = meter.rejected_changes
        candidates = self._ground(outcome, window, meter)
        if meter.rejected_changes > rejected_before:
            return WindowReview(
                candidates, ProviderFailure("UNVERIFIED_EVIDENCE"),
                frozenset(segment.page for segment in window.primary),
            )
        return WindowReview(candidates)

    async def _attempt(
        self, call: WindowCall, window: DetectionWindow, state: _RunState, *,
        retry: bool, recovery: bool,
    ) -> WindowResult | ProviderFailure:
        amount = Decimal(0)
        reservation = None
        if state.meter.accounted_cost_usd is not None:
            try:
                size = (
                    self._request_size(window, recovery) if self._request_size is not None else
                    sum(len(segment.text.encode()) for segment in (*window.before, *window.primary, *window.after))
                    + 4096
                )
                amount = request_reservation(size)
                reservation = state.reserve(amount)
            except ProviderFailure as error:
                if error.abort:
                    state.stop(error.code)
                return error
        if retry or recovery:
            state.meter.retries += 1
        if recovery:
            state.meter.recovery_attempts += 1
        try:
            outcome = await asyncio.to_thread(call, window)
        except TimeoutError:
            outcome = ProviderFailure("OPENROUTER_TIMEOUT", retryable=True)
        except ProviderFailure as error:
            outcome = error
        state.settle(amount, reservation, outcome.usage)
        if isinstance(outcome, ProviderFailure) and outcome.abort:
            state.stop(outcome.code)
        return outcome

    @staticmethod
    def _ground(outcome: WindowResult, window: DetectionWindow, meter: RunMeter) -> list[Candidate]:
        verified = []
        for change in outcome.changes:
            try:
                verified.append(ground_change(change, window))
            except ContextOnlyEvidence:
                meter.dialogue_predictions_filtered += 1
            except ValueError:
                meter.rejected_changes += 1
        if meter.first_implicit_result_ms is None and any(item.cue == "inferred" for item in verified):
            meter.first_implicit_result_ms = int((monotonic() - meter.started) * 1000)
        return verified

    async def detect(
        self, blocks: list[SourceBlock], *, on_progress: ProgressCallback | None = None,
        is_active: ActivityCheck | None = None,
    ) -> DetectionRun:
        started = monotonic()
        windows = [
            window for window in build_windows(blocks, pack_short_scenes=self._pack_windows)
            if any(segment.can_anchor_event for segment in window.primary)
        ]
        explicit_markers = detect_explicit(blocks)
        candidates = list(explicit_markers)
        meter = RunMeter(self._model, self._provider, windows, started=started)
        state = _RunState(meter, self._run_limit, self._spending, self._timeout, is_active)
        outcomes: dict[int, WindowReview] = {}
        work = iter(windows)

        if on_progress is not None and on_progress(meter.snapshot()) is False:
            state.stop()
        if self._call is None:
            state.stop("OPENROUTER_CONFIG")

        async def worker() -> None:
            for window in work:
                outcome = await self._analyze_window(window, state)
                if outcome is None:
                    return
                outcomes[window.index] = outcome
                if outcome.failure is None:
                    meter.completed_windows += 1
                elif outcome.attempted:
                    meter.failed_windows += 1
                else:
                    meter.skipped_windows += 1
                if on_progress is not None and on_progress(meter.snapshot()) is False:
                    state.stop()

        async with asyncio.TaskGroup() as workers:
            for _ in range(min(self._concurrency, len(windows))):
                workers.create_task(worker())

        error_code = state.stop_reason
        incomplete_pages: set[int] = set()
        recovered_ids: set[int] = set()
        for window in windows:
            outcome = outcomes.get(window.index)
            if outcome is None:
                incomplete_pages.update(segment.page for segment in window.primary)
                continue
            incomplete_pages.update(outcome.incomplete_pages)
            candidates.extend(outcome.candidates)
            recovered_ids.update(id(candidate) for candidate in outcome.recovered_candidates)
            if error_code is None and outcome.failure is not None:
                error_code = outcome.failure.code

        meter.skipped_windows = meter.total_windows - meter.completed_windows - meter.failed_windows
        meter.unreviewed_pages = sorted(incomplete_pages)
        merged = merge_candidates(candidates, blocks, explicit_markers=explicit_markers)
        meter.duplicate_changes = len(candidates) - len(merged)
        meter.recovered_changes = sum(id(candidate) in recovered_ids for candidate in merged)
        if meter.skipped_windows and error_code is None:
            error_code = "OPENROUTER_PARTIAL"
        return DetectionRun(merged, meter.snapshot(), error_code)


def make_live_detector(*, spending: DailySpend | None = None) -> LiveDetector:
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    privacy_confirmed = os.getenv("OPENROUTER_PRIVACY_CONFIRMED", "").strip().lower() == "true"
    if not key:
        return LiveDetector(call=None, configuration_error="Set OPENROUTER_API_KEY in the server environment.")
    if not privacy_confirmed:
        return LiveDetector(
            call=None, configuration_error="Confirm OpenRouter ZDR-only routing and disabled prompt logging."
        )
    try:
        client = OpenRouterClient(api_key=key)
    except ProviderFailure:
        return LiveDetector(call=None, configuration_error="Check the OpenRouter key configuration.")
    try:
        run_limit = validate_limit(Decimal(os.getenv("LIVE_ANALYSIS_RUN_LIMIT_USD", str(DEFAULT_RUN_LIMIT_USD))))
        timeout = float(os.getenv("LIVE_ANALYSIS_DEADLINE_SECONDS", "120"))
        if not isfinite(timeout) or not 0 < timeout <= 3600:
            raise ValueError("The analysis deadline must be between 0 and 3600 seconds.")
        if spending is None:
            spending = DailySpend(
                os.getenv("LIVE_ANALYSIS_SPEND_DB", ".live-analysis-spend.sqlite3"),
                Decimal(os.getenv("LIVE_ANALYSIS_DAILY_LIMIT_USD", str(DEFAULT_DAILY_LIMIT_USD))),
            )
    except (InvalidOperation, ValueError, sqlite3.Error):
        return LiveDetector(call=None, configuration_error="Check the live analysis spending limits and ledger.")
    return LiveDetector(
        call=client.detect_window,
        recovery_call=lambda window: client.detect_window(window, recover=True),
        request_size=lambda window, recover: detection_request_bytes(window, recover=recover),
        run_limit=run_limit, spending=spending, timeout=timeout, concurrency=4, pack_windows=True,
    )
