"""Export saved camera changes and their screenplay provenance."""

import re
from collections.abc import Iterator
from io import BytesIO
from operator import attrgetter

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import SourceBlock, SourceSpan, WorkspaceJob

_CAMERA_COLUMNS = (
    ("Change #", 12),
    ("PDF Page(s)", 16),
    ("Change Type", 21),
    ("Reviewed Excerpt", 48),
    ("Complete Excerpt", 76),
    ("Description", 42),
    ("Scene", 16),
    ("Review Status", 18),
    ("Scene heading", 28),
    ("From location", 20),
    ("To location", 20),
    ("Time cue", 16),
    ("Subject / focus", 22),
    ("Cue", 14),
    ("Notes", 32),
    ("Original PDF pages", 20),
    ("Original excerpt", 48),
    ("Reviewed PDF pages", 20),
    ("Visual beat", 18),
    ("Coverage mode", 18),
    ("Coverage setup", 32),
    ("Coverage timing", 32),
    ("Coverage rationale", 36),
    ("Event PDF page", 18),
)
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_MAX_CELL_BYTES = 2 * 32_767
_MAX_CELL_LINE_FEEDS = 253
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_FILL = PatternFill("solid", fgColor="24364B")
_HEADER_ALIGNMENT = Alignment(vertical="center")
_LINE_ALIGNMENT = Alignment(vertical="top", wrap_text=True)

type CellValue = str | int | None


def _excel_text(value: str) -> str:
    lines = value.split("\n", _MAX_CELL_LINE_FEEDS)
    lines[-1] = lines[-1].replace("\n", " ")
    text = _INVALID_XML.sub("\ufffd", "\n".join(lines)).encode("utf-16-le")
    if len(text) > _MAX_CELL_BYTES:
        # Set aside one UTF-16 code unit for the ellipsis and skip an incomplete surrogate pair.
        return text[:_MAX_CELL_BYTES - 2].decode("utf-16-le", errors="ignore") + "…"
    return text.decode("utf-16-le")


def _label(value: str | None) -> str | None:
    return value.replace("_", " ").capitalize() if value is not None else None


def _source_blocks(spans: list[SourceSpan], block_by_id: dict[str, SourceBlock]) -> list[SourceBlock]:
    block_ids = dict.fromkeys(span.block_id for span in spans)
    return sorted(
        (block_by_id[block_id] for block_id in block_ids if block_id in block_by_id),
        key=attrgetter("order"),
    )


def _page_ranges(blocks: list[SourceBlock]) -> str | None:
    ranges: list[tuple[int, int]] = []
    for page in sorted({block.page for block in blocks}):
        if ranges and page == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], page)
        else:
            ranges.append((page, page))
    return ", ".join(str(start) if start == end else f"{start}–{end}" for start, end in ranges) or None


def _camera_rows(job: WorkspaceJob) -> Iterator[tuple[CellValue, ...]]:
    block_by_id = {block.block_id: block for block in job.blocks}
    for number, change in enumerate(job.rows, start=1):
        original = _source_blocks(change.original_spans, block_by_id)
        reviewed = _source_blocks(change.reviewed_spans, block_by_id)
        pages = _page_ranges(original)
        reviewed_pages = _page_ranges(reviewed)
        evidence = reviewed or original
        complete_excerpt = "\n\n".join(block.original_text for block in evidence) or None
        anchor = change.reviewed_anchor
        anchor_block = block_by_id.get(anchor.block_id) if anchor else None
        coverage = change.coverage
        yield (
            number,
            reviewed_pages or pages,
            _label(change.category),
            change.reviewed_excerpt,
            complete_excerpt,
            change.description,
            change.scene_label,
            _label(change.review_status),
            change.scene_heading,
            change.from_location,
            change.to_location,
            change.time_cue,
            change.subject,
            _label(change.cue),
            change.reviewer_notes,
            pages,
            change.original_excerpt,
            reviewed_pages,
            _label(change.visual_beat),
            _label(coverage.mode) if coverage else None,
            coverage.setup if coverage else None,
            coverage.timing if coverage else None,
            coverage.rationale if coverage else None,
            anchor_block.page if anchor_block else None,
        )


def build_workbook(job: WorkspaceJob) -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Camera Changes")
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    sheet.row_dimensions[1].height = 24

    headers = []
    for index, (label, width) in enumerate(_CAMERA_COLUMNS, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
        cell = WriteOnlyCell(sheet, value=label)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _HEADER_ALIGNMENT
        headers.append(cell)
    sheet.append(headers)

    for row in _camera_rows(job):
        cells = []
        for value in row:
            cell = WriteOnlyCell(sheet, value=_excel_text(value) if isinstance(value, str) else value)
            if isinstance(value, str):
                # Never interpret script or reviewer text as an Excel formula or error.
                cell.data_type = "s"
            cell.alignment = _LINE_ALIGNMENT
            cells.append(cell)
        sheet.append(cells)

    sheet.auto_filter.ref = f"A1:{get_column_letter(len(_CAMERA_COLUMNS))}{len(job.rows) + 1}"

    with BytesIO() as output:
        workbook.save(output)
        return output.getvalue()
