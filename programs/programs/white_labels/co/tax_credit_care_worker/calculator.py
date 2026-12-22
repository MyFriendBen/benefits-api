"""CoCareWorkerCredit."""

from programs.framework.pe_base import PolicyEngineTaxUnitCalulator
import programs.framework.pe_dependencies as dependency


class CoCareWorkerCredit(PolicyEngineTaxUnitCalulator):
    """
    Colorado Child Care Worker Credit, computed whole by PolicyEngine for the program's configured tax year.

    There is no spec yet. The figures are PolicyEngine's, used as they are and not
    independently verified. Ages and dependents are judged on December 31 of the tax year
    (`tax_year_members`), so a member born after it isn't counted.
    """

    program_code = "co_tax_credit_care_worker"
    pe_name = "co_care_worker_credit"
    pe_inputs = [
        dependency.member.CareWorkerEligibleDependency,
        *dependency.tax_year_members,
        dependency.member.TaxUnitHeadDependency,
        dependency.member.TaxUnitSpouseDependency,
        dependency.household.CoStateCodeDependency,
        *dependency.irs_gross_income,
    ]
    pe_outputs = [dependency.tax.CoCareWorkerCredit]
