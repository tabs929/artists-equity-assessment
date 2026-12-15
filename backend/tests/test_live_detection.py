import asyncio
from decimal import Decimal
from threading import Event

from app import live_detection
from app.budget import DailySpend
from app.detection_contracts import (
    ProviderFailure,
    UsageSample,
    WindowChange,
    WindowEvidence,
    WindowResult,
)
from app.live_detection import LiveDetector, make_live_detector
from app.models import SourceBlock


def block(i, text):
    return SourceBlock(block_id=f"p1-b{i}", order=i, page=1, original_text=text)


def event(ref, quote):
    return WindowChange(
        category="subject_change", description="The porter enters.", cue="inferred",
        evidence=[WindowEvidence(block_id=ref, quote=quote)],
        subject=None, from_location=None, to_location=None, time_cue=None,
    )


def test_retry_preserves_attempt_usage_and_invalid_evidence_is_reported():
    calls = []

    def call(window):
        calls.append(window.index)
        if len(calls) == 1:
            raise ProviderFailure(
                "OPENROUTER_RATE_LIMIT", retryable=True, usage=UsageSample(8, 0, Decimal("0.01"))
            )
        ref = window.primary[0].ref
        return WindowResult(
            [event(ref, "A porter enters."), event("invented", "No such text.")],
            UsageSample(15, 10, Decimal("0.02")),
        )

    progress = []
    detector = LiveDetector(call=call, retry_delay=0)
    result = asyncio.run(detector.detect([block(0, "A porter enters.")], on_progress=progress.append))

    assert len(calls) == 3
    assert len(result.candidates) == 1
    assert result.error_code is not None
    assert result.summary.rejected_changes == 2
    assert result.summary.failed_windows == 1
    assert result.summary.reported_cost_usd == Decimal("0.05")
    assert result.summary.retries == 2
    assert progress[0].completed_windows == progress[0].failed_windows == 0


def test_invalid_evidence_recovers_in_smaller_ranges_and_preserves_good_suggestions():
    attempts = []

    def call(window):
        attempts.append([segment.page for segment in window.primary])
        if len(window.primary) > 1:
            first, second = window.primary
            return WindowResult(
                [event(first.ref, "A porter enters."), event(second.ref, "A paraphrased quote.")],
                UsageSample(cost_usd=Decimal("0.01")),
            )
        segment = window.primary[0]
        changes = [event(segment.ref, segment.text)] if segment.page == 2 else []
        return WindowResult(changes, UsageSample(cost_usd=Decimal("0.01")))

    result = asyncio.run(LiveDetector(call=call).detect([
        block(0, "A porter enters."),
        block(1, "A guest approaches.").model_copy(update={"page": 2}),
    ]))

    assert attempts == [[1, 2], [1], [2]]
    assert [item.source_spans[0].block_id for item in result.candidates] == ["p1-b0", "p1-b1"]
    assert result.error_code is None
    assert result.summary.completed_windows == 1
    assert result.summary.failed_windows == 0
    assert result.summary.unreviewed_pages == []
    assert result.summary.rejected_changes == 1
    assert result.summary.retries == 2
    assert result.summary.recovery_attempts == 2
    assert result.summary.recovered_changes == 1
    assert result.summary.first_implicit_result_ms is not None
    assert result.summary.reported_cost_usd == Decimal("0.03")


def test_valid_zero_changes_is_complete_even_without_formal_headings():
    seen = []

    def call(window):
        seen.extend(segment.block_id for segment in window.primary)
        return WindowResult([], UsageSample(20, 4, Decimal("0.0001")))

    detector = LiveDetector(call=call)
    result = asyncio.run(detector.detect([block(0, "Two friends keep talking."), block(1, "The same conversation continues.")]))
    assert seen == ["p1-b0", "p1-b1"]
    assert result.candidates == []
    assert result.error_code is None
    assert result.summary.completed_windows == result.summary.total_windows


def test_truncated_window_recovers_with_smaller_primary_ranges():
    sizes = []

    def call(window):
        sizes.append(len(window.primary))
        if len(window.primary) > 1:
            raise ProviderFailure("OPENROUTER_TRUNCATED", usage=UsageSample(cost_usd=Decimal("0.01")))
        segment = window.primary[0]
        return WindowResult([event(segment.ref, segment.text)], UsageSample(cost_usd=Decimal("0.01")))

    result = asyncio.run(LiveDetector(call=call).detect([
        block(0, "A porter enters."), block(1, "A guest approaches."),
    ]))
    assert sizes == [2, 1, 1]
    assert len(result.candidates) == 2
    assert result.error_code is None
    assert result.summary.completed_windows == 1
    assert result.summary.retries == 2
    assert result.summary.reported_cost_usd == Decimal("0.03")


def test_truncated_window_keeps_successful_half_if_second_half_fails():
    def call(window):
        if len(window.primary) > 1 or window.primary[0].block_id == "p1-b1":
            raise ProviderFailure("OPENROUTER_TRUNCATED")
        segment = window.primary[0]
        return WindowResult([event(segment.ref, segment.text)], UsageSample())

    result = asyncio.run(LiveDetector(call=call).detect([
        block(0, "A porter enters."), block(1, "A guest approaches."),
    ]))
    assert len(result.candidates) == 1
    assert result.error_code == "OPENROUTER_TRUNCATED"
    assert result.summary.failed_windows == 1


def test_recovery_reports_only_the_unresolved_pages_and_rejects_context_only_quotes():
    def call(window):
        if len(window.primary) > 1:
            raise ProviderFailure("OPENROUTER_TRUNCATED")
        segment = window.primary[0]
        if segment.page == 2:
            neighbor = window.before[-1]
            return WindowResult([event(neighbor.ref, neighbor.text)], UsageSample())
        return WindowResult([event(segment.ref, segment.text)], UsageSample())

    result = asyncio.run(LiveDetector(call=call).detect([
        block(0, "A porter enters."),
        block(1, "A guest approaches.").model_copy(update={"page": 2}),
    ]))

    assert [item.source_spans[0].block_id for item in result.candidates] == ["p1-b0"]
    assert result.error_code == "UNVERIFIED_EVIDENCE"
    assert result.summary.unreviewed_pages == [2]
    assert result.summary.rejected_changes == result.summary.failed_windows == 1


def test_fatal_provider_failure_stops_scheduling_further_windows():
    calls = []

    def call(window):
        calls.append(window.index)
        raise ProviderFailure("OPENROUTER_AUTH", abort=True)

    detector = LiveDetector(call=call, concurrency=1)
    blocks = [block(i, "A quiet moment remains unchanged. " * 120) for i in range(20)]
    result = asyncio.run(detector.detect(blocks))
    assert len(calls) == 1
    assert result.error_code == "OPENROUTER_AUTH"
    assert result.summary.skipped_windows == result.summary.total_windows - 1


def test_missing_key_or_privacy_confirmation_keeps_text_and_local_cues(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_PRIVACY_CONFIRMED", "false")
    detector = make_live_detector()
    assert detector.configuration_error
    result = asyncio.run(detector.detect([block(0, "INT. PARKING GARAGE - NIGHT")]))
    assert result.error_code == "OPENROUTER_CONFIG"
    assert result.summary.skipped_windows == result.summary.total_windows
    assert len(result.candidates) == 1


def test_malformed_local_key_disables_live_detection_without_raising(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "token with whitespace")
    monkeypatch.setenv("OPENROUTER_PRIVACY_CONFIRMED", "true")
    detector = make_live_detector()
    assert detector.configuration_error


def test_run_can_stop_before_the_first_model_call_when_workspace_clears():
    def forbidden(_):
        raise AssertionError("Cleared workspace must not start a model call.")

    detector = LiveDetector(call=forbidden)
    result = asyncio.run(detector.detect([block(0, "The garage is quiet.")], on_progress=lambda _: False))
    assert result.summary.skipped_windows == result.summary.total_windows == 1


def test_live_detection_keeps_one_formal_marker_even_if_the_model_relabels_it():
    def call(window):
        marker, action_segment = window.primary
        relabeled = event(marker.ref, "INT. PARKING GARAGE - NIGHT").model_copy(
            update={"category": "location_shift"}
        )
        action = event(action_segment.ref, "Nora steps into view.")
        return WindowResult([relabeled, action], UsageSample())

    blocks = [block(0, "INT. PARKING GARAGE - NIGHT\nNora steps into view.")]
    result = asyncio.run(LiveDetector(call=call).detect(blocks))
    assert [candidate.category for candidate in result.candidates] == [
        "scene_heading", "subject_change",
    ]
    assert result.summary.duplicate_changes == 1


def test_quote_recovery_cannot_launch_when_original_attempt_reserved_remaining_run_budget():
    attempts = []

    def call(window):
        attempts.append(window.index)
        return WindowResult(
            [event(window.primary[0].ref, "This quote does not exist.")], UsageSample()
        )

    detector = LiveDetector(call=call, request_size=lambda window, recovery: 2_000, run_limit=Decimal("0.001"))
    result = asyncio.run(detector.detect([block(0, "A porter enters.")]))

    assert len(attempts) == 1
    assert result.error_code == "DETECTION_BUDGET_EXCEEDED"
    assert result.summary.recovery_attempts == 0
    assert result.summary.failed_windows == 1
    assert result.summary.reported_cost_usd is None
    assert result.summary.accounted_cost_usd == Decimal("0.00082944")


def test_repeated_jobs_cannot_spend_an_unknown_prior_charge_after_reopening_ledger(tmp_path):
    attempts = []

    def call(window):
        attempts.append(window.index)
        return WindowResult([], UsageSample())

    path = tmp_path / "spend.db"
    daily_limit = Decimal("0.001")
    for _ in range(2):
        detector = LiveDetector(
            call=call, request_size=lambda window, recovery: 2_000, spending=DailySpend(path, daily_limit),
        )
        result = asyncio.run(detector.detect([block(0, "A porter enters.")]))

    assert len(attempts) == 1
    assert result.error_code == "DETECTION_DAILY_BUDGET_EXCEEDED"
    assert result.summary.skipped_windows == 1


def test_valid_empty_recovery_is_distinct_from_a_recovered_change():
    def call(window):
        return WindowResult(
            [event(window.primary[0].ref, "This quote does not exist.")], UsageSample()
        )

    detector = LiveDetector(call=call, recovery_call=lambda _: WindowResult([], UsageSample()))
    result = asyncio.run(detector.detect([block(0, "A porter enters.")]))

    assert result.summary.recovery_attempts == result.summary.rejected_changes == 1
    assert result.summary.completed_windows == 1
    assert result.summary.recovered_changes == 0


def test_rate_retry_honors_provider_delay_and_stops_if_delay_cannot_fit(monkeypatch):
    delays = []
    attempts = []

    async def record_sleep(delay):
        delays.append(delay)

    def call(window):
        attempts.append(window.index)
        if len(attempts) == 1:
            raise ProviderFailure("OPENROUTER_RATE_LIMIT", retryable=True, retry_after=5)
        return WindowResult([], UsageSample())

    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    blocks = [block(0, "A porter enters.")]
    result = asyncio.run(LiveDetector(call=call).detect(blocks))
    assert delays == [5]
    assert len(attempts) == 2
    assert result.error_code is None

    attempts.clear()
    delays.clear()
    result = asyncio.run(LiveDetector(call=call, timeout=2).detect(blocks))
    assert delays == []
    assert len(attempts) == 1
    assert result.error_code == "OPENROUTER_RATE_LIMIT"


def test_rolling_schedule_starts_next_window_before_slow_request_finishes():
    third_started = Event()

    def call(window):
        if window.index == 0:
            assert third_started.wait(2)
        if window.index == 2:
            third_started.set()
        return WindowResult([], UsageSample())

    result = asyncio.run(LiveDetector(call=call, concurrency=2).detect([
        block(index, f"INT. ROOM {index} - DAY\nA porter enters.") for index in range(3)
    ]))
    assert result.summary.completed_windows == 3


def test_deadline_blocks_unscheduled_windows_but_retains_completed_ones(monkeypatch):
    clock = 0.0
    attempts = []

    def call(window):
        nonlocal clock
        attempts.append(window.index)
        clock = 20
        return WindowResult([], UsageSample())

    monkeypatch.setattr(live_detection, "monotonic", lambda: clock)
    result = asyncio.run(LiveDetector(call=call, concurrency=1, timeout=10).detect([
        block(index, f"INT. ROOM {index} - DAY\nA porter enters.") for index in range(3)
    ]))
    assert attempts == [0]
    assert result.error_code == "DETECTION_DEADLINE"
    assert result.summary.completed_windows == 1
    assert result.summary.skipped_windows == 2
