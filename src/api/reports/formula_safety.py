"""Spreadsheet formula-injection neutralization for report output (CWE-1236).

Neutralization is an output concern, applied once at each file sink:
CSV cells (the full prefix set) and XLSX cells (only a leading "=", which is the
one form openpyxl writes as an executable formula). Keeping it here, not in
castutils, means the neutral type helpers stay free of output escaping.
"""

from ..utils.castutils import to_number

# Leading characters a spreadsheet treats as the start of a formula.
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def neutralize_csv_cell(value):
    """Prefix a quote to a string cell a spreadsheet would run as a formula. A numeric
    string (e.g. "-5") is left alone so the number is preserved. Idempotent: an
    already-quoted value is returned unchanged. Non-strings pass through."""
    if isinstance(value, str) and value and value[0] in _CSV_FORMULA_PREFIXES:
        if to_number(value) is not None:
            return value
        return "'" + value
    return value


def unescape_csv_cell(value):
    """Reverse neutralize_csv_cell. Used when CSV output is re-read as a data source
    (the XLSX summary) so the value is neutralized once, for the right sink, not twice."""
    if (
        isinstance(value, str)
        and len(value) > 1
        and value[0] == "'"
        and value[1] in _CSV_FORMULA_PREFIXES
    ):
        return value[1:]
    return value


def neutralize_xlsx_cell(value):
    """openpyxl stores a string starting with "=" as an executable formula; quote-prefix
    those. Other prefixes are stored as plain strings, so quoting them would only show a
    stray apostrophe (e.g. a note like "- 3 colonies")."""
    if isinstance(value, str) and value.startswith("="):
        return "'" + value
    return value
