import csv
import gzip
import io
import os
import tempfile
from unittest.mock import MagicMock, patch

import pytest
from django.http import StreamingHttpResponse
from openpyxl import Workbook, load_workbook

from api.models import Project
from api.reports import xl
from api.reports.summary_report import (
    PROJECT_MEMBER,
    PROTOCOL_VIEW_MAPPING,
    _get_project_metadata,
    create_protocol_report,
    get_viewset_csv_content,
)
from api.utils import cached
from api.utils.castutils import cast_str_value
from api.utils.project import citation_retrieved_text, get_profiles, suggested_citation
from api.utils.reports import create_sample_unit_method_summary_report


def test_get_project_metadata_num_sample_units(project1, benthic_lit1):
    rows = _get_project_metadata([project1.pk], {})
    header = rows[0]
    data = rows[1]

    idx = header.index("Number of Sample Units")
    assert data[idx] == 1


def test_get_project_metadata_suggested_citation(project1, benthic_lit1):
    rows = _get_project_metadata([project1.pk], {})
    header = rows[0]
    data = rows[1]

    idx = header.index("Suggested Citation")
    profiles = get_profiles(project1)
    expected = f"{suggested_citation(project1, profiles)} {citation_retrieved_text(project1.name)}"
    assert data[idx] == expected


_CSV_ROWS = [
    ["protocol", "name", "value"],
    ["beltfish", "Site One", "42"],
]

# Includes a site_id column — get_viewset_csv_content no longer inspects headers at
# all, so this must stream through unchanged just like _CSV_ROWS above.
_CSV_ROWS_WITH_SITE_ID = [
    ["protocol", "name", "value", "site_id"],
    ["beltfish", "Site One", "42", "11111111-1111-1111-1111-111111111111"],
]


def _rows_to_bytes(rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8")


def _make_view_cls(
    response: StreamingHttpResponse | None = None,
    csv_side_effect: Exception | None = None,
) -> type:
    class MockView:
        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)
            self.kwargs = {}
            self.request = None

        def csv(self, request, *args, **kwargs):
            if csv_side_effect is not None:
                raise csv_side_effect
            return response

    return MockView


def test_get_viewset_csv_content_plain_response():
    csv_bytes = _rows_to_bytes(_CSV_ROWS)
    view_cls = _make_view_cls(StreamingHttpResponse(iter([csv_bytes])))

    with patch("api.reports.summary_report.cached.get_cached_textfile", return_value=None):
        result = list(get_viewset_csv_content(view_cls, "test-pk", None))

    assert result == _CSV_ROWS


def test_get_viewset_csv_content_gzip_response():
    """Viewset returns gzip-encoded streaming content; verifies gzip decompression."""
    csv_bytes = _rows_to_bytes(_CSV_ROWS)
    response = StreamingHttpResponse(iter([gzip.compress(csv_bytes)]))
    response["Content-Encoding"] = "gzip"
    view_cls = _make_view_cls(response)

    with patch("api.reports.summary_report.cached.get_cached_textfile", return_value=None):
        result = list(get_viewset_csv_content(view_cls, "test-pk", None))

    assert result == _CSV_ROWS


def test_get_viewset_csv_content_non_200_raises():
    response = StreamingHttpResponse(iter([b"error"]), status=500)
    view_cls = _make_view_cls(response)

    with patch("api.reports.summary_report.cached.get_cached_textfile", return_value=None):
        with pytest.raises(ValueError):
            list(get_viewset_csv_content(view_cls, "test-pk", None))


def test_get_viewset_csv_content_cached_file():
    """When get_cached_textfile returns data, it is used directly without calling the viewset."""
    csv_lines = [",".join(row) for row in _CSV_ROWS]
    view_cls = _make_view_cls(
        csv_side_effect=AssertionError("viewset csv should not be called when cache is populated")
    )

    with patch(
        "api.reports.summary_report.cached.get_cached_textfile", return_value=iter(csv_lines)
    ):
        result = list(get_viewset_csv_content(view_cls, "test-pk", None))

    assert result == _CSV_ROWS


def test_get_viewset_csv_content_site_id_column_passes_through_unchanged():
    """A response with a site_id column streams through unchanged — there is no
    covariate enrichment or column-filtering branch to divert it anymore."""
    csv_bytes = _rows_to_bytes(_CSV_ROWS_WITH_SITE_ID)
    view_cls = _make_view_cls(StreamingHttpResponse(iter([csv_bytes])))

    with patch("api.reports.summary_report.cached.get_cached_textfile", return_value=None):
        result = list(get_viewset_csv_content(view_cls, "test-pk", None))

    assert result == _CSV_ROWS_WITH_SITE_ID


def _report(content, viewable_levels, protocol="fishbelt", metadata=(("Project",),)):
    """Build a report from {project_id: {view_cls: rows}} and read it back."""

    def csv_content(view_cls, project_pk, request):
        return iter(content[project_pk][view_cls])

    with (
        patch("api.reports.summary_report.get_viewset_csv_content", side_effect=csv_content),
        patch(
            "api.reports.summary_report.get_project_protocol_viewable_level",
            return_value=viewable_levels,
        ),
        patch("api.reports.summary_report._get_project_metadata", return_value=list(metadata)),
    ):
        wb = create_protocol_report(None, list(viewable_levels), protocol)

    buf = io.BytesIO()
    wb.save(buf)
    return load_workbook(buf)


def _rows(ws):
    return list(ws.iter_rows(values_only=True))


def _fishbelt(se, su=None, obs=None):
    se_view, su_view, obs_view = PROTOCOL_VIEW_MAPPING["fishbelt"]["views"]
    return {se_view: se, su_view: su or [], obs_view: obs or []}


def test_create_protocol_report_aligns_differing_project_columns_by_name():
    """Fishbelt SE/SU columns vary by project; values must land under their own header."""
    F = "Biomass kg/ha by family average"
    content = {
        "p1": [["Site", f"{F}: Siganidae", f"{F}: Zanclidae"], ["a", "1", "2"]],
        "p2": [["Site", F]],  # no rows: JSON columns keep their raw name and add no column
        "p3": [["Site", f"{F}: Scaridae", f"{F}: Siganidae"], ["b", "3", "4"], ["c", "5", "6"]],
    }
    obs = {"p1": [["Site"], ["a"]], "p2": [["Site"]], "p3": [["Site"], ["b"], ["c"]]}
    wb = _report(
        {pk: _fishbelt(content[pk], content[pk], obs[pk]) for pk in content},
        {project_id: PROJECT_MEMBER for project_id in content},
    )

    for sheet_name in ("Belt Fish SE", "Belt Fish SU"):
        assert _rows(wb[sheet_name]) == [
            ("Site", f"{F}: Siganidae", f"{F}: Zanclidae", f"{F}: Scaridae"),
            ("a", 1, 2, None),
            ("b", 4, None, 3),
            ("c", 6, None, 5),
        ]
    # Obs has different columns, so leaked column state between sheets shows up here
    assert _rows(wb["Belt Fish Obs"]) == [("Site",), ("a",), ("b",), ("c",)]


def test_create_protocol_report_uses_empty_header_when_no_project_has_rows():
    wb = _report(
        {"p1": _fishbelt([["Site", "Biomass"]]), "p2": _fishbelt([["Site", "Other"]])},
        {"p1": PROJECT_MEMBER, "p2": PROJECT_MEMBER},
    )

    assert _rows(wb["Belt Fish SE"]) == [("Site", "Biomass")]
    assert _rows(wb["Belt Fish SU"]) == []


def test_create_protocol_report_public_summary_projects_only_fill_se():
    content = {
        "member": _fishbelt([["Site"], ["m"]], [["Site"], ["m su"]], [["Site"], ["m obs"]]),
        "summary": _fishbelt([["Site"], ["s"]], [["Site"], ["s su"]], [["Site"], ["s obs"]]),
        "private": _fishbelt([["Site"], ["p"]], [["Site"], ["p su"]], [["Site"], ["p obs"]]),
    }
    wb = _report(
        content,
        {"member": PROJECT_MEMBER, "summary": Project.PUBLIC_SUMMARY, "private": Project.PRIVATE},
    )

    assert _rows(wb["Belt Fish SE"]) == [("Site",), ("m",), ("s",)]
    assert _rows(wb["Belt Fish SU"]) == [("Site",), ("m su",)]
    assert _rows(wb["Belt Fish Obs"]) == [("Site",), ("m obs",)]


def test_create_protocol_report_all_private_has_only_metadata_rows():
    metadata = (("Project", "Sample Events"), ("p1", "No"))
    wb = _report({}, {"p1": Project.PRIVATE}, metadata=metadata)

    assert _rows(wb["Metadata"]) == list(metadata)
    for sheet_name in PROTOCOL_VIEW_MAPPING["fishbelt"]["sheet_names"]:
        assert _rows(wb[sheet_name]) == []


@pytest.mark.parametrize("protocol", list(PROTOCOL_VIEW_MAPPING))
def test_create_protocol_report_sheets(protocol):
    wb = _report({}, {"p1": Project.PRIVATE}, protocol=protocol)

    sheet_names = PROTOCOL_VIEW_MAPPING[protocol]["sheet_names"]
    assert wb.sheetnames == ["Metadata", *sheet_names]


def test_create_protocol_report_column_widths():
    se = [["Site", "Long column name", "Notes"], ["a", "1", "x" * 100], ["b", "22", ""]]
    wb = _report({"p1": _fishbelt(se)}, {"p1": PROJECT_MEMBER})

    widths = wb["Belt Fish SE"].column_dimensions
    assert [widths[c].width for c in "ABC"] == [6, len("Long column name") + 2, 60]
    assert wb["Metadata"].column_dimensions["A"].width == len("Project") + 2


def test_create_protocol_report_column_widths_use_first_rows_only():
    se = [["Site"], *[["a"]] * 200, ["a much longer site name"]]
    wb = _report({"p1": _fishbelt(se)}, {"p1": PROJECT_MEMBER})

    assert wb["Belt Fish SE"].column_dimensions["A"].width == len("Site") + 2
    assert _rows(wb["Belt Fish SE"])[-1] == ("a much longer site name",)


def test_create_protocol_report_continues_on_new_sheets_at_excel_row_limit():
    content = {
        "p1": _fishbelt([["Site", "A"], ["a", "1"], ["b", "2"]]),
        "p2": _fishbelt([["Site", "B"], ["c", "3"], ["d", "4"], ["e", "5"]]),
    }
    levels = {"p1": PROJECT_MEMBER, "p2": PROJECT_MEMBER}
    with patch.object(xl, "EXCEL_MAX_ROWS", 3):
        wb = _report(content, levels)

    header = ("Site", "A", "B")
    assert wb.sheetnames[:4] == ["Metadata", "Belt Fish SE", "Belt Fish SE 2", "Belt Fish SE 3"]
    assert _rows(wb["Belt Fish SE"]) == [header, ("a", 1, None), ("b", 2, None)]
    assert _rows(wb["Belt Fish SE 2"]) == [header, ("c", None, 3), ("d", None, 4)]
    assert _rows(wb["Belt Fish SE 3"]) == [header, ("e", None, 5)]
    widths = [wb[name].column_dimensions["A"].width for name in wb.sheetnames[1:4]]
    assert widths == [len("Site") + 2] * 3

    # Exactly full: no empty extra sheet
    with patch.object(xl, "EXCEL_MAX_ROWS", 6):
        assert "Belt Fish SE 2" not in _report(content, levels).sheetnames


def test_continued_sheet_names_fit_excel_limit():
    names = [n for config in PROTOCOL_VIEW_MAPPING.values() for n in config["sheet_names"]]
    assert all(len(f"{name} 99") <= 31 for name in names)


def test_create_protocol_report_keeps_text_and_drops_characters_xlsx_cannot_store():
    se = [["Site", "Notes", "Code"], ["a", 'Original DMS:\nLAT : 8S, "x"\x0b', "01"]]
    wb = _report({"p1": _fishbelt(se)}, {"p1": PROJECT_MEMBER})

    assert _rows(wb["Belt Fish SE"])[1] == ("a", 'Original DMS:\nLAT : 8S, "x"', "01")


def test_create_protocol_report_column_widths_match_columns_across_projects():
    wb = _report(
        {
            "p1": _fishbelt([["Site", "A"], ["x", "1" * 5]]),
            "p2": _fishbelt([["B", "Site"], ["y" * 20, "z" * 10]]),
        },
        {"p1": PROJECT_MEMBER, "p2": PROJECT_MEMBER},
    )

    assert _rows(wb["Belt Fish SE"])[0] == ("Site", "A", "B")
    widths = wb["Belt Fish SE"].column_dimensions
    assert [widths[c].width for c in "ABC"] == [12, 7, 22]


def test_create_protocol_report_failed_write_removes_temp_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    write_only_sheet = xl.write_only_sheet

    def fail_on_su(wb, title, *args):
        write_only_sheet(wb, title, *args)
        if title == "Belt Fish SU":
            raise OSError("No space left on device")

    with patch.object(xl, "write_only_sheet", side_effect=fail_on_su):
        with pytest.raises(OSError):
            _report({"p1": _fishbelt([["Site"], ["a"]])}, {"p1": PROJECT_MEMBER})

    assert list(tmp_path.iterdir()) == []


def test_failed_save_removes_temp_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    wb = Workbook(write_only=True)
    xl.write_only_sheet(wb, "a", ["Site"], [["x"]], [6])
    xl.write_only_sheet(wb, "b", ["Site"], [["x"]], [6])
    assert len(list(tmp_path.iterdir())) == 2

    with (
        patch("api.utils.reports.create_protocol_report", return_value=wb),
        patch("openpyxl.writer.excel.ExcelWriter.write_worksheet", side_effect=OSError("full")),
    ):
        assert create_sample_unit_method_summary_report(["p1"], "fishbelt") is None

    assert list(tmp_path.iterdir()) == []


def _open_files_in(directory):
    paths = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            paths.append(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            pass  # the descriptor listdir itself used
    return [path for path in paths if path.startswith(str(directory))]


def _unsaved_workbook():
    wb = Workbook(write_only=True)
    for title in ("a", "b"):
        xl.write_only_sheet(wb, title, ["Site"], [["x"]], [6])
    return wb


def test_failed_output_dir_removes_temp_files_and_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    wb = _unsaved_workbook()

    with (
        patch("api.utils.reports.create_protocol_report", return_value=wb),
        patch("api.utils.reports.mkdtemp", side_effect=OSError("full")),
        pytest.raises(OSError, match="full"),
    ):
        create_sample_unit_method_summary_report(["p1"], "fishbelt")

    assert list(tmp_path.iterdir()) == []


def test_remove_temp_files_closes_files_before_deleting(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    wb = _unsaved_workbook()
    assert len(_open_files_in(tmp_path)) == 2

    xl.remove_temp_files(wb)

    # A deleted file that is still open would be listed as "<path> (deleted)"
    assert _open_files_in(tmp_path) == []
    assert list(tmp_path.iterdir()) == []


def test_remove_temp_files_continues_after_failed_close(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    wb = _unsaved_workbook()
    first = wb.worksheets[0]
    first._rows = MagicMock(close=MagicMock(side_effect=OSError("full")))

    xl.remove_temp_files(wb)

    assert _open_files_in(tmp_path) == []
    assert list(tmp_path.iterdir()) == []


_FORMULA_TEXT = '=HYPERLINK("https://example.com","x")'


def test_create_protocol_report_keeps_formula_text_as_text():
    se = [["Site", "Notes", "Code"], ["a", _FORMULA_TEXT, "1"], ["b", "plain", "2"]]
    ws = _report({"p1": _fishbelt(se)}, {"p1": PROJECT_MEMBER})["Belt Fish SE"]

    assert _rows(ws)[1:] == [("a", _FORMULA_TEXT, 1), ("b", "plain", 2)]
    assert ws["B2"].data_type == "s"


def test_write_data_to_sheet_keeps_formula_text_as_text():
    wb = xl.get_workbook()
    xl.write_data_to_sheet(wb, "data", [[_FORMULA_TEXT]])
    buf = io.BytesIO()
    wb.save(buf)

    cell = load_workbook(buf)["data"]["A1"]
    assert (cell.value, cell.data_type) == (_FORMULA_TEXT, "s")


_MULTILINE_ROWS = [["site", "notes"], ["Site One", "Original DMS:\nLAT : 8S"]]


def test_get_viewset_csv_content_keeps_line_breaks_in_fields():
    view_cls = _make_view_cls(StreamingHttpResponse(iter([_rows_to_bytes(_MULTILINE_ROWS)])))

    with patch("api.reports.summary_report.cached.get_cached_textfile", return_value=None):
        result = list(get_viewset_csv_content(view_cls, "test-pk", None))

    assert result == _MULTILINE_ROWS


def test_cached_text_file_keeps_line_breaks_in_fields():
    body = MagicMock()
    body.iter_chunks.return_value = [gzip.compress(_rows_to_bytes(_MULTILINE_ROWS))]
    s3_response = {"Body": body, "ContentType": "text/csv", "ContentEncoding": "gzip"}

    assert list(csv.reader(cached._cached_text_file(s3_response))) == _MULTILINE_ROWS


@pytest.mark.parametrize(
    "value,expected",
    [
        ("42", 42),
        ("-3.5", -3.5),
        ("0", 0),
        ("0.25", 0.25),
        ("1e-05", 1e-05),
        ("01", "01"),
        ("006", "006"),
        ("1_1", "1_1"),
        ("12E5", 1200000),
        ("nan", "nan"),
        ("inf", "inf"),
        (" 5", " 5"),
        ("", ""),
        (7, 7),
    ],
)
def test_cast_str_value(value, expected):
    assert cast_str_value(value) == expected


def test_write_data_to_sheet_drops_characters_xlsx_cannot_store():
    wb = xl.get_workbook()
    xl.write_data_to_sheet(wb, "data", [["a\x0bb\x0c\x1c\nc\td"]])

    assert wb["data"]["A1"].value == "ab\nc\td"
