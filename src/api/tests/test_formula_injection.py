import pytest
from openpyxl import Workbook

from api.reports import xl
from api.reports.formula_safety import (
    neutralize_csv_cell,
    neutralize_xlsx_cell,
    unescape_csv_cell,
)
from api.reports.rawcsv import RawCSVReport
from api.utils.castutils import cast_str_value

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@pytest.mark.parametrize("prefix", FORMULA_PREFIXES)
def test_neutralize_csv_cell_prefixes_formula_characters(prefix):
    value = f"{prefix}danger"
    assert neutralize_csv_cell(value) == "'" + value


def test_neutralize_csv_cell_is_idempotent_and_leaves_safe_values():
    assert neutralize_csv_cell("'=already") == "'=already"  # not double-quoted
    assert neutralize_csv_cell("Reef Site 1") == "Reef Site 1"
    assert neutralize_csv_cell("") == ""
    assert neutralize_csv_cell(5) == 5
    assert neutralize_csv_cell(None) is None


def test_neutralize_csv_cell_exempts_numeric_strings():
    # A leading "-"/"+" on a real number must stay a number, not become "'-5".
    assert neutralize_csv_cell("-5") == "-5"
    assert neutralize_csv_cell("+5") == "+5"
    assert neutralize_csv_cell("-5.5") == "-5.5"
    assert neutralize_csv_cell("-cmd|'/c calc'") == "'-cmd|'/c calc'"  # non-numeric still quoted


@pytest.mark.parametrize("prefix", FORMULA_PREFIXES)
def test_unescape_csv_cell_reverses_neutralize(prefix):
    value = f"{prefix}danger"
    assert unescape_csv_cell(neutralize_csv_cell(value)) == value


def test_unescape_csv_cell_leaves_unescaped_values():
    assert unescape_csv_cell("- 3 colonies") == "- 3 colonies"
    assert unescape_csv_cell("'apostrophe note") == "'apostrophe note"  # not a formula escape


def test_neutralize_xlsx_cell_only_escapes_equals():
    # openpyxl only writes a leading "=" as an executable formula.
    assert neutralize_xlsx_cell("=cmd") == "'=cmd"
    assert neutralize_xlsx_cell("- 3 colonies bleached") == "- 3 colonies bleached"
    assert neutralize_xlsx_cell("+1") == "+1"
    assert neutralize_xlsx_cell("@SUM") == "@SUM"
    assert neutralize_xlsx_cell(5) == 5


def test_xlsx_round_trip_from_escaped_csv_is_single_escaped():
    # A value read back from the (CSV-escaped) summary source is unescaped, then the XLSX
    # sink re-escapes for its own format - so no stray apostrophe on a "-" note.
    assert neutralize_xlsx_cell(unescape_csv_cell("'- 3 colonies")) == "- 3 colonies"
    assert neutralize_xlsx_cell(unescape_csv_cell("'=1+1")) == "'=1+1"


def test_cast_str_value_is_pure_casting():
    assert cast_str_value("123") == 123
    assert cast_str_value("-5") == -5
    assert cast_str_value("=cmd") == "=cmd"  # no escaping here anymore
    assert cast_str_value("Site A") == "Site A"


@pytest.mark.parametrize("prefix", FORMULA_PREFIXES)
def test_rawcsv_flatten_neutralizes_string_cells(prefix):
    report = RawCSVReport()
    value = f"{prefix}HYPERLINK"
    row = report._flatten_record({"name": value, "n": 5})
    assert row["name"] == "'" + value
    assert row["n"] == 5


def test_rawcsv_flatten_neutralizes_joined_list_but_skips_list_of_dicts():
    report = RawCSVReport()
    joined = report._flatten_record({"tags": ["=1+1", "b"]})
    assert joined["tags"] == "'=1+1,b"
    # A list of mappings is left as-is (expanded elsewhere), not neutralized.
    mappings = [{"a": "=1+1"}]
    out = report._flatten_record({"obs": mappings})
    assert out["obs"] == mappings


def test_rawcsv_stream_list_neutralizes_cells():
    report = RawCSVReport()
    out = "".join(report.stream_list(["name"], [["=cmd"], ["Site A"]]))
    assert "'=cmd" in out
    assert "Site A" in out


def test_rawcsv_stream_neutralizes_cells():
    report = RawCSVReport()
    out = "".join(report.stream(["name"], [{"name": "=cmd"}]))
    assert "'=cmd" in out


def test_write_data_to_sheet_neutralizes_only_executable_formulas():
    wb = Workbook()
    xl.write_data_to_sheet(wb, "Sheet", [["=cmd", "- 3 colonies", "Site A", "5"]])
    ws = wb["Sheet"]
    assert ws.cell(row=1, column=1).value == "'=cmd"  # escaped
    assert ws.cell(row=1, column=2).value == "- 3 colonies"  # not escaped, no stray quote
    assert ws.cell(row=1, column=3).value == "Site A"
    assert ws.cell(row=1, column=4).value == 5  # numeric string cast to number
