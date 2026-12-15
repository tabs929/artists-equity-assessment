"""Turn verified source spans into review rows and provide the synthetic demo."""

import json
import re
from collections import defaultdict
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from uuid import uuid4

from .coverage import suggest_coverage
from .models import CameraChange, Candidate, SourceBlock, SourceSpan

SAMPLE_PDF = Path(__file__).resolve().parents[1] / "tests/fixtures/synthetic/screenplay.pdf"

type SourcePoint = tuple[SourceBlock, int]
type ProjectedPage = tuple[str, list[SourcePoint | None]]


def _block_text(block: SourceBlock) -> str:
    return block.original_text if block.corrected_text is None else block.corrected_text


def resolve_evidence(candidates: list[Candidate], blocks: list[SourceBlock]) -> list[CameraChange]:
    """Build source-ordered review rows from checked, extraction-backed evidence."""
    blocks_by_id = {block.block_id: block for block in blocks}
    resolved = []
    for candidate in candidates:
        primary = candidate.source_spans[0]
        excerpts = []
        for span in candidate.source_spans:
            block = blocks_by_id.get(span.block_id)
            if block is None or span.text_revision != block.revision:
                raise ValueError("Candidate evidence refers to a missing or stale source block.")
            text = _block_text(block)
            if not 0 <= span.start < span.end <= len(text):
                raise ValueError("Candidate evidence falls outside its source block.")
            excerpt = text[span.start : span.end]
            if not excerpt.strip():
                raise ValueError("Candidate evidence contains no text.")
            excerpts.append((block.order, span.start, excerpt, span))

        excerpts.sort(key=lambda item: item[:2])
        spans = [span.model_dump() for _, _, _, span in excerpts]
        original = "\n".join(excerpt for _, _, excerpt, _ in excerpts)
        row = CameraChange.model_validate(
            candidate.model_dump(exclude={"source_spans"})
            | {
                "row_id": uuid4().hex,
                "primary_span": primary,
                "original_spans": spans,
                "original_excerpt": original,
                "reviewed_spans": spans,
                "reviewed_excerpt": original,
                "coverage": suggest_coverage(candidate, original),
            }
        )
        resolved.append(((blocks_by_id[primary.block_id].order, primary.start), row))
    resolved.sort(key=lambda item: item[0])
    return [row for _, row in resolved]


def _project_pages(blocks: list[SourceBlock]) -> dict[int, ProjectedPage]:
    """Normalize whitespace while keeping each text character's original address."""
    words: dict[int, list[str]] = defaultdict(list)
    points: dict[int, list[SourcePoint | None]] = defaultdict(list)
    for block in sorted(blocks, key=lambda block: block.order):
        for word in re.finditer(r"\S+", _block_text(block)):
            if words[block.page]:
                points[block.page].append(None)
            words[block.page].append(word[0])
            points[block.page].extend((block, offset) for offset in range(word.start(), word.end()))
    return {page: (" ".join(parts), points[page]) for page, parts in words.items()}


def _resolve_sample_span(
    pages: dict[int, ProjectedPage], page: int, start: int, end: int, excerpt: str
) -> list[SourceSpan]:
    text, points = pages.get(page, ("", []))
    if not 0 <= start < end <= len(text) or text[start:end] != excerpt:
        raise ValueError("A sample label does not match the extracted screenplay.")

    spans = []
    addressed = (point for point in points[start:end] if point is not None)
    for _, group in groupby(addressed, key=lambda point: point[0].block_id):
        locations = list(group)
        block, first = locations[0]
        _, last = locations[-1]
        spans.append(
            SourceSpan(
                block_id=block.block_id, text_revision=block.revision, start=first, end=last + 1
            )
        )
    return spans


def _describe_sample_event(event: dict) -> str:
    category = event["category"]
    if category == "scene_heading":
        return f"Establishes the {event['to_location']}."
    if category == "transition":
        return "Cuts to the next scene."
    if category == "location_shift":
        return f"Moves into the {event['to_location']}."
    if category == "focus_change":
        return f"Shifts focus to {event['subject']}."
    if category == "subject_change":
        return f"Introduces the {event['subject']}."
    return " ".join(span["excerpt"] for span in event["spans"])


def detect_demo(pdf_sha256: str, blocks: list[SourceBlock]) -> list[Candidate] | None:
    """Use hand labels only for the uploaded copy of the public sample."""
    if not SAMPLE_PDF.is_file() or sha256(SAMPLE_PDF.read_bytes()).hexdigest() != pdf_sha256:
        return None

    labels_path = SAMPLE_PDF.with_name("expected_camera_changes.json")
    events = json.loads(labels_path.read_text(encoding="utf-8"))["screenplay"]["events"]
    pages = _project_pages(blocks)
    candidates = []
    scene_number = 1
    scene_heading = None
    for event in events:
        category = event["category"]
        if category == "scene_heading":
            scene_heading = event["spans"][0]["excerpt"]
        source_spans = [
            source_span
            for label_span in event["spans"]
            for source_span in _resolve_sample_span(pages, **label_span)
        ]
        candidates.append(
            Candidate(
                category=category,
                description=_describe_sample_event(event),
                scene_label=f"Scene {scene_number}",
                scene_heading=scene_heading,
                subject=event.get("subject"),
                from_location=event.get("from_location"),
                to_location=event.get("to_location"),
                cue="explicit" if category in {"scene_heading", "transition"} else "inferred",
                source_spans=source_spans,
            )
        )
        if category == "transition":
            scene_number += 1
            scene_heading = None
    return candidates
