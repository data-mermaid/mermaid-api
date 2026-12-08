import shutil
from datetime import date

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from api.models import (
    GFCRFinanceSolution,
    GFCRIndicatorSet,
    GFCRInvestmentSource,
    GFCRRevenue,
    ProjectProfile,
    RestrictedProjectSummarySampleEvent,
)


@pytest.fixture
def gfcr_report():
    """Call create_report and always remove the report folders afterwards."""
    from api.reports.gfcr import create_report

    report_dirs = []

    def _create(*args, **kwargs):
        report_path = create_report(*args, **kwargs)
        if report_path is not None:
            report_dirs.append(report_path.parent)
        return report_path

    yield _create

    for report_dir in report_dirs:
        shutil.rmtree(report_dir, ignore_errors=True)


@pytest.fixture
def create_indicator_set_payload():
    return {
        "title": "Baseline",
        "report_date": "2024-02-10",
        "report_year": 2024,
        "indicator_set_type": "report",
        "f4_start_date": "1970-01-01",
        "f4_end_date": "2024-04-29",
        "finance_solutions": [
            {
                "name": "My FS",
                "fs_type": "business",
                "sector": "ce_waste_management",
                "revenues": [{"revenue_type": "debt_conversion"}],
                "investment_sources": [
                    {"investment_source": "public", "investment_type": "concessional_loan"},
                    {"investment_source": "philanthropy", "investment_type": "financial_guarantee"},
                ],
            }
        ],
    }


@pytest.fixture
def indicator_set(project1):
    return GFCRIndicatorSet.objects.create(
        project=project1,
        title="Baseline",
        report_date="2024-02-10",
        indicator_set_type="report",
        f4_start_date=date(1970, 1, 1),
        f4_end_date=date(2024, 4, 19),
    )


@pytest.fixture
def finance_solution(indicator_set):
    return GFCRFinanceSolution.objects.create(
        indicator_set=indicator_set,
        name="My FS",
        fs_type="business",
        sector="ce_waste_management",
    )


@pytest.fixture
def revenue(finance_solution):
    return GFCRRevenue.objects.create(
        finance_solution=finance_solution,
        revenue_type="debt_conversion",
    )


@pytest.fixture
def restricted_project_summary_sample_events(
    project1,
):
    return RestrictedProjectSummarySampleEvent.objects.create(
        project_id=project1.id,
        records=[
            {
                "sample_date": "2024-01-01",
                "protocols": {
                    "beltfish": {
                        "biomass_kgha_avg": 0,
                    },
                    "benthiclit": {
                        "percent_cover_benthic_category_avg": {"Hard coral": 5, "Macroalgae": 10},
                    },
                    "benthicpit": {
                        "percent_cover_benthic_category_avg": {"Hard coral": 10, "Macroalgae": 20},
                    },
                    "benthicpqt": {
                        "percent_cover_benthic_category_avg": {"Hard coral": 15, "Macroalgae": 30},
                    },
                },
            },
            {
                "sample_date": "2024-01-02",
                "protocols": {
                    "beltfish": {
                        "biomass_kgha_avg": 10,
                    },
                    "benthiclit": {
                        "percent_cover_benthic_category_avg": {"Hard coral": 20, "Macroalgae": 40}
                    },
                    "benthicpit": {
                        "percent_cover_benthic_category_avg": {"Hard coral": 25, "Macroalgae": 50}
                    },
                    "benthicpqt": {
                        "percent_cover_benthic_category_avg": {"Hard coral": 30, "Macroalgae": 60}
                    },
                },
            },
        ],
    )


def test_create_indicator_set_admin(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    create_indicator_set_payload,
):
    project1.includes_gfcr = True
    project1.save()

    url = reverse("indicatorset-list", kwargs={"project_pk": project1.pk})
    request = api_client1.post(url, data=create_indicator_set_payload, format="json")
    print(create_indicator_set_payload)

    assert request.status_code == 201
    response_data = request.json()

    indicator_set = GFCRIndicatorSet.objects.get(project=project1)
    finance_solution = indicator_set.finance_solutions.all()[0]
    investment_source = finance_solution.investment_sources.all()[0]
    revenue = finance_solution.revenues.all()[0]

    assert str(indicator_set.pk) == response_data["id"]

    finance_solution_data = response_data["finance_solutions"][0]

    assert finance_solution_data["id"] is not None
    assert str(finance_solution.pk) == finance_solution_data["id"]

    investment_source_data = finance_solution_data["investment_sources"][0]
    assert investment_source_data["id"] is not None
    assert str(investment_source.pk) == investment_source_data["id"]

    revenue_data = finance_solution_data["revenues"][0]
    assert revenue_data["id"] is not None
    assert str(revenue.pk) == revenue_data["id"]


def test_create_indicator_set_non_admin(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    create_indicator_set_payload,
):
    project_profile1.role = ProjectProfile.COLLECTOR
    project_profile1.save()
    url = reverse("indicatorset-list", kwargs={"project_pk": project1.pk})
    request = api_client1.post(url, data=create_indicator_set_payload, format="json")

    assert request.status_code == 403


def test_update_indicator_set(
    db_setup,
    api_client1,
    project1,
    indicator_set,
):
    project1.includes_gfcr = True
    project1.save()

    # Create an indicator set
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    create_request = api_client1.get(url, None, format="json")
    assert create_request.status_code == 200
    response_data = create_request.json()

    # Update the indicator set
    update_url = reverse(
        "indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id}
    )
    update_payload = response_data
    update_payload["title"] = "Mid-year report"
    update_request = api_client1.put(update_url, data=update_payload, format="json")
    assert update_request.status_code == 200
    updated_response_data = update_request.json()

    # Verify the updated indicator set
    assert updated_response_data["title"] == "Mid-year report"
    assert updated_response_data["id"] == str(indicator_set.id)


def test_coral_health_calculations(
    db_setup,
    api_client1,
    project1,
    indicator_set,
    restricted_project_summary_sample_events,
):
    project1.includes_gfcr = True
    project1.save()

    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    request = api_client1.get(url, None, format="json")

    assert request.status_code == 200
    response_data = request.json()

    assert response_data["f4_1_calc"] == 17.5
    assert response_data["f4_2_calc"] == 35
    assert response_data["f4_3_calc"] == 5


def test_reporting_range(
    db_setup,
    api_client1,
    project1,
    create_indicator_set_payload,
    belt_fish_project,
    update_summary_cache,
):
    project1.includes_gfcr = True
    project1.save()

    url = reverse("indicatorset-list", kwargs={"project_pk": project1.pk})
    request = api_client1.post(url, data=create_indicator_set_payload, format="json")
    assert request.status_code == 201
    response_data = request.json()
    assert response_data["f4_3"] is not None

    indicator_set = GFCRIndicatorSet.objects.get(pk=response_data["id"])
    indicator_set.f4_end_date = date(1980, 1, 1)
    indicator_set.save()

    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    request = api_client1.get(url, None, format="json")

    assert request.status_code == 200
    response_data = request.json()
    assert response_data["f4_3_calc"] is None


def test_notes_in_report_export(
    db_setup,
    project1,
    gfcr_report,
):
    """Test that all notes fields are included in the GFCR report export."""
    from openpyxl import load_workbook

    project1.includes_gfcr = True
    project1.save()

    # Create indicator set with all notes fields populated
    indicator_set = GFCRIndicatorSet.objects.create(
        project=project1,
        title="Baseline",
        report_date="2024-02-10",
        indicator_set_type="report",
        f1_notes="F1 test notes",
        f2_notes="F2 test notes",
        f3_notes="F3 test notes",
        f4_notes="F4 test notes",
        f4_start_date=date(1970, 1, 1),
        f4_end_date=date(2024, 4, 19),
        f5_notes="F5 test notes",
        f6_notes="F6 test notes",
        f7_notes="F7 test notes",
    )

    # Create finance solution with notes
    finance_solution = GFCRFinanceSolution.objects.create(
        indicator_set=indicator_set,
        name="Test Finance Solution",
        fs_type="business",
        sector="ce_waste_management",
        notes="Finance solution notes",
    )

    # Create investment with notes
    from api.models import GFCRInvestmentSource

    GFCRInvestmentSource.objects.create(
        finance_solution=finance_solution,
        investment_source="public",
        investment_type="grant",
        investment_amount=10000,
        notes="Investment notes",
    )

    # Create revenue with notes
    GFCRRevenue.objects.create(
        finance_solution=finance_solution,
        revenue_type="ecotourism",
        revenue_amount=5000,
        notes="Revenue notes",
    )

    # Generate report
    report_path = gfcr_report([project1.id])
    assert report_path is not None

    # Load the workbook and verify notes are present
    wb = load_workbook(report_path)

    # Check F1 sheet - should have notes in column 7
    f1_sheet = wb["F1"]
    f1_row = list(f1_sheet.iter_rows(min_row=2, max_row=2, values_only=True))[0]
    assert f1_row[6] == "F1 test notes", f"F1 notes not found. Row: {f1_row}"

    # Check F2 sheet - should have notes in column 7
    f2_sheet = wb["F2"]
    f2_rows = list(f2_sheet.iter_rows(min_row=2, values_only=True))
    # All F2 rows should have the same notes
    for row in f2_rows:
        if row[0] is not None:  # Skip empty rows
            assert row[6] == "F2 test notes", f"F2 notes not found in row: {row}"
            break

    # Check F3 sheet - should have notes in column 7
    f3_sheet = wb["F3"]
    f3_rows = list(f3_sheet.iter_rows(min_row=2, values_only=True))
    for row in f3_rows:
        if row[0] is not None:
            assert row[6] == "F3 test notes", f"F3 notes not found in row: {row}"
            break

    # Check F4 sheet - should have notes in column 9
    f4_sheet = wb["F4"]
    f4_rows = list(f4_sheet.iter_rows(min_row=2, values_only=True))
    for row in f4_rows:
        if row[0] is not None:
            assert row[8] == "F4 test notes", f"F4 notes not found in row: {row}"
            break

    # Check F5 sheet - should have notes in column 7
    f5_sheet = wb["F5"]
    f5_rows = list(f5_sheet.iter_rows(min_row=2, values_only=True))
    for row in f5_rows:
        if row[0] is not None:
            assert row[6] == "F5 test notes", f"F5 notes not found in row: {row}"
            break

    # Check F6 sheet - should have notes in column 7
    f6_sheet = wb["F6"]
    f6_rows = list(f6_sheet.iter_rows(min_row=2, values_only=True))
    for row in f6_rows:
        if row[0] is not None:
            assert row[6] == "F6 test notes", f"F6 notes not found in row: {row}"
            break

    # Check F7 sheet - should have notes in column 7
    f7_sheet = wb["F7"]
    f7_rows = list(f7_sheet.iter_rows(min_row=2, values_only=True))
    for row in f7_rows:
        if row[0] is not None:
            assert row[6] == "F7 test notes", f"F7 notes not found in row: {row}"
            break

    # Check FacilitiesSolutions sheet - notes are at column 16 (index 15)
    bfs_sheet = wb["FacilitiesSolutions"]
    bfs_row = next(bfs_sheet.iter_rows(min_row=2, max_row=2, values_only=True))
    assert (
        bfs_row[15] == "Finance solution notes"
    ), f"Finance solution notes not found. Row: {bfs_row}"

    # Check Investments sheet - notes are at column 10 (index 9)
    inv_sheet = wb["Investments"]
    inv_row = next(inv_sheet.iter_rows(min_row=2, max_row=2, values_only=True))
    assert inv_row[9] == "Investment notes", f"Investment notes not found. Row: {inv_row}"

    # Check Revenues sheet - notes are at column 10 (index 9)
    rev_sheet = wb["Revenues"]
    rev_row = next(rev_sheet.iter_rows(min_row=2, max_row=2, values_only=True))
    assert rev_row[9] == "Revenue notes", f"Revenue notes not found. Row: {rev_row}"


def test_finance_solution_new_fields_in_serializer(
    db_setup,
    api_client1,
    project1,
    indicator_set,
):
    project1.includes_gfcr = True
    project1.save()

    GFCRFinanceSolution.objects.create(
        indicator_set=indicator_set,
        name="FS with new fields",
        fs_type="ctf",
        geographical_coverage="national",
        taf_name="",
        number_of_solutions_supported_by=0,
    )

    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.get(url, format="json")
    assert response.status_code == 200
    fs_data = response.json()["finance_solutions"][0]
    assert fs_data["fs_type"] == "ctf"
    assert fs_data["geographical_coverage"] == "national"
    assert fs_data["taf_name"] == ""
    assert fs_data["number_of_solutions_supported_by"] == 0


def test_finance_solution_requires_fs_type(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
):
    project1.includes_gfcr = True
    project1.save()

    payload = {
        "id": str(indicator_set.id),
        "title": indicator_set.title,
        "report_date": str(indicator_set.report_date),
        "indicator_set_type": indicator_set.indicator_set_type,
        "f4_start_date": str(indicator_set.f4_start_date),
        "f4_end_date": str(indicator_set.f4_end_date),
        "project": str(project1.pk),
        "finance_solutions": [
            {
                "name": "FS no type",
                "sector": "ce_waste_management",
                # fs_type omitted — must be rejected in Phase 4
            }
        ],
    }
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(url, data=payload, format="json")
    assert response.status_code == 400
    assert "fs_type" in str(response.json())


def _fs_put_payload(indicator_set, project, fs_fields):
    return {
        "id": str(indicator_set.id),
        "title": indicator_set.title,
        "report_date": str(indicator_set.report_date),
        "indicator_set_type": indicator_set.indicator_set_type,
        "f4_start_date": str(indicator_set.f4_start_date),
        "f4_end_date": str(indicator_set.f4_end_date),
        "project": str(project.pk),
        "finance_solutions": [fs_fields],
    }


_FS_BASE = {
    "name": "FS",
    "fs_type": "business",
    "sector": "ce_waste_management",
    "geographical_coverage": "",
    "used_an_incubator": "",
    "taf_name": "",
    "number_of_solutions_supported_by": 0,
    "local_enterprise": False,
    "gender_smart": False,
    "sustainable_finance_mechanisms": [],
}


@pytest.mark.parametrize(
    "override,expected_error_field",
    [
        # sector is required for Business — no value to coerce to
        ({"fs_type": "business", "sector": ""}, "sector"),
        # geographical_coverage is required for CTF — no value to coerce to
        ({"fs_type": "ctf", "geographical_coverage": ""}, "geographical_coverage"),
    ],
)
def test_finance_solution_validate_errors(
    db_setup, api_client1, project1, project_profile1, indicator_set, override, expected_error_field
):
    project1.includes_gfcr = True
    project1.save()
    fs = {**_FS_BASE, **override}
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(
        url, data=_fs_put_payload(indicator_set, project1, fs), format="json"
    )
    assert response.status_code == 400
    assert expected_error_field in str(response.json())


@pytest.mark.parametrize(
    "override,coerced_field,expected_value",
    [
        # sector cleared for non-Business types
        (
            {
                "fs_type": "taf",
                "sector": "ce_waste_management",
                "number_of_solutions_supported_by": 1,
            },
            "sector",
            "",
        ),
        # geographical_coverage cleared for non-CTF types
        ({"fs_type": "business", "geographical_coverage": "national"}, "geographical_coverage", ""),
        # used_an_incubator cleared for types other than Business/Financial mechanism
        (
            {
                "fs_type": "taf",
                "used_an_incubator": "gfcr_funded",
                "number_of_solutions_supported_by": 1,
            },
            "used_an_incubator",
            None,
        ),
        # taf_name cleared for types other than Business/Financial mechanism
        (
            {"fs_type": "taf", "taf_name": "My TAF", "number_of_solutions_supported_by": 1},
            "taf_name",
            "",
        ),
        # taf_name cleared when used_an_incubator is not set (even for an allowed type)
        ({"fs_type": "business", "taf_name": "My TAF"}, "taf_name", ""),
        # local_enterprise cleared for types outside Financial facility/Business/Financial mechanism
        (
            {"fs_type": "taf", "local_enterprise": True, "number_of_solutions_supported_by": 1},
            "local_enterprise",
            False,
        ),
        # gender_smart cleared for types other than Business/Financial mechanism
        (
            {"fs_type": "taf", "gender_smart": True, "number_of_solutions_supported_by": 1},
            "gender_smart",
            False,
        ),
        # number_of_solutions_supported_by cleared for non-TAF types
        (
            {"fs_type": "business", "number_of_solutions_supported_by": 5},
            "number_of_solutions_supported_by",
            0,
        ),
        # 0 is a valid, saveable value for TAF/CTF/Financial facility — not coerced away
        (
            {"fs_type": "taf", "number_of_solutions_supported_by": 0},
            "number_of_solutions_supported_by",
            0,
        ),
        (
            {
                "fs_type": "ctf",
                "geographical_coverage": "national",
                "number_of_solutions_supported_by": 0,
            },
            "number_of_solutions_supported_by",
            0,
        ),
        (
            {"fs_type": "financial_facility", "number_of_solutions_supported_by": 0},
            "number_of_solutions_supported_by",
            0,
        ),
        # sustainable_finance_mechanisms cleared for non-Financial mechanism types
        (
            {"fs_type": "business", "sustainable_finance_mechanisms": ["blue_bonds"]},
            "sustainable_finance_mechanisms",
            [],
        ),
    ],
)
def test_finance_solution_validate_coercion(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
    override,
    coerced_field,
    expected_value,
):
    project1.includes_gfcr = True
    project1.save()
    fs = {**_FS_BASE, **override}
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(
        url, data=_fs_put_payload(indicator_set, project1, fs), format="json"
    )
    assert (
        response.status_code == 200
    ), f"Expected 200, got {response.status_code}: {response.json()}"
    assert response.json()["finance_solutions"][0][coerced_field] == expected_value


@pytest.mark.parametrize("fs_type", ["taf", "ctf", "financial_facility"])
@pytest.mark.parametrize("bad_value", [None, ""])
def test_finance_solution_number_of_solutions_rejects_null_and_blank(
    db_setup, api_client1, project1, project_profile1, indicator_set, fs_type, bad_value
):
    # 0 is valid (see test_finance_solution_validate_coercion), but null/"" are still
    # rejected by DRF's default IntegerField behavior on a non-nullable model field.
    project1.includes_gfcr = True
    project1.save()
    fs = {
        **_FS_BASE,
        "fs_type": fs_type,
        "geographical_coverage": "national",
        "number_of_solutions_supported_by": bad_value,
    }
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(
        url, data=_fs_put_payload(indicator_set, project1, fs), format="json"
    )
    assert response.status_code == 400
    assert "number_of_solutions_supported_by" in str(response.json())


def test_finance_solution_normalizes_empty_strings_for_hidden_fields(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
):
    # "" for boolean fields must not produce a 400 before validate() runs.
    project1.includes_gfcr = True
    project1.save()
    fs = {
        **_FS_BASE,
        "fs_type": "taf",
        "local_enterprise": "",
        "gender_smart": "",
        "used_an_incubator": "",
        "number_of_solutions_supported_by": 1,
    }
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(
        url, data=_fs_put_payload(indicator_set, project1, fs), format="json"
    )
    assert (
        response.status_code == 200
    ), f"Expected 200, got {response.status_code}: {response.json()}"
    fs_data = response.json()["finance_solutions"][0]
    assert fs_data["local_enterprise"] is False
    assert fs_data["gender_smart"] is False
    assert fs_data["used_an_incubator"] is None


def test_finance_solution_rejects_revenues_on_programmatic_co_financing(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
):
    project1.includes_gfcr = True
    project1.save()
    fs = {
        **_FS_BASE,
        "fs_type": "programmatic_co_financing",
        "revenues": [{"revenue_type": "debt_conversion"}],
    }
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(
        url, data=_fs_put_payload(indicator_set, project1, fs), format="json"
    )
    assert response.status_code == 400
    assert GFCRRevenue.objects.count() == 0


def _create_indicator_set_with_nested(project, num_finance_solutions):
    ind_set = GFCRIndicatorSet.objects.create(
        project=project,
        title="Baseline",
        report_date="2024-02-10",
        indicator_set_type="report",
        f4_start_date=date(1970, 1, 1),
        f4_end_date=date(2024, 4, 19),
    )
    for n in range(num_finance_solutions):
        fs = GFCRFinanceSolution.objects.create(
            indicator_set=ind_set, name=f"FS {n}", fs_type="business", sector="ce_waste_management"
        )
        for i in range(2):
            GFCRInvestmentSource.objects.create(
                finance_solution=fs,
                investment_source="public",
                investment_type="grant",
                investment_amount=i,
            )
            GFCRRevenue.objects.create(
                finance_solution=fs, revenue_type="debt_conversion", revenue_amount=i
            )
    return ind_set


def _nested_put_payload(ind_set, project):
    """Keep all but the first finance solution and add a new one. For each kept finance
    solution, update its first investment source and revenue, drop the second and add
    a new one."""
    finance_solutions = []
    expected = {}
    existing_fss = list(ind_set.finance_solutions.order_by("name"))
    deleted_fs_id = str(existing_fss[0].pk)
    for fs in existing_fss[1:]:
        inv_srcs = list(fs.investment_sources.order_by("investment_amount"))
        revenues = list(fs.revenues.order_by("revenue_amount"))
        finance_solutions.append(
            {
                **_FS_BASE,
                "id": str(fs.pk),
                "name": f"{fs.name} updated",
                "investment_sources": [
                    {
                        "id": str(inv_srcs[0].pk),
                        "investment_source": "private",
                        "investment_type": "grant",
                        "investment_amount": "10.00",
                    },
                    {
                        "investment_source": "gfcr",
                        "investment_type": "equity",
                        "investment_amount": "20.00",
                    },
                ],
                "revenues": [
                    {
                        "id": str(revenues[0].pk),
                        "revenue_type": "ecotourism",
                        "revenue_amount": "30.00",
                    },
                    {"revenue_type": "green_tax", "revenue_amount": "40.00"},
                ],
            }
        )
        expected[f"{fs.name} updated"] = {
            "id": str(fs.pk),
            "kept_inv_src_id": str(inv_srcs[0].pk),
            "deleted_inv_src_id": str(inv_srcs[1].pk),
            "kept_revenue_id": str(revenues[0].pk),
            "deleted_revenue_id": str(revenues[1].pk),
        }
    finance_solutions.append(
        {
            **_FS_BASE,
            "name": "New FS",
            "investment_sources": [
                {
                    "investment_source": "gfcr",
                    "investment_type": "equity",
                    "investment_amount": "20.00",
                }
            ],
            "revenues": [{"revenue_type": "green_tax", "revenue_amount": "40.00"}],
        }
    )
    payload = _fs_put_payload(ind_set, project, {})
    payload["finance_solutions"] = finance_solutions
    return payload, expected, deleted_fs_id


def _put_nested_and_capture(api_client, project, num_finance_solutions):
    ind_set = _create_indicator_set_with_nested(project, num_finance_solutions)
    payload, expected, deleted_fs_id = _nested_put_payload(ind_set, project)
    url = reverse("indicatorset-detail", kwargs={"project_pk": project.pk, "pk": ind_set.id})
    with CaptureQueriesContext(connection) as ctx:
        response = api_client.put(url, data=payload, format="json")
    assert response.status_code == 200, response.json()

    fss = {fs["name"]: fs for fs in response.json()["finance_solutions"]}
    assert len(fss) == num_finance_solutions
    assert deleted_fs_id not in {fs["id"] for fs in fss.values()}
    assert not GFCRFinanceSolution.objects.filter(pk=deleted_fs_id).exists()
    for name, exp in expected.items():
        fs = fss[name]
        assert fs["id"] == exp["id"]

        inv_srcs = fs["investment_sources"]
        assert len(inv_srcs) == 2
        inv_src_ids = {inv["id"] for inv in inv_srcs}
        assert exp["kept_inv_src_id"] in inv_src_ids
        assert exp["deleted_inv_src_id"] not in inv_src_ids
        kept_inv = next(inv for inv in inv_srcs if inv["id"] == exp["kept_inv_src_id"])
        new_inv = next(inv for inv in inv_srcs if inv["id"] != exp["kept_inv_src_id"])
        assert (kept_inv["investment_source"], kept_inv["investment_amount"]) == (
            "private",
            "10.00",
        )
        assert (new_inv["investment_source"], new_inv["investment_amount"]) == ("gfcr", "20.00")

        revenues = fs["revenues"]
        assert len(revenues) == 2
        revenue_ids = {rev["id"] for rev in revenues}
        assert exp["kept_revenue_id"] in revenue_ids
        assert exp["deleted_revenue_id"] not in revenue_ids
        kept_rev = next(rev for rev in revenues if rev["id"] == exp["kept_revenue_id"])
        new_rev = next(rev for rev in revenues if rev["id"] != exp["kept_revenue_id"])
        assert (kept_rev["revenue_type"], kept_rev["revenue_amount"]) == ("ecotourism", "30.00")
        assert (new_rev["revenue_type"], new_rev["revenue_amount"]) == ("green_tax", "40.00")

    new_fs = fss["New FS"]
    assert [inv["investment_source"] for inv in new_fs["investment_sources"]] == ["gfcr"]
    assert [rev["revenue_type"] for rev in new_fs["revenues"]] == ["green_tax"]

    return [q["sql"] for q in ctx.captured_queries]


def _non_write_queries(sqls):
    return [sql for sql in sqls if not sql.lstrip().upper().startswith(("INSERT", "UPDATE"))]


def test_update_indicator_set_nested_query_count_does_not_scale(
    db_setup, api_client1, project1, project_profile1
):
    project1.includes_gfcr = True
    project1.save()

    # Warm up any per-process caches so they don't skew the first measured request.
    _put_nested_and_capture(api_client1, project1, 2)
    small = _put_nested_and_capture(api_client1, project1, 3)
    large = _put_nested_and_capture(api_client1, project1, 6)

    small_reads = _non_write_queries(small)
    large_reads = _non_write_queries(large)
    assert len(large_reads) == len(small_reads), "\n".join(large_reads)


def test_choices_new_gfcr_keys(db_setup, api_client1):
    url = reverse("choice-list")
    response = api_client1.get(url, format="json")
    assert response.status_code == 200
    choices_list = response.json()
    choices_by_name = {item["name"]: item["data"] for item in choices_list}

    assert "financesolutiontypes" in choices_by_name
    assert "geographicalcoverage" in choices_by_name
    assert "indicatorsettitles" in choices_by_name

    fs_type_ids = {c["id"] for c in choices_by_name["financesolutiontypes"]}
    assert "taf" in fs_type_ids
    assert "business" in fs_type_ids

    geo_ids = {c["id"] for c in choices_by_name["geographicalcoverage"]}
    assert "national" in geo_ids

    title_ids = {c["id"] for c in choices_by_name["indicatorsettitles"]}
    assert "Baseline" in title_ids
    assert "Phase 1 target" in title_ids


@pytest.mark.parametrize(
    "fs_fields,expected_error_key",
    [
        # Deprecated sector value rejected for business type
        (
            {"fs_type": "business", "sector": "fm_biodiversity_credits"},
            "sector",
        ),
        # Deprecated SFM value rejected for financial_mechanism type
        (
            {
                "fs_type": "financial_mechanism",
                "sustainable_finance_mechanisms": ["conservation_trust_funds"],
            },
            "sustainable_finance_mechanisms",
        ),
    ],
)
def test_finance_solution_rejects_deprecated_choices(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
    fs_fields,
    expected_error_key,
):
    project1.includes_gfcr = True
    project1.save()
    fs = {**_FS_BASE, **fs_fields}
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(
        url, data=_fs_put_payload(indicator_set, project1, fs), format="json"
    )
    assert response.status_code == 400
    assert expected_error_key in str(response.json())


def test_investment_source_rejects_deprecated_investment_type(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
):
    project1.includes_gfcr = True
    project1.save()
    payload = _fs_put_payload(
        indicator_set,
        project1,
        {
            **_FS_BASE,
            "investment_sources": [
                {
                    "investment_source": "public",
                    "investment_type": "public_budget",
                }
            ],
        },
    )
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(url, data=payload, format="json")
    assert response.status_code == 400
    assert "investment_type" in str(response.json())


@pytest.mark.parametrize(
    "title,indicator_set_type",
    [
        # Target title used for a report
        ("Phase 1 target", "report"),
        # Report title used for a target
        ("Baseline", "target"),
        # Completely invalid title for either type
        ("My custom title", "report"),
    ],
)
def test_indicator_set_rejects_invalid_title_for_type(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
    title,
    indicator_set_type,
):
    project1.includes_gfcr = True
    project1.save()
    payload = {
        "id": str(indicator_set.id),
        "title": title,
        "report_date": str(indicator_set.report_date),
        "indicator_set_type": indicator_set_type,
        "f4_start_date": str(indicator_set.f4_start_date),
        "f4_end_date": str(indicator_set.f4_end_date),
        "project": str(project1.pk),
        "finance_solutions": [],
    }
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(url, data=payload, format="json")
    assert response.status_code == 400
    assert "title" in str(response.json())


def test_indicator_set_serializer_validates_title_on_partial_update(db_setup, indicator_set):
    # Regression: a partial update omitting a field must fall back to the instance's
    # existing value for that field, not skip the title/type check entirely. The API
    # doesn't currently issue partial=True saves itself (IndicatorSetViewSet always
    # writes the full record), but the serializer must still be correct in isolation
    # since it's the actual boundary that enforces this invariant.
    from api.resources.gfcr import GFCRIndicatorSetSerializer

    assert indicator_set.indicator_set_type == "report"
    assert indicator_set.title == "Baseline"

    # indicator_set_type omitted — must fall back to the instance's "report" type,
    # which makes this target-only title invalid.
    serializer = GFCRIndicatorSetSerializer(
        instance=indicator_set, data={"title": "Phase 1 target"}, partial=True
    )
    assert serializer.is_valid() is False
    assert "title" in serializer.errors

    # title omitted — must fall back to the instance's existing valid "Baseline" title
    # rather than treating a missing title as invalid.
    serializer = GFCRIndicatorSetSerializer(
        instance=indicator_set, data={"indicator_set_type": "report"}, partial=True
    )
    assert serializer.is_valid() is True


def test_choices_removes_deprecated_values(db_setup, api_client1):
    url = reverse("choice-list")
    response = api_client1.get(url, format="json")
    assert response.status_code == 200
    choices_by_name = {item["name"]: item["data"] for item in response.json()}

    sector_ids = {c["id"] for c in choices_by_name["sectors"]}
    for deprecated in (
        "fm_biodiversity_credits",
        "fm_blue_carbon_credits",
        "fm_conservation_trust_fund",
        "fm_insurance_mechanisms",
        "fm_mpa_user_fee",
        "fm_resilience_credits",
        "fm_other",
    ):
        assert deprecated not in sector_ids, f"Deprecated sector {deprecated!r} still in choices"

    sfm_ids = {c["id"] for c in choices_by_name["sustainablefinancemechanisms"]}
    for deprecated in (
        "conservation_trust_funds",
        "incubator_tecnical_assistance",
        "revolving_finance_facility",
    ):
        assert deprecated not in sfm_ids, f"Deprecated SFM {deprecated!r} still in choices"

    inv_type_ids = {c["id"] for c in choices_by_name["investmenttypes"]}
    assert "public_budget" not in inv_type_ids, "Deprecated 'public_budget' still in choices"


def test_used_an_incubator_null_accepted(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    indicator_set,
):
    project1.includes_gfcr = True
    project1.save()
    fs = {**_FS_BASE, "fs_type": "business", "used_an_incubator": None}
    url = reverse("indicatorset-detail", kwargs={"project_pk": project1.pk, "pk": indicator_set.id})
    response = api_client1.put(
        url, data=_fs_put_payload(indicator_set, project1, fs), format="json"
    )
    assert (
        response.status_code == 200
    ), f"Expected 200, got {response.status_code}: {response.json()}"
    assert response.json()["finance_solutions"][0]["used_an_incubator"] is None


def test_report_new_columns_and_sheet_name(db_setup, project1, gfcr_report):
    from openpyxl import load_workbook

    project1.includes_gfcr = True
    project1.save()

    indicator_set = GFCRIndicatorSet.objects.create(
        project=project1,
        title="Baseline",
        report_date="2024-02-10",
        indicator_set_type="report",
        f4_start_date=date(1970, 1, 1),
        f4_end_date=date(2024, 4, 19),
    )
    GFCRFinanceSolution.objects.create(
        indicator_set=indicator_set,
        name="Test FS",
        fs_type="ctf",
        geographical_coverage="national",
        taf_name="",
        number_of_solutions_supported_by=0,
    )

    report_path = gfcr_report([project1.id])
    assert report_path is not None

    wb = load_workbook(report_path)
    assert "FacilitiesSolutions" in [ws.title for ws in wb.worksheets]
    assert "BusinessesFinanceSolutions" not in [ws.title for ws in wb.worksheets]

    fs_sheet = wb["FacilitiesSolutions"]
    row = next(fs_sheet.iter_rows(min_row=2, max_row=2, values_only=True))
    # type is at index 4, geographical_coverage at index 7
    assert row[4] == "Conservation trust fund (CTF)", f"Expected CTF display, got: {row}"
    assert row[7] == "National", f"Expected 'National', got: {row}"
