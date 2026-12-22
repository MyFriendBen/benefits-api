from programs.programs.white_labels.nj.tag.calculator import VARIES_VALUE, NjTag
from programs.translation_overrides.base import TranslationOverrideCalculator


class NjTagVaries(TranslationOverrideCalculator):
    """Show the override text ("Varies") in place of the TAG figure when any eligible student's amount can't be estimated."""

    dependencies = NjTag.dependencies

    def eligible(self) -> bool:
        calculator = NjTag(self.screen, self.translation_override.program, {}, self.missing_dependencies)
        eligibility = calculator.eligible()
        return any(m.eligible and calculator.award(m.member) == VARIES_VALUE for m in eligibility.eligible_members)
