"""Estimate and reserve model spend before a request can leave the app."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import ceil
from pathlib import Path
from time import monotonic
from uuid import uuid4

from .detection_contracts import DetectionWindow, UsageSample
from .models import DetectionSummary
from .openrouter import (
    QWEN4_MODEL,
    QWEN_INPUT_USD_PER_MILLION,
    QWEN_MAX_OUTPUT_TOKENS,
    QWEN_OUTPUT_USD_PER_MILLION,
)

DEFAULT_RUN_LIMIT_USD = Decimal("0.30")
DEFAULT_DAILY_LIMIT_USD = Decimal("1.00")
INPUT_OVERHEAD_TOKENS = 1400
ESTIMATED_OUTPUT_TOKENS = 750
MILLION = Decimal(1_000_000)
_USD_UNITS = Decimal(1_000_000_000)


def validate_limit(limit: Decimal) -> Decimal:
    if not limit.is_finite() or not 0 <= limit <= Decimal("1000000"):
        raise ValueError("Analysis spending limits must be between $0 and $1,000,000.")
    return limit


def request_reservation(request_bytes: int) -> Decimal:
    """Reserve one input token per UTF-8 byte plus provider framing and maximum output."""
    return (
        (request_bytes + 1024) * QWEN_INPUT_USD_PER_MILLION
        + QWEN_MAX_OUTPUT_TOKENS * QWEN_OUTPUT_USD_PER_MILLION
    ) / MILLION


def _units(amount: Decimal, *, rounding: str = ROUND_CEILING) -> int:
    return int((amount * _USD_UNITS).to_integral_value(rounding=rounding))


def _today() -> date:
    return datetime.now(UTC).date()


@dataclass(frozen=True)
class DailyReservation:
    day: str
    reservation_id: str


class DailySpend:
    """Durable UTC-day spend ledger with atomic reservations across app processes."""

    def __init__(
        self, path: str | Path, limit: Decimal, *, today: Callable[[], date] = _today,
    ) -> None:
        self.path = Path(path).absolute()
        self.limit = validate_limit(limit)
        self._limit_units = _units(limit, rounding=ROUND_FLOOR)
        self._today = today
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_reservations (
                    day TEXT NOT NULL, reservation_id TEXT NOT NULL, units INTEGER NOT NULL,
                    settled INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, reservation_id)
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=1)

    def reserve(self, amount: Decimal) -> DailyReservation | None:
        units = _units(amount)
        if units > self._limit_units:
            return None
        today = self._today()
        day = today.isoformat()
        reservation_id = uuid4().hex
        with closing(self._connect()) as connection, connection:
            updated = connection.execute(
                """
                INSERT INTO daily_reservations (day, reservation_id, units)
                SELECT ?, ?, ? WHERE (
                    SELECT coalesce(sum(units), 0) FROM daily_reservations WHERE day = ?
                ) <= ?
                """,
                (day, reservation_id, units, day, self._limit_units - units),
            )
            connection.execute(
                "DELETE FROM daily_reservations WHERE day < ?", ((today - timedelta(days=7)).isoformat(),)
            )
            return DailyReservation(day, reservation_id) if updated.rowcount == 1 else None

    def settle(self, reservation: DailyReservation, cost: Decimal) -> None:
        """Apply known provider usage to the request's reservation day, even after midnight."""
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "UPDATE daily_reservations SET units = ?, settled = 1 "
                "WHERE day = ? AND reservation_id = ? AND settled = 0",
                (_units(cost), reservation.day, reservation.reservation_id),
            )


def estimate_run(
    windows: list[DetectionWindow], model: str
) -> tuple[Decimal | None, Decimal | None]:
    """Project base API charges from approximate tokens, including repeated context."""
    if model != QWEN4_MODEL:
        return None, None
    input_tokens = 0
    for window in windows:
        segments = window.before + window.primary + window.after
        input_bytes = sum(len(segment.text.encode("utf-8")) for segment in segments)
        input_tokens += ceil(input_bytes / 3) + 16 * len(segments) + INPUT_OVERHEAD_TOKENS
    output_tokens = len(windows) * ESTIMATED_OUTPUT_TOKENS
    return (
        input_tokens * QWEN_INPUT_USD_PER_MILLION / MILLION,
        output_tokens * QWEN_OUTPUT_USD_PER_MILLION / MILLION,
    )


class RunMeter:
    """One detection run's counters, owned by the job event loop."""

    def __init__(
        self, model: str, provider: str, windows: list[DetectionWindow], *, started: float | None = None,
    ) -> None:
        self.model = model
        self.provider = provider
        self.total_windows = len(windows)
        self.estimated_input_cost_usd, self.estimated_output_cost_usd = estimate_run(windows, model)
        self.started = monotonic() if started is None else started
        self.completed_windows = 0
        self.failed_windows = 0
        self.skipped_windows = 0
        self.unreviewed_pages: list[int] = []
        self.rejected_changes = 0
        self.dialogue_predictions_filtered = 0
        self.duplicate_changes = 0
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None
        self.reported_cost_usd: Decimal | None = None
        self.accounted_cost_usd: Decimal | None = None
        self.run_limit_usd: Decimal | None = None
        self.daily_limit_usd: Decimal | None = None
        self.unreported_attempts = 0
        self.retries = 0
        self.recovery_attempts = 0
        self.recovered_changes = 0
        self.first_implicit_result_ms: int | None = None

    def record_usage(self, usage: UsageSample | None) -> None:
        if usage is None:
            self.unreported_attempts += 1
            return
        if usage.input_tokens is not None:
            self.input_tokens = (self.input_tokens or 0) + usage.input_tokens
        if usage.output_tokens is not None:
            self.output_tokens = (self.output_tokens or 0) + usage.output_tokens
        if usage.cost_usd is None:
            self.unreported_attempts += 1
        else:
            self.reported_cost_usd = (self.reported_cost_usd or Decimal(0)) + usage.cost_usd

    def snapshot(self) -> DetectionSummary:
        return DetectionSummary(
            model=self.model, provider=self.provider, total_windows=self.total_windows,
            completed_windows=self.completed_windows, failed_windows=self.failed_windows,
            skipped_windows=self.skipped_windows, unreviewed_pages=self.unreviewed_pages,
            rejected_changes=self.rejected_changes,
            dialogue_predictions_filtered=self.dialogue_predictions_filtered,
            duplicate_changes=self.duplicate_changes, input_tokens=self.input_tokens,
            output_tokens=self.output_tokens, reported_cost_usd=self.reported_cost_usd,
            accounted_cost_usd=self.accounted_cost_usd, run_limit_usd=self.run_limit_usd,
            daily_limit_usd=self.daily_limit_usd,
            estimated_input_cost_usd=self.estimated_input_cost_usd,
            estimated_output_cost_usd=self.estimated_output_cost_usd,
            unreported_attempts=self.unreported_attempts, retries=self.retries,
            recovery_attempts=self.recovery_attempts, recovered_changes=self.recovered_changes,
            elapsed_ms=int((monotonic() - self.started) * 1000),
            first_implicit_result_ms=self.first_implicit_result_ms,
        )
