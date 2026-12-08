"""IL Early Head Start."""

from decimal import ROUND_HALF_UP, Decimal
from typing import ClassVar

from programs.programs.cross_white_label.early_head_start.mfb_base import MfbEarlyHeadStart
from programs.programs.shared.age import age_in_months
from programs.programs.white_labels.il.ccap_county_groups import GROUP_1A, GROUP_1B, GROUP_2, ccap_county_group
from screener.models import HouseholdMember


class IlEarlyHeadStart(MfbEarlyHeadStart):
    """
    Illinois Early Head Start. Inherits every federal rule from ``MfbEarlyHeadStart``; IL sets
    its public assistance programs and prices the value its own way.

    - The value prices a year at Illinois's full-day CCAP rate for a licensed day care center
      (updated July 1, 2026), by the household's county group and the enrollee's age band:
      under 2 (0 to 23 months) or age 2 (24 to 35 months). A pregnant woman is priced as an
      infant. The year is 1,380 annual hours at an assumed 8-hour program day, 172.5 days, so
      each value is the daily rate × 1,380 ÷ 8, rounded half-up to whole dollars. Illinois
      prices care per day, so this replaces the base's weekly price over whole weeks.
    - Public assistance reads ``federal_ssi``, ``il_snap`` and ``il_tanf``, which IL households
      see, as well as any of them reported as a current benefit.

    The spec is ``programs/cross_white_label/early_head_start/il/early_head_start_il_spec.md``
    in program-ops.
    """

    program_code = "il_early_head_start"

    gates_on_any = ("federal_ssi", "il_snap", "il_tanf")
    dependencies = [*MfbEarlyHeadStart.dependencies, "county"]

    annual_hours: ClassVar[int] = 1_380
    program_day_hours: ClassVar[int] = 8
    age_2_first_month: ClassVar[int] = 24
    # (under 2 or pregnant, age 2) full-day rates by county group.
    daily_rates: ClassVar[dict[str, tuple[Decimal, Decimal]]] = {
        GROUP_1A: (Decimal("67.00"), Decimal("54.00")),
        GROUP_1B: (Decimal("64.00"), Decimal("51.00")),
        GROUP_2: (Decimal("57.00"), Decimal("46.00")),
    }

    def member_value(self, member: HouseholdMember) -> int:
        under_2_rate, age_2_rate = self.daily_rates[ccap_county_group(self.screen.county)]
        months = age_in_months(member, self.screen.get_reference_date()) if self._is_under_three(member) else 0
        daily_rate = age_2_rate if months >= self.age_2_first_month else under_2_rate
        annual = daily_rate * self.annual_hours / self.program_day_hours

        return int(annual.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
