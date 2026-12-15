"""Export saved camera changes and their screenplay provenance."""

import re
from collections.abc import Iterator
from io import BytesIO
from itertools import zip_longest
from operator import attrgetter

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import SourceBlock, SourceSpan, WorkspaceJob

_CAMERA_COLUMNS = (
    ("Change #", 12), ("Original PDF pages", 20), ("Scene", 16),
    ("Change type", 18), ("Description", 42), ("Reviewed excerpt", 48),
    ("Original excerpt", 48), ("Source block IDs", 22), ("Scene heading", 28),
    ("From location", 20), ("To location", 20), ("Time cue", 16),
    ("Subject / focus", 22), ("Cue", 14), ("Review status", 18), ("Notes", 32),
    ("Reviewed PDF pages", 20), ("Reviewed source block IDs", 24),
    ("Visual beat", 18), ("Coverage mode", 18), ("Coverage setup", 32),
    ("Coverage timing", 32), ("Coverage rationale", 36), ("Event PDF page", 18),
)
_SCREENPLAY_COLUMNS = (("S.No.", 10), ("PDF Page", 13), ("Script Line", 100))
_CORRECTION_COLUMNS = (
    ("PDF Page", 13), ("Source block ID", 22), ("Original text", 64), ("Corrected text", 64),
)
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_MAX_CELL_BYTES = 2 * 32_767
_MAX_CELL_LINE_FEEDS = 253
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_FILL = PatternFill("solid", fgColor="24364B")
_HEADER_ALIGNMENT = Alignment(vertical="center")
_LINE_ALIGNMENT = Alignment(vertical="top", wrap_text=True)
type CellValue = str | int | None


def _cell_text(line: str) -> Iterator[str]:
    remaining = _INVALID_XML.sub("\ufffd", line).encode("utf-16-le")
    while len(remaining) > _MAX_CELL_BYTES:
        # A surrogate pair crossing the cell boundary belongs in the next cell.
        fragment = remaining[:_MAX_CELL_BYTES].decode("utf-16-le", errors="ignore")
        yield fragment
        remaining = remaining[len(fragment.encode("utf-16-le")) :]
    yield remaining.decode("utf-16-le")


def _correction_parts(value: str) -> Iterator[str]:
    for fragment in _cell_text(value):
        lines = fragment.split("\n")
        for start in range(0, len(lines), _MAX_CELL_LINE_FEEDS):
            end = start + _MAX_CELL_LINE_FEEDS
            part = "\n".join(lines[start:end])
            yield part + "\n" if end < len(lines) else part


def _excel_text(value: str) -> str:
    lines = value.split("\n", _MAX_CELL_LINE_FEEDS)
    lines[-1] = lines[-1].replace("\n", " ")
    parts = _cell_text("\n".join(lines))
    first = next(parts)
    if next(parts, None) is not None:
        return first[:-1] + "…"
    return first


def _write_sheet(
    workbook: Workbook, name: str, columns: tuple[tuple[str, int], ...],
    rows: Iterator[tuple[CellValue, ...]],
) -> None:
    sheet = workbook.create_sheet(name)
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    sheet.row_dimensions[1].height = 24

    headers = []
    for index, (label, width) in enumerate(columns, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
        cell = WriteOnlyCell(sheet, value=label)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _HEADER_ALIGNMENT
        headers.append(cell)
    sheet.append(headers)

    last_row = 1
    for row in rows:
        cells = []
        for value in row:
            cell = WriteOnlyCell(sheet, value=_excel_text(value) if isinstance(value, str) else value)
            if isinstance(value, str):
                # Never interpret script or reviewer text as an Excel formula or error.
                cell.data_type = "s"
            cell.alignment = _LINE_ALIGNMENT
            cells.append(cell)
        sheet.append(cells)
        last_row += 1

    sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{last_row}"


def _label(value: str | None) -> str | None:
    return value.replace("_", " ").capitalize() if value is not None else None


def _source_columns(spans: list[SourceSpan], page_by_block: dict[str, int]) -> tuple[str | None, str | None]:
    block_ids = dict.fromkeys(span.block_id for span in spans)
    pages = sorted({page_by_block[block] for block in block_ids if block in page_by_block})
    return ", ".join(map(str, pages)) or None, ", ".join(block_ids) or None


def _camera_rows(job: WorkspaceJob) -> Iterator[tuple[CellValue, ...]]:
    page_by_block = {block.block_id: block.page for block in job.blocks}
    for number, change in enumerate(job.rows, start=1):
        pages, blocks = _source_columns(change.original_spans, page_by_block)
        reviewed_pages, reviewed_blocks = _source_columns(change.reviewed_spans, page_by_block)
        anchor = change.reviewed_anchor
        coverage = change.coverage
        yield (
            number, pages, change.scene_label, _label(change.category), change.description,
            change.reviewed_excerpt, change.original_excerpt, blocks, change.scene_heading,
            change.from_location, change.to_location, change.time_cue, change.subject,
            _label(change.cue), _label(change.review_status), change.reviewer_notes,
            reviewed_pages, reviewed_blocks, _label(change.visual_beat),
            _label(coverage.mode) if coverage else None, coverage.setup if coverage else None,
            coverage.timing if coverage else None, coverage.rationale if coverage else None,
            page_by_block.get(anchor.block_id) if anchor else None,
        )


def _screenplay_rows(blocks: list[SourceBlock]) -> Iterator[tuple[CellValue, ...]]:
    lines = ((block.page, line) for block in blocks for line in block.original_text.splitlines())
    for number, (page, line) in enumerate(lines, start=1):
        for fragment in _cell_text(line):
            yield number, page, fragment


def _correction_rows(blocks: list[SourceBlock]) -> Iterator[tuple[CellValue, ...]]:
    for block in blocks:
        if block.corrected_text is not None:
            for original, corrected in zip_longest(
                _correction_parts(block.original_text), _correction_parts(block.corrected_text),
            ):
                yield block.page, block.block_id, original, corrected


def _coverage_rows(job: WorkspaceJob) -> Iterator[tuple[CellValue, ...]]:
    yield "Status", "Partial"
    if job.error_summary:
        yield "Review note", job.error_summary
    summary = job.detection_summary
    if summary is not None:
        if summary.unreviewed_pages:
            yield "PDF pages needing review", ", ".join(map(str, summary.unreviewed_pages))
        yield "Total analysis windows", summary.total_windows
        yield "Completed windows", summary.completed_windows
        yield "Failed windows", summary.failed_windows
        yield "Skipped windows", summary.skipped_windows


def build_workbook(job: WorkspaceJob) -> bytes:
    workbook = Workbook(write_only=True)
    blocks = sorted(job.blocks, key=attrgetter("order"))
    _write_sheet(workbook, "Camera Changes", _CAMERA_COLUMNS, _camera_rows(job))
    _write_sheet(workbook, "Screenplay", _SCREENPLAY_COLUMNS, _screenplay_rows(blocks))
    if any(block.corrected_text is not None for block in blocks):
        _write_sheet(workbook, "Script Corrections", _CORRECTION_COLUMNS, _correction_rows(blocks))
    if job.status == "partial":
        _write_sheet(workbook, "Analysis Coverage", (("Metric", 28), ("Value", 60)), _coverage_rows(job))

    with BytesIO() as output:
        workbook.save(output)
        return output.getvalue()
