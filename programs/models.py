import logging
import re

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from phonenumber_field.modelfields import PhoneNumberField
from screener.models import WhiteLabel
from translations.model_data import ModelDataController
from translations.models import BLANK_TRANSLATION_PLACEHOLDER, Translation
from programs.allowed_values import (
    USER_SELECTED_LEGAL_STATUSES,
    check_legal_status_label,
    check_navigator_language_code,
    unknown_warning_calculator,
    validate_legal_status_label,
    validate_navigator_language_code,
)
from programs.federal import FEDERAL_WHITE_LABEL, may_link_navigator
from programs.util import Dependencies, UnregisteredCalculatorError
from sentry_sdk import capture_message
from typing import Optional, TypedDict, Union
from programs.translation_overrides import warning_calculators

logger = logging.getLogger(__name__)

_FPL_DEFAULTS = {
    "2023": {
        1: 14_580,
        2: 19_720,
        3: 24_860,
        4: 30_000,
        5: 35_140,
        6: 40_280,
        7: 45_420,
        8: 50_560,
        "additional": 5_140,
    },
    "2024": {
        1: 15_060,
        2: 20_440,
        3: 25_820,
        4: 31_200,
        5: 36_580,
        6: 41_960,
        7: 47_340,
        8: 52_720,
        "additional": 5_380,
    },
    "2025": {
        1: 15_650,
        2: 21_150,
        3: 26_650,
        4: 32_150,
        5: 37_650,
        6: 43_150,
        7: 48_650,
        8: 54_150,
        "additional": 5_500,
    },
    "2026": {
        1: 15_960,
        2: 21_640,
        3: 27_320,
        4: 33_000,
        5: 38_680,
        6: 44_360,
        7: 50_040,
        8: 55_720,
        "additional": 5_680,
    },
}


def _get_fpl_data() -> dict:
    """Return the FPL table.

    Not cached: the values are a module-level constant, so a cache round-trip buys
    nothing and costs a network hop. The pre-existing FplCache appeared to fetch
    from the ASPE Poverty Guidelines API, but update() opened with
    `return self.default`, leaving that request code unreachable -- the cached
    value has only ever been this constant.

    Returning it directly also removes an identity hazard: a cache miss handed
    back _FPL_DEFAULTS itself while a hit handed back a deserialized copy, so a
    caller mutating the result corrupted the constant for the life of the process
    but only on the miss path.
    """
    return _FPL_DEFAULTS


# Sentinel FederalPoveryLimit.year values shared by every calendar_year/fiscal_year
# Program (and, potentially, UrgentNeed). Their `period` is rolled forward by
# set_year_type/the yearly FPL update, not owned by any single program, so code
# importing per-program data must never blindly overwrite `period` on these rows.
DYNAMIC_FPL_YEARS = {"THIS_YEAR_CALENDAR", "THIS_YEAR_FISCAL"}


class FederalPoveryLimit(models.Model):
    year = models.CharField(max_length=32, unique=True)
    period = models.CharField(max_length=32)

    MAX_DEFINED_SIZE = 8

    def clean(self):
        if self.period not in _get_fpl_data():
            raise ValidationError(
                {"period": f"No FPL data defined for period '{self.period}'. Add it to _FPL_DEFAULTS first."}
            )

    def save(self, *args, **kwargs):
        # Fail here, at write time, with a clear message instead of deep inside
        # eligibility calculation: as_dict()/get_limit() do a bare
        # _get_fpl_data()[self.period] lookup and raise a bare KeyError, which
        # otherwise only surfaces later when some program using this row gets
        # screened, crashing the results endpoint for every program on it.
        self.clean()
        super().save(*args, **kwargs)

    def get_limit(self, household_size: int):
        limits = self.as_dict()

        if household_size <= self.MAX_DEFINED_SIZE:
            return limits[household_size]

        additional_member_count = household_size - self.MAX_DEFINED_SIZE
        return limits[self.MAX_DEFINED_SIZE] + limits["additional"] * additional_member_count

    def as_dict(self):
        return _get_fpl_data()[self.period]

    def __str__(self):
        return self.year


class FederalPovertyLimitValue(models.Model):
    """A database mirror of FederalPoveryLimit.get_limit(), one row per size.

    The canonical explanation of this table lives here; other modules point back
    rather than restate it.

    WHY: FederalPoveryLimit stores a year and a period, while the dollar
    thresholds live in the _FPL_DEFAULTS constant above. A consumer that can only
    read the database -- the dbt/Metabase analytics pipeline -- therefore cannot
    compute a percent-of-FPL band. This table is for those consumers.

    NOT A SECOND SOURCE OF TRUTH: the constant stays authoritative and the
    calculators keep reading it through get_limit(). sync_fpl_values() rewrites
    this table from the constant and runs on every deploy, so adding a year to
    the constant cannot leave the table behind. Unit tests verify sync produces a
    table matching get_limit(); they cannot verify a given environment has been
    synced, which is why the deploy hook rather than the tests is what keeps prod
    honest.

    CONTRACT WITH CONSUMERS:
      * Sizes beyond MAX_DEFINED_SIZE are materialized with the
        per-additional-person amount already applied, so a join does not have to
        reimplement that arithmetic.
      * Rows stop at fpl_values.MAX_MATERIALIZED_SIZE. get_limit() extrapolates
        without limit, so a household larger than the cap has no row. Consumers
        must clamp to the largest available size rather than joining loosely and
        reading a NULL as "no band". The dbt bridge model does this.
      * Keyed on `period`, deliberately not a FK. FederalPoveryLimit.period is
        not unique (only `year` is), so there is no single row to point at, and
        an analytics mirror should not gain a write-path constraint. The cost is
        that a FederalPoveryLimit whose period has no rows here is possible;
        as_dict() already raises KeyError for that case.
    """

    period = models.CharField(max_length=32, db_index=True)
    household_size = models.PositiveSmallIntegerField()
    annual_limit = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["period", "household_size"], name="unique_fpl_value_per_size"),
        ]
        ordering = ("period", "household_size")

    def __str__(self):
        return f"{self.period} / {self.household_size} person: ${self.annual_limit:,}"


class LegalStatus(models.Model):
    status = models.CharField(max_length=256, validators=[validate_legal_status_label])
    parent = models.ForeignKey(
        "self",
        related_name="children",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )

    @classmethod
    def for_label(cls, label: str) -> "LegalStatus":
        """The row for a known label, created if this environment doesn't have it yet."""
        check_legal_status_label(label)
        return cls.objects.filter(status=label).first() or cls.objects.create(status=label)

    def save(self, *args, **kwargs) -> None:
        check_legal_status_label(self.status)
        super().save(*args, **kwargs)

    @property
    def is_user_selected(self) -> bool:
        """
        Check if this is a basic user-selected status (not auto-calculated).

        User-selected statuses are the core citizenship categories that users
        directly choose from. All other statuses are auto-calculated filters.
        """
        return self.status in USER_SELECTED_LEGAL_STATUSES

    def __str__(self):
        if self.is_user_selected:
            return f"{self.status}"
        return f"[auto-calculated] {self.status}"


class CategoryIconName(models.Model):
    name = models.CharField(max_length=120, unique=True)

    def __str__(self):
        return self.name


class Icon(models.Model):
    name = models.CharField(max_length=100, unique=True)
    lucide_name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name} ({self.lucide_name})"

    class Meta:
        ordering = ["name"]


class FormOption(models.Model):
    OPTION_TYPE_CHOICES = [
        ("condition", "Condition"),
        ("health_insurance", "Health Insurance"),
        ("referral", "Referral Source"),
    ]

    white_label = models.ForeignKey(WhiteLabel, on_delete=models.CASCADE, related_name="form_options")
    option_type = models.CharField(max_length=50, choices=OPTION_TYPE_CHOICES)
    value = models.CharField(max_length=100)
    icon = models.ForeignKey(Icon, on_delete=models.SET_NULL, null=True, blank=True)
    text = models.ForeignKey(Translation, on_delete=models.CASCADE)
    order = models.IntegerField(default=0)
    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.white_label.code} - {self.option_type}: {self.value}"

    class Meta:
        unique_together = [["white_label", "option_type", "value"]]
        ordering = ["white_label", "option_type", "order"]
        indexes = [
            models.Index(fields=["white_label", "option_type"]),
        ]


class ProgramCategoryManager(models.Manager):
    translated_fields = ("name", "description")

    def new_program_category(self, white_label: Optional[str], external_name: str, icon: str):
        """
        Create a program category. A falsy white_label creates a shared category,
        usable by programs in every white label.
        """
        translations = {}
        for field in self.translated_fields:
            translations[field] = Translation.objects.add_translation(
                f"program_category.{external_name}_temporary_key-{field}"
            )

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label) if white_label else None

        # set icon
        icon_instance = None
        if icon:
            icon_instance = CategoryIconName.objects.filter(name=icon).first()
        program_category = self.create(
            external_name=external_name,
            icon=icon_instance,
            white_label=white_label,
            **translations,
        )

        for [field, translation] in translations.items():
            translation.label = f"program_category.{external_name}_{program_category.id}-{field}"
            translation.save()

        return program_category


class ProgramCategoryDataController(ModelDataController["ProgramCategory"]):
    _model_name = "ProgramCategory"

    DataType = TypedDict(
        "DataType",
        {
            "calculator": str,
            "icon": str,
            "tax_category": bool,
            "priority": Union[int, type(None)],
            "white_label": str,
        },
    )

    def to_model_data(self) -> DataType:
        program_category = self.instance
        return {
            "calculator": program_category.calculator,
            "icon": program_category.icon.name if program_category.icon else None,
            "tax_category": program_category.tax_category,
            # None for a shared category, which has no white label
            "white_label": program_category.white_label.code if program_category.white_label else None,
            "priority": program_category.priority,
        }

    def from_model_data(self, data: DataType):
        program_category = self.instance

        program_category.calculator = data["calculator"]
        program_category.priority = data["priority"]
        program_category.tax_category = data["tax_category"]

        if data["white_label"] is None:
            # Shared category, usable by every white label
            program_category.white_label = None
        else:
            try:
                white_label = WhiteLabel.objects.get(code=data["white_label"])
            except WhiteLabel.DoesNotExist:
                white_label = WhiteLabel.objects.create(name=data["white_label"], code=data["white_label"])
            program_category.white_label = white_label

        if data["icon"]:
            icon = CategoryIconName.objects.filter(name=data["icon"]).first()
            if not icon:
                icon = CategoryIconName.objects.create(name=data["icon"])
            program_category.icon = icon
        else:
            program_category.icon = None

        program_category.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["ProgramCategory"]) -> "ProgramCategory":
        return Model.objects.new_program_category("_default", external_name, "housing")


class ProgramCategory(models.Model):
    class Meta:
        verbose_name_plural = "Program categories"

    # A null white_label means the category is shared: programs in any white label
    # point at the same row, so a category like "cash" exists exactly once and
    # cannot drift between states. A set white_label scopes the category to that
    # white label, for categories only it has (CESN's efficiency upgrades, the CO
    # tax calculator).
    #
    # Editing a shared row changes it for every white label. The admin surfaces a
    # warning to that effect; see ProgramCategoryAdmin.
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="program_categories",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )
    external_name = models.CharField(max_length=120, blank=True, null=True, unique=True)
    calculator = models.CharField(max_length=120, blank=True, null=True)
    icon = models.ForeignKey(
        CategoryIconName,
        related_name="program_categories_icon",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    tax_category = models.BooleanField(default=False)
    name = models.ForeignKey(
        Translation,
        related_name="program_category_name",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    priority = models.IntegerField(blank=True, null=True)

    description = models.ForeignKey(
        Translation,
        related_name="program_category_description",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = ProgramCategoryManager()

    TranslationExportBuilder = ProgramCategoryDataController

    @property
    def icon_name(self):
        if self.icon is not None:
            return self.icon.name
        return "default"

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        return f"{white_label_name}{self.name.text}"


class DocumentManager(models.Manager):
    translated_fields = ("text", "link_url", "link_text")
    no_auto_fields = ("link_url",)

    def new_document(self, white_label: str, external_name: str):
        translations = {}
        for field in self.translated_fields:
            translations[field] = Translation.objects.add_translation(
                f"document.{external_name}_temporary_key-{field}",
                "",
                no_auto=(field in self.no_auto_fields),
            )

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label)
        document = self.create(external_name=external_name, white_label=white_label, **translations)

        for [field, translation] in translations.items():
            translation.label = f"document.{external_name}_{document.id}-{field}"
            translation.save()

        return document


class DocumentDataController(ModelDataController["Document"]):
    _model_name = "Document"

    DataType = TypedDict(
        "DataType",
        {
            "white_label": str,
        },
    )

    def to_model_data(self) -> DataType:
        document = self.instance
        return {
            "white_label": document.white_label.code,
        }

    def from_model_data(self, data: DataType):
        document = self.instance

        try:
            white_label = WhiteLabel.objects.get(code=data["white_label"])
        except WhiteLabel.DoesNotExist:
            white_label = WhiteLabel.objects.create(name=data["white_label"], code=data["white_label"])
        document.white_label = white_label

        document.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["Document"]) -> "Document":
        return Model.objects.new_document("_default", external_name)


class Document(models.Model):
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="documents",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    external_name = models.CharField(max_length=120, blank=True, null=True, unique=True)
    text = models.ForeignKey(
        Translation,
        related_name="documents",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    link_url = models.ForeignKey(
        Translation,
        related_name="document_link_url",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    link_text = models.ForeignKey(
        Translation,
        related_name="document_link_text",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = DocumentManager()

    TranslationExportBuilder = DocumentDataController

    def __str__(self) -> str:
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        name = self.external_name if self.external_name is not None else self.text
        return f"{white_label_name}{name}"


class BaseProgram(models.TextChoices):
    ACA = "aca", "ACA"
    CCAP = "ccap", "CCAP"
    CDCC = "cdcc", "CDCC"
    CHP = "chp", "CHP"
    CSFP = "csfp", "CSFP"
    CTC = "ctc", "CTC"
    EARLY_HEAD_START = "early_head_start", "Early Head Start"
    EITC = "eitc", "EITC"
    ETV = "etv", "ETV"
    HEAD_START = "head_start", "Head Start"
    LIHEAP = "liheap", "LIHEAP"
    LIFELINE = "lifeline", "Lifeline"
    MEDICAID = "medicaid", "Medicaid"
    MEDICARE_SAVINGS = "medicare_savings", "Medicare Savings"
    NFP = "nfp", "NFP"
    NSLP = "nslp", "NSLP"
    OAP = "oap", "OAP"
    SECTION_8 = "section_8", "Section 8"
    SNAP = "snap", "SNAP"
    SSI = "ssi", "SSI"
    SSDI = "ssdi", "SSDI"
    TANF = "tanf", "TANF"
    WAP = "wap", "WAP"
    WIC = "wic", "WIC"


class ProgramManager(models.Manager):
    translated_fields = (
        "description_short",
        "name",
        "description",
        "learn_more_link",
        "apply_button_link",
        "apply_button_description",
        "estimated_delivery_time",
        "estimated_decision_time",
        "estimated_application_time",
        "estimated_value",
        "website_description",
    )
    no_auto_fields = ("apply_button_link", "learn_more_link")
    # Fields a new program starts empty on rather than with the placeholder: an empty decision time
    # means the wait varies, and an empty button description renders the default label.
    blank_by_default_fields = ("apply_button_description", "estimated_decision_time")

    def new_program(self, white_label: str, name_abbreviated: str, external_name: Optional[str] = None):
        translations = {}
        for field in self.translated_fields:
            default_message = "" if field in self.blank_by_default_fields else BLANK_TRANSLATION_PLACEHOLDER
            translations[field] = Translation.objects.add_translation(
                f"program.{name_abbreviated}_temporary_key-{field}",
                default_message=default_message,
                no_auto=(field in self.no_auto_fields),
            )

        # external_name priority:
        # 1. external_name (must be unique if provided)
        if external_name:
            if self.filter(external_name=external_name).exists():
                raise ValueError(f"external_name='{external_name}' already exists.")
            candidate_external_name = external_name

        # 2. name_abbreviated (if unique)
        elif not self.filter(external_name=name_abbreviated).exists():
            candidate_external_name = name_abbreviated

        # 3. {white_label}_{name_abbreviated} as final fallback
        else:
            candidate_external_name = f"{white_label}_{name_abbreviated}"
            if self.filter(external_name=candidate_external_name).exists():
                raise ValueError(f"Cannot generate unique external_name. Conflict on '{candidate_external_name}'")

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label)
        program = self.create(
            name_abbreviated=name_abbreviated,
            external_name=candidate_external_name,
            year=None,
            active=False,
            low_confidence=False,
            white_label=white_label,
            **translations,
        )

        for [field, translation] in translations.items():
            translation.label = f"program.{name_abbreviated}_{program.id}-{field}"
            translation.save()

        return program


class ProgramDataController(ModelDataController["Program"]):
    _model_name = "Program"
    dependencies = ["Document", "ProgramCategory"]

    YearDataType = TypedDict("FplDataType", {"year": str, "period": str})
    LegalStatusesDataType = list[TypedDict("LegalStatusDataType", {"status": str})]
    DataType = TypedDict(
        "DataType",
        {
            "fpl": Optional[YearDataType],
            "legal_status_required": LegalStatusesDataType,
            "name_abbreviated": str,
            "active": bool,
            "low_confidence": bool,
            "show_on_current_benefits": bool,
            "documents": list[str],
            "category": Optional[str],
            "required_programs": list[str],
            "excludes_programs": list[str],
            "value_format": Optional[str],
            "white_label": str,
            "year_type": str,
        },
    )

    def _year(self) -> Optional[YearDataType]:
        if self.instance.year is None:
            return None
        return {"year": self.instance.year.year, "period": self.instance.year.period}

    def _legal_statuses(self) -> LegalStatusesDataType:
        return [{"status": l.status} for l in self.instance.legal_status_required.all()]

    def to_model_data(self) -> DataType:
        program = self.instance
        return {
            "fpl": self._year(),
            "legal_status_required": self._legal_statuses(),
            "active": program.active,
            "low_confidence": program.low_confidence,
            "show_on_current_benefits": program.show_on_current_benefits,
            "name_abbreviated": program.name_abbreviated,
            "documents": [d.external_name for d in program.documents.all()],
            "category": (program.category.external_name if program.category is not None else None),
            "required_programs": [p.external_name for p in program.required_programs.all()],
            "excludes_programs": [p.external_name for p in program.excludes_programs.all()],
            "value_format": program.value_format,
            "white_label": program.white_label.code,
            "year_type": program.year_type,
        }

    def from_model_data(self, data: DataType):
        program = self.instance

        # set fields
        program.name_abbreviated = data["name_abbreviated"]
        program.active = data["active"]
        program.low_confidence = data["low_confidence"]
        program.show_on_current_benefits = data.get("show_on_current_benefits", True)
        program.value_format = data["value_format"]
        program.year_type = data.get("year_type", "hardcoded")

        # get or create fpl
        fpl = data["fpl"]
        if fpl is not None:
            try:
                fpl_instance = FederalPoveryLimit.objects.get(year=fpl["year"])
                # Dynamic rows are shared by every program/need pointing at them, so
                # importing one program's (possibly stale) exported snapshot must
                # not silently roll the shared period back for everyone else on it.
                # Only a genuinely per-row hardcoded year is safe to overwrite here.
                if fpl["year"] not in DYNAMIC_FPL_YEARS:
                    fpl_instance.period = fpl["period"]
                    fpl_instance.save()
            except FederalPoveryLimit.DoesNotExist:
                fpl_instance = FederalPoveryLimit.objects.create(year=fpl["year"], period=fpl["period"])
            program.year = fpl_instance
        else:
            program.year = None

        # get or create legal status required
        legal_status_required = data["legal_status_required"]
        statuses = []
        for status in legal_status_required:
            statuses.append(LegalStatus.for_label(status["status"]))
        program.legal_status_required.set(statuses)

        # add documents
        documents = []
        for document_name in data["documents"]:
            doc = Document.objects.get(external_name=document_name)
            documents.append(doc)
        program.documents.set(documents)

        # get program category
        program_category = None
        if data["category"] is not None:
            # external_name is unique, so this needs no white label scoping: a
            # shared category resolves for every white label.
            try:
                program_category = ProgramCategory.objects.get(external_name=data["category"])
            except ProgramCategory.DoesNotExist:
                raise ProgramCategory.DoesNotExist(
                    f"No program category with external_name '{data['category']}'"
                ) from None
        program.category = program_category

        # add required programs
        required_programs = []
        for required_program_name in data["required_programs"]:
            try:
                required_program = Program.objects.get(external_name=required_program_name)
            except Program.DoesNotExist:
                raise self.DeferCreation()  # wait until the program gets created
            required_programs.append(required_program)
        program.required_programs.set(required_programs)

        # add excluded programs
        excluded_programs = []
        for excluded_program_name in data.get("excludes_programs", []):
            try:
                excluded_program = Program.objects.get(external_name=excluded_program_name)
            except Program.DoesNotExist:
                raise self.DeferCreation()  # wait until the program gets created
            excluded_programs.append(excluded_program)
        program.excludes_programs.set(excluded_programs)

        try:
            white_label = WhiteLabel.objects.get(code=data["white_label"])
        except WhiteLabel.DoesNotExist:
            white_label = WhiteLabel.objects.create(name=data["white_label"], code=data["white_label"])
        program.white_label = white_label

        program.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["Program"]) -> "Program":
        return Model.objects.new_program("_default", external_name)


# This model describes all of the benefit programs available in the screener
# results. Each program has a specific folder in /programs where the specific
# logic for eligibility and value is stored.
class Program(models.Model):
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="programs",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    name_abbreviated = models.CharField(max_length=120)
    external_name = models.CharField(max_length=120, unique=True)
    legal_status_required = models.ManyToManyField(
        LegalStatus,
        related_name="programs",
        blank=True,
        verbose_name="Legal status required",
        help_text="User must match at least one of the selected statuses to be eligible for this program.",
    )
    documents = models.ManyToManyField(Document, related_name="program_documents", blank=True)
    active = models.BooleanField(blank=True, default=True)
    low_confidence = models.BooleanField(blank=True, null=False, default=False)
    show_on_current_benefits = models.BooleanField(
        default=True, help_text="Display this program on the current benefits page"
    )
    show_in_has_benefits_step = models.BooleanField(
        default=False, help_text="Show this program in the 'already has benefits' screener step"
    )
    has_calculator = models.BooleanField(default=True, help_text="Whether this program has an eligibility calculator")
    base_program = models.CharField(
        max_length=32,
        choices=BaseProgram.choices,
        blank=True,
        null=True,
        help_text="Cross-white-label program grouping for analytics (e.g. co_snap, il_snap → snap)",
    )
    #: PROTECT, not SET_NULL: deleting a FederalPoveryLimit must not silently null `year` on
    #: the programs pointing at it, because a PolicyEngine program with no year can't be
    #: calculated. Nullable because most programs have no FPL.
    year = models.ForeignKey(
        FederalPoveryLimit,
        related_name="fpl",
        blank=True,
        null=True,
        on_delete=models.PROTECT,
    )
    YEAR_TYPE_CHOICES = [
        ("hardcoded", "Hardcoded"),
        ("fiscal_year", "Fiscal Year"),
        ("calendar_year", "Calendar Year"),
        ("prior_tax_year", "Prior Tax Year"),
    ]
    year_type = models.CharField(
        max_length=32,
        default="hardcoded",
        choices=YEAR_TYPE_CHOICES,
    )
    flip_month = models.IntegerField(
        default=1,
        help_text="Month (1-12) when roll_program_years moves this program to the next period. 1=Jan, 2=Feb, 10=Oct.",
    )
    year_offset = models.IntegerField(
        default=0,
        help_text="Offset applied to the target year. -1 for prior tax year (e.g. 2026 target -> 2025 period).",
    )
    category = models.ForeignKey(
        ProgramCategory,
        related_name="programs",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    required_programs = models.ManyToManyField("self", related_name="dependent_programs", symmetrical=False, blank=True)
    excludes_programs = models.ManyToManyField(
        "self",
        related_name="excluded_by_programs",
        symmetrical=False,
        blank=True,
        help_text="Programs that are excluded when eligible for this program.",
    )
    VALUE_FORMAT_CHOICES = [
        (None, "Default (Monthly)"),
        ("lump_sum", "Lump Sum (One-time payment)"),
        ("estimated_annual", "Estimated Annual (Average annual savings)"),
    ]
    value_format = models.CharField(
        max_length=120,
        blank=True,
        null=True,
        choices=VALUE_FORMAT_CHOICES,
        help_text="Configure how the program value is displayed to users.",
    )

    description_short = models.ForeignKey(
        Translation,
        related_name="program_description_short",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    name = models.ForeignKey(
        Translation,
        related_name="program_name",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    description = models.ForeignKey(
        Translation,
        related_name="program_description",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    learn_more_link = models.ForeignKey(
        Translation,
        related_name="program_learn_more_link",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    apply_button_link = models.ForeignKey(
        Translation,
        related_name="program_apply_button_link",
        null=False,
        on_delete=models.PROTECT,
    )
    apply_button_description = models.ForeignKey(
        Translation,
        related_name="program_apply_button_description",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    estimated_delivery_time = models.ForeignKey(
        Translation,
        related_name="program_estimated_delivery_time",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    estimated_decision_time = models.ForeignKey(
        Translation,
        related_name="program_estimated_decision_time",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    estimated_application_time = models.ForeignKey(
        Translation,
        related_name="program_estimated_application_time",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    estimated_value = models.ForeignKey(
        Translation,
        related_name="program_estimated_value",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    website_description = models.ForeignKey(
        Translation,
        related_name="program_website_description",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = ProgramManager()

    TranslationExportBuilder = ProgramDataController

    # This function provides eligibility calculation for any benefit program
    # in the system when passed the screen. As some benefits depend on
    # eligibility for others, data is passed to eligibility functions which
    # contains the eligibility information and values for all currently
    # calculated benefits in the chain.
    def eligibility(self, screen, data, missing_dependencies: Dependencies):
        # Imported here rather than at module scope: the registry is built by
        # walking every calculator, and the PolicyEngine base imports Program
        # from this module. At import time that cycle is unresolvable.
        from programs.programs import calculators

        name = self.name_abbreviated.lower()
        if name not in calculators:
            # Reported and dropped rather than raised: an active row with no calculator
            # would otherwise fail every program on the results page.
            capture_message(
                f"Program {self.white_label.code}/{name} has no registered calculator; left out of the results.",
                level="error",
            )
            raise UnregisteredCalculatorError(self.white_label.code, name)

        Calculator = calculators[name]

        calculator = Calculator(screen, self, data, missing_dependencies)

        eligibility = calculator.calc()

        return eligibility

    def clean(self):
        # Catches the admin case: year_type is still "hardcoded" but someone
        # picked a dynamic row (THIS_YEAR_CALENDAR/THIS_YEAR_FISCAL) directly in
        # the year dropdown. That combination is inherently inconsistent, reject
        # it at form-submit time rather than letting save() silently correct it
        # out from under the admin. Scripts/commands that go straight to .save()
        # (e.g. set_year_type demoting a program) skip clean() entirely, that
        # path is handled by save() itself, below.
        if self.year_type == "hardcoded" and self.year_id and self.year.year in DYNAMIC_FPL_YEARS:
            raise ValidationError(
                {
                    "year": (
                        "A hardcoded program can't point at a dynamic row "
                        f"({self.year.year}). Set Year type to Calendar Year or Fiscal "
                        "Year instead, or pick a specific year."
                    )
                }
            )

    def save(self, *args, **kwargs):
        # Normalize name_abbreviated to lowercase. It's used as a case-sensitive
        # key in several places — the calculator registry lookup above (.lower()),
        # the CurrentBenefit join table, and the frontend's current_benefits
        # round-trip, which matches tile keys against name_abbreviated exactly (no
        # case coercion). Enforcing lowercase here keeps that invariant true for
        # admin-entered and imported values alike, rather than leaving it to
        # convention.
        if self.name_abbreviated:
            self.name_abbreviated = self.name_abbreviated.lower()

        # Keep `year` in sync with `year_type` so the two can never drift,
        # regardless of whether this save comes from the admin, a script, or a
        # management command. Dynamic year types always point at the shared
        # sentinel FederalPoveryLimit row; "hardcoded" programs manage their own
        # `year` FK by hand, so leave it untouched in that case. Note: this only
        # fires on .save(), a bulk .update() bypasses it, same caveat as the
        # name_abbreviated normalization above.
        if self.year_type == "calendar_year":
            self.year = FederalPoveryLimit.objects.get(year="THIS_YEAR_CALENDAR")
        elif self.year_type == "fiscal_year":
            self.year = FederalPoveryLimit.objects.get(year="THIS_YEAR_FISCAL")
        elif self.year_type == "hardcoded" and self.year_id and self.year.year in DYNAMIC_FPL_YEARS:
            # Demoted from a dynamic type back to hardcoded (e.g. via
            # set_year_type, which saves directly and never goes through
            # clean()). Freeze it at whatever period the shared row currently
            # has rather than leaving `year` empty, an empty `year` 500s
            # PolicyEngine calculators that do program.year.period.
            period = self.year.period
            self.year, _ = FederalPoveryLimit.objects.get_or_create(year=period, defaults={"period": period})
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["white_label", "name_abbreviated"],
                name="program_unique_wl_name_abbreviated",
            ),
            # name_abbreviated is a case-sensitive key (calculator registry, the
            # CurrentBenefit join table, and the frontend current_benefits round-trip
            # which matches tile keys exactly). save() lowercases it, but that misses
            # bulk_create/.update()/raw SQL — this constraint enforces the invariant
            # at the DB so the frontend's no-case-coercion assumption can't be broken.
            models.CheckConstraint(
                check=Q(name_abbreviated=Lower("name_abbreviated")),
                name="program_name_abbreviated_lowercase",
            ),
        ]

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        return f"{white_label_name}{self.name.text}"

    def __unicode__(self):
        return self.__str__()

    @property
    def imported_from_spec(self) -> bool:
        """Whether `apply_program` has imported this program from its program-ops v2 spec.

        Such a program takes every field but `active` from the spec, so the admin locks the rest.
        """
        return self.pk is not None and self.import_logs.exists()

    def get_translation(self, screen, missing_dependencies: Dependencies, field: str):
        if field not in Program.objects.translated_fields:
            raise ValueError(f"translation with name {field} does not exist")

        translation_overrides: list[TranslationOverride] = self.translation_overrides.all()
        for translation_override in translation_overrides:
            if not translation_override.active:
                continue
            if translation_override.field != field:
                continue

            Calculator = warning_calculators[translation_override.calculator]
            calculator = Calculator(screen, translation_override, missing_dependencies)
            if calculator.calc() is True:
                return translation_override.translation

        return getattr(self, field)


class UrgentNeedFunction(models.Model):
    name = models.CharField(max_length=32)

    def __str__(self):
        return self.name


class UrgentNeedCategory(models.Model):
    name = models.CharField(max_length=120)

    class Meta:
        verbose_name_plural = "Urgent Need Categories"

    def __str__(self):
        return f"{self.name}"


class ExpenseType(models.Model):
    """
    Represents types of expenses that can be used to filter urgent needs.
    Matches expense types from configuration/white_labels/base.py expense_options_by_category
    """

    name = models.CharField(max_length=120, unique=True)

    class Meta:
        verbose_name_plural = "Expense Types"

    def __str__(self):
        return f"{self.name}"


from typing import TypedDict
from translations.model_data import ModelDataController


class UrgentNeedTypeDataController(ModelDataController["UrgentNeedType"]):
    _model_name = "UrgentNeedType"

    DataType = TypedDict(
        "DataType",
        {
            "white_label": str | None,
            "icon": str | None,
        },
    )

    def to_model_data(self) -> DataType:
        return {
            # None for a shared type, which has no white label
            "white_label": self.instance.white_label.code if self.instance.white_label else None,
            "icon": self.instance.icon.name if self.instance.icon else None,
        }

    def from_model_data(self, data: DataType) -> None:
        from screener.models import WhiteLabel
        from programs.models import CategoryIconName

        if data["white_label"] is None:
            # Shared type, usable by every white label
            self.instance.white_label = None
        else:
            try:
                white_label = WhiteLabel.objects.get(code=data["white_label"])
            except WhiteLabel.DoesNotExist:
                white_label = WhiteLabel.objects.create(code=data["white_label"], name=data["white_label"])
            self.instance.white_label = white_label

        if data["icon"]:
            icon = CategoryIconName.objects.filter(name=data["icon"]).first()
            if not icon:
                icon = CategoryIconName.objects.create(name=data["icon"])
            self.instance.icon = icon
        else:
            self.instance.icon = None

        self.instance.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["UrgentNeedType"]):
        return Model.objects.new_urgent_need_type("_default", external_name, "housing")


class UrgentNeedTypeManager(models.Manager):
    translated_fields = ("name",)

    def new_urgent_need_type(
        self, white_label: Optional[str], external_name: str, icon: Optional[str]
    ) -> "UrgentNeedType":
        """
        Create an urgent need type. A falsy white_label creates a shared type,
        usable by urgent needs in every white label.
        """
        translations = {}
        for field in self.translated_fields:
            translations[field] = Translation.objects.add_translation(
                f"urgent_need_type.{external_name}_temporary_key-{field}"
            )

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label) if white_label else None

        # set icon
        icon_instance = None
        if icon:
            icon_instance = CategoryIconName.objects.filter(name=icon).first()
        urgent_need_type = self.create(
            external_name=external_name,
            icon=icon_instance,
            white_label=white_label,
            **translations,
        )

        for [field, translation] in translations.items():
            translation.label = f"urgent_need_type.{external_name}_{urgent_need_type.id}-{field}"
            translation.save()

        return urgent_need_type


class UrgentNeedType(models.Model):
    # Null means the type is shared: urgent needs in any white label can use it.
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="urgent_need_types",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )
    external_name = models.CharField(max_length=120, blank=True, null=True, unique=True)
    icon = models.ForeignKey(
        CategoryIconName,
        related_name="urgent_need_type_icon",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    name = models.ForeignKey(
        Translation,
        related_name="urgent_need_type_name",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = UrgentNeedTypeManager()

    TranslationExportBuilder = UrgentNeedTypeDataController

    @property
    def icon_name(self):
        if self.icon is not None:
            return self.icon.name
        return "default"

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        return f"{white_label_name}{self.name.text}"


class UrgentNeedManager(models.Manager):
    translated_fields = (
        "name",
        "description",
        "link",
        "warning",
        "website_description",
        "notification_message",
    )
    no_auto_fields = ("link",)
    no_placeholder_fields = ("notification_message",)

    def new_urgent_need(self, white_label: str, name: str, phone_number: str):
        translations = {}
        for field in self.translated_fields:
            default_message = "" if field in self.no_placeholder_fields else BLANK_TRANSLATION_PLACEHOLDER
            translations[field] = Translation.objects.add_translation(
                f"urgent_need.{name}_temporary_key-{field}",
                default_message=default_message,
                no_auto=(field in self.no_auto_fields),
            )

        # try to set the external_name to the name
        external_name_exists = self.filter(external_name=name).count() > 0

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label)
        urgent_need = self.create(
            phone_number=phone_number,
            external_name=name if not external_name_exists else None,
            active=False,
            low_confidence=False,
            white_label=white_label,
            **translations,
        )

        for [field, translation] in translations.items():
            translation.label = f"urgent_need.{name}_{urgent_need.id}-{field}"
            translation.save()

        return urgent_need


class UrgentNeedDataController(ModelDataController["UrgentNeed"]):
    _model_name = "UrgentNeed"
    dependencies = ["UrgentNeedType"]

    YearDataType = TypedDict("FplDataType", {"year": str, "period": str})
    CategoriesType = list[TypedDict("CategoryType", {"name": str})]
    NeedFunctionsType = list[TypedDict("NeedFunctionType", {"name": str})]
    CountiesType = list[TypedDict("CountyType", {"name": str})]
    ExpenseTypesType = list[TypedDict("ExpenseTypeType", {"name": str})]
    DataType = TypedDict(
        "DataType",
        {
            "phone_number": Optional[str],
            "active": bool,
            "low_confidence": str,
            "show_on_current_benefits": bool,
            "category_type": Optional[str],
            "categories": CategoriesType,
            "functions": NeedFunctionsType,
            "fpl": Optional[YearDataType],
            "white_label": str,
            "counties": CountiesType,
            "required_expense_types": ExpenseTypesType,
        },
    )

    def _counties(self) -> CountiesType:
        return [{"name": c.name} for c in self.instance.counties.all()]

    def _expense_types(self) -> ExpenseTypesType:
        return [{"name": e.name} for e in self.instance.required_expense_types.all()]

    def _year(self) -> Optional[YearDataType]:
        if self.instance.year is None:
            return None
        return {"year": self.instance.year.year, "period": self.instance.year.period}

    def _category(self) -> CategoriesType:
        return [{"name": t.name} for t in self.instance.type_short.all()]

    def _functions(self) -> NeedFunctionsType:
        return [{"name": f.name} for f in self.instance.functions.all()]

    def to_model_data(self) -> DataType:
        need = self.instance
        return {
            "phone_number": (str(need.phone_number) if need.phone_number is not None else None),
            "active": need.active,
            "low_confidence": need.low_confidence,
            "show_on_current_benefits": need.show_on_current_benefits,
            "category_type": (need.category_type.external_name if need.category_type is not None else None),
            "categories": self._category(),
            "functions": self._functions(),
            "fpl": self._year(),
            "white_label": need.white_label.code,
            "counties": self._counties(),
            "required_expense_types": self._expense_types(),
        }

    def from_model_data(self, data: DataType):
        need = self.instance
        need.phone_number = data["phone_number"]
        need.active = data["active"]
        need.low_confidence = data["low_confidence"]
        need.show_on_current_benefits = data.get("show_on_current_benefits", True)

        # get or create fpl
        fpl = data["fpl"]
        if fpl is not None:
            try:
                fpl_instance = FederalPoveryLimit.objects.get(year=fpl["year"])
                # Dynamic rows are shared by every program/need pointing at them, so
                # importing one program's (possibly stale) exported snapshot must
                # not silently roll the shared period back for everyone else on it.
                # Only a genuinely per-row hardcoded year is safe to overwrite here.
                if fpl["year"] not in DYNAMIC_FPL_YEARS:
                    fpl_instance.period = fpl["period"]
                    fpl_instance.save()
            except FederalPoveryLimit.DoesNotExist:
                fpl_instance = FederalPoveryLimit.objects.create(year=fpl["year"], period=fpl["period"])
            need.year = fpl_instance
        else:
            need.year = None

        try:
            white_label = WhiteLabel.objects.get(code=data["white_label"])
        except WhiteLabel.DoesNotExist:
            white_label = WhiteLabel.objects.create(name=data["white_label"], code=data["white_label"])
        need.white_label = white_label

        # get urgent need type
        category_type = None
        if data["category_type"] is not None:
            try:
                category_type = UrgentNeedType.objects.get(external_name=data["category_type"])
            except UrgentNeedType.DoesNotExist:
                category_type = UrgentNeedType.objects.create(
                    external_name=data["category_type"],
                    white_label=white_label,
                )
            category_type = UrgentNeedType.objects.get(external_name=data["category_type"])
        need.category_type = category_type

        # get or create type short
        categories = []
        for category in data["categories"]:
            try:
                cat_instance = UrgentNeedCategory.objects.get(name=category["name"])
            except UrgentNeedCategory.DoesNotExist:
                cat_instance = UrgentNeedCategory.objects.create(name=category["name"])

            categories.append(cat_instance)
        need.type_short.set(categories)

        # get or create functions
        functions = []
        for function in data["functions"]:
            try:
                func_instance = UrgentNeedFunction.objects.get(name=function["name"])
            except UrgentNeedFunction.DoesNotExist:
                func_instance = UrgentNeedFunction.objects.create(name=function["name"])
            functions.append(func_instance)
        need.functions.set(functions)

        # get or create counties
        counties = []
        for county in data["counties"]:
            try:
                county_instance = County.objects.get(name=county["name"], white_label__code=data["white_label"])
            except County.DoesNotExist:
                county_instance = County.objects.create(name=county["name"], white_label=white_label)
            counties.append(county_instance)
        need.counties.set(counties)

        # get or create expense types
        expense_types = []
        for expense_type in data.get("required_expense_types", []):
            try:
                exp_type_instance = ExpenseType.objects.get(name=expense_type["name"])
            except ExpenseType.DoesNotExist:
                exp_type_instance = ExpenseType.objects.create(name=expense_type["name"])
            expense_types.append(exp_type_instance)
        need.required_expense_types.set(expense_types)

        need.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["UrgentNeed"]) -> "UrgentNeed":
        return Model.objects.new_urgent_need("_default", external_name, None)


class County(models.Model):
    class Meta:
        verbose_name_plural = "Counties"

    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="counties",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    name = models.CharField(max_length=64)

    def __str__(self) -> str:
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        return f"{white_label_name}{self.name}"


class UrgentNeed(models.Model):
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="urgent_needs",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    external_name = models.CharField(max_length=120, blank=True, null=True, unique=True)
    phone_number = PhoneNumberField(blank=True, null=True)
    type_short = models.ManyToManyField(
        UrgentNeedCategory,
        related_name="urgent_needs",
    )
    category_type = models.ForeignKey(
        UrgentNeedType,
        related_name="urgent_needs",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    active = models.BooleanField(blank=True, null=False, default=True)
    low_confidence = models.BooleanField(blank=True, null=False, default=False)
    show_on_current_benefits = models.BooleanField(
        default=True, help_text="Display this urgent need on the current benefits page"
    )
    functions = models.ManyToManyField(UrgentNeedFunction, related_name="function", blank=True)
    year = models.ForeignKey(
        FederalPoveryLimit,
        related_name="urgent_need",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    counties = models.ManyToManyField(County, related_name="urgent_need", blank=True)
    required_expense_types = models.ManyToManyField(
        ExpenseType,
        related_name="urgent_needs",
        blank=True,
        help_text="If empty, urgent need shown to all users. If selected, user must have at least one of these expense types.",
    )

    name = models.ForeignKey(
        Translation,
        related_name="urgent_need_name",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    description = models.ForeignKey(
        Translation,
        related_name="urgent_need_description",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    link = models.ForeignKey(
        Translation,
        related_name="urgent_need_link",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    warning = models.ForeignKey(
        Translation,
        related_name="urgent_need_warning",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    website_description = models.ForeignKey(
        Translation,
        related_name="urgent_website_description",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    notification_message = models.ForeignKey(
        Translation,
        related_name="urgent_need_notification_message",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = UrgentNeedManager()

    TranslationExportBuilder = UrgentNeedDataController

    @property
    def county_names(self) -> list[str]:
        """List of county names"""
        return [c.name for c in self.counties.all()]

    @property
    def required_expense_type_names(self) -> list[str]:
        """List of required expense type names"""
        return [e.name for e in self.required_expense_types.all()]

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        return f"{white_label_name}{self.name.text}"


class NavigatorLanguage(models.Model):
    code = models.CharField(max_length=8, unique=True, validators=[validate_navigator_language_code])

    def __str__(self) -> str:
        return self.code

    @classmethod
    def for_code(cls, code: str) -> "NavigatorLanguage":
        """The row for a known code, created if this environment doesn't have it yet."""
        check_navigator_language_code(code)
        return cls.objects.get_or_create(code=code)[0]

    def save(self, *args, **kwargs) -> None:
        check_navigator_language_code(self.code)
        super().save(*args, **kwargs)


class NavigatorManager(models.Manager):
    translated_fields = (
        "name",
        "email",
        "assistance_link",
        "description",
    )
    # An email is an address, not text: machine translation turns it into a lookalike
    # that reaches the wrong inbox (MFB-2292).
    no_auto_fields = ("assistance_link", "email")

    def new_navigator(self, white_label: str, name: str, phone_number: Optional[str] = None):
        translations = {}
        for field in self.translated_fields:
            translations[field] = Translation.objects.add_translation(
                f"navigator.{name}_temporary_key-{field}",
                no_auto=(field in self.no_auto_fields),
            )

        # try to set the external_name to the name
        external_name_exists = self.filter(external_name=name).count() > 0

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label)
        navigator = self.create(
            phone_number=phone_number,
            external_name=name if not external_name_exists else None,
            white_label=white_label,
            **translations,
        )

        for [field, translation] in translations.items():
            translation.label = f"navigator.{name}_{navigator.id}-{field}"
            translation.save()

        return navigator


def _log_cross_state_link(navigator: "Navigator", program: "Program", relation: str) -> None:
    """A snapshot copies links the environment it came from already holds, so it keeps a link the
    linking rule (`programs.federal.may_link`) would refuse if someone made it today, such as a
    state program on another state's navigator: refusing it failed the whole snapshot load.
    Logged so the cross-state links that predate the rule can be found and cleaned up."""
    logger.warning(
        "Snapshot keeps navigator %s (%s) %s %s/%s, which the linking rule would refuse today.",
        navigator.external_name,
        navigator.white_label.code,
        relation,
        program.white_label.code,
        program.name_abbreviated,
    )


class NavigatorDataController(ModelDataController["Navigator"]):
    _model_name = "Navigator"
    dependencies = ["Program"]

    CountiesType = list[TypedDict("CountyType", {"name": str, "white_label": str}, total=False)]
    LanugagesType = list[TypedDict("LanguageType", {"code": str})]
    DataType = TypedDict(
        "DataType",
        {
            "phone_number": Optional[str],
            "counties": CountiesType,
            "languages": LanugagesType,
            "programs": list[str],  # older snapshots only; no longer exported
            "program_links": list[dict],
            "eligibility_programs": list[str],
            "white_label": str,
            "assistant_notes": str,
        },
    )

    def _counties(self) -> CountiesType:
        # Each county with its own white label: a navigator moved to `federal` keeps its state's
        # counties, and looking them up under the navigator's white label would make federal copies.
        return [{"name": c.name, "white_label": c.white_label.code} for c in self.instance.counties.all()]

    def _languages(self) -> LanugagesType:
        return [{"code": l.code} for l in self.instance.languages.all()]

    def _set_program_links(self, navigator: "Navigator", items: list) -> None:
        """Make the navigator's program links match a snapshot's `program_links`, keeping each order."""
        programs = []
        program_orders = {}
        for item in items:
            if isinstance(item, str):
                external_name = item
                order_value = None
            else:
                external_name = item.get("external_name") or item.get("name")
                order_value = item.get("order") if isinstance(item, dict) else None
            if not external_name:
                continue
            program_instance = Program.objects.select_related("white_label").get(external_name=external_name)
            if not may_link_navigator(program_instance, navigator.white_label.code):
                _log_cross_state_link(navigator, program_instance, "linked to")
            programs.append(program_instance)
            if order_value is not None:
                program_orders[program_instance.id] = order_value

        seen_program_ids = set()
        for program in programs:
            if program.id in seen_program_ids:
                continue
            seen_program_ids.add(program.id)
            defaults = {}
            if program.id in program_orders:
                defaults["order"] = program_orders[program.id]
            ProgramNavigator.objects.update_or_create(
                program=program,
                navigator=navigator,
                defaults=defaults,
            )

        ProgramNavigator.objects.filter(navigator=navigator).exclude(program__in=programs).delete()

        through = Navigator._meta.get_field("programs").remote_field.through
        if getattr(through, "__name__", str(through)) != "ProgramNavigator":
            navigator.programs.set(programs)

    def _county(self, county: dict, navigator_white_label: str) -> "County":
        """The County row a snapshot names. A snapshot that gives the county's white label is exact.
        An older one gives only the name: a county the navigator already has is kept, so a navigator
        moved to `federal` doesn't get federal copies of its state's counties; otherwise it's looked
        up, or created, under the navigator's white label from the snapshot."""
        name = county["name"]
        white_label_code = county.get("white_label")
        if white_label_code is None:
            existing = self.instance.counties.filter(name=name).first() if self.instance.pk else None
            if existing is not None:
                return existing
            white_label_code = navigator_white_label
        found = County.objects.filter(name=name, white_label__code=white_label_code).first()
        if found is not None:
            return found
        white_label, _ = WhiteLabel.objects.get_or_create(code=white_label_code, defaults={"name": white_label_code})
        return County.objects.create(name=name, white_label=white_label)

    def to_model_data(self) -> DataType:
        navigator = self.instance
        return {
            "phone_number": (str(navigator.phone_number) if navigator.phone_number is not None else None),
            "counties": self._counties(),
            "languages": self._languages(),
            # Every link, from `ProgramNavigator`, which the admin inline and the record import write
            # and the results page reads. The legacy `programs` list is no longer exported: it missed
            # every link made since the ordering migration (0126), and a loader that predates
            # `program_links` deleted the links it left out. Without it, such a loader fails on the
            # missing key and the whole load rolls back.
            "program_links": [
                {"external_name": link.program.external_name, "order": link.order}
                for link in navigator.program_navigators.select_related("program").order_by("order", "id")
            ],
            "eligibility_programs": [p.external_name for p in navigator.eligibility_programs.all()],
            "white_label": navigator.white_label.code,
            "assistant_notes": navigator.assistant_notes,
        }

    def from_model_data(self, data: DataType) -> None:
        navigator = self.instance

        navigator.phone_number = data["phone_number"]
        # Absent from snapshots exported before the field existed (MFB-2364). Left alone
        # then, so importing an old snapshot doesn't wipe notes written since.
        if "assistant_notes" in data:
            navigator.assistant_notes = data["assistant_notes"]

        try:
            white_label = WhiteLabel.objects.get(code=data["white_label"])
        except WhiteLabel.DoesNotExist:
            white_label = WhiteLabel.objects.create(name=data["white_label"], code=data["white_label"])
        # A navigator is moved to `federal` on purpose (a migration, or a federal program record
        # that owns it), never back, and on a federal program a state navigator reaches only that
        # state. A snapshot exported before the move would undo it, so it stays on `federal`.
        if not (navigator.white_label_id and navigator.white_label.code == FEDERAL_WHITE_LABEL):
            navigator.white_label = white_label

        # get or create counties
        counties = [self._county(county, data["white_label"]) for county in data["counties"]]
        navigator.counties.set(counties)

        # get or create languages
        langs = []
        for lang in data["languages"]:
            langs.append(NavigatorLanguage.for_code(lang["code"]))
        navigator.languages.set(langs)

        # A snapshot with `program_links` lists every link, so the navigator's links are made to match
        # it. An older one lists only the legacy table, which misses the links made since the
        # ordering migration (0126) and still holds links removed in the admin since, so its links
        # are left alone: neither added nor removed.
        if "program_links" in data:
            self._set_program_links(navigator, data["program_links"])
        else:
            logger.info(
                "Snapshot predates program_links; left navigator %s's program links alone.",
                navigator.external_name,
            )

        eligibility_programs = []
        for item in data.get("eligibility_programs", []):
            external_name = item if isinstance(item, str) else (item.get("external_name") or item.get("name"))
            if not external_name:
                continue
            program_instance = Program.objects.select_related("white_label").get(external_name=external_name)
            if not may_link_navigator(program_instance, navigator.white_label.code):
                _log_cross_state_link(navigator, program_instance, "requiring")
            eligibility_programs.append(program_instance)
        navigator.eligibility_programs.set(eligibility_programs)

        navigator.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["Navigator"]) -> "Navigator":
        return Model.objects.new_navigator("_default", external_name, None)


# One address, no display name, no scheme. The assistant's card-email check anchors it
# (`screener.assistant._EMAIL_SHAPED`); the note check below searches for it anywhere.
EMAIL_BODY = r"[^@\s]+@[^@\s]+\.[^@\s]+"

# Contact details in free text, matched anywhere in the string: a US phone number (10
# digits, or 7 with or without a separator), an international number written with a
# leading +, an email address, or a link, bare domains included. Kept in step with
# ai-service's `_CONTACT_SHAPED`, which drops the same notes as a last line.
NAVIGATOR_NOTE_CONTACT_SHAPED = re.compile(
    r"(?<!\d)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)"
    r"|(?<!\d)\d{3}[\s.-]?\d{4}(?!\d)"
    r"|\+\d[\d\s().-]{6,}\d"
    rf"|{EMAIL_BODY}"
    r"|https?://|\bwww\.|\b[\w-]+\.(?:org|com|gov|net|us|edu|info)\b",
    re.IGNORECASE,
)


def validate_no_contact_details(value: str) -> None:
    """Keep phone numbers, emails and links out of a navigator's assistant notes.

    Benji may only give contact details copied from the card's own fields, so a note is
    never a place for them: a number typed here would reach the model with nothing on
    the household's card to match it.
    """
    if NAVIGATOR_NOTE_CONTACT_SHAPED.search(value):
        raise ValidationError(
            "Notes can't contain phone numbers, email addresses or links. Put those in the "
            "navigator's phone number, email or assistance link fields instead."
        )


class Navigator(models.Model):
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="navigators",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    # Old M2M - kept for backward compatibility during migration
    programs = models.ManyToManyField(
        Program,
        related_name="navigator",
        blank=True,
        db_table="programs_navigator_programs",
    )
    # New M2M with ordering - uses ProgramNavigator through table
    programs_ordered = models.ManyToManyField(
        Program,
        through="ProgramNavigator",
        related_name="navigators_ordered",
        blank=True,
    )
    external_name = models.CharField(max_length=120, blank=True, null=True, unique=True)
    phone_number = PhoneNumberField(blank=True, null=True)
    counties = models.ManyToManyField(County, related_name="navigator", blank=True)
    languages = models.ManyToManyField(NavigatorLanguage, related_name="navigator", blank=True)
    eligibility_programs = models.ManyToManyField(
        Program,
        related_name="eligibility_navigators",
        blank=True,
        help_text="Navigator is only shown when the household qualifies for ALL of these programs.",
    )
    # What Benji should know about how this organization works that the card doesn't say
    # (MFB-2364): "help is by phone, not email", "no longer offers tax help". Read only by
    # the assistant, never rendered on the results page, so it is plain English text
    # rather than a Translation. The form-level max_length matches the assistant's
    # MAX_PROMPT_TEXT_LEN, so admins see the limit instead of having notes clipped.
    assistant_notes = models.TextField(
        blank=True,
        default="",
        max_length=800,
        validators=[validate_no_contact_details],
        help_text=(
            "Notes for Benji only, never shown on the results page. Describe how this "
            "organization works, e.g. 'Helps by phone only; does not take requests by email.' "
            "Put phone numbers, emails and links in the card fields, not here."
        ),
    )

    name = models.ForeignKey(
        Translation,
        related_name="navigator_name",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    email = models.ForeignKey(
        Translation,
        related_name="navigator_email",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    assistance_link = models.ForeignKey(
        Translation,
        related_name="navigator_assistance_link",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    description = models.ForeignKey(
        Translation,
        related_name="navigator_name_description",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = NavigatorManager()

    TranslationExportBuilder = NavigatorDataController

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        return f"{white_label_name}{self.name.text}"


class ProgramNavigator(models.Model):
    """
    Through model for Program-Navigator M2M relationship with ordering support.
    Enables per-program priority ordering for navigators using drag-and-drop in admin.
    """

    program = models.ForeignKey(
        Program,
        on_delete=models.CASCADE,
        related_name="program_navigators",
    )
    navigator = models.ForeignKey(
        Navigator,
        on_delete=models.CASCADE,
        related_name="program_navigators",
    )
    order = models.PositiveIntegerField(
        default=999,
        db_index=True,
        help_text="Lower values appear first. Drag to reorder in admin.",
    )

    class Meta:
        ordering = ["order", "id"]
        unique_together = [["program", "navigator"]]
        verbose_name = "Program Navigator"
        verbose_name_plural = "Program Navigators"
        db_table = "programs_program_navigators_ordered"

    def __str__(self):
        return f"{self.program.name_abbreviated} - {self.navigator.name.text} (order: {self.order})"


class WarningMessageManager(models.Manager):
    translated_fields = ("message", "link_url", "link_text")
    no_auto_fields = ("link_url",)

    def new_warning(self, white_label: str, calculator: str, external_name: Optional[str] = None):
        if unknown_warning_calculator(calculator):
            raise ValueError(f"'{calculator}' isn't a registered warning calculator")
        translations = {}
        for field in self.translated_fields:
            translations[field] = Translation.objects.add_translation(
                f"warning.{calculator}_temporary_key-{field}",
                "",
                no_auto=(field in self.no_auto_fields),
            )

        if external_name is None:
            external_name = calculator

        # try to set the external_name to the name
        external_name_exists = self.filter(external_name=external_name).count() > 0

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label)
        warning = self.create(
            external_name=external_name if not external_name_exists else None,
            calculator=calculator,
            white_label=white_label,
            **translations,
        )

        for [field, translation] in translations.items():
            translation.label = f"warning.{calculator}_{warning.id}-{field}"
            translation.save()

        return warning


class WarningMessageDataController(ModelDataController["WarningMessage"]):
    _model_name = "WarningMessage"
    dependencies = ["Program"]

    CountiesType = list[TypedDict("CountyType", {"name": str})]
    LegalStatusesDataType = list[TypedDict("LegalStatusDataType", {"status": str})]
    DataType = TypedDict(
        "DataType",
        {
            "calculator": str,
            "counties": CountiesType,
            "programs": list[str],
            "white_label": str,
        },
    )

    def _legal_statuses(self) -> LegalStatusesDataType:
        return [{"status": l.status} for l in self.instance.legal_statuses.all()]

    def _counties(self) -> CountiesType:
        return [{"name": c.name} for c in self.instance.counties.all()]

    def to_model_data(self) -> DataType:
        warning = self.instance
        return {
            "calculator": warning.calculator,
            "legal_status_required": self._legal_statuses(),
            "counties": self._counties(),
            "programs": [p.external_name for p in warning.programs.all()],
            "white_label": warning.white_label.code,
        }

    def from_model_data(self, data: DataType):
        warning = self.instance

        warning.calculator = data["calculator"]

        try:
            white_label = WhiteLabel.objects.get(code=data["white_label"])
        except WhiteLabel.DoesNotExist:
            white_label = WhiteLabel.objects.create(name=data["white_label"], code=data["white_label"])
        warning.white_label = white_label

        # get or create legal status required
        legal_status_required = data["legal_status_required"]
        statuses = []
        for status in legal_status_required:
            statuses.append(LegalStatus.for_label(status["status"]))
        warning.legal_statuses.set(statuses)

        # get or create counties
        counties = []
        for county in data["counties"]:
            try:
                county_instance = County.objects.get(name=county["name"], white_label__code=data["white_label"])
            except County.DoesNotExist:
                county_instance = County.objects.create(name=county["name"], white_label=white_label)
            counties.append(county_instance)
        warning.counties.set(counties)

        # get programs
        programs = []
        for external_name in data["programs"]:
            program_instance = Program.objects.get(external_name=external_name)
            programs.append(program_instance)
        warning.programs.set(programs)

        warning.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["WarningMessage"]) -> "WarningMessage":
        # A registered placeholder: `from_model_data` sets the snapshot's calculator next, and saving
        # checks that one.
        return Model.objects.new_warning("_default", "_show", external_name)


class WarningMessage(models.Model):
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="warning_messages",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    programs = models.ManyToManyField(Program, related_name="warning_messages", blank=True)
    external_name = models.CharField(max_length=120, blank=True, null=True, unique=True)
    calculator = models.CharField(max_length=120, blank=False, null=False)
    counties = models.ManyToManyField(County, related_name="warning_messages", blank=True)
    legal_statuses = models.ManyToManyField(LegalStatus, related_name="warning_messages", blank=True)

    message = models.ForeignKey(
        Translation,
        related_name="warning_messages",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    link_url = models.ForeignKey(
        Translation,
        related_name="warning_message_link_url",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )
    link_text = models.ForeignKey(
        Translation,
        related_name="warning_message_link_text",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = WarningMessageManager()

    TranslationExportBuilder = WarningMessageDataController

    def clean(self) -> None:
        super().clean()
        if unknown_warning_calculator(self.calculator):
            raise ValidationError({"calculator": f"'{self.calculator}' isn't a registered warning calculator"})

    def save(self, *args, **kwargs) -> None:
        # The registry lives in code and changes without a migration, so it is checked here rather
        # than by a database constraint. A warning on an unknown calculator would never show.
        if unknown_warning_calculator(self.calculator):
            raise ValueError(f"'{self.calculator}' isn't a registered warning calculator")
        super().save(*args, **kwargs)

    @property
    def county_names(self) -> list[str]:
        """List of county names"""
        return [c.name for c in self.counties.all()]

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        name = self.external_name if self.external_name is not None else self.calculator
        return f"{white_label_name}{name}"


class WebHookFunction(models.Model):
    name = models.CharField(max_length=64)

    def __str__(self):
        return self.name


class Referrer(models.Model):
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="referrers",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    referrer_code = models.CharField(max_length=64)
    name = models.CharField(max_length=255)
    show_in_dropdown = models.BooleanField(default=True)
    is_partner = models.BooleanField(default=False)
    webhook_url = models.CharField(max_length=320, blank=True, null=True)
    webhook_functions = models.ManyToManyField(WebHookFunction, related_name="web_hook", blank=True)
    primary_navigators = models.ManyToManyField(Navigator, related_name="primary_navigators", blank=True)
    remove_programs = models.ManyToManyField(Program, related_name="removed_programs", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["white_label", "referrer_code"], name="referrer_unique_wl_code"),
            models.CheckConstraint(check=~models.Q(name=""), name="referrer_name_not_blank"),
        ]

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        return f"{white_label_name}{self.name}"


class TranslationOverrideManager(models.Manager):
    translated_fields = ("translation",)

    def new_translation_override(
        self,
        white_label: str,
        calculator: str,
        program_field: str,
        external_name: Optional[str] = None,
    ):
        """Make a new translation override with the calculator, field, and external_name"""

        translations = {}
        for field in self.translated_fields:
            translations[field] = Translation.objects.add_translation(
                f"translation_override.{calculator}_temporary_key-{field}",
                no_auto=(program_field in ProgramManager.no_auto_fields),
            )

        if external_name is None:
            external_name = calculator

        # try to set the external_name to the name
        external_name_exists = self.filter(external_name=external_name).count() > 0

        # set white label
        white_label = WhiteLabel.objects.get(code=white_label)
        translation_override = self.create(
            external_name=external_name if not external_name_exists else None,
            calculator=calculator,
            field=program_field,
            white_label=white_label,
            **translations,
        )

        for [field, translation] in translations.items():
            translation.label = f"translation_override.{calculator}_{translation_override.id}-{field}"
            translation.save()

        return translation_override


class TranslationOverrideDataController(ModelDataController["TranslationOverride"]):
    _model_name = "TranslationOverride"
    dependencies = ["Program"]

    CountiesType = list[TypedDict("CountyType", {"name": str})]
    DataType = TypedDict(
        "DataType",
        {
            "calculator": str,
            "field": str,
            "active": bool,
            "counties": CountiesType,
            "program": str,
            "white_label": str,
        },
    )

    def _counties(self) -> CountiesType:
        return [{"name": c.name} for c in self.instance.counties.all()]

    def to_model_data(self) -> DataType:
        translation_override = self.instance
        return {
            "calculator": translation_override.calculator,
            "field": translation_override.field,
            "active": translation_override.active,
            "counties": self._counties(),
            "program": translation_override.program.external_name,
            "white_label": translation_override.white_label.code,
        }

    def from_model_data(self, data: DataType):
        translation_override = self.instance

        translation_override.calculator = data["calculator"]
        translation_override.field = data["field"]
        translation_override.active = data["active"]

        try:
            white_label = WhiteLabel.objects.get(code=data["white_label"])
        except WhiteLabel.DoesNotExist:
            white_label = WhiteLabel.objects.create(name=data["white_label"], code=data["white_label"])
        translation_override.white_label = white_label

        # get or create counties
        counties = []
        for county in data["counties"]:
            try:
                county_instance = County.objects.get(name=county["name"], white_label__code=data["white_label"])
            except County.DoesNotExist:
                county_instance = County.objects.create(name=county["name"], white_label=white_label)
            counties.append(county_instance)
        translation_override.counties.set(counties)

        # get programs
        translation_override.program = Program.objects.get(external_name=data["program"])

        translation_override.save()

    @classmethod
    def create_instance(cls, external_name: str, Model: type["TranslationOverride"]) -> "TranslationOverride":
        return Model.objects.new_translation_override("_default", "__temp__", "", external_name)


class TranslationOverride(models.Model):
    white_label = models.ForeignKey(
        WhiteLabel,
        related_name="translation_overrides",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
    )
    external_name = models.CharField(max_length=120, blank=True, null=True, unique=True)
    calculator = models.CharField(max_length=120, blank=False, null=False)
    field = models.CharField(max_length=64, blank=False, null=False)
    program = models.ForeignKey(
        Program,
        related_name="translation_overrides",
        blank=False,
        null=True,
        on_delete=models.CASCADE,
    )
    active = models.BooleanField(blank=True, null=False, default=True)
    counties = models.ManyToManyField(County, related_name="translation_overrides", blank=True)
    translation = models.ForeignKey(
        Translation,
        related_name="translation_overrides",
        blank=False,
        null=False,
        on_delete=models.PROTECT,
    )

    objects = TranslationOverrideManager()

    TranslationExportBuilder = TranslationOverrideDataController

    @property
    def county_names(self) -> list[str]:
        """List of county names"""
        return [c.name for c in self.counties.all()]

    def __str__(self):
        white_label_name = f"[{self.white_label.name}] " if self.white_label and self.white_label.name else ""
        name = self.external_name if self.external_name is not None else self.calculator
        return f"{white_label_name}{name}"


class ProgramRecordImport(models.Model):
    """
    One row per program-ops program record, written by `import_program_records`.

    `applied_record` holds what the record set when it was last applied, which is how the
    next import tells a record change from an admin edit.
    """

    filename = models.CharField(
        max_length=255,
        unique=True,
        help_text="Name of the JSON configuration file (without path)",
    )
    program_name = models.CharField(
        max_length=255,
        help_text="The name_abbreviated of the program that was created",
    )
    white_label_code = models.CharField(
        max_length=64,
        help_text="The white label code for this program",
    )
    imported_at = models.DateTimeField(
        auto_now_add=True,
        help_text="When this configuration was imported",
    )
    content_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="SHA-256 of the config file when it was applied. A file whose hash no longer matches "
        "is treated as pending again, so edits to a config are picked up on the next run.",
    )
    applied_record = models.JSONField(
        null=True,
        blank=True,
        help_text="What a program-ops record set when it was last applied, field by field. Comparing it with "
        "the record and the database tells a record edit from an admin edit.",
    )

    class Meta:
        ordering = ["-imported_at"]
        verbose_name = "Program Config Import"
        verbose_name_plural = "Program Config Imports"

    def __str__(self):
        return f"{self.filename} ({self.program_name}) - {self.imported_at.strftime('%Y-%m-%d %H:%M')}"


class ProgramImportLog(models.Model):
    """
    One row per `apply_program` run that applied a payload, kept forever.

    The audit trail for spec-driven imports: what each environment received, from which spec,
    and when, so an apply can be checked or rolled back to. A program with a row here has been
    imported from a program-ops v2 spec.
    """

    program = models.ForeignKey(
        Program,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="import_logs",
        help_text="The program the payload was applied to. Kept as a name below if the program is deleted.",
    )
    white_label_code = models.CharField(max_length=64)
    program_name = models.CharField(max_length=255, help_text="The program's name_abbreviated when applied")
    payload = models.JSONField(help_text="The payload exactly as it was applied")
    changes = models.JSONField(default=list, help_text="What the apply changed, one line per change")
    source = models.CharField(max_length=255, blank=True, default="", help_text="The spec the payload came from")
    spec_commit = models.CharField(max_length=64, blank=True, default="", help_text="program-ops commit of the spec")
    applied_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-applied_at"]
        indexes = [models.Index(fields=["white_label_code", "program_name"])]

    def __str__(self) -> str:
        return f"{self.white_label_code}/{self.program_name} - {self.applied_at.strftime('%Y-%m-%d %H:%M')}"
