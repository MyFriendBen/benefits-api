import requests
from collections.abc import Mapping
from typing import Any, Optional
from uuid import UUID
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from integrations.clients.rewiring_america import RewiringAmericaClient
from integrations.clients.google_places import GooglePlacesClient
from integrations.services.communications import MessageUser, UntextableNumber
from integrations.clients.policyengine import versions as pe_versions
from integrations.clients.policyengine.registry import all_calculators
from programs.programs.cross_white_label.medicaid.base import Medicaid
from django.db import transaction
from screener.models import (
    Screen,
    WhiteLabel,
    HouseholdMember,
    IncomeStream,
    Expense,
    Message,
    CurrentBenefit,
    EligibilitySnapshot,
    ProgramEligibilitySnapshot,
)
from rest_framework import viewsets, views, status, mixins
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from screener.serializers import (
    ScreenSerializer,
    HouseholdMemberSerializer,
    IncomeStreamSerializer,
    ExpenseSerializer,
    EligibilitySerializer,
    MessageSerializer,
    ResultsSerializer,
    WarningMessageSerializer,
    NPSScoreSerializer,
    NPSScoreReasonSerializer,
    RemImpactSerializer,
    CurrentBenefitToggleSerializer,
)

# Throttles live in screener/throttles.py so `assistant.py` can use them without
# importing this module. HashedIPAnonRateThrottle is re-exported for existing
# `screener.views` references.
from screener.throttles import (  # noqa: F401
    HashedIPAnonRateThrottle,
    NPSRateThrottle,
    PlacesRateThrottle,
    RemRateThrottle,
    SaveResultsRateThrottle,
    save_results_phone,
)
from integrations.services.communications.benji_sms_hash import InvalidPhoneNumber
from integrations.clients.policyengine.policy_engine import PEData, calc_pe_eligibility
from integrations.external_api_status import track_external_api_failures, get_external_api_failures
from programs.util import DependencyError, Dependencies, UnregisteredCalculatorError, UpstreamAbsentError
from programs.framework.gates import force_calculated_codes
from programs.federal import filter_programs_by_name, shown_in_results, visible_program, visible_to, visible_to_code
from programs.models import (
    Document,
    Navigator,
    ProgramCategory,
    Program,
    Referrer,
    WarningMessage,
    TranslationOverride,
)
from programs.categories import ProgramCategoryCapCalculator, category_cap_calculators
from django.core.exceptions import ObjectDoesNotExist
from programs.warnings import warning_calculators
from programs.serializers import HasBenefitsProgramSerializer
from .webhooks import get_web_hook
from .urgent_needs import eligible_urgent_needs
from .navigators import navigators_for_program
from drf_yasg.utils import swagger_auto_schema
import math
import json
from datetime import datetime, timezone
from django.conf import settings
from django.db.models import Prefetch
from sentry_sdk import capture_exception, capture_message
import logging

logger = logging.getLogger(__name__)


def index(request):
    return HttpResponse("Colorado Benefits Screener API")


class ScreenViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """
    API endpoint that allows screens to be viewed or edited.
    """

    queryset = (
        Screen.objects.all()
        .select_related("user", "white_label")
        .prefetch_related(
            "current_benefits__program",
            "household_members__income_streams",
            "household_members__insurance",
            "household_members__energy_calculator",
            "expenses",
            "energy_calculator",
        )
        .order_by("-submission_date")
    )
    serializer_class = ScreenSerializer
    permission_classes = [permissions.DjangoModelPermissions]
    filterset_fields = ["agree_to_tos", "is_test"]
    paginate_by = 10
    paginate_by_param = "page_size"
    max_paginate_by = 100

    def retrieve(self, request, pk=None):
        queryset = self.queryset
        screen = get_object_or_404(queryset, uuid=pk)
        serializer = ScreenSerializer(screen)
        return Response(serializer.data)

    def update(self, request, pk=None):
        queryset = self.queryset
        user = get_object_or_404(queryset, uuid=pk)
        body = json.loads(request.body.decode())
        serializer = ScreenSerializer(user, data=body)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class ScreenCurrentBenefitsView(views.APIView):
    """
    PATCH /api/screens/<uuid>/current-benefits/

    Lightweight single-benefit toggle for the results-page "already have this"
    control (MFB-871). Adds or removes exactly one CurrentBenefit row instead of
    revalidating and rewriting the whole screen the way the Screen PATCH path does.
    Idempotent — repeating the same payload is a no-op:

        body: {"name_abbreviated": "snap", "has": true}   # ensure the row exists
        body: {"name_abbreviated": "snap", "has": false}  # ensure the row is absent

    `name_abbreviated` is a program name resolved against the screen's white label;
    an unknown name (or one offered only by another white label) is a 404, so a
    toggle can't write a cross-WL program. Returns the updated current-benefits
    list as {"current_benefits": [...sorted name_abbreviated...]}.

    Unlike the bulk write path (`_write_current_benefits`), this does NOT OR in
    derived benefits (e.g. SSI implied by an sSI income stream) — it's a targeted
    single-row operation. The next full Screen PATCH reapplies those compound rules.
    """

    # Same gate as the Screen PATCH path: DjangoModelPermissions maps PATCH to
    # `screener.change_screen`, so whoever may edit the screen may toggle its
    # benefits. The queryset is required for DjangoModelPermissions to resolve
    # the model the permission is checked against.
    permission_classes = [permissions.DjangoModelPermissions]
    queryset = Screen.objects.all()

    def patch(self, request: Request, screen_uuid: UUID) -> Response:
        serializer = CurrentBenefitToggleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name_abbreviated = serializer.validated_data["name_abbreviated"]
        has = serializer.validated_data["has"]

        # Lock the screen for the read-modify-write so concurrent toggles (or a
        # toggle racing a Screen PATCH) can't interleave on the join table. The
        # locked fetch also serves as the screen-missing 404 (an empty
        # transaction just rolls back), and the program lookup resolves against
        # the locked screen's white label rather than a pre-lock read.
        with transaction.atomic():
            screen = get_object_or_404(Screen.objects.select_for_update(), uuid=screen_uuid)
            # Not a get(): a federal row and the deactivated state row it replaced share a name,
            # and get() would raise MultipleObjectsReturned on the pair.
            program = visible_program(screen.white_label, name_abbreviated, "current benefit toggle")
            if program is None:
                raise NotFound(
                    f"No program '{name_abbreviated}' is offered to white label '{screen.white_label.code}'."
                )
            # Match the screen's rows by name, not by `program`: a screen saved before its program
            # moved to federal still points at the deactivated state row. Clearing every row with
            # this name lets an untick remove that old row, and a tick replace it with the federal
            # one rather than add a second row for the same benefit.
            CurrentBenefit.objects.filter(
                visible_to(screen.white_label, prefix="program__"),
                screen=screen,
                program__name_abbreviated=name_abbreviated,
            ).delete()
            if has:
                CurrentBenefit.objects.create(screen=screen, program=program)
            current_benefits = sorted(
                CurrentBenefit.objects.filter(screen=screen).values_list("program__name_abbreviated", flat=True)
            )

        return Response({"current_benefits": current_benefits})


class HouseholdMemberViewSet(viewsets.ModelViewSet):
    """
    API endpoint that allows screens to be viewed or edited.
    """

    queryset = HouseholdMember.objects.all()
    serializer_class = HouseholdMemberSerializer
    permission_classes = [permissions.DjangoModelPermissions]
    filterset_fields = ["has_income"]


class IncomeStreamViewSet(viewsets.ModelViewSet):
    """
    API endpoint that allows income streams to be viewed or edited.
    """

    queryset = IncomeStream.objects.all()
    serializer_class = IncomeStreamSerializer
    permission_classes = [permissions.DjangoModelPermissions]
    filterset_fields = ["screen"]


class ExpenseViewSet(viewsets.ModelViewSet):
    """
    API endpoint that allows expenses to be viewed or edited.
    """

    queryset = Expense.objects.all()
    serializer_class = ExpenseSerializer
    permission_classes = [permissions.DjangoModelPermissions]
    filterset_fields = ["screen"]


class EligibilityView(views.APIView):
    def get(self, request, id):
        data = eligibility_results(id)
        results = EligibilitySerializer(data, many=True).data
        return Response(results)


# Everything eligibility_results reads per member. Without it every calculator re-queries
# members and income streams, thousands of queries per screen.
ELIGIBILITY_PREFETCH = (
    "household_members",
    "household_members__income_streams",
    "household_members__insurance",
    "household_members__energy_calculator",
    "expenses",
    "energy_calculator",
    "current_benefits__program",
)


class EligibilityTranslationView(views.APIView):
    @swagger_auto_schema(responses={200: ResultsSerializer()})
    def get(self, request, id):
        """
        A ?pe_version= override is a test-only preview of a specific PolicyEngine
        version. We validate it (rejecting typos rather than silently testing the wrong
        version) and promote the screen to a test screen so the resulting snapshot is
        excluded from exports/marts; the referrer webhook is also skipped for test
        screens (see below). The flip must happen before all_results(), which writes the
        EligibilitySnapshot — that ordering is locked by
        screener/tests/test_pe_version_override.py.
        """
        screen = Screen.objects.select_related("white_label").prefetch_related(*ELIGIBILITY_PREFETCH).get(uuid=id)

        is_admin = request.query_params.get("admin")

        pe_version = request.query_params.get("pe_version")
        if pe_version:
            if not pe_versions.is_valid_override(pe_version):
                return Response(
                    {"pe_version": "must be a version number like '1.715.2', or 'current'/'frontier'"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # Flip before the calc so the snapshot is born under is_test (see docstring).
            if not screen.is_test:
                screen.is_test = True
                screen.save(update_fields=["is_test"])

        results = all_results(screen, is_admin=is_admin, pe_version=pe_version)

        if screen.submission_date is None:
            screen.submission_date = datetime.now(timezone.utc)

        # Never deliver a test screen's results to a partner's webhook — covers the
        # ?pe_version= preview (which flips is_test above) and any other test screen.
        if not screen.is_test:
            hook = get_web_hook(screen)
            if hook is not None:
                hook.send(screen, results)

        screen.completed = True
        screen.save()

        return Response(results)


# The `code` of Save My Results' 422 for a number Twilio won't text. The frontend
# reads the status; the code names it for anyone reading the response.
UNTEXTABLE_NUMBER = "untextable_number"


class AnyContentTypeJSONParser(JSONParser):
    """Reads the body as JSON whatever Content-Type the caller declared.

    The message endpoint parsed `request.body` as JSON regardless of Content-Type
    before it was throttled. The phone throttles need the parsed body too, so the
    endpoint now goes through DRF's parsing, and this keeps it accepting the same
    requests it did.
    """

    media_type = "*/*"


class MessageViewSet(mixins.CreateModelMixin, viewsets.GenericViewSet):
    """
    API endpoint that logs messages sent.

    Throttled per IP and per phone number: it makes MyFriendBen send to any address
    the caller supplies, behind a token that ships in the frontend bundle. The rules
    are in `SaveResultsRateThrottle`; the rates are in `DEFAULT_THROTTLE_RATES`.
    """

    queryset = Message.objects.all().order_by("-sent")
    serializer_class = MessageSerializer
    permission_classes = [permissions.DjangoModelPermissions]
    parser_classes = [AnyContentTypeJSONParser]
    throttle_classes = [SaveResultsRateThrottle]

    def create(self, request: Request) -> Response:
        # `request.data`, the same parse the throttle reads, so the number it checks
        # is the number sent to.
        body = request.data
        if not isinstance(body, Mapping):
            raise ValidationError("Expected a JSON object.")
        try:
            phone = save_results_phone(body)
        except InvalidPhoneNumber:
            raise ValidationError({"phone": "Not a phone number."}) from None

        # The throttle took a slot from the number's budget. It is given back unless
        # Twilio accepts the text, so a request that fails first (an unknown screen,
        # a failed email, Twilio refusing) doesn't spend it, and one that fails after
        # (logging) still does, because the text went out.
        text_sent = False
        try:
            screen = Screen.objects.get(uuid=body["screen"])

            message = MessageUser(screen, self._message_language(body, screen))
            if "email" in body:
                message.email(body["email"], send_tests=True)
            if phone is not None:
                try:
                    text_sent = message.send_text(phone, send_tests=True)
                except UntextableNumber as e:
                    # A landline, an unassigned number, one that replied STOP: trying
                    # again can't work, so the popup says so instead of "try again".
                    # Answered without raising, so it isn't a Sentry event per attempt.
                    logger.info("Save My Results: %s", e)
                    return Response({"code": UNTEXTABLE_NUMBER}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
                message.log("textScreen")
        finally:
            if not text_sent:
                SaveResultsRateThrottle.release_text(request)

        return Response({}, status=status.HTTP_201_CREATED)

    @staticmethod
    def _message_language(body, screen: Screen) -> str:
        """The language to compose the results message in.

        Defaults to the language the screener was taken in, which is what every
        caller relied on before the frontend could ask. An unsupported or
        unrecognized code falls back to that default instead of erroring: the
        language only picks which copy to send, and sending the results in the
        screener's language beats refusing to send them.
        """
        return screen.supported_language_code(body.get("language"))


def all_results(screen: Screen, batch=False, is_admin: bool = False, pe_version: Optional[str] = None):
    # Track any external-API failure (e.g. PolicyEngine) that occurs while computing
    # this screen's results, so we can tell the frontend results may be incomplete.
    with track_external_api_failures():
        eligibility, missing_programs, categories, _pe_data = eligibility_results(screen, batch, pe_version=pe_version)
        urgent_needs = urgent_need_results(screen, eligibility)
        external_api_failures = get_external_api_failures()

    # A failed integration means some answer came from a fallback: HUD-backed programs
    # degrade to "not eligible (income limit unknown)" rather than dropping out, so nothing
    # in the eligibility loop would otherwise flag them.
    missing_programs = missing_programs or bool(external_api_failures)

    results = {
        "programs": eligibility,
        "urgent_needs": urgent_needs,
        "screen_id": screen.id,
        "default_language": screen.request_language_code,
        "missing_programs": missing_programs,
        "program_categories": categories,
        "pe_data": _pe_data,
        # Unlike pe_data (admin-only, popped below), this is sent to all users so the
        # results page can show a "some results may be unavailable" banner.
        "external_api_failures": external_api_failures,
    }

    if not is_admin:
        results.pop("pe_data", None)

    return results


def translations_prefetch_name(prefix: str, fields):
    return [f"{prefix}{f}__translations" for f in fields]


def update_navigators(
    eligible_program_data: list,
    program_eligibility: dict,
    data: list,
    screen_white_label: WhiteLabel,
    screen_county: Optional[str],
    referrer,
) -> None:
    """Attach each eligible program's navigators to its results entry, in place.

    The selection itself lives in `screener.navigators` so Benji's context builder can
    run the same four filters against the same inputs — see that module for why the
    two consumers must not drift.
    """
    primary_navs = list(referrer.primary_navigators.all()) if referrer is not None else []
    for program, idx in eligible_program_data:
        navigators = navigators_for_program(
            program, program_eligibility, screen_white_label, screen_county, primary_navs
        )
        data[idx]["navigators"] = [serialized_navigator(navigator) for navigator in navigators]


def medicaid_program_codes() -> tuple:
    """Every program code backed by a `Medicaid` calculator, including the narrower members
    of the family (`ma_mass_health_limited`, TX's four)."""

    # __subclasses__() only sees imported classes. The `all_calculators` import at the top
    # of this module builds the PolicyEngine registry eagerly, and building it walks every
    # calculator package — so every Medicaid subclass is imported before this runs. That
    # import is load-bearing for this function, not just for its own use below.
    def subclasses(cls):
        for subclass in cls.__subclasses__():
            yield subclass
            yield from subclasses(subclass)

    return tuple(
        sorted(
            subclass.program_code
            for subclass in subclasses(Medicaid)
            if not subclass._abstract and getattr(subclass, "program_code", None)
        )
    )


# The order programs are calculated in. A program that reads another program's result
# out of `data` must be listed after it, because `data` holds only what has already been
# calculated. Programs not listed here calculate last, in any order.
#
# The Medicaid programs are derived rather than listed, so each state's Medicaid
# resolves before the programs gating on it through `ProgramCalculator.program_eligible`.
# That gate raises rather than reading False when its key is absent, which makes this
# ordering load-bearing; `screener/tests/test_calc_order.py` asserts it holds.
CALC_ORDER = (
    "nslp",
    "chp",
    *medicaid_program_codes(),
    # Custom calculators that gate on Medicaid rather than subclassing `Medicaid`, and are
    # themselves gated on by il_aca_adults — so they sit after the derived block and before
    # their own dependent. A program that only gates on others needs no slot: unlisted
    # sorts last, which is already after everything it reads.
    "il_family_care",
    "il_moms_and_babies",
    "cesn_leap",
    "cesn_eoc",
    "cesn_cowap",
    "cesn_care",
    # ks_rca is defined as the program for refugees TANF cannot reach, so it gates on
    # ks_tanf strictly and needs it resolved first.
    "ks_tanf",
    # NJ Head Start and NJ and IL Early Head Start read SSI, SNAP and TANF eligibility as public
    # assistance.
    "federal_ssi",
    "nj_snap",
    "nj_tanf",
    "il_snap",
    "il_tanf",
    # NJ's ACA Premium Tax Credit reads who NJ FamilyCare's Medicaid and CHIP would cover.
    # NJ Medicaid is on the federal Medicaid base, not `Medicaid`, so the derived block above
    # doesn't list it.
    "nj_medicaid",
    "nj_chip",
)


def eligibility_results(
    screen: Screen, batch: bool = False, pe_version: Optional[str] = None
) -> tuple[list[dict[str, Any]], bool, list[dict[str, Any]], PEData]:
    try:
        referrer = Referrer.objects.prefetch_related("remove_programs", "primary_navigators").get(
            white_label=screen.white_label,
            referrer_code=screen.referrer_code,
        )
    except ObjectDoesNotExist:
        referrer = None

    # By name, not id: a program moved to federal gets a new row under the same name, and a
    # referrer that removed the old state row means to remove its replacement too.
    excluded_names = []
    if referrer is not None:
        excluded_names = [p.name_abbreviated for p in referrer.remove_programs.all()]

    all_programs = (
        Program.objects.filter(shown_in_results(screen.white_label), active=True, category__isnull=False)
        .select_related("white_label")
        .prefetch_related(
            "legal_status_required",
            "year",
            "required_programs",
            "excludes_programs",
            *translations_prefetch_name("", Program.objects.translated_fields),
            "program_navigators",
            "program_navigators__navigator",
            "program_navigators__navigator__white_label",
            "program_navigators__navigator__counties",
            "program_navigators__navigator__languages",
            "program_navigators__navigator__eligibility_programs",
            *translations_prefetch_name("program_navigators__navigator__", Navigator.objects.translated_fields),
            # Ordered explicitly so this and the assistant context (screener.assistant,
            # `_documents_prefetch`) render the same sequence. Neither Document nor the
            # auto-created M2M declares an ordering, so without this the two queries
            # could return the same checklist in different orders — and the assistant is
            # meant to read back exactly what this panel shows.
            Prefetch("documents", queryset=Document.objects.order_by("id")),
            *translations_prefetch_name("documents__", Document.objects.translated_fields),
            "warning_messages",
            "warning_messages__white_label",
            "warning_messages__counties",
            "warning_messages__legal_statuses",
            *translations_prefetch_name("warning_messages__", WarningMessage.objects.translated_fields),
            "translation_overrides",
            "translation_overrides__counties",
            *translations_prefetch_name("translation_overrides__", TranslationOverride.objects.translated_fields),
            "category",
            *translations_prefetch_name("category__", ProgramCategory.objects.translated_fields),
        )
        .exclude(name_abbreviated__in=excluded_names)
        # Explicit so the response order is stable: CALC_ORDER only reorders its own programs and
        # keeps the rest in query order, which without this is whatever Postgres returns and
        # shifts with the query plan or an edited row.
        .order_by("id")
    )
    # Every name below keys a dict (`program_by_abbr`, `program_eligibility`), so a name active
    # under both this white label and `federal` would silently drop one row from the PE payload
    # while still displaying both.
    all_programs = filter_programs_by_name(all_programs, "eligibility_results")
    data = []

    try:
        previous_snapshot = (
            EligibilitySnapshot.objects.prefetch_related("program_snapshots")
            .filter(is_batch=False, screen=screen, had_error=False)
            .latest("submission_date")
        )
        previous_results = None if previous_snapshot is None else previous_snapshot.program_snapshots.all()
    except ObjectDoesNotExist:
        previous_snapshot = None
    snapshot = EligibilitySnapshot.objects.create(screen=screen, is_batch=batch, had_error=True)

    missing_dependencies = screen.missing_fields()
    _report_malformed_screen_data(screen, missing_dependencies)

    program_by_abbr = {p.name_abbreviated: p for p in all_programs}

    # Gated upstreams the filters above dropped. A strict gate raises when its upstream was
    # not calculated, and `active=False`, a NULL category, `has_calculator=False`,
    # `Referrer.remove_programs` and `shown_in_results` all remove a row from `all_programs` —
    # none of which says anything about this household. These rows are calculated for their result only and
    # withheld from the response (see `skip` below), which decouples the gate from display
    # configuration. `remove_programs` is overridden deliberately: it is a display filter,
    # and a force-calculated upstream is never displayed.
    #
    # Built after `program_by_abbr` on purpose. `force_calculated_codes()` contains no
    # PolicyEngine program, and keeping the two lists separate makes that structural — a
    # row added here can never reach `pe_calculators` and perturb the shared PE payload.
    upstream_only_programs = filter_programs_by_name(
        Program.objects.filter(
            visible_to(screen.white_label),
            name_abbreviated__in=force_calculated_codes(),
        )
        .exclude(name_abbreviated__in=list(program_by_abbr))
        .select_related("year", "white_label")
        .order_by("id"),
        "eligibility_results upstream",
    )
    upstream_only_ids = {program.id for program in upstream_only_programs}

    pe_calculators = {}
    for calculator_name, Calculator in all_calculators.items():
        program = program_by_abbr.get(calculator_name)

        if program is not None:
            pe_calculators[calculator_name] = Calculator(screen, program, missing_dependencies)

    result = calc_pe_eligibility(screen, pe_calculators, pe_version=pe_version)
    pe_eligibility = result["eligibility"]
    pe_data = result["_pe_data"]

    pe_programs = pe_calculators.keys()

    def sort_first(program: Program) -> int:
        if program.name_abbreviated not in CALC_ORDER:
            return len(CALC_ORDER)

        return CALC_ORDER.index(program.name_abbreviated)

    # Flagged whether or not a calculator declares the malformed field: one that reads it
    # without declaring it computed from data we know is bad.
    missing_programs = bool(missing_dependencies.malformed)

    # make certain benifits calculate first so that they can be used in other benefits
    all_programs = sorted(all_programs, key=sort_first)
    ordered_programs = sorted([*all_programs, *upstream_only_programs], key=sort_first)

    program_snapshots = []
    eligible_program_data: list[tuple] = []  # (program, data_index) for post-loop navigator pass

    program_eligibility = {}

    # {name_abbreviated: EligibilitySnapshot.DROPPED_*} for every program left out of the
    # results, written to the snapshot below. `missing_programs` says only that something
    # was omitted; this says which program and why.
    dropped_programs: dict[str, str] = {}

    force_calculated = force_calculated_codes()

    # Force-calculated upstreams that were withheld from the response. They stay in
    # `program_eligibility` for the gates that read them, but display consumers below
    # (navigator eligibility, category caps) must not see them.
    withheld_programs: set[str] = set()

    for program in ordered_programs:
        # `upstream_only_ids` rows were fetched past the display filters, so being active is
        # not enough to publish one — a row removed for a referrer is active.
        displayable = program.active and program.has_calculator and program.id not in upstream_only_ids

        # A force-calculated upstream: run it for its result, then withhold it from the
        # response. Every use of `skip` below is one half of that.
        skip = not displayable

        # Tracking-only programs (has_calculator=False) and disabled programs
        # (active=False) are skipped before any eligibility lookup. Without this guard, the
        # loop would fall through and reuse the previous iteration's `eligibility` value
        # when writing program_snapshots. A gated custom upstream is the exception: not
        # being displayable is exactly the state it is here to survive, and it always has a
        # calculator in code whatever `has_calculator` claims.
        if skip and program.name_abbreviated not in force_calculated:
            continue
        if program.name_abbreviated not in pe_programs:
            try:
                eligibility = program.eligibility(screen, program_eligibility, missing_dependencies)
            except DependencyError as e:
                # A force-calculated upstream is not part of the household's results, so
                # its absence is not a missing program — the dependent that gates on it
                # reports that for itself when its own gate raises.
                if not skip:
                    missing_programs = True
                    if isinstance(e, UnregisteredCalculatorError):
                        reason = EligibilitySnapshot.DROPPED_NO_CALCULATOR
                    elif isinstance(e, UpstreamAbsentError):
                        reason = EligibilitySnapshot.DROPPED_UPSTREAM_ABSENT
                    else:
                        reason = EligibilitySnapshot.DROPPED_MISSING_FIELD
                    dropped_programs[program.name_abbreviated] = reason
                continue
            except Exception as e:
                # A bug, or screen data the calculator could not handle. Drop just this
                # program, loudly, rather than 500 the response and lose every other one.
                if not skip:
                    missing_programs = True
                    dropped_programs[program.name_abbreviated] = EligibilitySnapshot.DROPPED_CALCULATOR_ERROR
                    _report_program_failure(screen, program, e)
                    continue

                # A force-calculated upstream is never displayed. Leaving its key absent lets
                # the dependent's gate raise and drop it exactly as before it was calculated.
                capture_exception(e, level="error")
                capture_message(
                    f"Force-calculated upstream {program.name_abbreviated} raised; programs "
                    "gating on it drop out as they did before it was force-calculated.",
                    level="error",
                )
                dropped_programs[program.name_abbreviated] = EligibilitySnapshot.DROPPED_UPSTREAM_ERROR
                continue
        else:
            if program.name_abbreviated not in pe_eligibility:
                missing_programs = True
                # `calc_pe_eligibility` filters on `can_calc` before it builds a payload, so
                # absence here has two causes worth telling apart: a screener field this
                # program needs and the household did not give, or PolicyEngine not
                # answering. Only the second is outside our control.
                calculator = pe_calculators[program.name_abbreviated]
                dropped_programs[program.name_abbreviated] = (
                    EligibilitySnapshot.DROPPED_POLICY_ENGINE
                    if calculator.can_calc()
                    else EligibilitySnapshot.DROPPED_MISSING_FIELD
                )
                continue

            eligibility = pe_eligibility[program.name_abbreviated]

        program_eligibility[program.name_abbreviated] = eligibility
        if skip:
            withheld_programs.add(program.name_abbreviated)

        if previous_snapshot is not None:
            new = True
            for previous_snapshot in previous_results:
                if (
                    previous_snapshot.name_abbreviated == program.name_abbreviated
                    and eligibility.eligible == previous_snapshot.eligible
                ):
                    new = False
        else:
            new = False

        warnings = []

        # don't calculate warnings for ineligible programs, or for a force-calculated
        # upstream whose warnings will never be rendered
        if not skip and eligibility.eligible:
            for warning in program.warning_messages.all():
                # A broken warning costs only itself: the program's result is still right,
                # so it is skipped and reported at warning level rather than 500ing the
                # response or marking the results incomplete.
                calculator = warning_calculators.get(warning.calculator)
                if calculator is None:
                    _report_warning_failure(
                        screen, program, warning, f"'{warning.calculator}' is not a valid calculator name"
                    )
                    continue

                try:
                    shown = calculator(screen, warning, eligibility, missing_dependencies, program=program).calc()
                except Exception as e:
                    _report_warning_failure(screen, program, warning, "its calculator raised", error=e)
                    continue

                if shown:
                    warnings.append(WarningMessageSerializer(warning).data)

        if not skip and program.active:
            legal_status = [status.status for status in program.legal_status_required.all()]
            program_snapshots.append(
                ProgramEligibilitySnapshot(
                    eligibility_snapshot=snapshot,
                    name=program.name.text,
                    name_abbreviated=program.name_abbreviated,
                    estimated_value=eligibility.value,
                    estimated_delivery_time=program.estimated_delivery_time.text,
                    estimated_application_time=program.estimated_application_time.text,
                    eligible=eligibility.eligible,
                    failed_tests=json.dumps(eligibility.fail_messages),
                    passed_tests=json.dumps(eligibility.pass_messages),
                    new=new,
                )
            )
            program_translations = GetProgramTranslation(screen, program, missing_dependencies)

            member_data = []
            for member_eligibility in eligibility.eligible_members:
                member_data.append(
                    {
                        "frontend_id": str(member_eligibility.member.frontend_id),
                        "eligible": member_eligibility.eligible,
                        "value": member_eligibility.value,
                        "already_has": member_eligibility.member.has_insurance(program.name_abbreviated),
                    }
                )

            data.append(
                {
                    "program_id": program.id,
                    "name": program_translations.get_translation("name"),
                    "name_abbreviated": program.name_abbreviated,
                    "external_name": program.external_name,
                    "estimated_value": eligibility.value,
                    "household_value": eligibility.household_value,
                    "estimated_delivery_time": program_translations.get_translation("estimated_delivery_time"),
                    "estimated_application_time": program_translations.get_translation("estimated_application_time"),
                    "description_short": program_translations.get_translation("description_short"),
                    "short_name": program.name_abbreviated,
                    "description": program_translations.get_translation("description"),
                    "learn_more_link": program_translations.get_translation("learn_more_link"),
                    "apply_button_link": program_translations.get_translation("apply_button_link"),
                    "apply_button_description": program_translations.get_translation("apply_button_description"),
                    "legal_status_required": legal_status,
                    "estimated_value_override": program_translations.get_translation("estimated_value"),
                    "eligible": eligibility.eligible,
                    "payment_unit": eligibility.payment_unit,
                    "members": member_data,
                    "failed_tests": eligibility.fail_messages,
                    "passed_tests": eligibility.pass_messages,
                    "navigators": [],  # populated in second pass once program_eligibility is complete
                    "already_has": screen.has_benefit(program.name_abbreviated),
                    "new": new,
                    "low_confidence": program.low_confidence,
                    "documents": [serialized_document(document) for document in program.documents.all()],
                    "warning_messages": warnings,
                    "required_programs": [p.id for p in program.required_programs.all()],
                    "excludes_programs": [p.id for p in program.excludes_programs.all()],
                    "value_format": program.value_format,
                }
            )

            if eligibility.eligible:
                eligible_program_data.append((program, len(data) - 1))

    displayed_eligibility = {
        code: eligibility for code, eligibility in program_eligibility.items() if code not in withheld_programs
    }

    update_navigators(eligible_program_data, displayed_eligibility, data, screen.white_label, screen.county, referrer)

    category_map = {}
    program_ids = [p["program_id"] for p in data]
    for program in all_programs:
        if program.id not in program_ids:
            continue

        category = program.category
        if category.id in category_map:
            category_map[category.id]["programs"].append(program.id)
            continue

        CategoryCalculator = ProgramCategoryCapCalculator
        if category.calculator is not None and category.calculator != "":
            CategoryCalculator = category_cap_calculators[category.calculator]

        calculator = CategoryCalculator(displayed_eligibility)

        caps = []
        for cap in calculator.caps():
            caps.append({"programs": cap.programs, "household_cap": cap.household_cap, "member_caps": cap.member_caps})

        category_map[category.id] = {
            "external_name": category.external_name,
            "icon": category.icon_name,
            "name": default_message(category.name),
            "description": default_message(category.description),
            "caps": caps,
            "tax_category": category.tax_category,
            "priority": category.priority,
            "programs": [program.id],
        }
    categories = list(category_map.values())

    ProgramEligibilitySnapshot.objects.bulk_create(program_snapshots)
    snapshot.had_error = False
    snapshot.dropped_programs = dropped_programs
    # Persists the `external_api_failures` signal the response sends the frontend. Callers
    # that don't open a tracking context (the validation harness) always record False.
    snapshot.had_external_api_failure = bool(get_external_api_failures())
    snapshot.save()

    eligible_programs = []
    for program in data:
        clean_program = program
        clean_program["estimated_value"] = math.trunc(clean_program["estimated_value"])
        eligible_programs.append(clean_program)

    return eligible_programs, missing_programs, categories, pe_data


def _report_malformed_screen_data(screen: Screen, missing_dependencies: Dependencies) -> None:
    """Report fields holding a value we can't compute with, as one event per screen.

    Unlike an unanswered question this is corruption or serializer drift. The message is
    static and the fingerprint is the set of fields, so Sentry opens one issue per kind of
    bad data rather than one per screen.
    """
    malformed = missing_dependencies.malformed
    if not malformed:
        return

    fields = sorted({m.field for m in malformed})
    capture_message(
        "Malformed screen data treated as missing; programs declaring these fields were skipped "
        "and the results are flagged incomplete.",
        level="error",
        contexts={
            "screen": {"id": screen.id, "white_label": screen.white_label.code},
            "malformed_data": {"fields": fields, "values": [m.describe() for m in malformed]},
        },
        fingerprint=["malformed-screen-data", *fields],
    )


def _report_program_failure(screen: Screen, program: Program, error: Exception) -> None:
    """Report a displayed program whose calculator raised. The message is fingerprinted on
    the program, one issue per broken calculator; the exception groups on its own stack so
    two bugs in one program stay apart."""
    context = {
        "program": {"name_abbreviated": program.name_abbreviated, "id": program.id},
        "screen": {"id": screen.id, "white_label": screen.white_label.code},
    }
    capture_exception(error, level="error", contexts=context)
    capture_message(
        "A program's calculator raised; the program was dropped for this screen.",
        level="error",
        contexts=context,
        fingerprint=["program-eligibility-failure", program.name_abbreviated],
    )


def _report_warning_failure(
    screen: Screen, program: Program, warning: WarningMessage, reason: str, error: Exception | None = None
) -> None:
    """Report a warning message skipped because it couldn't be evaluated. Fingerprinted on
    the warning's calculator, so one broken calculator is one issue across programs."""
    context = {
        "program": {"name_abbreviated": program.name_abbreviated, "id": program.id},
        "warning": {"id": warning.id, "external_name": warning.external_name, "calculator": warning.calculator},
        "screen": {"id": screen.id, "white_label": screen.white_label.code},
    }
    if error is not None:
        capture_exception(error, level="warning", contexts=context)
    capture_message(
        f"Skipped a warning message on {program.name_abbreviated}: {reason}.",
        level="warning",
        contexts=context,
        fingerprint=["warning-message-failure", warning.calculator],
    )


class GetProgramTranslation:
    def __init__(self, screen: Screen, program: Program, missing_dependencies: Dependencies):
        self.screen = screen
        self.program = program
        self.missing_dependencies = missing_dependencies

    def get_translation(self, field: str):
        return default_message(self.program.get_translation(self.screen, self.missing_dependencies, field))


def default_message(translation):
    translation.set_current_language(settings.LANGUAGE_CODE)
    d = {"default_message": translation.text, "label": translation.label}
    return d


def serialized_navigator(navigator):
    phone_number = str(navigator.phone_number) if navigator.phone_number else None
    langs = [lang.code for lang in navigator.languages.all()]
    return {
        "id": navigator.id,
        "name": default_message(navigator.name),
        "phone_number": phone_number,
        "email": default_message(navigator.email),
        "assistance_link": default_message(navigator.assistance_link),
        "description": default_message(navigator.description),
        "languages": langs,
    }


def serialized_document(document):
    return {
        "text": default_message(document.text),
        "link_url": default_message(document.link_url),
        "link_text": default_message(document.link_text),
    }


def urgent_need_results(screen: Screen, data):
    """The additional resources this screen qualifies for, serialized for the browser.

    Selection lives in `screener.urgent_needs` because Benji reads the same list
    through `screener.assistant` and the two must not drift — see that module. What
    stays here is the shape the frontend wants: `default_message` translation dicts
    it resolves against its own locale, rather than resolved text.
    """
    eligible = eligible_urgent_needs(screen, data)

    return [
        {
            "name": default_message(need.name),
            "description": default_message(need.description),
            "link": default_message(need.link),
            "category_type": default_message(need.category_type.name),
            "icon": need.category_type.icon_name,
            "warning": default_message(need.warning),
            "phone_number": str(need.phone_number) if need.phone_number else None,
            "notification_message": (default_message(need.notification_message) if need.notification_message else None),
        }
        for need in eligible
    ]


class NPSScoreView(views.APIView):
    """
    API endpoint for submitting NPS (Net Promoter Score) feedback.
    """

    permission_classes = [permissions.AllowAny]
    throttle_classes = [NPSRateThrottle]

    def post(self, request, screen_uuid):
        # Inject UUID from URL into request data
        data = {**request.data, "uuid": str(screen_uuid)}
        serializer = NPSScoreSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response({"status": "success"}, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def patch(self, request, screen_uuid):
        # Inject UUID from URL into request data
        data = {**request.data, "uuid": str(screen_uuid)}
        serializer = NPSScoreReasonSerializer(data=data)
        if serializer.is_valid():
            uuid = serializer.validated_data.pop("uuid")
            nps_score = serializer.get_nps_score(uuid)
            serializer.update(nps_score, serializer.validated_data)
            return Response({"status": "success"}, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class HasBenefitsProgramsView(views.APIView):
    """Returns programs shown in the 'already has benefits' screener step.

    Response is a flat, unsorted list. Each program includes its `category`.
    Callers are responsible for sorting and grouping by the user-facing
    `default_message` of `name` and `category` (sorting server-side would order
    by translation label, which is the internal i18n key, not the display text).

    Response shape:
        [
            {
                "name_abbreviated": "SNAP",
                "name": {"label": "...", "default_message": "Supplemental Nutrition Assistance Program"},
                "website_description": {"label": "...", "default_message": "Monthly food assistance for groceries"},
                "category": {"label": "...", "default_message": "Food and Nutrition"}
            },
            ...
        ]
    """

    permission_classes = [permissions.DjangoModelPermissions]
    queryset = Program.objects.none()  # Required for DjangoModelPermissions

    def get(self, request: Request, white_label: str) -> Response:
        programs = filter_programs_by_name(
            Program.objects.filter(
                visible_to_code(white_label),
                active=True,
                show_in_has_benefits_step=True,
            ).select_related("name", "website_description", "category__name", "white_label"),
            "has-benefits step",
        )

        serializer = HasBenefitsProgramSerializer(programs, many=True)
        return Response(serializer.data)


class ReferralSourcesView(views.APIView):
    """Returns referral source options for the screener dropdown, grouped by type.

    Response shape:
        {
            "generic": {"friend": "Friend / Family", ...},
            "partners": {"bia": "Benefits in Action", ...},
            "hidden": {"211chicago": "211 Metro Chicago", ...}
        }

    generic and partners are the dropdown options. hidden holds referrers with
    show_in_dropdown=False: not offered in the dropdown, but still known, so a
    ?referrer= link to one skips the referral step like any other referrer.

    All groups are sorted alphabetically by display name.
    """

    permission_classes = [permissions.DjangoModelPermissions]
    queryset = Referrer.objects.none()  # Required for DjangoModelPermissions

    def get(self, request, white_label):
        referrers = Referrer.objects.filter(white_label__code=white_label).order_by("name")

        generic = {}
        partners = {}
        hidden = {}
        for ref in referrers:
            if not ref.show_in_dropdown:
                hidden[ref.referrer_code] = ref.name
            elif ref.is_partner:
                partners[ref.referrer_code] = ref.name
            else:
                generic[ref.referrer_code] = ref.name

        return Response({"generic": generic, "partners": partners, "hidden": hidden})


def _str_param(params: Any, key: str) -> str:
    """A request value as a stripped string; anything that isn't a string reads as missing.

    `params` is whatever the body parsed to, so a JSON list or string reads as all missing.
    """
    value = params.get(key) if isinstance(params, Mapping) else None
    return value.strip() if isinstance(value, str) else ""


class RemImpactView(views.APIView):
    """
    Proxies a request to the Rewiring America REM /api/v1/rem/address endpoint
    and returns only the total cost delta (bill impact) and total emissions delta
    that the frontend needs to render the Calculate Impact results view.

    POST only: the address travels in the JSON body so it stays out of request URLs,
    which Heroku's router logs and Sentry capture.
    """

    permission_classes = [permissions.AllowAny]
    throttle_classes = [RemRateThrottle]

    def post(self, request: Request, **_kwargs: Any) -> Response:
        params = request.data
        upgrade = _str_param(params, "upgrade")
        address = _str_param(params, "address")
        heating_fuel = _str_param(params, "heating_fuel")
        water_heater_fuel = _str_param(params, "water_heater_fuel") or None

        if not all([upgrade, address, heating_fuel]):
            return Response(
                {"error": "upgrade, address, and heating_fuel are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            client = RewiringAmericaClient()
            raw = client.fetch_rem_impact(upgrade, address, heating_fuel, water_heater_fuel)
        except requests.HTTPError as e:
            try:
                detail = e.response.json()
            except Exception:
                detail = e.response.text
            # REM returns 400 with a typed detail dict for address-level errors the frontend
            # can surface meaningfully. Known types (per docs.rewiringamerica.org/api/
            # residential-electrification-model#get-by-address):
            #   multifamily_not_supported, building_type_not_supported,
            #   address_not_parsable, building_not_supported
            # Return 422 so the frontend can distinguish these from backend/network failures.
            _ADDRESS_ERROR_TYPES = {
                "multifamily_not_supported",
                "building_type_not_supported",
                "address_not_parsable",
                "building_not_supported",
            }
            nested = detail.get("detail") if isinstance(detail, dict) else None
            if e.response.status_code < 500 and isinstance(nested, dict) and nested.get("type") in _ADDRESS_ERROR_TYPES:
                return Response(
                    {"error": "address_not_supported", "detail": detail},
                    status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            return Response(
                {"error": f"Rewiring America API error: {e.response.status_code}", "detail": detail},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except requests.RequestException:
            # No str(e): connection errors embed the upstream URL, address included.
            return Response(
                {"error": "Rewiring America request failed."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except ValueError:
            return Response(
                {"error": "Rewiring America returned an invalid response."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        serializer = RemImpactSerializer(raw)
        return Response(serializer.data)


class PlacesAutocompleteView(views.APIView):
    """
    Proxies address autocomplete requests to the Google Places API,
    keeping the API key server-side. Returns US street address predictions
    restricted to street-level addresses.

    POST only, with the typed text in the JSON body, for the same reason as RemImpactView.
    """

    permission_classes = [permissions.AllowAny]
    throttle_classes = [PlacesRateThrottle]

    def post(self, request: Request, **_kwargs: Any) -> Response:
        input_text = _str_param(request.data, "input")

        if not input_text:
            return Response([], status=status.HTTP_200_OK)

        try:
            client = GooglePlacesClient()
            predictions = client.autocomplete_address(input_text)
        except requests.HTTPError as e:
            http_status = e.response.status_code if e.response is not None else "unknown"
            return Response(
                {"error": f"Google Places API error: {http_status}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except requests.RequestException:
            # No str(e): connection errors embed the upstream URL, API key included.
            return Response(
                {"error": "Google Places request failed."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(predictions)
