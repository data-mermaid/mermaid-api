import statistics
import uuid
from datetime import datetime

from django.db import transaction
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from ..models import (
    GFCRFinanceSolution,
    GFCRIndicatorSet,
    GFCRInvestmentSource,
    GFCRRevenue,
    Project,
    RestrictedProjectSummarySampleEvent,
)
from ..permissions import AuthenticatedReadOnlyPermission, ProjectDataAdminPermission
from ..utils.project import (
    citation_retrieved_text,
    default_citation,
    get_profiles,
    suggested_citation,
)
from .base import BaseAPISerializer, BaseProjectApiViewSet

BENTHIC_LIT = "benthiclit"
BENTHIC_PIT = "benthicpit"
BENTHIC_PQT = "benthicpqt"
QUADRAT_BENTHIC_PERCENT = "quadrat_benthic_percent"


def get_quadrat_benthic_percent_averages(protocols_data, protocol):
    percent_cover = protocols_data.get(protocol) or {}
    hard_coral = percent_cover.get("percent_hard_avg_avg")
    macro_algae = percent_cover.get("percent_algae_avg_avg")
    return hard_coral, macro_algae


def get_benthic_averages(protocols_data, protocol):
    if protocol == QUADRAT_BENTHIC_PERCENT:
        return get_quadrat_benthic_percent_averages(protocols_data, protocol)

    percent_cover = (protocols_data.get(protocol) or {}).get(
        "percent_cover_benthic_category_avg"
    ) or {}
    hard_coral = percent_cover.get("Hard coral")
    macro_algae = percent_cover.get("Macroalgae")
    return hard_coral, macro_algae


def get_biomass_average(protocols_data):
    beltfish_data = protocols_data.get("beltfish") or {}
    return beltfish_data.get("biomass_kgha_avg")


def get_coral_reef_health(project_id, start_date, end_date):
    obj = RestrictedProjectSummarySampleEvent.objects.get_or_none(project_id=project_id)
    recs = obj.records if obj else []

    benthic_protocols = [
        BENTHIC_LIT,
        BENTHIC_PIT,
        BENTHIC_PQT,
        QUADRAT_BENTHIC_PERCENT,
    ]

    avg_vals = {
        "hard_coral_avgs": [],
        "macro_algae_avgs": [],
        "fish_biomass_avgs": [],
    }
    for rec in recs:
        sample_date_str = rec.get("sample_date")

        if sample_date_str is None:
            continue

        sample_date = datetime.strptime(rec.get("sample_date"), "%Y-%m-%d").date()
        if sample_date < start_date or sample_date > end_date:
            continue

        for benthic_protocol in benthic_protocols:
            protocols = rec.get("protocols") or {}
            hard_coral, macro_algae = get_benthic_averages(protocols, benthic_protocol)
            if hard_coral is not None:
                avg_vals["hard_coral_avgs"].append(hard_coral)
            if macro_algae is not None:
                avg_vals["macro_algae_avgs"].append(macro_algae)

        biomass = get_biomass_average(rec.get("protocols") or {})
        if biomass is not None:
            avg_vals["fish_biomass_avgs"].append(biomass)

    hard_coral_median = None
    macro_algae_median = None
    biomass_median = None

    if avg_vals["hard_coral_avgs"]:
        hard_coral_median = statistics.median(avg_vals["hard_coral_avgs"])
    if avg_vals["macro_algae_avgs"]:
        macro_algae_median = statistics.median(avg_vals["macro_algae_avgs"])
    if avg_vals["fish_biomass_avgs"]:
        biomass_median = statistics.median(avg_vals["fish_biomass_avgs"])

    return hard_coral_median, macro_algae_median, biomass_median


def create_id():
    return str(uuid.uuid4())


class GFCRRevenueSerializer(BaseAPISerializer):
    class Meta:
        model = GFCRRevenue
        exclude = []


class GFCRInvestmentSourceSerializer(BaseAPISerializer):
    class Meta:
        model = GFCRInvestmentSource
        exclude = []


class GFCRFinanceSolutionSerializer(BaseAPISerializer):
    investment_sources = GFCRInvestmentSourceSerializer(many=True, default=list, read_only=True)
    revenues = GFCRRevenueSerializer(many=True, default=list, read_only=True)

    class Meta:
        model = GFCRFinanceSolution
        exclude = []

    def to_internal_value(self, data):
        # "" breaks BooleanField validation, and "" isn't a valid used_an_incubator
        # choice, before validate() can run.
        data = data.copy()
        for field_name in ("local_enterprise", "gender_smart"):
            if data.get(field_name) == "":
                data[field_name] = False
        if data.get("used_an_incubator") == "":
            data["used_an_incubator"] = None
        return super().to_internal_value(data)

    def validate(self, data):
        type_val = data.get("fs_type")
        errors = {}

        # Sector: only Business — coerce clear for all other types; error if missing for Business.
        if type_val != "business":
            data["sector"] = ""
        elif not data.get("sector", ""):
            errors["sector"] = "sector required for Business solution"

        # Geographical coverage: only CTF — coerce clear; error if missing for CTF.
        if type_val != "ctf":
            data["geographical_coverage"] = ""
        elif not data.get("geographical_coverage", ""):
            errors["geographical_coverage"] = "geographical_coverage required for CTF"

        # used_an_incubator + taf_name: only Business and Financial mechanism.
        # field is still nullable (null→"" deferred to Phase 4); both None and "" mean not set.
        if type_val not in ("business", "financial_mechanism"):
            data["used_an_incubator"] = None
            data["taf_name"] = ""
        elif not (data.get("used_an_incubator") or ""):
            # taf_name requires used_an_incubator — coerce clear if not set.
            data["taf_name"] = ""

        # local_enterprise: only Financial facility, Business, Financial mechanism.
        if type_val not in ("financial_facility", "business", "financial_mechanism"):
            data["local_enterprise"] = False

        # gender_smart: only Business and Financial mechanism.
        if type_val not in ("business", "financial_mechanism"):
            data["gender_smart"] = False

        # number_of_solutions_supported_by: TAF, CTF, and Financial facility only.
        if type_val not in ("taf", "ctf", "financial_facility"):
            data["number_of_solutions_supported_by"] = 0

        # sustainable_finance_mechanisms: only Financial mechanism.
        if type_val != "financial_mechanism":
            data["sustainable_finance_mechanisms"] = []
        else:
            valid_sfm = {c[0] for c in GFCRFinanceSolution.SUSTAINABLE_FINANCE_MECHANISM_CHOICES}
            sfm = data.get("sustainable_finance_mechanisms") or []
            invalid = [v for v in sfm if v not in valid_sfm]
            if invalid:
                errors["sustainable_finance_mechanisms"] = f"Invalid or removed choices: {invalid}"

        if errors:
            raise ValidationError(errors)

        return data


class GFCRIndicatorSetSerializer(BaseAPISerializer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cached_profiles = {}

    def validate(self, data):
        instance_title = self.instance.title if self.instance else ""
        instance_type = self.instance.indicator_set_type if self.instance else ""
        title = data.get("title", instance_title)
        indicator_set_type = data.get("indicator_set_type", instance_type)
        report_titles = {c[0] for c in GFCRIndicatorSet.REPORT_TITLE_CHOICES}
        target_titles = {c[0] for c in GFCRIndicatorSet.TARGET_TITLE_CHOICES}
        if indicator_set_type == "report" and title not in report_titles:
            raise ValidationError({"title": "title must be a valid report title"})
        if indicator_set_type == "target" and title not in target_titles:
            raise ValidationError({"title": "title must be a valid target title"})
        return data

    finance_solutions = GFCRFinanceSolutionSerializer(many=True, default=list, read_only=True)
    f4_1_calc = serializers.ReadOnlyField()
    f4_2_calc = serializers.ReadOnlyField()
    f4_3_calc = serializers.ReadOnlyField()
    suggested_citation = serializers.SerializerMethodField()

    class Meta:
        model = GFCRIndicatorSet
        exclude = []

    def _single_digit_precision(self, value):
        return round(value, 1) if isinstance(value, (int, float)) else None

    def _get_profiles(self, obj):
        project_id = str(obj.id)
        if project_id not in self._cached_profiles or self._cached_profiles[project_id] is None:
            self._cached_profiles[project_id] = get_profiles(obj)
        return self._cached_profiles[project_id]

    def get_citation_retrieved_text(self, obj):
        return citation_retrieved_text(obj.project.name)

    def get_default_citation(self, obj):
        project = obj.project
        profiles = self._get_profiles(project)
        return default_citation(project, profiles)

    def get_suggested_citation(self, obj):
        project = obj.project
        profiles = self._get_profiles(project)
        return f"{suggested_citation(project, profiles)} {citation_retrieved_text(project.name)}"

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        hard_coral_median, macro_algae_median, biomass_median = get_coral_reef_health(
            instance.project_id, instance.f4_start_date, instance.f4_end_date
        )
        ret["f4_1_calc"] = self._single_digit_precision(hard_coral_median)
        ret["f4_2_calc"] = self._single_digit_precision(macro_algae_median)
        ret["f4_3_calc"] = self._single_digit_precision(biomass_median)

        return ret


class IndicatorSetViewSet(BaseProjectApiViewSet):
    serializer_class = GFCRIndicatorSetSerializer
    project_lookup = "project"
    permission_classes = [ProjectDataAdminPermission | AuthenticatedReadOnlyPermission]

    def get_queryset(self):
        project_id = self.kwargs.get("project_pk")
        if project_id is None:
            return GFCRIndicatorSet.objects.none()
        return GFCRIndicatorSet.objects.filter(project_id=project_id, project__includes_gfcr=True)

    def _save_data(self, record, serializer, request, instance=None, related=None):
        kwargs = {
            "data": record,
            "context": {"request": request},
        }
        if instance:
            kwargs["instance"] = instance
        serializer_instance = serializer(**kwargs)
        # Parent FKs are passed as already-loaded instances so that validating
        # each nested row doesn't run a SELECT for its parent.
        related = related or {}
        for field_name in related:
            serializer_instance.fields.pop(field_name, None)
        serializer_instance.is_valid(raise_exception=True)
        return serializer_instance.save(**related)

    def _pop_nested_data(self, record, nested_data_key):
        return record.pop(nested_data_key) if nested_data_key in record else []

    def _stale_children(self, existing, parent_id, nested_data):
        submitted = {str(rec["id"]) for rec in nested_data if rec.get("id")}
        return {
            child_id
            for child_id, child in existing.items()
            if str(child.finance_solution_id) == parent_id and child_id not in submitted
        }

    @transaction.atomic
    def _save(self, request, project_pk, pk=None, *args, **kwargs):
        project = Project.objects.get_or_none(pk=project_pk)
        if project.includes_gfcr is False:
            raise ValidationError(
                f"GFCR reporting for project {project.id}: {project.name} has not been enabled."
            )
        elif project_pk is None or project is None:
            return Response(status=status.HTTP_404_NOT_FOUND)

        queryset = self.get_queryset()
        if pk:
            try:
                indicator_set = queryset.get(pk=pk)
            except GFCRIndicatorSet.DoesNotExist:
                return Response(status=status.HTTP_404_NOT_FOUND)
        else:
            indicator_set = None

        data = request.data
        data["project"] = project_pk
        finance_solutions_data = self._pop_nested_data(data, "finance_solutions")

        # Save the indicator set
        indicator_set = self._save_data(
            request.data, self.serializer_class, request, instance=indicator_set
        )

        # Load existing nested rows once, scoped to the project.
        existing_fs = {
            str(fs.pk): fs
            for fs in GFCRFinanceSolution.objects.filter(indicator_set__project_id=project_pk)
        }
        existing_inv_srcs = {
            str(inv.pk): inv
            for inv in GFCRInvestmentSource.objects.filter(
                finance_solution__indicator_set__project_id=project_pk
            )
        }
        existing_revenues = {
            str(rev.pk): rev
            for rev in GFCRRevenue.objects.filter(
                finance_solution__indicator_set__project_id=project_pk
            )
        }

        nested_records = []
        for fs_record in finance_solutions_data:
            nested_records.append(
                (
                    fs_record,
                    self._pop_nested_data(fs_record, "investment_sources"),
                    self._pop_nested_data(fs_record, "revenues"),
                )
            )

        # Work out stale rows
        stale_fs_ids = set()
        if pk:
            submitted_fs_ids = {
                str(fs_record["id"]) for fs_record in finance_solutions_data if fs_record.get("id")
            }
            stale_fs_ids = {
                fs_id
                for fs_id, fs in existing_fs.items()
                if str(fs.indicator_set_id) == str(indicator_set.pk)
                and fs_id not in submitted_fs_ids
            }

        stale_inv_src_ids = set()
        stale_revenue_ids = set()
        for fs_record, investment_sources_data, revenues_data in nested_records:
            fs_id = str(fs_record.get("id") or "")
            if fs_id in existing_fs:
                stale_inv_src_ids |= self._stale_children(
                    existing_inv_srcs, fs_id, investment_sources_data
                )
                stale_revenue_ids |= self._stale_children(existing_revenues, fs_id, revenues_data)

        # Children of stale finance solutions are removed by the cascade.
        for existing, stale_ids in (
            (existing_inv_srcs, stale_inv_src_ids),
            (existing_revenues, stale_revenue_ids),
        ):
            for child_id, child in list(existing.items()):
                if child_id in stale_ids or str(child.finance_solution_id) in stale_fs_ids:
                    del existing[child_id]

        # Delete stale rows
        if stale_inv_src_ids:
            GFCRInvestmentSource.objects.filter(id__in=stale_inv_src_ids).delete()
        if stale_revenue_ids:
            GFCRRevenue.objects.filter(id__in=stale_revenue_ids).delete()
        if stale_fs_ids:
            GFCRFinanceSolution.objects.filter(id__in=stale_fs_ids).delete()
            for fs_id in stale_fs_ids:
                del existing_fs[fs_id]

        # Save finance solutions
        for fs_record, investment_sources_data, revenues_data in nested_records:
            fs_instance = existing_fs.get(str(fs_record.get("id") or ""))
            fin_sol_record = self._save_data(
                fs_record,
                GFCRFinanceSolutionSerializer,
                request,
                instance=fs_instance,
                related={"indicator_set": indicator_set},
            )
            fin_sol_id = str(fin_sol_record.pk)

            has_revenues = bool(revenues_data) or any(
                str(rev.finance_solution_id) == fin_sol_id for rev in existing_revenues.values()
            )
            if fin_sol_record.fs_type == "programmatic_co_financing" and has_revenues:
                raise ValidationError(
                    "Programmatic co-financing finance solutions cannot have revenues."
                )

            # Save investment sources
            for investment_source_record in investment_sources_data:
                inv_src_instance = existing_inv_srcs.get(
                    str(investment_source_record.get("id") or "")
                )
                self._save_data(
                    investment_source_record,
                    GFCRInvestmentSourceSerializer,
                    request,
                    instance=inv_src_instance,
                    related={"finance_solution": fin_sol_record},
                )

            # Save revenues
            for revenue_record in revenues_data:
                rev_instance = existing_revenues.get(str(revenue_record.get("id") or ""))
                self._save_data(
                    revenue_record,
                    GFCRRevenueSerializer,
                    request,
                    instance=rev_instance,
                    related={"finance_solution": fin_sol_record},
                )

        # Re-fetch so the response reflects the saved nested rows and doesn't
        # trigger a query per finance solution.
        indicator_set = (
            GFCRIndicatorSet.objects.select_related("project")
            .prefetch_related(
                "finance_solutions__investment_sources", "finance_solutions__revenues"
            )
            .get(pk=indicator_set.pk)
        )
        output_serializer = self.get_serializer(instance=indicator_set)
        return output_serializer.data

    def create(self, request, project_pk, *args, **kwargs):
        data = self._save(request, project_pk)
        return Response(data, status=status.HTTP_201_CREATED)

    def update(self, request, project_pk, pk=None, *args, **kwargs):
        data = self._save(request, project_pk, pk)
        return Response(data, status=status.HTTP_200_OK)
