import pytest
from django.urls import reverse

from api.models import SUPERUSER_APPROVED, BenthicAttribute, ObsBenthicPIT
from api.tests.utils import get_csv_rows as _get_rows
from api.utils.summary_cache import update_summary_cache


def _call(client, token, url):
    response = client.get(url, HTTP_AUTHORIZATION=f"Bearer {token}")
    data = response.json()
    return data["count"], data["results"], response


def test_beltfish_su_view(
    client,
    db_setup,
    project1,
    token1,
    belt_fish_project,
    all_choices,
    site2,
    management2,
    profile2,
    obs_belt_fish1_1_biomass,
    obs_belt_fish1_2_biomass,
    obs_belt_fish1_3_biomass,
    obs_belt_fish2_1_biomass,
    obs_belt_fish2_2_biomass,
    obs_belt_fish2_3_biomass,
    obs_belt_fish2_4_biomass,
    fishbelt_transect1,
    fishbelt_transect2,
    update_summary_cache,
):
    url = reverse("beltfishmethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    count, data, _ = _call(client, token1, url)

    assert count == 2
    n = 0
    for record in data:
        if record["sample_unit_ids"][0] == str(fishbelt_transect1.pk):
            biomass_kgha_1 = sum(
                [obs_belt_fish1_1_biomass, obs_belt_fish1_2_biomass, obs_belt_fish1_3_biomass]
            )

            biomass_kgha_1_other = sum([obs_belt_fish1_2_biomass, obs_belt_fish1_3_biomass])

            assert record["biomass_kgha"] == pytest.approx(biomass_kgha_1, 0.1)
            assert record["biomass_kgha_trophic_group"]["other"] == pytest.approx(
                biomass_kgha_1_other, 0.1
            )
            assert record["biomass_kgha_trophic_group"]["omnivore"] == pytest.approx(
                obs_belt_fish1_1_biomass, 0.1
            )

            biomass_kgha_2 = sum(
                [
                    obs_belt_fish2_1_biomass,
                    obs_belt_fish2_2_biomass,
                    obs_belt_fish2_3_biomass,
                    obs_belt_fish2_4_biomass,
                ]
            )

            assert data[1]["biomass_kgha"] == pytest.approx(biomass_kgha_2, 0.1)

            fish_family_biomass_0 = record["biomass_kgha_fish_family"]
            assert fish_family_biomass_0["Fish Family 1"] == pytest.approx(
                obs_belt_fish1_1_biomass, 0.1
            )
            assert fish_family_biomass_0["Fish Family 2"] == pytest.approx(
                obs_belt_fish1_2_biomass, 0.1
            )
            assert fish_family_biomass_0["Fish Family 3"] == pytest.approx(
                obs_belt_fish1_3_biomass, 0.1
            )

            fish_family_biomass_1 = data[1]["biomass_kgha_fish_family"]
            fish_family_2_biomass = sum([obs_belt_fish2_1_biomass, obs_belt_fish2_4_biomass])
            assert fish_family_biomass_1["Fish Family 1"] == pytest.approx(
                obs_belt_fish2_3_biomass, 0.1
            )
            assert fish_family_biomass_1["Fish Family 2"] == pytest.approx(
                fish_family_2_biomass, 0.1
            )
            assert fish_family_biomass_1["Fish Family 3"] == pytest.approx(
                obs_belt_fish2_2_biomass, 0.1
            )
            n += 1

        elif record["sample_unit_ids"][0] == str(fishbelt_transect2.pk):
            assert record["site_name"] == site2.name
            n += 1

    if n != count:
        assert False, f"Wrong number of sample units, {n} should be {count}"


def test_beltinvert_su_view_group_of_interest(
    client,
    db_setup,
    project1,
    token1,
    invert_belt_transect1,
    belt_invert1_with_goi_obs,
    invert_group_of_interest_1,
    invert_group_of_interest_2,
    update_summary_cache,
):
    # invert_genus_1 (count=3) attributes fully to GoI 1; invert_family_1 (count=10)
    # splits equally between GoI 1 and GoI 2 (2 distinct GoIs → 50/50).
    # invert_genus_3 is a second GoI-1 genus in the family (2:1 ratio) so the
    # expected values only hold under equal-split, not genus-proportion weighting.
    # density_indha = count / (len_surveyed * width_m) * 10000 = count * 200
    url = reverse("beltinvertmethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    count, data, _ = _call(client, token1, url)

    assert count == 1
    record = data[0]
    assert record["total_abundance"] == 13
    assert record["density_indha"] == pytest.approx(2600.0, 0.01)

    goi_density = record["density_indha_group_interest"]
    assert goi_density[invert_group_of_interest_1.name] == pytest.approx(1600.0, 0.01)
    assert goi_density[invert_group_of_interest_2.name] == pytest.approx(1000.0, 0.01)


def test_beltinvert_su_view_family_no_goi(
    client,
    db_setup,
    project1,
    token1,
    invert_belt_transect1,
    belt_invert1_with_no_goi_family_obs,
    invert_group_of_interest_1,
    update_summary_cache,
):
    # A family-level obs whose family has no genera in the DB produces no rows in
    # goi_weights_by_family. Even though invert_group_of_interest_1 exists, the obs
    # count is not attributed to any GoI: all densities are 0.0, which are stripped by
    # FILTER (WHERE density > 0), so density_indha_group_interest is NULL.
    # The count still appears in total_abundance and density_indha.
    # density_indha = 5 / (50 * 1) * 10000 = 1000.0
    url = reverse("beltinvertmethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    count, data, _ = _call(client, token1, url)

    assert count == 1
    record = data[0]
    assert record["total_abundance"] == 5
    assert record["density_indha"] == pytest.approx(1000.0, 0.01)
    assert record["density_indha_group_interest"] is None


def test_benthicpit_su_view(
    client,
    db_setup,
    project1,
    token1,
    benthic_pit_project,
    all_choices,
    benthic_transect1,
    benthic_transect1_2,
    benthic_transect2,
    ba_gf_lh1,
    management2,
    profile2,
    update_summary_cache,
):
    url = reverse("benthicpitmethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    count, data, _ = _call(client, token1, url)

    assert count == 3
    n = 0
    for record in data:
        if record["sample_unit_ids"][0] == str(benthic_transect1.pk):
            assert record["percent_cover_benthic_category"]["Macroalgae"] == 20.0
            assert record["percent_cover_benthic_category"]["Hard coral"] == 60.0
            assert record["percent_cover_benthic_category"]["Rock"] == 20.0
            # generalist (4 BA LHs on 1 obs): 0+0+0+0+.25/5 = 5%
            # weedy (4 BA LHs on 1 obs, 1 GF LH on 1 obs): 1+0+0+0+.25/5 = 25%
            assert record["percent_cover_life_histories"]["generalist"] == 5.0
            assert record["percent_cover_life_histories"]["weedy"] == 25.0
            n += 1
        elif record["sample_unit_ids"][0] == str(benthic_transect1_2.pk):
            assert record["percent_cover_benthic_category"]["Macroalgae"] == 60.0
            assert record["percent_cover_benthic_category"]["Hard coral"] == 40.0
            n += 1
        elif record["sample_unit_ids"][0] == str(benthic_transect2.pk):
            assert record["percent_cover_benthic_category"]["Hard coral"] == 60.0
            assert record["percent_cover_benthic_category"]["Rock"] == 40.0
            n += 1

    if n != count:
        assert False, f"Wrong number of sample units, {n} should be {count}"


def test_benthicpit_su_view_includes_other_in_percent_cover(
    client,
    db_setup,
    project1,
    token1,
    benthic_pit_project,
    benthic_pit1,
    all_choices,
    benthic_transect1,
    ba_gf_lh1,
):
    # #1832: "Other" (abiotic) counts toward benthic PIT percent cover, but not toward
    # life-history percentages. transect1 has 5 non-"Other" obs (interval_size 1); add a
    # 6th "Other" obs so su_length = 6.
    other = BenthicAttribute.objects.create(status=SUPERUSER_APPROVED, name="Other")
    ObsBenthicPIT.objects.create(benthicpit=benthic_pit1, attribute=other, interval=6)

    update_summary_cache(project1.pk, skip_cached_files=True)

    url = reverse("benthicpitmethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    _, data, _ = _call(client, token1, url)

    record = next(r for r in data if r["sample_unit_ids"][0] == str(benthic_transect1.pk))
    pc = record["percent_cover_benthic_category"]
    # Denominator now 6 (includes the Other interval): 1/6, 3/6, 1/6, 1/6.
    assert pc["Other"] == 16.67
    assert pc["Macroalgae"] == 16.67
    assert pc["Hard coral"] == 50.0
    assert pc["Rock"] == 16.67
    # Life histories still exclude "Other" (denominator stays 5 non-Other obs), unchanged.
    assert record["percent_cover_life_histories"]["generalist"] == 5.0
    assert record["percent_cover_life_histories"]["weedy"] == 25.0


def test_benthiclit_su_view(
    client,
    db_setup,
    project1,
    token1,
    benthic_lit_project,
    benthic_transect1,
    benthic_transect2,
    all_choices,
    site2,
    management2,
    profile2,
    update_summary_cache,
):
    url = reverse("benthiclitmethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    count, data, _ = _call(client, token1, url)

    assert count == 2
    n = 0
    for record in data:
        if record["sample_unit_ids"][0] == str(benthic_transect1.pk):
            assert record["percent_cover_benthic_category"]["Macroalgae"] == 16.92
            assert record["percent_cover_benthic_category"]["Hard coral"] == 60.0
            assert record["percent_cover_benthic_category"]["Rock"] == 23.08
            n += 1
        elif record["sample_unit_ids"][0] == str(benthic_transect2.pk):
            assert record["site_name"] == site2.name
            assert record["percent_cover_benthic_category"]["Hard coral"] == 58.46
            assert record["percent_cover_benthic_category"]["Rock"] == 41.54
            n += 1

    if n != count:
        assert False, f"Wrong number of sample units, {n} should be {count}"


def test_habitatcomplexity_su_view(
    client,
    db_setup,
    project1,
    token1,
    habitat_complexity_project,
    benthic_transect1,
    benthic_transect2,
    all_choices,
    site1,
    update_summary_cache,
):
    url = reverse("habitatcomplexitymethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    count, data, _ = _call(client, token1, url)

    assert count == 2
    n = 0
    for record in data:
        if record["sample_unit_ids"][0] == str(benthic_transect1.pk):
            assert record["site_name"] == site1.name
            assert record["score_avg"] == 2.0
            n += 1
        elif record["sample_unit_ids"][0] == str(benthic_transect2.pk):
            n += 1

    if n != count:
        assert False, f"Wrong number of sample units, {n} should be {count}"


def test_bleachingqc_su_view(
    client,
    db_setup,
    project1,
    token1,
    bleaching_project,
    quadrat_collection1,
    all_choices,
    site1,
    update_summary_cache,
):
    url = reverse("bleachingqcsmethod-sampleunit-list", kwargs=dict(project_pk=project1.pk))
    count, data, _ = _call(client, token1, url)

    assert count == 1
    n = 0
    for record in data:
        if record["sample_unit_ids"][0] == str(quadrat_collection1.pk):
            assert record["site_name"] == site1.name
            assert record["count_total"] == 500
            assert record["count_genera"] == 4
            assert record["percent_normal"] == 5.0
            assert record["percent_pale"] == 24.0
            assert record["percent_bleached"] == 71.0
            assert record["quadrat_count"] == 5
            assert record["percent_hard_avg"] == 59.0
            assert record["percent_soft_avg"] == 19.6
            assert record["percent_algae_avg"] == 20.4
            n += 1

    if n != count:
        assert False, f"Wrong number of sample units, {n} should be {count}"


def test_beltfish_su_field_report(
    client,
    db_setup,
    project1,
    token1,
    belt_fish_project,
    all_choices,
    site2,
    management2,
    profile2,
    obs_belt_fish1_1_biomass,
    obs_belt_fish1_2_biomass,
    obs_belt_fish1_3_biomass,
    obs_belt_fish2_1_biomass,
    obs_belt_fish2_2_biomass,
    obs_belt_fish2_3_biomass,
    obs_belt_fish2_4_biomass,
    fishbelt_transect1,
    fishbelt_transect2,
    update_summary_cache,
):
    url = reverse("beltfishmethod-sampleunit-csv", kwargs=dict(project_pk=project1.pk))
    fieldnames, rows, response = _get_rows(client, token1, f"{url}?field_report=true")

    assert response.has_header("Content-Disposition")
    assert len(rows) == 2
    assert "Country" in fieldnames
    assert "site_id" not in fieldnames
    assert len(rows[0].keys()) == 48
