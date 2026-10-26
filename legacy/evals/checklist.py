"""The acceptance gate.

Structural checks only -- these say whether a run produced a usable package, not
whether the writing is good. Judging the prose is what reading the printed PRD is
for.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from graph.nodes import PRD_SECTIONS
from graph.schemas import PRICE_LABEL
from graph.state import PipelineState

# Phrasings that would turn an estimate into a quote.
FIRM_PRICE_PATTERNS = [
    re.compile(r"\bthe (?:price|cost|fee) (?:is|will be)\b", re.I),
    re.compile(r"\b(?:total|final|fixed) (?:price|cost|fee)\b", re.I),
    re.compile(r"\bwe(?:'ll| will) (?:charge|quote)\b", re.I),
    re.compile(r"\bquoted? at\b", re.I),
]


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


def _check(name: str, passed: bool, detail: str = "") -> Check:
    return Check(name, passed, detail)


def run_checklist(state: PipelineState, expect_decision: str) -> list[Check]:
    decision = state.get("decision")
    checks: list[Check] = []

    status = decision.status if decision else None
    checks.append(
        _check(
            f"routed to {expect_decision!r}",
            status == expect_decision,
            f"got {status!r}",
        )
    )

    fit = state.get("fit_score")
    checks.append(
        _check(
            "fit_score in [0, 1]",
            isinstance(fit, (int, float)) and 0.0 <= fit <= 1.0,
            f"got {fit!r}",
        )
    )

    if status == "declined":
        checks.extend(_decline_checks(state))
    else:
        checks.extend(_proceed_checks(state))

    return checks


def _decline_checks(state: PipelineState) -> list[Check]:
    decision = state["decision"]
    note = (decision.referral_note or "").strip()

    return [
        _check("referral note written", len(note) > 150, f"{len(note)} chars"),
        _check(
            "referral note names an alternative",
            bool(re.search(r"\b(studio|agency|firm|specialis|introduc)\w*", note, re.I)),
        ),
        _check(
            "no internal machinery leaked",
            not re.search(r"\b(fit[_ ]score|threshold|0\.\d|wheelhouse score)\b", note, re.I),
        ),
        _check("no PRD produced", not state.get("prd")),
        _check("no price quoted", not state.get("price_range")),
    ]


def _proceed_checks(state: PipelineState) -> list[Check]:
    prd = state.get("prd") or ""
    price_range = state.get("price_range")
    effort = state.get("effort_estimate")
    checks: list[Check] = []

    # Every required section is present.
    missing = [s for s in PRD_SECTIONS if f"## {s}" not in prd]
    checks.append(
        _check(
            f"all {len(PRD_SECTIONS)} PRD sections present",
            not missing,
            f"missing: {', '.join(missing)}" if missing else "",
        )
    )

    # ...and none of them is an empty heading.
    checks.append(_check("no empty sections", *_empty_sections(prd)))

    checks.append(
        _check("effort estimated as a band", bool(effort) and effort.high_days > effort.low_days,
               f"{effort.low_days}-{effort.high_days} days" if effort else "no estimate")
    )

    if price_range is None:
        checks.append(_check("price range produced", False, "no price_range in state"))
        return checks

    checks.append(
        _check(
            "price is a range, not a number",
            price_range.high > price_range.low,
            f"{price_range.low}-{price_range.high}",
        )
    )
    checks.append(
        _check(
            f"labelled {PRICE_LABEL!r}",
            PRICE_LABEL in prd and price_range.label == PRICE_LABEL,
        )
    )
    firm = [p.pattern for p in FIRM_PRICE_PATTERNS if p.search(prd)]
    checks.append(
        _check("no firm-price phrasing", not firm, f"matched: {'; '.join(firm)}" if firm else "")
    )
    checks.append(
        _check(
            "price band appears exactly once",
            prd.count(f"{price_range.low:,}") == 1,
            f"{prd.count(f'{price_range.low:,}')} occurrences",
        )
    )
    checks.append(
        _check("open questions listed", "_None outstanding._" not in prd)
    )
    checks.append(
        _check("milestones sequenced", prd.count("| Milestone") >= 1)
    )
    checks.append(
        _check("risks have mitigations", "| Risk | Impact | Mitigation |" in prd)
    )

    return checks


def _empty_sections(prd: str) -> tuple[bool, str]:
    """A heading immediately followed by another heading means a hole in the doc."""
    empty: list[str] = []
    blocks = re.split(r"^## ", prd, flags=re.M)[1:]
    for block in blocks:
        title, _, body = block.partition("\n")
        stripped = re.sub(r"^###.*$", "", body, flags=re.M).strip()
        if not stripped:
            empty.append(title.strip())
    return (not empty, f"empty: {', '.join(empty)}" if empty else "")
