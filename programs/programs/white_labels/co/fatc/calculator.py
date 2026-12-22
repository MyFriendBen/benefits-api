"""FamilyAffordabilityTaxCredit."""

from programs.framework.pe_base import PolicyEngineMembersCalculator
import programs.framework.pe_dependencies as dependency


class FamilyAffordabilityTaxCredit(PolicyEngineMembersCalculator):
    """
    Colorado Family Affordability Tax Credit, computed whole by PolicyEngine for the program's configured tax year.

    There is no spec yet. The figures are PolicyEngine's, used as they are and not
    independently verified. Ages and dependents are judged on December 31 of the tax year
    (`tax_year_members`), so a member born after it isn't counted.
    """

    program_code = "fatc"
    pe_name = "co_family_affordability_credit"
    pe_inputs = [
        *dependency.tax_year_members,
        dependency.household.CoStateCodeDependency,
        dependency.member.TaxUnitSpouseDependency,
        *dependency.irs_gross_income,
    ]
    pe_outputs = [dependency.member.FamilyAffordabilityTaxCredit]
