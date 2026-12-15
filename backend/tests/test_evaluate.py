import asyncio
from pathlib import Path
from shutil import copytree

import pytest

from app.evaluate import (
    FIXTURES,
    Event,
    PageSpan,
    evaluate_fixtures,
    match_events,
    score_candidates,
)
from app.models import Candidate, SourceBlock, SourceSpan


def event(start, end, category="location_shift"):
    return Event(category, (PageSpan(1, start, end),))


def test_matching_maximizes_count_before_overlap():
    predicted = [event(0, 15), event(0, 4)]
    expected = [event(0, 10), event(10, 20)]

    assert match_events(predicted, expected) == [(1, 0), (0, 1)]


def test_matching_uses_overlap_and_then_document_order():
    predicted = [event(6, 12), event(0, 6), event(0, 6), event(0, 9, "focus_change")]

    assert match_events(predicted, [event(0, 9)]) == [(1, 0)]


def test_strict_matching_rejects_support_only_wrong_page_or_broad_overlap():
    label = event(10, 20)
    broad = event(10, 32)
    wrong_page = Event(label.category, (PageSpan(1, 10, 20), PageSpan(2, 10, 20)), PageSpan(2, 10, 20))
    early = event(8, 20)
    tight = event(12, 20)

    for prediction in (broad, wrong_page, early):
        assert match_events([prediction], [label]) == [(0, 0)]
        assert match_events([prediction], [label], strict_primary=True) == []
    assert match_events([tight], [label], strict_primary=True) == [(0, 0)]


def span(start, end):
    return {"page": 1, "start": start, "end": end}


def candidate(start, end, category="location_shift", revision=0):
    return Candidate(
        category=category,
        description="Cut.",
        cue="explicit" if category == "scene_heading" else "inferred",
        source_spans=[SourceSpan(block_id="p01", text_revision=revision, start=start, end=end)],
    )


def test_scoring_projects_block_offsets_and_counts_misses_duplicates_and_bad_anchors():
    blocks = [SourceBlock(block_id="p01", page=1, order=0, original_text="INT.\n HALL  Past")]
    labels = {
        "events": [
            {"category": "scene_heading", "spans": [span(0, 4)]},
            {"category": "location_shift", "spans": [span(5, 9)]},
            {"category": "focus_change", "spans": [span(5, 9)]},
        ],
        "hard_negatives": [{"span": span(10, 14)}],
    }
    predictions = [
        candidate(0, 4, "scene_heading"),
        candidate(6, 10),
        candidate(6, 10),
        candidate(12, 16),
        candidate(6, 10, revision=1),
    ]

    scores = score_candidates(predictions, blocks, labels)

    assert scores["explicit"] == {
        "true_positives": 1, "false_positives": 0, "misses": 0, "precision": 1, "recall": 1,
    }
    assert scores["implicit"] == {
        "true_positives": 1, "false_positives": 3, "misses": 1, "precision": 0.25, "recall": 0.5,
    }
    assert scores["bad_anchors"] == 1
    assert scores["duplicate_predictions"] == 1
    assert scores["hard_negative_overlaps"] == 1
    assert scores["strict_primary"]["implicit"] == scores["implicit"]


def test_mock_fixture_report_distinguishes_unevaluated_variants():
    report = asyncio.run(evaluate_fixtures(FIXTURES, provider="mock", split="all"))

    fixtures = {fixture["fixture"]: fixture for fixture in report["fixtures"]}
    assert fixtures["screenplay"]["scores"]["overall"]["true_positives"] == 7
    assert fixtures["prose"]["status"] == fixtures["holdout"]["status"] == "skipped"
    assert report["aggregate"]["overall"]["true_positives"] == 7
    assert report["provider"] == "mock"


def test_exact_repeats_without_a_label_count_only_additional_predictions_as_duplicates():
    blocks = [SourceBlock(block_id="p01", page=1, order=0, original_text="The balcony")]
    labels = {"events": [], "hard_negatives": []}

    scores = score_candidates([candidate(0, 11)] * 3, blocks, labels)

    assert scores["duplicate_predictions"] == 2
    assert scores["implicit"]["false_positives"] == 3
    assert scores["implicit"]["recall"] is None


def test_tuning_split_keeps_holdout_out_of_default_report():
    report = asyncio.run(evaluate_fixtures(FIXTURES, provider="mock"))

    assert [fixture["fixture"] for fixture in report["fixtures"]] == ["screenplay", "prose"]


def test_live_evaluation_rejects_changed_fixture_before_contacting_provider(tmp_path: Path):
    copied_fixtures = tmp_path / "fixtures"
    copytree(FIXTURES, copied_fixtures)
    (copied_fixtures / "screenplay.pdf").write_bytes(b"%PDF-1.7")

    with pytest.raises(ValueError, match="approved synthetic fixture"):
        asyncio.run(evaluate_fixtures(copied_fixtures, provider="openrouter", limit=1))
