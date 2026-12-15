"""Score source-anchored detections against the approved synthetic screenplays."""

import argparse
import asyncio
import json
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from .detection import SAMPLE_PDF, _project_pages, detect_demo
from .models import Candidate, SourceBlock
from .openrouter import PROMPT_VERSION
from .pdf_worker import extract_blocks

FIXTURES = SAMPLE_PDF.parent
# Live evaluation may transmit only these reviewed, synthetic fixture bytes.
_FIXTURE_HASHES = {
    "expected_camera_changes.json": "2f12d68b6c5aaaa28355620f233d4b112f2b77304e3e09e06ba5089d313f631d",
    "screenplay.pdf": "a961ed79feba24711ce0faa7ed9e48fa26564136484ac3c951414069eafce56d",
    "prose.pdf": "30fa04f41855346c415e468ee507a64e808157350595b0b823b14e59436ae371",
    "holdout.pdf": "9a1a4accae0475ae7fa03eca5c6cd49b12639e07f16d95cd1893f42e40979133",
}
_EXPLICIT = {"scene_heading", "transition"}
_GROUPS = ("overall", "explicit", "implicit")
_COUNT_KEYS = ("true_positives", "false_positives", "misses")
_DIAGNOSTICS = ("bad_anchors", "duplicate_predictions", "hard_negative_overlaps")


class EvaluationError(ValueError):
    """An evaluation error safe to display without provider or script content."""


@dataclass(frozen=True, order=True)
class PageSpan:
    page: int
    start: int
    end: int


@dataclass(frozen=True)
class Event:
    category: str
    spans: tuple[PageSpan, ...]
    primary: PageSpan | None = field(default=None, compare=False)


def _coalesce(spans: tuple[PageSpan, ...]) -> tuple[PageSpan, ...]:
    merged: list[PageSpan] = []
    for span in sorted(spans):
        if merged and merged[-1].page == span.page and span.start <= merged[-1].end:
            previous = merged[-1]
            merged[-1] = PageSpan(previous.page, previous.start, max(previous.end, span.end))
        else:
            merged.append(span)
    return tuple(merged)


def _overlap(left: tuple[PageSpan, ...], right: tuple[PageSpan, ...]) -> int:
    return sum(
        max(0, min(one.end, two.end) - max(one.start, two.start))
        for one in left
        for two in right
        if one.page == two.page
    )


def _event_order(event: Event) -> PageSpan:
    return min(event.spans)


def _primary_overlap(predicted: Event, expected: Event) -> int:
    """Require a precise primary anchor independently of supporting excerpts."""
    first = predicted.primary or predicted.spans[0]
    label = expected.primary or expected.spans[0]
    if first.page != label.page or not label.start <= first.start < label.end:
        return 0
    intersection = min(first.end, label.end) - first.start
    union = max(first.end, label.end) - label.start
    return intersection if 2 * intersection >= union else 0


def _match_category(
    predicted: list[Event], expected: list[Event], predictions: list[int], labels: list[int],
    *, strict_primary: bool,
) -> list[tuple[int, int]]:
    """Optimize cardinality, overlap, then source order for a small label set."""
    if len(labels) > 12:
        raise EvaluationError("A fixture has too many labels of the same category to score.")
    if not labels or not predictions:
        return []

    # State is the bit set of labels paired so far. Each state keeps the most
    # overlapping assignment, preferring earlier source positions on ties.
    label_spans = [_coalesce(expected[label].spans) for label in labels]
    paths: dict[int, tuple[int, tuple[tuple[int, int], ...]]] = {0: (0, ())}
    for row, prediction in enumerate(predictions):
        spans = _coalesce(predicted[prediction].spans)
        if strict_primary:
            overlaps = [_primary_overlap(predicted[prediction], expected[label]) for label in labels]
        else:
            overlaps = [_overlap(spans, label) for label in label_spans]
        next_paths = paths.copy()
        for mask, (score, pairs) in paths.items():
            for column, overlap in enumerate(overlaps):
                bit = 1 << column
                if not overlap or mask & bit:
                    continue
                new_mask = mask | bit
                new_score = score + overlap
                new_pairs = (*pairs, (row, column))
                previous = next_paths.get(new_mask)
                if previous is None or (-new_score, new_pairs) < (-previous[0], previous[1]):
                    next_paths[new_mask] = (new_score, new_pairs)
        paths = next_paths

    _, (_, pairs) = min(
        paths.items(), key=lambda item: (-item[0].bit_count(), -item[1][0], item[1][1])
    )
    return [(predictions[prediction], labels[label]) for prediction, label in pairs]


def match_events(
    predicted: list[Event], expected: list[Event], *, strict_primary: bool = False,
) -> list[tuple[int, int]]:
    """Return pairs of prediction/label indices in source order."""
    predictions: dict[str, list[int]] = defaultdict(list)
    labels: dict[str, list[int]] = defaultdict(list)
    for index in sorted(range(len(predicted)), key=lambda index: _event_order(predicted[index])):
        predictions[predicted[index].category].append(index)
    for index in sorted(range(len(expected)), key=lambda index: _event_order(expected[index])):
        labels[expected[index].category].append(index)

    pairs = [
        pair
        for category, indexes in predictions.items()
        for pair in _match_category(predicted, expected, indexes, labels[category], strict_primary=strict_primary)
    ]
    return sorted(pairs, key=lambda pair: (_event_order(predicted[pair[0]]), *pair))


def _label_span(span: dict) -> PageSpan:
    return PageSpan(span["page"], span["start"], span["end"])


def _project_predictions(
    candidates: list[Candidate], blocks: list[SourceBlock]
) -> tuple[list[Event], list[Candidate]]:
    offsets: dict[str, list[tuple[int, int]]] = defaultdict(list)
    blocks_by_id = {block.block_id: block for block in blocks}
    for _, points in _project_pages(blocks).values():
        for offset, point in enumerate(points):
            if point is not None:
                block, block_offset = point
                offsets[block.block_id].append((block_offset, offset))

    projected = []
    invalid = []
    for candidate in candidates:
        spans = []
        for span in candidate.source_spans:
            block = blocks_by_id.get(span.block_id)
            if block is None or block.revision != span.text_revision:
                break
            text = block.original_text if block.corrected_text is None else block.corrected_text
            if not 0 <= span.start < span.end <= len(text):
                break
            positions = offsets[block.block_id]
            first = bisect_left(positions, (span.start, -1))
            last = bisect_left(positions, (span.end, -1))
            if first == last:
                break
            spans.append(PageSpan(block.page, positions[first][1], positions[last - 1][1] + 1))
        else:
            projected.append(Event(candidate.category, _coalesce(tuple(spans)), spans[0]))
            continue
        invalid.append(candidate)
    return projected, invalid


def _metrics(true_positives: int, false_positives: int, misses: int) -> dict:
    predictions = true_positives + false_positives
    labels = true_positives + misses
    return {
        "true_positives": true_positives,
        "false_positives": false_positives,
        "misses": misses,
        "precision": true_positives / predictions if predictions else None,
        "recall": true_positives / labels if labels else None,
    }


def _group(category: str) -> str:
    return "explicit" if category in _EXPLICIT else "implicit"


def _score_matches(
    candidates: list[Candidate], predicted: list[Event], expected: list[Event], matched: set[int],
) -> dict:
    scores = {}
    for group in _GROUPS:
        true_positives = sum(
            group == "overall" or _group(predicted[index].category) == group
            for index in matched
        )
        prediction_count = sum(group == "overall" or _group(item.category) == group for item in candidates)
        label_count = sum(group == "overall" or _group(item.category) == group for item in expected)
        scores[group] = _metrics(
            true_positives, prediction_count - true_positives, label_count - true_positives
        )
    return scores


def score_candidates(candidates: list[Candidate], blocks: list[SourceBlock], labels: dict) -> dict:
    expected = []
    for event in labels["events"]:
        spans = tuple(map(_label_span, event["spans"]))
        expected.append(Event(event["category"], _coalesce(spans), spans[0]))
    negatives = [_label_span(item["span"]) for item in labels["hard_negatives"]]
    predicted, invalid = _project_predictions(candidates, blocks)
    pairs = match_events(predicted, expected)
    matched_predictions = {prediction for prediction, _ in pairs}
    matched_labels = {label for _, label in pairs}

    # Separate diagnostics from the one-to-one scores. A duplicate prediction
    # is always unmatched and either repeats an anchor or overlaps a taken label.
    seen = {predicted[index] for index in matched_predictions}
    duplicates = 0
    for index, event in enumerate(predicted):
        if index in matched_predictions:
            continue
        if event in seen or any(
            event.category == expected[label].category
            and _overlap(event.spans, expected[label].spans)
            for label in matched_labels
        ):
            duplicates += 1
        seen.add(event)

    strict_matches = {prediction for prediction, _ in match_events(predicted, expected, strict_primary=True)}
    return _score_matches(candidates, predicted, expected, matched_predictions) | {
        "strict_primary": _score_matches(candidates, predicted, expected, strict_matches),
        "bad_anchors": len(invalid),
        "duplicate_predictions": duplicates,
        "hard_negative_overlaps": sum(
            any(_overlap(event.spans, (negative,)) for negative in negatives) for event in predicted
        ),
    }


def _read_fixture(directory: Path, name: str) -> bytes:
    # The fixed fixtures are all well under 64 KiB. Reject changed files without
    # buffering an unbounded user-selected input.
    with (directory / name).open("rb") as source:
        data = source.read(64 * 1024 + 1)
    if sha256(data).hexdigest() != _FIXTURE_HASHES[name]:
        raise EvaluationError(f"{name} is not an approved synthetic fixture.")
    return data


def _aggregate_metrics(scored: list[dict]) -> dict:
    return {
        group: _metrics(*(sum(item[group][key] for item in scored) for key in _COUNT_KEYS))
        for group in _GROUPS
    }


def _aggregate(scored: list[dict]) -> dict:
    return _aggregate_metrics(scored) | {
        "strict_primary": _aggregate_metrics([scores["strict_primary"] for scores in scored]),
        **{key: sum(item[key] for item in scored) for key in _DIAGNOSTICS},
    }


async def evaluate_fixtures(
    directory: Path, *, provider: str, split: str = "tuning", limit: int | None = None,
) -> dict:
    if provider not in {"mock", "openrouter"}:
        raise EvaluationError("Choose the mock or OpenRouter provider.")
    if split not in {"tuning", "holdout", "all"}:
        raise EvaluationError("Choose the tuning, holdout, or all fixture split.")
    if limit is not None and limit < 1:
        raise EvaluationError("The fixture limit must be positive.")
    catalog = json.loads(_read_fixture(directory, "expected_camera_changes.json"))
    names = [name for name, fixture in catalog.items() if split == "all" or fixture["split"] == split]
    selected = [(name, _read_fixture(directory, f"{name}.pdf")) for name in names[:limit]]

    detector = None
    if provider == "openrouter":
        from .live_detection import make_live_detector

        detector = make_live_detector()
        if detector.configuration_error:
            raise EvaluationError(
                "Live evaluation requires a configured OpenRouter key, model, and provider."
            )

    fixtures = []
    scored = []
    for name, data in selected:
        started = perf_counter()
        blocks = extract_blocks(data)
        analysis_started = perf_counter()
        record = {
            "fixture": name, "split": catalog[name]["split"], "status": "evaluated",
            "extraction_ms": round((analysis_started - started) * 1000),
        }
        if detector is None:
            candidates = detect_demo(sha256(data).hexdigest(), blocks)
            if candidates is None:
                fixtures.append(
                    record | {"status": "skipped", "reason": "No mock detections for this fixture."}
                )
                continue
        else:
            detected = await detector.detect(blocks)
            candidates = detected.candidates
            record["detection"] = detected.summary.model_dump(mode="json")
            first = detected.summary.first_implicit_result_ms
            record["first_implicit_result_ms"] = None if first is None else record["extraction_ms"] + first
            if detected.error_code:
                record.update(status="incomplete", error_code=detected.error_code)

        record["analysis_ms"] = round((perf_counter() - analysis_started) * 1000)
        record["elapsed_ms"] = round((perf_counter() - started) * 1000)
        scores = score_candidates(candidates, blocks, catalog[name])
        scored.append(scores)
        fixtures.append(record | {"scores": scores})

    report = {
        "provider": provider,
        "prompt_version": PROMPT_VERSION if provider == "openrouter" else None,
        "split": split,
        "evaluated_fixtures": len(scored),
        "incomplete_fixtures": sum(item["status"] == "incomplete" for item in fixtures),
        "skipped_fixtures": sum(item["status"] == "skipped" for item in fixtures),
        "fixtures": fixtures,
        "aggregate": _aggregate(scored),
    }
    return report


def _positive_limit(value: str) -> int:
    limit = int(value)
    if limit < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return limit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    parser.add_argument("--provider", choices=("mock", "openrouter"), default="mock")
    parser.add_argument("--split", choices=("tuning", "holdout", "all"), default="tuning")
    parser.add_argument("--limit", type=_positive_limit)
    args = parser.parse_args()

    try:
        report = asyncio.run(
            evaluate_fixtures(
                args.fixtures, provider=args.provider, split=args.split,
                limit=args.limit,
            )
        )
    except OSError:
        parser.exit(2, "Evaluation could not read the approved synthetic fixture files.\n")
    except EvaluationError as error:
        parser.exit(2, f"{error}\n")

    print(json.dumps(report, indent=2))
    if any(fixture["status"] == "incomplete" for fixture in report["fixtures"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
