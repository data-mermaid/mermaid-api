import csv
import gzip
import io
from unittest.mock import MagicMock, patch

import pytest
from django.http import StreamingHttpResponse

from api.reports import xl
from api.reports.summary_report import (
    PROJECT_MEMBER,
    _get_project_metadata,
    create_protocol_report,
    get_viewset_csv_content,
)
from api.resources.sampleunitmethods.beltfishmethod import BeltFishProjectMethodObsView
from api.utils import cached
from api.utils.castutils import cast_str_value
from api.utils.project import citation_retrieved_text, get_profiles, suggested_citation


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


def test_create_protocol_report_aligns_differing_project_columns_by_name():
    """Fishbelt SE/SU columns vary by project; values must land under their own header."""
    F = "Biomass kg/ha by family average"
    content = {
        "p1": [["Site", f"{F}: Siganidae", f"{F}: Zanclidae"], ["a", "1", "2"]],
        "p2": [["Site", F]],  # no rows: JSON columns keep their raw name and add no column
        "p3": [["Site", f"{F}: Scaridae", f"{F}: Siganidae"], ["b", "3", "4"], ["c", "5", "6"]],
    }
    obs = {"p1": [["Site"], ["a"]], "p2": [["Site"]], "p3": [["Site"], ["b"], ["c"]]}

    def csv_content(view_cls, project_pk, request):
        return iter((obs if view_cls is BeltFishProjectMethodObsView else content)[project_pk])

    with (
        patch("api.reports.summary_report.get_viewset_csv_content", side_effect=csv_content),
        patch(
            "api.reports.summary_report.get_project_protocol_viewable_level",
            return_value={project_id: PROJECT_MEMBER for project_id in content},
        ),
        patch("api.reports.summary_report._get_project_metadata", return_value=[["Project"]]),
    ):
        wb = create_protocol_report(None, list(content), "fishbelt")

    for sheet_name in ("Belt Fish SE", "Belt Fish SU"):
        assert list(wb[sheet_name].iter_rows(values_only=True)) == [
            ("Site", f"{F}: Siganidae", f"{F}: Zanclidae", f"{F}: Scaridae"),
            ("a", 1, 2, None),
            ("b", 4, None, 3),
            ("c", 6, None, 5),
        ]
    # Obs has different columns, so leaked column state between sheets shows up here
    obs_rows = list(wb["Belt Fish Obs"].iter_rows(values_only=True))
    assert obs_rows == [("Site",), ("a",), ("b",), ("c",)]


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
