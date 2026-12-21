from ..base import UrgentNeedFunction


class WaEceap(UrgentNeedFunction):
    """
    WA ECEAP resource card (MFB-2694), for families the ECEAP calculator can't evaluate.

    Shown when the household has a child aged 2 to 4, at any income. The ages are wider than
    ECEAP's own (3 and 4 by the start of the school year) so a 2-year-old who turns 3 before
    enrolling still sees it. It is a referral, not an eligibility result: income is not tested
    because several ways in apply at any income (homelessness, earlier birth-to-three services,
    special education eligibility, Tribal status, continuing enrollment).

    It does not check for the ECEAP program card. No federal or state ECEAP calculator exists yet,
    so nothing can be duplicated; revisit when one is added.
    """

    dependencies = ["age"]
    min_age = 2
    max_age = 4

    def eligible(self) -> bool:
        return self.screen.num_children(age_min=self.min_age, age_max=self.max_age) > 0
