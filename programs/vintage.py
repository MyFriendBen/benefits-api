"""Which edition of a threshold table each program is meant to be evaluated against.

`Program.year` is a foreign key to a `FederalPoveryLimit` row, and that row's `period`
decides two different things depending on the program:

  * for a PolicyEngine program it becomes the request period, so it names the benefit year
    PolicyEngine is asked about;
  * for a custom calculator it selects an edition of the FPL, AMI or SMI table read directly.

Nothing in the codebase recorded which of those a given program meant, or why it was on the
edition it was on. The result was 112 active rows a year or more behind with no way to tell a
deliberate pin from a forgotten one -- SSI paying $6,840 in four states and $7,332 in four
others for the same household, because half the config rows had been rolled forward and half
had not.

This module is that record. It does not change behaviour: the migration that corrects rows
reads from it, and the CI guard and the environment audit both check against it.

BEING BEHIND IS NOT THE SAME AS BEING WRONG. Several programs are deliberately on an older
edition because the agency administering them is:

  * ACA marketplace subsidies are adjudicated against the guideline in effect when open
    enrollment opened -- the prior year's -- under 26 U.S.C. 36B;
  * weatherization follows the Department of Energy's effective-date lag;
  * Illinois' CBRAP used the FY2025 limits for its FY2026 round.

So the question a row answers is never "is this the newest edition", it is "is this the
edition in force for this program right now".

ONLY ROWS WITH A DECISION APPEAR HERE. A program is listed because somebody established
what edition it should be on (CONFIRMED) or decided to leave it alone for a stated reason
(DEFERRED). Unresearched programs are deliberately absent rather than recorded with a
placeholder: restating what the database already says would add nothing, go stale the
moment a row changed, and bury the entries that carry real information. The environment
audit is what reports an active program with no entry here, so absence is the signal for
"nobody has looked at this yet".
"""

from dataclasses import dataclass
from enum import Enum


class Basis(Enum):
    """What the configured period names for a given program.

    The distinction matters because the two look identical in the database and mean opposite
    things. `il_aca` on 2026 means *coverage year 2026*, which PolicyEngine scores against the
    2025 guideline on its own. `mo_wap` on 2025 means *the 2025 guideline itself*. Reading one
    as the other is how a correct row gets "fixed" into a wrong one.
    """

    #: The benefit or coverage year. Any statutory lag between that year and the guideline it
    #: is scored against is applied downstream -- inside PolicyEngine, or by the calculator.
    COVERAGE_YEAR = "coverage_year"

    #: The edition of the FPL, AMI or SMI table the calculator reads directly. Any lag has
    #: already been applied in choosing this value.
    TABLE_EDITION = "table_edition"


class Status(Enum):
    """How much is actually known about a row's edition."""

    #: Established against a published rule or a validated case, with the citation in `source`.
    #:
    #: Some entries rest on an OBSERVATION of PolicyEngine rather than a citation, where no
    #: spec states the rule. Those record the model version they were observed against,
    #: because production never pins a version -- the private API serves only what
    #: `current` and `frontier` point at, so a pinned production would start 422ing the
    #: week PolicyEngine promoted past it. `current` therefore moves roughly weekly, and an
    #: observation is a snapshot: if PolicyEngine changes the rule, the entry needs
    #: re-probing rather than trusting.
    CONFIRMED = "confirmed"

    #: Deliberately left alone, for a reason `rule` states. Not an unknown -- a decision.
    DEFERRED = "deferred"

    #: Recorded as production has it. Nobody has established what it should be.
    #:
    #: Retained for a row that needs an entry before it has an answer -- a program under
    #: active investigation, or the tax credits pending a product decision. The audit lists
    #: these even when they match, since the match is by construction. It is NOT how
    #: unresearched programs are tracked: those
    #: are simply absent, and the environment audit reports any active program with no
    #: entry here as having no recorded intent. Restating the database for every
    #: unresearched row would add nothing, go stale on the next edit, and bury the rows
    #: that do carry a decision.
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class Vintage:
    """The edition one program should be on, and the reasoning behind it."""

    #: The `FederalPoveryLimit.period` this program's `year` should point at.
    edition: str
    basis: Basis
    status: Status
    #: Why this edition, in one line. Required for CONFIRMED and DEFERRED.
    rule: str
    #: Where `rule` comes from: a statute, an agency notice, a validated case, a docstring.
    source: str


#: The tax year a household is filing: the calendar year just ended, rolling over on January 1
#: rather than when filing season opens. Nothing rolls it forward automatically, so an entry
#: on this rule goes stale every January.
_PRIOR_TAX_YEAR = (
    "prior tax year: the calendar year just ended, which is what a household screening now "
    "files; rolls over on January 1"
)

#: The prior tax year as of January 1, 2027, set in December 2026. Values due on January 1 may
#: ship before it, so these credits moved straight to 2026 rather than to 2025 for a few weeks.
#: The prior-tax-year warning stays hidden on them until January 1, when 2026 becomes last year.
_PRIOR_TAX_YEAR_FROM_2027 = (
    "prior tax year from January 1, 2027; set ahead of the rollover, since values due on "
    "January 1 may ship before it"
)

#: The PolicyEngine tax credits carry no spec of their own to cite: PolicyEngine computes the
#: whole credit, and its figures are taken as they are, not independently verified.
_PE_TAX_CREDIT_SOURCE = (
    "PolicyEngine computes the credit for the configured tax year; figures are from "
    "policyengine-us (2.230.2 on 2026-12-17), not independently verified"
)


#: Keyed by ``(white_label.code, Program.name_abbreviated)``.
#:
#: Covers every active program whose answer depends on the period -- every PolicyEngine
#: program, plus every custom calculator that reads `program.year`. Programs that never read
#: it are deliberately absent; their `year` has no effect and recording one would imply a
#: decision nobody needs to make.
#:
#: UrgentNeed carries the same foreign key and nine active needs read it, but it is out of
#: scope here and wants its own pass.
PROGRAM_VINTAGE: dict[tuple[str, str], Vintage] = {
    # --- CONFIRMED ---------------------------------------------------------------------
    ("co", "co_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("co", "co_tanf"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="validated against a real Colorado Works award to the dollar",
        source="partner case review, 2026-09",
    ),
    ("federal", "federal_ctc"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR,
        source="program-ops programs/white_labels/federal/ctc/federal_ctc_spec.md, section 7 (2025 parameters)",
    ),
    ("il", "il_aca"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="coverage year; PolicyEngine applies the prior-year poverty guideline internally",
        source="26 U.S.C. 36B; cross_white_label/aca/specs/ks.md",
    ),
    ("il", "il_cbrap"): Vintage(
        edition="2025",
        basis=Basis.TABLE_EDITION,
        status=Status.CONFIRMED,
        rule="per-round parameter: IHDA used the FY2025 limits for the FY2026 round",
        source="il/cbrap/calculator.py docstring",
    ),
    ("il", "il_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("ks", "ks_aca_ptc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="coverage year; PolicyEngine applies the prior-year poverty guideline internally",
        source="26 U.S.C. 36B; cross_white_label/aca/specs/ks.md",
    ),
    ("ks", "ks_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("ma", "ma_aca"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="coverage year; PolicyEngine applies the prior-year poverty guideline internally",
        source="26 U.S.C. 36B; cross_white_label/aca/specs/ks.md",
    ),
    ("ma", "ma_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("mo", "mo_aca_ptc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="coverage year; PolicyEngine applies the prior-year poverty guideline internally",
        source="26 U.S.C. 36B; cross_white_label/aca/specs/ks.md",
    ),
    ("mo", "mo_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("mo", "mo_wap"): Vintage(
        edition="2025",
        basis=Basis.TABLE_EDITION,
        status=Status.CONFIRMED,
        rule="DOE effective-date lag: the 200% column in force is the prior year's guideline",
        source="DOE Weatherization Program Notice 25-3",
    ),
    ("nj", "nj_medicaid"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="coverage year; NJ's 2026 income standards chart (Medicaid Communication 26-03) uses the 2026 guideline",
        source="program-ops cross_white_label/medicaid/nj/medicaid_nj_spec.md",
    ),
    ("nj", "nj_aca_ptc"): Vintage(
        edition="2026",
        basis=Basis.TABLE_EDITION,
        status=Status.CONFIRMED,
        rule="the guideline in effect when open enrollment for coverage year 2027 opened on November 1, 2026: the 2026 guideline",
        source="program-ops cross_white_label/aca/base/aca_base_spec.md (income_fpl_band)",
    ),
    ("nj", "nj_cover_all_kids"): Vintage(
        edition="2026",
        basis=Basis.TABLE_EDITION,
        status=Status.CONFIRMED,
        rule="NJ FamilyCare's published $9,763/month family-of-four limit is 355% of the 2026 guideline",
        source="white_labels/nj/cover_all_kids/spec.md",
    ),
    ("nc", "nc_aca"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="coverage year; PolicyEngine applies the prior-year poverty guideline internally",
        source="26 U.S.C. 36B; cross_white_label/aca/specs/ks.md",
    ),
    ("nc", "nc_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("tx", "tx_aca"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="coverage year; PolicyEngine applies the prior-year poverty guideline internally",
        source="26 U.S.C. 36B; cross_white_label/aca/specs/ks.md",
    ),
    ("tx", "tx_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("wa", "wa_snap"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; PolicyEngine re-bases the BBCE limit within the year off fpg_year_start_month, so the month carries the schedule, not the year",
        source="cross_white_label/snap/base.py",
    ),
    ("ma", "ma_ccdf"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Established by the work migrating ma_ccdf off federal CCDF onto Massachusetts'
        # own ma_ccfa_eligible, which ships its own migration moving this row. Recorded
        # here so the two efforts agree rather than silently contradicting: the vintage
        # audit would otherwise keep reporting this row as unexamined.
        rule="coverage year; moved with the migration onto Massachusetts' CCFA rules",
        source="ma_ccdf CCFA migration, benefits-api#1767",
    ),
    ("ks", "ks_k40h"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.DEFERRED,
        # Production has no `year` row at all, which looks like drift and is not. The
        # calculator is pinned to the 2025 K-40H booklet in four places -- income_limit
        # 43,389, the whole refund-percentage table, the senior age test, and claim_year's
        # own fallback -- so the unset row lands it on 2025 consistently with the rest.
        # Claim year 2025 is what Kansans file during 2026, so that is also the live claim
        # year today. Setting `year` to 2026 in isolation would be actively wrong: the age
        # tests would move while the income limit and refund table stayed behind.
        rule="tax claim year, hardcoded consistently across the calculator; moving it "
        "requires the 2026 K-40H booklet's income limit and refund table together",
        source="K.S.A. 79-4501 et seq.; 2025 K-40H booklet",
    ),
    ("co", "ssi"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year; the federal benefit rate is adjusted by COLA each January and "
        "SSI is federally administered, so there is no state adoption step to lag behind",
        source="2026 SSI Annual Report section III.C, FBR $994 individual / $1,491 couple",
    ),
    ("il", "ssi"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year; the federal benefit rate is adjusted by COLA each January and "
        "SSI is federally administered, so there is no state adoption step to lag behind",
        source="2026 SSI Annual Report section III.C, FBR $994 individual / $1,491 couple",
    ),
    ("ma", "ssi"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year; the federal benefit rate is adjusted by COLA each January and "
        "SSI is federally administered, so there is no state adoption step to lag behind",
        source="2026 SSI Annual Report section III.C, FBR $994 individual / $1,491 couple",
    ),
    ("tx", "tx_ssi"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year; the federal benefit rate is adjusted by COLA each January and "
        "SSI is federally administered, so there is no state adoption step to lag behind",
        source="2026 SSI Annual Report section III.C, FBR $994 individual / $1,491 couple",
    ),
    ("federal", "federal_ssi"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year; the federal benefit rate is adjusted by COLA each January and "
        "SSI is federally administered, so there is no state adoption step to lag behind",
        source="program-ops federal_ssi_spec.md section 7, which prices the 2026 FBR at "
        "$994 individual / $1,491 couple",
    ),
    ("federal", "federal_wic"): Vintage(
        edition="2026",
        basis=Basis.TABLE_EDITION,
        status=Status.CONFIRMED,
        rule="WIC's 185% limits are the reduced-price meal guidelines, set from the current HHS "
        "guideline each July 1; the 2026 guideline runs July 2026 to June 2027",
        source="program-ops federal_wic_spec.md section 4 income_limit, 91 FR 23050",
    ),
    ("federal", "federal_pell_grant"): Vintage(
        edition="2026",
        basis=Basis.TABLE_EDITION,
        status=Status.DEFERRED,
        rule="the 2026-27 award year compares 2024 income with the 2024 guideline; the screener "
        "tests current income, so the current-year guideline is used instead",
        source="program-ops federal_pell_grant_spec.md section 4 need_based_award "
        "(poverty_guideline_year), 2026-27 SAI and Pell Grant Eligibility Guide",
    ),
    ("il", "il_msp"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Established by observation, not by citation. The spec states the thresholds as
        # percentages and never says which edition they apply against, so PolicyEngine is
        # the source of truth for now -- see the data-gap section in msp/specs/tx.md, which
        # records what still needs establishing.
        rule="current year, per PolicyEngine: probed at period 2026 the outer boundary is "
        "135% of the 2026 guideline plus SSI's $240/yr exclusion, and no 2025 threshold fits",
        source="qa/MFB-1786-threshold-probe.py observed against PolicyEngine 1.824.6 "
        "on 2026-09-18; msp/specs/tx.md data-gap section",
    ),
    ("tx", "tx_medicare_savings_program"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Established by observation, not by citation. The spec states the thresholds as
        # percentages and never says which edition they apply against, so PolicyEngine is
        # the source of truth for now -- see the data-gap section in msp/specs/tx.md, which
        # records what still needs establishing.
        rule="current year, per PolicyEngine: probed at period 2026 the outer boundary is "
        "135% of the 2026 guideline plus SSI's $240/yr exclusion, and no 2025 threshold fits",
        source="qa/MFB-1786-threshold-probe.py observed against PolicyEngine 1.824.6 "
        "on 2026-09-18; msp/specs/tx.md data-gap section",
    ),
    ("tx", "tx_csfp"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Texas runs its own income test (`tx_dta_csfp_income_eligible`) at 130%; every
        # other state is on the federal 150%. See csfp/specs/wa.md.
        rule="current year, per PolicyEngine: probed at period 2026 the boundary is 130% of "
        "the 2026 guideline, Texas' own limit",
        source="qa/MFB-1786-threshold-probe.py observed against PolicyEngine 1.824.6 "
        "on 2026-09-18; qa/MFB-1786-csfp-limit-probe.py",
    ),
    ("ma", "ma_csfp"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Federal limit, 150% of the guideline (`gov.usda.csfp.fpg_limit`, from 2025). The
        # 130% boundary the original probe observed is Texas' own test. See csfp/specs/wa.md.
        rule="current year, per PolicyEngine: the federal limit is 150% of the guideline at "
        "the request period, and no 2025 threshold fits",
        source="policyengine-us gov/usda/csfp/fpg_limit.yaml; qa/MFB-1786-csfp-limit-probe.py",
    ),
    ("il", "il_csfp"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Custom calculator at the federal 150% (`fpl_percent` in csfp/il.py), matching
        # PolicyEngine's `gov.usda.csfp.fpg_limit`. Follows the family's edition.
        rule="current year: the federal limit is 150% of the current guideline, as for "
        "the PolicyEngine-backed members of the family",
        source="cross_white_label/csfp/il.py; policyengine-us gov/usda/csfp/fpg_limit.yaml",
    ),
    ("co", "ede"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Everyday Eats, Colorado's CSFP: the same PolicyEngine calculator as ma_csfp with a
        # fixed $600 value, so it follows the family's edition. Probed at 150% on CO rows.
        rule="current year, per PolicyEngine: the federal limit is 150% of the guideline at "
        "the request period, as for ma_csfp",
        source="cross_white_label/csfp/co.py; qa/MFB-1786-csfp-limit-probe.py observed against "
        "PolicyEngine current and frontier on 2026-09-24",
    ),
    ("ks", "ks_csfp"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # Kansas adopts whichever FNS memorandum is current, so the edition is the row's year.
        rule="current year: the federal limit is 150% of the guideline at the request period, "
        "and Kansas fixes no table of its own",
        source="cross_white_label/csfp/specs/ks.md, all 14 scenarios verified at period 2026",
    ),
    ("mo", "mo_csfp"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year: the federal limit is 150% of the guideline at the request period, "
        "matching the FNS 2026 income guidelines",
        source="cross_white_label/csfp/specs/mo.md, all 17 scenarios verified at period 2026",
    ),
    ("mo", "mo_medicaid"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; the Appendix A income maximums the spec uses are in force "
        "July 2026 to March 2027, and the spec is written and validated at policy year 2026",
        source="cross_white_label/medicaid/specs/mo.md (policy year 2026); MO DSS MAGI Appendix A",
    ),
    ("mo", "mo_chip"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # PolicyEngine reads the premium at a month, not the year (see chip/mo.py), so the
        # year picks the income maximums and the month picks the premium table.
        rule="current benefit year; the Appendix A income maximums in force run April 2026 to "
        "March 2027, and the spec's scenarios are validated at policy year 2026",
        source="cross_white_label/medicaid/chip/specs/mo.md (policy year 2026); MO DSS MAGI Appendix A",
    ),
    ("mo", "mo_tanf"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current benefit year; the spec's scenarios are evaluated against its year, 2026",
        source="cross_white_label/tanf/specs/mo.md (year 2026)",
    ),
    ("mo", "mo_head_start"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year: income is tested against the current poverty guideline, and the "
        "per-child value is PolicyEngine's state spending uprated to the request period",
        source="45 CFR 1302.12; cross_white_label/head_start/specs/mo.md (2026 per-child value)",
    ),
    ("mo", "mo_early_head_start"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year: income is tested against the current poverty guideline, and the "
        "per-participant value is PolicyEngine's state spending uprated to the request period",
        source="45 CFR 1302.12; cross_white_label/early_head_start/specs/mo.md (2026 uprating)",
    ),
    ("tx", "tx_head_start"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule="current year: income is tested against the current poverty guideline, and the "
        "per-child value is PolicyEngine's state spending uprated to the request period",
        # The TX spec's scenarios are still worked against the 2025 guideline; it predates
        # this move and needs re-basing, so it is not cited as support here.
        source="45 CFR 1302.12; policyengine-us gov/hhs/head_start/spending.yaml (uprated by "
        "gov.hhs.uprating), observed at PolicyEngine 2.153.8 on 2026-12-03",
    ),
    ("nc", "nc_tanf"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        # There is no NC Work First spec yet, so this rests on the parameters, not a spec.
        rule="current benefit year; the need standard has not changed since 1997, so the year "
        "only selects which of PolicyEngine's dated Work First rules apply",
        source="policyengine-us gov/states/nc/ncdhhs/tanf/need_standard/main.yaml, read on "
        "2026-12-03 when PolicyEngine current was 2.153.8; WF-114 Income and Budgeting (January 2024)",
    ),
    # --- DEFERRED ----------------------------------------------------------------------
    ("cesn", "cesn_care"): Vintage(
        edition="2025",
        basis=Basis.TABLE_EDITION,
        status=Status.DEFERRED,
        rule="the AMI table carries no 2026 edition; rolling forward raises KeyError at calculation time",
        source="integrations/services/income_limits.py",
    ),
    ("cesn", "cesn_eoc"): Vintage(
        edition="2025",
        basis=Basis.TABLE_EDITION,
        status=Status.DEFERRED,
        rule="the AMI table carries no 2026 edition; rolling forward raises KeyError at calculation time",
        source="integrations/services/income_limits.py",
    ),
    ("cesn", "cesn_eocs"): Vintage(
        edition="2025",
        basis=Basis.TABLE_EDITION,
        status=Status.DEFERRED,
        rule="the AMI table carries no 2026 edition; rolling forward raises KeyError at calculation time",
        source="integrations/services/income_limits.py",
    ),
    ("co", "co_expanded_eitc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("co", "coctc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("co", "coeitc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("co", "dptr"): Vintage(
        edition="2024",
        basis=Basis.TABLE_EDITION,
        status=Status.DEFERRED,
        rule="the AMI table carries no 2026 edition; rolling forward raises KeyError at calculation time",
        source="integrations/services/income_limits.py",
    ),
    ("co", "dsr"): Vintage(
        edition="2025",
        basis=Basis.TABLE_EDITION,
        status=Status.DEFERRED,
        rule="the AMI table carries no 2026 edition; rolling forward raises KeyError at calculation time",
        source="integrations/services/income_limits.py",
    ),
    ("co", "dtr"): Vintage(
        edition="2025",
        basis=Basis.TABLE_EDITION,
        status=Status.DEFERRED,
        rule="the AMI table carries no 2026 edition; rolling forward raises KeyError at calculation time",
        source="integrations/services/income_limits.py",
    ),
    ("co", "fatc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("co_tax_calculator", "co_tax_credit_care_worker"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("co_tax_calculator", "coctc"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("co_tax_calculator", "coeitc"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("co_tax_calculator", "fatc"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("il", "il_ctc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("il", "il_eitc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("ks", "ks_cdcc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("ks", "ks_eitc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("ma", "ma_cfc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("ma", "ma_maeitc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
    ("mo", "mo_pts"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR,
        source="RSMo 135.030 (claim years through 2025); 2025 Form MO-PTC and Property Tax Credit Chart; "
        "programs/programs/white_labels/mo/pts/spec.md",
    ),
    ("mo", "mo_wftc"): Vintage(
        edition="2025",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR,
        source="Form MO-WFTC (2025); programs/programs/white_labels/mo/wftc/spec.md, validated at TY2025",
    ),
    ("wa", "wa_wftc"): Vintage(
        edition="2026",
        basis=Basis.COVERAGE_YEAR,
        status=Status.CONFIRMED,
        rule=_PRIOR_TAX_YEAR_FROM_2027,
        source=_PE_TAX_CREDIT_SOURCE,
    ),
}
