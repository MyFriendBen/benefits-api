"""
Federal programs: one `Program` row under the `federal` white label, shown to every white
label instead of a copy per state. A white label in `WHITE_LABELS_WITHOUT_FEDERAL_PROGRAMS`
leaves them out of its results (`shown_in_results`) but still sees them everywhere else.

A federal row is prefixed like every other white label's — `federal_trump_account`, not
`trump_account` — so no program is left under a bare name. The prefix is also the
calculator's `program_code`, because the registry resolves a calculator by matching it to
`Program.name_abbreviated`.

That prefix means a federal row never shares a name with the state rows it replaces, so no
name comparison can tell the two apart. There is therefore no name-based duplicate check:
one would read as protection while being unable to fire. Each program's move still
deactivates its state rows, and the move's own ticket lists every row it switches off,
checked against prod — that list is what makes a move safe.

The helpers below match on the white label, not the name, and so are unaffected by the
prefix. `preferred_program` and `filter_programs_by_name` resolve a name that matches two
rows; with prefixed names they no longer find a collision to resolve, and are kept for the
un-prefixed rows that predate this and for callers that key results by name.
"""

import logging
from typing import TYPE_CHECKING, Iterable, Optional

from django.db.models import Q

if TYPE_CHECKING:
    # Type-only: importing models at module load would cycle through apps that import this module.
    from programs.models import Program
    from screener.models import WhiteLabel

logger = logging.getLogger(__name__)

FEDERAL_WHITE_LABEL = "federal"

# White labels whose results leave out every federal program. This also hides any program added
# to `federal` later, with no warning. Results only: the current-benefits step and its saves
# still see federal programs, so a household can still report it gets one.
WHITE_LABELS_WITHOUT_FEDERAL_PROGRAMS: frozenset[str] = frozenset({"cesn"})


def visible_to(white_label: "WhiteLabel", prefix: str = "") -> Q:
    """Programs a screen under `white_label` sees: the white label's own plus the federal ones.

    `prefix` reaches the program through a relation, e.g. `prefix="program__"` on CurrentBenefit.
    """
    return Q(**{f"{prefix}white_label": white_label}) | Q(**{f"{prefix}white_label__code": FEDERAL_WHITE_LABEL})


def shown_in_results(white_label: "WhiteLabel") -> Q:
    """Programs a screen under `white_label` may show in results: `visible_to`, without the federal
    ones for a white label in `WHITE_LABELS_WITHOUT_FEDERAL_PROGRAMS`."""
    if white_label.code in WHITE_LABELS_WITHOUT_FEDERAL_PROGRAMS:
        return Q(white_label=white_label)
    return visible_to(white_label)


def visible_to_code(white_label_code: str, prefix: str = "") -> Q:
    """`visible_to` for a white label code, optionally through a relation (`prefix="programs__"`)."""
    return Q(**{f"{prefix}white_label__code": white_label_code}) | Q(
        **{f"{prefix}white_label__code": FEDERAL_WHITE_LABEL}
    )


def is_federal(program: "Program") -> bool:
    return program.white_label.code == FEDERAL_WHITE_LABEL


def visible_to_any(white_labels: Iterable["WhiteLabel"]) -> Q:
    """Rows on any of `white_labels`, or on `federal`: what a partner admin may pick from."""
    return Q(white_label__in=white_labels) | Q(white_label__code=FEDERAL_WHITE_LABEL)


def serves_screen(owner: "WhiteLabel", program: "Program", screen_white_label: "WhiteLabel") -> bool:
    """Whether a row owned by `owner` and attached to `program` applies to a screen on `screen_white_label`.

    A federal program is one row every white label sees, so it carries every state's navigators and
    warnings for it, and each state should see only its own. On a federal program a row applies when
    its owner is `federal`, the screen's white label, or another white label in the screen's state
    (same `state_code`, so a screen on another Colorado white label sees `co`'s); a white label with no state matches only
    itself. On any other program every row applies: navigators are global by `external_name`, so a
    state program may use one another white label imported first.

    County scoping can't do this: county names repeat across states (Jackson County is in CO, KS, MO
    and NC), so a CO row listing every CO county would still match Jackson County, MO.

    Reads `owner`, `program.white_label` and `screen_white_label` only, so callers must select them.
    """
    if not is_federal(program):
        return True
    if owner.code == FEDERAL_WHITE_LABEL or owner.id == screen_white_label.id:
        return True
    state = screen_white_label.state_code
    return bool(state) and owner.state_code == state


def may_link(white_label_code: str, other_white_label_code: str) -> bool:
    """The navigator linking rule: a program and a navigator may be linked when either is on
    `federal` or both are on the same white label.

    A federal program takes any white label's navigators, because `serves_screen` shows each
    state's only to that state's screens.
    A state program takes federal navigators (a national hotline) as well as its own. The rule is
    symmetric, so it also says which programs a navigator may require (`eligibility_programs`).
    `linkable_with` is the same rule as a query filter.
    """
    return (
        FEDERAL_WHITE_LABEL in (white_label_code, other_white_label_code) or white_label_code == other_white_label_code
    )


def linkable_with(white_label: "WhiteLabel") -> Q:
    """`may_link` as a filter on a model with a `white_label`: the navigators a program on
    `white_label` may link, or the programs and counties a navigator on it may use."""
    if white_label.code == FEDERAL_WHITE_LABEL:
        # Not an empty Q(): OR-ing an empty Q with another condition drops it.
        return Q(pk__isnull=False)
    return Q(white_label_id=white_label.id) | Q(white_label__code=FEDERAL_WHITE_LABEL)


def navigators_linkable_to(program: "Program") -> Q:
    """The navigators `program` may link (`linkable_with` its white label)."""
    return linkable_with(program.white_label)


def may_link_navigator(program: "Program", navigator_white_label_code: str) -> bool:
    """Whether `program` may link a navigator on `navigator_white_label_code` (`may_link`)."""
    return may_link(program.white_label.code, navigator_white_label_code)


def preferred_program(kept: Optional["Program"], candidate: "Program", where: str) -> "Program":
    """Of two programs with the same name, the one a screen should see.

    A query built with `visible_to` (a white label's own programs plus the federal ones) can
    match one name twice where a federal row is not prefixed. `kept` is the program already
    chosen for the name, or None when `candidate` is the first. The database allows one row
    per (white label, name), so a name never matches more than one state row and one federal
    row. The choice:

    - **An active row beats an inactive one.** Before a move the state row is live and a
      federal row may already exist inactive (the importer creates programs inactive); after
      it, the federal row is live and the state row is deactivated, not deleted. Either way
      the live row is the program.
    - **Between two rows in the same state, the federal one wins.** Both inactive covers
      callers that resolve benefits no longer offered. Both active means the state row was
      never deactivated; that is logged at ERROR (which reaches Sentry) with `where` naming the
      calling read path, rather than raised, so a stale row can't take a page down.

    Neither rule depends on which row arrives first, so query order can't change the result.
    Both programs must have `white_label` loaded (`select_related("white_label")`), or the
    comparison costs a query.
    """
    if kept is None:
        return candidate

    if kept.active != candidate.active:
        return kept if kept.active else candidate

    if kept.active:
        logger.error(
            "Program '%s' is active under both white labels '%s' and '%s' (%s); using the federal row. "
            "Deactivate the state row.",
            candidate.name_abbreviated,
            kept.white_label.code,
            candidate.white_label.code,
            where,
        )

    return candidate if is_federal(candidate) and not is_federal(kept) else kept


def filter_programs_by_name(programs: Iterable["Program"], where: str) -> list["Program"]:
    """`programs` with one program per name, chosen by `preferred_program`.

    For the result of a `visible_to` query, which every caller keys by `name_abbreviated`. The
    list keeps the order in which each name first appeared.
    """
    kept: dict[str, "Program"] = {}
    for program in programs:
        name = program.name_abbreviated
        kept[name] = preferred_program(kept.get(name), program, where)
    return list(kept.values())


def visible_program(white_label: "WhiteLabel", name_abbreviated: str, where: str) -> Optional["Program"]:
    """The program a screen under `white_label` sees by this name, or None.

    The white label's own row or the federal one, chosen by `preferred_program` when both exist.
    Inactive rows are included: a caller deciding whether a household holds a benefit has to
    resolve programs that are no longer offered.
    """
    from programs.models import Program

    candidates = Program.objects.filter(visible_to(white_label), name_abbreviated=name_abbreviated)

    program: Optional[Program] = None
    for candidate in candidates.select_related("white_label"):
        program = preferred_program(program, candidate, where)
    return program
