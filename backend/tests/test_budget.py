from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

from app.budget import DailySpend, RunMeter, estimate_run, request_reservation
from app.detection_contracts import DetectionWindow, UsageSample, WindowSegment
from app.openrouter import QWEN4_MODEL, QWEN4_PROVIDER


def test_qwen4_uses_its_deepinfra_input_and_output_rates():
    segment = WindowSegment("p1-b1", "p1-b1", 1, 0, 0, "A porter enters.")
    windows = [DetectionWindow(0, (segment,))]

    assert estimate_run(windows, QWEN4_MODEL) == (Decimal("0.00008532"), Decimal("0.00027"))
    assert estimate_run(windows, "anthropic/claude-sonnet-4.6") == (None, None)


def test_estimate_includes_overlap_and_reservation_includes_maximum_output():
    segment = WindowSegment("p1-b1", "p1-b1", 1, 0, 0, "script text " * 1000)
    windows = [DetectionWindow(i, (segment,), (segment,)) for i in range(12)]
    estimate = estimate_run(windows, QWEN4_MODEL)
    without_overlap = estimate_run([DetectionWindow(i, (segment,)) for i in range(12)], QWEN4_MODEL)

    assert estimate[0] > without_overlap[0]
    assert estimate[1] == without_overlap[1]
    assert request_reservation(2_000) == Decimal("0.00082944")


def test_usage_preserves_missing_cost_without_zeroing_the_reported_subtotal():
    meter = RunMeter(QWEN4_MODEL, QWEN4_PROVIDER, [])
    assert meter.snapshot().reported_cost_usd is None

    meter.record_usage(UsageSample(120, 24, Decimal("0.0023")))
    meter.record_usage(UsageSample(30, None))
    meter.record_usage(None)
    summary = meter.snapshot()

    assert (summary.input_tokens, summary.output_tokens) == (150, 24)
    assert summary.reported_cost_usd == Decimal("0.0023")
    assert summary.unreported_attempts == 2


def test_daily_ledger_is_atomic_across_connections_and_survives_reopen(tmp_path):
    path = tmp_path / "spend.db"
    daily = DailySpend(path, Decimal("0.10"))

    with ThreadPoolExecutor(max_workers=8) as workers:
        reservations = list(workers.map(daily.reserve, [Decimal("0.025")] * 8))

    accepted = [reservation for reservation in reservations if reservation is not None]
    assert len(accepted) == 4
    reopened = DailySpend(path, Decimal("0.10"))
    assert reopened.reserve(Decimal("0.000001")) is None
    reopened.settle(accepted[0], Decimal("0.015"))
    assert reopened.reserve(Decimal("0.01")) is not None
    reopened.settle(accepted[0], Decimal(0))
    assert reopened.reserve(Decimal("0.000001")) is None


def test_daily_ledger_resets_at_utc_day_and_late_usage_adjusts_original_day(tmp_path):
    day = date(2026, 12, 1)
    daily = DailySpend(tmp_path / "spend.db", Decimal("0.1"), today=lambda: day)
    yesterday = daily.reserve(Decimal("0.10"))
    assert yesterday is not None
    day = date(2026, 12, 2)
    assert daily.reserve(Decimal("0.10")) is not None
    daily.settle(yesterday, Decimal("0.05"))
    assert daily.reserve(Decimal("0.01")) is None
