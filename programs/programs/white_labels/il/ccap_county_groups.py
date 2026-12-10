"""
Illinois's child care rate county groups.

IDEC's CCAP rate table prices care by county group, so every Illinois program priced from that
table reads its county's group here: IL CCAP, and IL Early Head Start, whose value is the same
table's licensed-center rates. Source: IDEC "Current CCAP Rates" (updated July 1, 2026),
https://idec.illinois.gov/forproviders/ccap/ccap-rates.html.

County names are the bare form Illinois's ZIP map emits ("Cook", "DeKalb", "St. Clair").
"""

from typing import Optional

GROUP_1A = "GROUP_1A"
GROUP_1B = "GROUP_1B"
GROUP_2 = "GROUP_2"

GROUP_1A_COUNTIES = frozenset({"Cook", "DeKalb", "DuPage", "Kane", "Kendall", "Lake", "McHenry"})
GROUP_1B_COUNTIES = frozenset(
    {
        "Boone",
        "Champaign",
        "Kankakee",
        "Madison",
        "McLean",
        "Monroe",
        "Ogle",
        "Peoria",
        "Rock Island",
        "Sangamon",
        "St. Clair",
        "Tazewell",
        "Whiteside",
        "Will",
        "Winnebago",
        "Woodford",
    }
)


def ccap_county_group(county: Optional[str]) -> str:
    """The county's rate group: 1A or 1B when named, otherwise 2, which covers every other county."""
    if county in GROUP_1A_COUNTIES:
        return GROUP_1A
    if county in GROUP_1B_COUNTIES:
        return GROUP_1B

    return GROUP_2
