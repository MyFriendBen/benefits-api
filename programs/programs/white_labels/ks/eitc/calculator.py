"""Kseitc."""

from programs.framework.pe_base import PolicyEngineTaxUnitCalulator
import programs.framework.pe_dependencies as dependency


class Kseitc(PolicyEngineTaxUnitCalulator):
    """
    Kansas Earned Income Tax Credit, computed whole by PolicyEngine for the program's configured tax year.

    There is no spec yet. The figures are PolicyEngine's, used as they are and not
    independently verified. Ages and dependents are judged on December 31 of the tax year
    (`tax_year_members`), so a member born after it isn't counted.
    """

    program_code = "ks_eitc"
    pe_name = "ks_total_eitc"
    pe_inputs = [
        *dependency.eitc_inputs,
        dependency.household.KsStateCodeDependency,
    ]
    pe_outputs = [dependency.tax.Kseitc]
