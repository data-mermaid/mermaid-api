import os
from collections.abc import Iterable, Sequence
from contextlib import suppress
from typing import Any

from django.conf import settings
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, WriteOnlyCell
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from ..utils.castutils import cast_str_value

EXCEL_MAX_ROWS = 1_048_576


def clean_cell(value: Any) -> Any:
    """Prepare a value for an XLSX cell. Both sheet writers in this module use it."""
    value = cast_str_value(value)
    if isinstance(value, str):
        # Control characters XLSX can't store would abort the whole workbook
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
    return value


def _keep_as_text(cell):
    """Stop openpyxl from storing user text that starts with "=" as a live formula."""
    if cell.data_type == "f":
        cell.data_type = "s"
    return cell


def _write_only_value(worksheet, value):
    value = clean_cell(value)
    if isinstance(value, str) and value.startswith("="):
        return _keep_as_text(WriteOnlyCell(worksheet, value))
    return value


def _get_xlsx_template(template: str):
    if not template.endswith(".xlsx"):
        template = f"{template}.xlsx"

    for report_tmpl_dir in settings.REPORT_TEMPLATES:
        tpl_path = os.path.join(report_tmpl_dir, template)
        if os.path.exists(tpl_path):
            return tpl_path

    raise ValueError(f"Template [{template}] not found.")


def get_workbook(workbook: Workbook | str | None = None) -> Workbook:
    if isinstance(workbook, str):
        tpl = _get_xlsx_template(workbook)
        wb = load_workbook(tpl)
    elif isinstance(workbook, Workbook):
        wb = workbook
    else:
        wb = Workbook()
        # Remove the default sheet
        wb.remove(wb.active)

    return wb


def get_worksheet(wb: Workbook, name: str | None = None, create: bool = False) -> Worksheet:
    if name:
        name = name.lower()
        for ws in wb.worksheets:
            if ws.title.lower() == name:
                return ws

        if create:
            return wb.create_sheet(title=name)

        raise ValueError(f"Worksheet [{name}] not found.")

    else:
        return wb.worksheets[0]


def write_data_to_sheet(
    workbook: Workbook | str | None,
    sheet_name: str,
    data: Iterable[Iterable[Any]],
    row: int = 1,
    col: int = 1,
) -> tuple[int, int]:
    wb = get_workbook(workbook)
    ws = get_worksheet(wb, sheet_name, create=True)

    current_row = row
    current_col = col
    for n, row_val in enumerate(data):
        current_row = row + n
        for m, col_val in enumerate(row_val):
            current_col = col + m
            cell = ws.cell(row=current_row, column=current_col)
            cell.value = clean_cell(col_val)
            _keep_as_text(cell)

    return current_row, current_col


def auto_size_columns(worksheet, max_width=60):
    for col in worksheet.columns:
        max_length = 0
        column = col[0].column_letter

        for cell in col:
            try:
                max_length = max(max_length, len(str(cell.value)))
            except Exception as e:
                print(f"Auto sizing excel columns: {e}")
                pass

        adjusted_width = min(max_length + 2, max_width)
        worksheet.column_dimensions[column].width = adjusted_width


def column_widths(rows: Iterable[Sequence[Any]], max_width: int = 60) -> list[int]:
    """Widths from the longest value in each column, as auto_size_columns sets them."""
    lengths = []
    for row in rows:
        for n, value in enumerate(row):
            length = 0 if value is None else len(str(value))
            if n == len(lengths):
                lengths.append(length)
            elif length > lengths[n]:
                lengths[n] = length
    return [min(length + 2, max_width) for length in lengths]


def write_only_sheet(
    workbook: Workbook,
    title: str,
    header: Sequence[str],
    rows: Iterable[Sequence[Any]],
    widths: Sequence[int],
) -> None:
    """Add a sheet to a write-only workbook. Widths must be known before the first row.

    Rows past Excel's limit continue on "<title> 2", "<title> 3" etc., each with the header.
    """

    def add_sheet(sheet_title):
        ws = workbook.create_sheet(sheet_title)
        for n, width in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(n)].width = width
        if header:
            ws.append([_write_only_value(ws, value) for value in header])
        return ws

    ws = add_sheet(title)
    data_rows_per_sheet = EXCEL_MAX_ROWS - 1
    for n, row in enumerate(rows):
        if n and n % data_rows_per_sheet == 0:
            ws = add_sheet(f"{title} {n // data_rows_per_sheet + 1}")
        ws.append([_write_only_value(ws, value) for value in row])


def remove_temp_files(workbook: Workbook) -> None:
    """Delete the sheet files of a write-only workbook that was not saved. openpyxl keeps them
    until the process exits, which a worker rarely does.

    Best-effort: it runs while another error is being handled, and must not replace it."""
    for ws in workbook.worksheets:
        writer = getattr(ws, "_writer", None)
        if writer is None or not os.path.exists(writer.out):
            continue
        # A deleted file that is still open keeps its disk space. The row stream writes to the
        # sheet stream, so close it first.
        for stream in (ws._rows, writer.xf):
            if stream is not None:
                with suppress(Exception):
                    stream.close()
        with suppress(Exception):
            writer.cleanup()
