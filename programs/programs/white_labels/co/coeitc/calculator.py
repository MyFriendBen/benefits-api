"""Coeitc."""

from programs.framework.pe_base import PolicyEngineTaxUnitCalulator
import programs.framework.pe_dependencies as dependency


class Coeitc(PolicyEngineTaxUnitCalulator):
    """
    Colorado Earned Income Tax Credit, computed whole by PolicyEngine for the program's configured tax year.

    There is no spec yet. The figures are PolicyEngine's, used as they are and not
    independently verified. Ages and dependents are judged on December 31 of the tax year
    (`tax_year_members`), so a member born after it isn't counted.
    """

    program_code = "coeitc"
    pe_name = "co_eitc"
    pe_inputs = [
        *dependency.eitc_inputs,
        dependency.household.CoStateCodeDependency,
    ]
    pe_outputs = [dependency.tax.Coeitc]
