"""Split screenplay text into bounded windows and ground detected changes."""

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from .detection_contracts import (
    ContextOnlyEvidence,
    DetectionWindow,
    PassageKind,
    WindowChange,
    WindowSegment,
)
from .models import Candidate, SourceBlock, SourceSpan

MAX_SEGMENT_BYTES = 1_800
MAX_PRIMARY_BYTES = 8_400
MAX_PRIMARY_BLOCKS = 12
MAX_PACKED_BLOCKS = 32
MAX_ROLE_SLICES = 48
CONTEXT_SEGMENTS = 2

_HEADING = re.compile(
    r"(?:(?:INT\.?\s*/\s*EXT\.?|EXT\.?\s*/\s*INT\.?)[ \t]+"
    r"|(?:I/E\.|INT\.|EXT\.|EST\.)[ \t]*)(\S.*)", re.IGNORECASE
)
_TRANSITION = re.compile(
    r"(?:(?:CUT|HARD CUT|SMASH CUT|JUMP CUT|DISSOLVE|WIPE|MATCH CUT|FADE) TO"
    r"|(?:CUT|FADE) TO BLACK|FADE (?:IN|OUT|UP)|CUT BACK TO|BACK TO SCENE|INTERCUT WITH"
    r"|BACK TO(?=:)|TITLE CARD(?: OVER BLACK)?(?=:))(?::|\.)?", re.IGNORECASE
)
_ROOM = re.compile(
    r"(?:LIVING ROOM|DINING ROOM|MOTEL ROOM|HOTEL ROOM|BATHROOM|BEDROOM|"
    r"KITCHEN|HALLWAY|STAIRWELL|BASEMENT|GARAGE|ATTIC)"
)
_TIME_CUES = {
    "DAY", "NIGHT", "DAWN", "DUSK", "MORNING", "AFTERNOON", "EVENING",
    "SUNRISE", "SUNSET", "MIDDAY", "MIDNIGHT", "CONTINUOUS", "LATER",
    "MOMENTS LATER", "SAME TIME",
}
_SPEAKER = re.compile(
    r"[A-Z][A-Z0-9 .’'&/#-]{0,45}(?:\s*\((?:CONT[’']?D|CONTINUED|V\.?O\.?|O\.?S\.?|O\.?C\.?)\))*"
)
_END_OF_SPEECH = re.compile(r"""[.!?…]["'”’)]*$""")
_PAREN_ACTION = re.compile(
    r"\b(?:cross(?:es|ing)?|walk(?:s|ing)?|step(?:s|ping)?|enter(?:s|ing)?|"
    r"leave(?:s)?|leaving|exit(?:s|ing)?|move(?:s)?|moving|"
    r"open(?:s|ing)?|close(?:s)?|closing|turn(?:s|ing)?|pick(?:s|ing)? up|reveal(?:s|ing)?)\b",
    re.IGNORECASE,
)
_CAMERA_DIRECTION = re.compile(r"^(?:ANGLE ON|CLOSE[- ]UP|PAN TO|TILT (?:UP|DOWN)|ZOOM IN|TRACK WITH)\b", re.IGNORECASE)


@dataclass(frozen=True)
class _Marker:
    kind: Literal["scene_heading", "transition", "location_shift"]
    line_start: int
    start: int
    end: int
    text: str
    location: str | None = None
    time_cue: str | None = None


def _current_text(block: SourceBlock) -> str:
    return block.original_text if block.corrected_text is None else block.corrected_text


def _markers(text: str) -> Iterator[_Marker]:
    line_start = 0
    for line in text.splitlines(keepends=True):
        marker = line.strip()
        start = line_start + len(line) - len(line.lstrip())
        end = start + len(marker)
        heading = _HEADING.fullmatch(marker)
        if heading:
            parts = [part.strip() for part in re.split(r"\s+[-–—]\s+", heading[1])]
            time_cue = parts[-1] if len(parts) > 1 and parts[-1].upper() in _TIME_CUES else None
            location = " - ".join(parts[:-1]) if time_cue else heading[1]
            yield _Marker("scene_heading", line_start, start, end, marker, location, time_cue)
        elif _TRANSITION.fullmatch(marker):
            yield _Marker("transition", line_start, start, end, marker)
        elif line == line.lstrip() and _ROOM.fullmatch(marker):
            yield _Marker("location_shift", line_start, start, end, marker, marker)
        line_start += len(line)


def detect_explicit(blocks: Sequence[SourceBlock]) -> list[Candidate]:
    """Recognize standalone structural markers without gating semantic analysis."""
    changes = []
    scene = 0
    heading = None
    current_location = None
    for block, sections in _classified_blocks(blocks):
        for _, _, _, marker in sections:
            if marker is None:
                continue
            if marker.kind == "scene_heading":
                scene += 1
                heading = marker.text
            previous_location = current_location
            if marker.location:
                current_location = marker.location
            changes.append(
                Candidate(
                    category=marker.kind,
                    cue="explicit",
                    description=(
                        f"Establishes {marker.location}."
                        if marker.location
                        else "Transitions to the next view."
                    ),
                    scene_label=f"Scene {scene}" if scene else None,
                    scene_heading=heading,
                    from_location=previous_location if marker.location and previous_location != current_location else None,
                    to_location=marker.location,
                    time_cue=marker.time_cue,
                    source_spans=[
                        SourceSpan(
                            block_id=block.block_id, text_revision=block.revision,
                            start=marker.start, end=marker.end,
                        )
                    ],
                )
            )
    return changes


def _bounded_parts(text: str) -> Iterator[tuple[int, str]]:
    """Yield exact slices, preferring whitespace over splitting a word."""
    data = text.encode()
    byte_start = character_start = 0
    while byte_start < len(data):
        byte_end = min(byte_start + MAX_SEGMENT_BYTES, len(data))
        while byte_end < len(data) and data[byte_end] & 0b1100_0000 == 0b1000_0000:
            byte_end -= 1
        part = data[byte_start:byte_end].decode()
        if byte_end < len(data):
            boundary = max(part.rfind(" "), part.rfind("\n"), part.rfind("\t"))
            if boundary >= len(part) // 2:
                part = part[:boundary + 1]
        yield character_start, part
        byte_start += len(part.encode())
        character_start += len(part)


type Section = tuple[int, int, PassageKind, _Marker | None]


def _indent(line: str) -> int:
    return len(line[:len(line) - len(line.lstrip())].expandtabs(4))


def _speech_column(cue: str, following: str) -> int | None:
    """Recognize a speaker when layout also supports a dialogue column."""
    cue_column, column = _indent(cue), _indent(following)
    if cue_column >= 8 and 3 <= column <= cue_column - 2 and _SPEAKER.fullmatch(cue.strip()):
        return column
    return None


def _parenthetical(line: str) -> bool:
    return line.startswith("(") and line.endswith(")")


def _classified_blocks(blocks: Sequence[SourceBlock]) -> Iterator[tuple[SourceBlock, list[Section]]]:
    """Read exact slices while inferring roles from screenplay layout."""
    ordered = [(block, _current_text(block).splitlines(keepends=True))
               for block in sorted(blocks, key=lambda item: item.order)]
    dialogue_column = None
    can_continue = False
    for index, (block, lines) in enumerate(ordered):
        text = "".join(lines)
        markers = {marker.line_start: marker for marker in _markers(text)}
        next_lines = ordered[index + 1][1] if index + 1 < len(ordered) else ()
        next_spoken_line = next((line for line in next_lines if line.strip() and not _parenthetical(line.strip())), "")
        following_lines = []
        for line in reversed(lines):
            following_lines.append(next_spoken_line)
            if line.strip() and not _parenthetical(line.strip()):
                next_spoken_line = line
        if not can_continue:
            dialogue_column = None
        sections: list[Section] = []
        offset = 0
        spoken = ""
        for i, line in enumerate(lines):
            stripped = line.strip()
            marker = markers.get(offset)
            following = following_lines[-i - 1]
            cue_column = _speech_column(line, following) if marker is None else None
            if not stripped:
                kind = sections[-1][2] if sections else "unknown"
                marker = None
            elif (
                marker is None and _CAMERA_DIRECTION.match(stripped)
                and (dialogue_column is None or _indent(line) < dialogue_column or cue_column is not None)
            ):
                dialogue_column, kind = None, "action"
                spoken = ""
            elif cue_column is not None:
                dialogue_column, kind = cue_column, "dialogue"
                spoken = ""
            elif dialogue_column is not None and _indent(line) >= dialogue_column:
                marker = None
                if _parenthetical(stripped) and _PAREN_ACTION.search(stripped):
                    kind = "action"
                else:
                    kind = "dialogue"
                    if not _parenthetical(stripped):
                        spoken = stripped
            elif marker is not None:
                dialogue_column, kind = None, "marker"
                spoken = ""
            else:
                dialogue_column = None
                spoken = ""
                kind = "action" if _indent(line) < 3 and not stripped.isupper() else "unknown"
            end = offset + len(line)
            if sections and marker is None and sections[-1][3] is None and (
                kind == sections[-1][2] or {kind, sections[-1][2]} == {"action", "unknown"}
            ):
                start, _, last_kind, _ = sections[-1]
                if last_kind != kind:
                    kind = "unknown"
                sections[-1] = (start, end, kind, None)
            else:
                sections.append((offset, end, kind, marker))
            offset = end
        can_continue = dialogue_column is not None and (not spoken or not _END_OF_SPEECH.search(spoken))
        if sections:
            yield block, sections


def _window_segments(
    blocks: Sequence[SourceBlock],
) -> Iterator[tuple[WindowSegment, _Marker | None]]:
    for block, sections in _classified_blocks(blocks):
        text = _current_text(block)
        for start, end, kind, marker in sections:
            if not text[start:end].strip():
                continue
            for offset, part in _bounded_parts(text[start:end]):
                beginning = start + offset
                ref = block.block_id if part == text else f"{block.block_id}@{beginning}"
                yield (
                    WindowSegment(
                        ref=ref, block_id=block.block_id, page=block.page,
                        revision=block.revision, start=beginning, text=part, kind=kind,
                    ),
                    marker if not offset and marker and marker.location else None,
                )


def build_windows(
    blocks: Sequence[SourceBlock], *, pack_short_scenes: bool = False,
) -> list[DetectionWindow]:
    """Assign every text segment one primary owner with adjacent read-only context."""
    segments = []
    groups: list[tuple[int, int, _Marker | None]] = []
    first = total_bytes = 0
    heading = None
    location = None
    previous_location = None
    scene = 0
    primary_blocks: set[str] = set()
    block_limit = MAX_PACKED_BLOCKS if pack_short_scenes else MAX_PRIMARY_BLOCKS
    for segment, new_heading in _window_segments(blocks):
        end = len(segments)
        segment_bytes = len(segment.text.encode())
        if first < end and (
            (new_heading is not None and not pack_short_scenes)
            or (segment.block_id not in primary_blocks and len(primary_blocks) >= block_limit)
            or end - first >= MAX_ROLE_SLICES
            or total_bytes + segment_bytes > MAX_PRIMARY_BYTES
        ):
            groups.append((first, end, heading))
            first = end
            total_bytes = 0
            primary_blocks.clear()
        if new_heading is not None and new_heading.kind == "scene_heading":
            heading = new_heading
            scene += 1
            location, previous_location = new_heading.location, None
        elif new_heading is not None and new_heading.location != location:
            previous_location, location = location, new_heading.location
        if location is not None:
            segment = replace(
                segment, scene_heading=heading.text if heading else None, location=location,
                time_cue=heading.time_cue if heading else None,
                scene_label=f"Scene {scene}" if scene else None, previous_location=previous_location,
                scene_location=heading.location if heading else None,
            )
        segments.append(segment)
        primary_blocks.add(segment.block_id)
        total_bytes += segment_bytes

    if first < len(segments):
        groups.append((first, len(segments), heading))

    return [
        DetectionWindow(
            index=index,
            primary=tuple(segments[first:end]),
            before=tuple(segments[max(0, first - CONTEXT_SEGMENTS):first]),
            after=tuple(segments[end:end + CONTEXT_SEGMENTS]),
            scene_heading=heading.text if heading is not None and not pack_short_scenes else None,
            location=heading.location if heading is not None and not pack_short_scenes else None,
            time_cue=heading.time_cue if heading is not None and not pack_short_scenes else None,
        )
        for index, (first, end, heading) in enumerate(groups)
    ]


def _normalized(value: str) -> str:
    return " ".join(re.findall(r"\w+", value.casefold()))


def _quote_offsets(text: str, quote: str) -> tuple[int, int]:
    start = text.find(quote)
    if start >= 0:
        if text.find(quote, start + 1) < 0:
            return start, start + len(quote)
    else:
        # PDF layout can wrap a line that the model quotes with ordinary spaces.
        # Allow layout whitespace only and recover the original character offsets.
        pattern = r"\s+".join(re.escape(part) for part in quote.split())
        matches = re.finditer(rf"(?=({pattern}))", text)
        match = next(matches, None)
        if match is not None and next(matches, None) is None:
            return match.span(1)
    raise ValueError("Evidence must identify one unambiguous passage in its cited block.")


def ground_change(change: WindowChange, window: DetectionWindow) -> Candidate:
    """Anchor model quotes to the original text of the supplied window."""
    primary = {segment.ref for segment in window.primary}
    segments = {
        segment.ref: segment for segment in (*window.before, *window.primary, *window.after)
    }
    if not change.evidence or change.evidence[0].block_id not in primary:
        raise ValueError("The first evidence span must anchor in a primary block.")
    anchor = segments[change.evidence[0].block_id]
    if anchor.kind == "dialogue":
        _quote_offsets(anchor.text, change.evidence[0].quote)
        raise ContextOnlyEvidence("Spoken dialogue provides context only.")

    spans: dict[tuple[str, int, int], SourceSpan] = {}
    for evidence in change.evidence:
        segment = segments.get(evidence.block_id)
        if segment is None or not evidence.quote.strip():
            raise ValueError("Evidence must identify an available block and quote.")
        local_start, local_end = _quote_offsets(segment.text, evidence.quote)
        start = segment.start + local_start
        end = segment.start + local_end
        spans[(segment.block_id, start, end)] = SourceSpan(
            block_id=segment.block_id, text_revision=segment.revision, start=start, end=end
        )

    visible_context = [
        f" {_normalized(value)} "
        for value in (
            anchor.location or window.location, anchor.time_cue or window.time_cue,
            anchor.previous_location, anchor.scene_location,
            *(item.text for item in segments.values()
              if item.scene_label == anchor.scene_label and item.can_anchor_event),
        )
        if value
    ]

    def supported(value: str | None) -> str | None:
        words = _normalized(value) if value else ""
        return value if words and any(f" {words} " in item for item in visible_context) else None

    destination = supported(change.to_location)
    origin = supported(change.from_location)
    active_room = anchor.location or window.location
    if change.category == "location_shift" and destination and active_room and not origin:
        if _normalized(destination).removeprefix("the ") != _normalized(active_room).removeprefix("the "):
            origin = active_room

    cue = "explicit" if _CAMERA_DIRECTION.match(change.evidence[0].quote.strip()) else change.cue
    return Candidate(
        category=change.category, description=change.description, cue=cue,
        source_spans=list(spans.values()), scene_heading=anchor.scene_heading or window.scene_heading,
        scene_label=anchor.scene_label, visual_beat=change.visual_beat,
        subject=supported(change.subject), from_location=origin,
        to_location=destination, time_cue=supported(change.time_cue),
    )


def _overlap(left: SourceSpan, right: SourceSpan) -> int:
    if (left.block_id, left.text_revision) != (right.block_id, right.text_revision):
        return 0
    return max(0, min(left.end, right.end) - max(left.start, right.start))


def _same_beat(left: Candidate, right: Candidate) -> bool:
    left_size = sum(span.end - span.start for span in left.source_spans)
    right_size = sum(span.end - span.start for span in right.source_spans)
    left_overlap = sum(
        max(_overlap(span, other) for other in right.source_spans) for span in left.source_spans
    )
    right_overlap = sum(
        max(_overlap(span, other) for other in left.source_spans) for span in right.source_spans
    )
    # A model may cite only the name inside a formal slugline. Within action,
    # require substantial overlap in both directions to preserve distinct beats.
    size = (
        min(left_size, right_size)
        if left.category in {"scene_heading", "transition"}
        else max(left_size, right_size)
    )
    return min(left_overlap, right_overlap) * 3 >= size * 2


def merge_candidates(
    candidates: Sequence[Candidate], blocks: Sequence[SourceBlock],
    *, explicit_markers: Sequence[Candidate] = (),
) -> list[Candidate]:
    """Collapse overlapping evidence for the same event without merging by prose."""
    order = {block.block_id: block.order for block in blocks}
    trusted_by_block: dict[str, list[tuple[str, SourceSpan]]] = defaultdict(list)
    for marker in explicit_markers:
        span = marker.source_spans[0]
        trusted_by_block[span.block_id].append((marker.category, span))

    def source_order(candidate: Candidate) -> tuple[int, int]:
        primary = candidate.source_spans[0]
        return order[primary.block_id], primary.start

    merged = []
    by_source: dict[tuple[str, str], set[int]] = defaultdict(set)
    for candidate in sorted(candidates, key=source_order):
        first_block = candidate.source_spans[0].block_id
        if any(
            category != candidate.category
            and all(
                _overlap(span, marker) == span.end - span.start
                for span in candidate.source_spans
            )
            for category, marker in trusted_by_block[first_block]
        ):
            continue
        locations = {(candidate.category, span.block_id) for span in candidate.source_spans}
        nearby = set().union(*(by_source[location] for location in locations))
        duplicates = [index for index in sorted(nearby) if _same_beat(candidate, merged[index])]
        if not duplicates:
            index = len(merged)
            merged.append(candidate)
        elif len(duplicates) == 1 and candidate.cue == "explicit" and merged[duplicates[0]].cue != "explicit":
            index = duplicates[0]
            merged[index] = candidate
        else:
            continue
        for location in locations:
            by_source[location].add(index)

    return sorted(merged, key=source_order)
