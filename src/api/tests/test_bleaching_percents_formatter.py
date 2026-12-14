from api.reports.csv_report import _flatten_json_columns
from api.reports.formatters import to_bleaching_percents


def test_to_bleaching_percents_orders_keys_by_status_val():
    # jsonb-style key order (shortest key first)
    value = {
        "pale": 10.0,
        "normal": 50.0,
        "fully_bleached": 20.0,
        "partially_bleached": 15.0,
        "recent_bleaching_mortality": 5.0,
    }

    result = to_bleaching_percents(value, None, None, None)

    assert list(result) == [
        "normal",
        "pale",
        "partially_bleached",
        "fully_bleached",
        "recent_bleaching_mortality",
    ]
    assert result["normal"] == 50.0


def test_to_bleaching_percents_drops_bleached_key():
    result = to_bleaching_percents({"normal": 50.0, "bleached": 50.0}, None, None, None)

    assert "bleached" not in result


def test_to_bleaching_percents_none():
    assert to_bleaching_percents(None, None, None, None) == {
        "normal": None,
        "pale": None,
        "partially_bleached": None,
        "fully_bleached": None,
        "recent_bleaching_mortality": None,
    }


def test_bleaching_percents_columns_same_with_and_without_bleaching():
    def headers(value):
        return _flatten_json_columns(
            [
                ["percent_bleached_hard_coral", "site_notes"],
                {
                    "percent_bleached_hard_coral": to_bleaching_percents(value, None, None, None),
                    "site_notes": "",
                },
            ]
        )[0]

    assert headers(None) == headers({"pale": 1.0, "normal": 2.0})


def test_bleaching_percents_csv_column_order():
    value = to_bleaching_percents({"pale": 1, "normal": 2}, None, None, None)
    headers = _flatten_json_columns(
        [["percent_bleached_hard_coral"], {"percent_bleached_hard_coral": value}]
    )[0]

    assert headers == [
        "percent_bleached_hard_coral_normal",
        "percent_bleached_hard_coral_pale",
        "percent_bleached_hard_coral_partially_bleached",
        "percent_bleached_hard_coral_fully_bleached",
        "percent_bleached_hard_coral_recent_bleaching_mortality",
    ]


class _DisplaySerializer:
    show_display_fields = True


def test_to_bleaching_percents_display_labels():
    value = {"pale": 10.0, "normal": 50.0, "recent_bleaching_mortality": 5.0}

    result = to_bleaching_percents(value, None, None, _DisplaySerializer())

    assert list(result) == [
        "normal",
        "pale",
        "partially bleached",
        "fully bleached",
        "recent bleaching mortality",
    ]
    assert result["recent bleaching mortality"] == 5.0
    assert result["partially bleached"] is None


def test_bleaching_percents_display_column_headers():
    value = to_bleaching_percents({"pale": 1, "normal": 2}, None, None, _DisplaySerializer())
    headers = _flatten_json_columns(
        [["Percent bleached hard coral"], {"Percent bleached hard coral": value}],
        show_display_fields=True,
    )[0]

    assert headers == [
        "Percent bleached hard coral: normal",
        "Percent bleached hard coral: pale",
        "Percent bleached hard coral: partially bleached",
        "Percent bleached hard coral: fully bleached",
        "Percent bleached hard coral: recent bleaching mortality",
    ]
