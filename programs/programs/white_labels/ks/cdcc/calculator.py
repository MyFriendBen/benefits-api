"""KsCdcc."""

from programs.framework.pe_base import PolicyEngineTaxUnitCalulator
import programs.framework.pe_dependencies as dependency


class KsCdcc(PolicyEngineTaxUnitCalulator):
    program_code = "ks_cdcc"
    pe_name = "ks_cdcc"
    pe_inputs = [
        *dependency.tax_year_members,
        dependency.member.TaxUnitHeadDependency,
        dependency.member.TaxUnitSpouseDependency,
        dependency.member.IsDisabledDependency,
        dependency.member.IsIncapableOfSelfCareDependency,
        dependency.spm.ChildCareDependency,
        dependency.member.CareExpensesDependency,
        dependency.household.KsStateCodeDependency,
        *dependency.irs_gross_income,
    ]
    pe_outputs = [dependency.tax.KsCdcc]
