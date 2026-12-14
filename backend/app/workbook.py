"""Export the saved review snapshot as an Excel workbook."""

import re
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import WorkspaceJob

_COLUMNS = (
    ("Change #", 12),
    ("Original PDF pages", 22),
    ("Scene", 16),
    ("Change type", 18),
    ("Description", 38),
    ("Reviewed excerpt", 44),
    ("Original excerpt", 44),
    ("Source block IDs", 24),
    ("Scene heading", 28),
    ("From location", 20),
    ("To location", 20),
    ("Time cue", 18),
    ("Subject / focus", 22),
    ("Cue", 14),
    ("Review status", 18),
    ("Notes", 32),
)
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_MAX_CELL_UNITS = 32_767
_MAX_LINE_FEEDS = 253


def _excel_text(value: str) -> str:
    text = _INVALID_XML.sub("\ufffd", value)
    lines = text.split("\n", maxsplit=_MAX_LINE_FEEDS)
    if len(lines) > _MAX_LINE_FEEDS:
        lines[-1] = lines[-1].replace("\n", " ")
    text = "\n".join(lines)

    encoded = text.encode("utf-16-le")
    if len(encoded) <= 2 * _MAX_CELL_UNITS:
        return text
    # Reserve one code unit for the ellipsis. A split surrogate pair drops its
    # incomplete half so the truncated cell is still valid Unicode.
    return encoded[: 2 * (_MAX_CELL_UNITS - 1)].decode("utf-16-le", errors="ignore") + "…"


def _display_label(value: str) -> str:
    return value.replace("_", " ").capitalize()


def build_workbook(job: WorkspaceJob) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Camera Changes"
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False

    header_fill = PatternFill("solid", fgColor="24364B")
    header_font = Font(bold=True, color="FFFFFF")
    header_align = Alignment(vertical="center")
    row_align = Alignment(vertical="top", wrap_text=True)
    alternating_fill = PatternFill("solid", fgColor="F0F5FA")

    sheet.row_dimensions[1].height = 26
    for column, (label, width) in enumerate(_COLUMNS, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
        cell = sheet.cell(row=1, column=column, value=label)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_align

    page_by_block = {block.block_id: block.page for block in job.blocks}
    for change_number, change in enumerate(job.rows, start=1):
        block_ids = dict.fromkeys(span.block_id for span in change.original_spans)
        pages = sorted({page_by_block[block] for block in block_ids if block in page_by_block})
        values = (
            change_number,
            ", ".join(map(str, pages)) or None,
            change.scene_label,
            _display_label(change.category),
            change.description,
            change.reviewed_excerpt,
            change.original_excerpt,
            ", ".join(block_ids) or None,
            change.scene_heading,
            change.from_location,
            change.to_location,
            change.time_cue,
            change.subject,
            _display_label(change.cue),
            _display_label(change.review_status),
            change.reviewer_notes,
        )
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=change_number + 1, column=column)
            if isinstance(value, str):
                cell.value = _excel_text(value)
                # openpyxl otherwise infers formulas and Excel error values.
                cell.data_type = "s"
            else:
                cell.value = value
            cell.alignment = row_align
            if change_number % 2 == 0:
                cell.fill = alternating_fill

    sheet.auto_filter.ref = sheet.dimensions
    with BytesIO() as output:
        workbook.save(output)
        return output.getvalue()
