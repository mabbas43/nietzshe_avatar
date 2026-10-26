"""Acceptance gate: run every scenario through the graph and report.

    python -m evals.run                    # all scenarios
    python -m evals.run good_fit vague     # just these
    python -m evals.run --quiet            # checklist only, no PRD bodies
    python -m evals.run --out ./out        # also write each PRD to a file

Exits non-zero if any check fails, so it drops straight into CI or a pre-commit
hook once you trust it.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from evals.checklist import Check, run_checklist
from evals.scenarios import Scenario, load_scenarios
from graph import run as run_pipeline
from graph.llm import get_llm

RULE = "=" * 78
THIN = "-" * 78

TICK, CROSS = "PASS", "FAIL"


def _color(text: str, code: str, enabled: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if enabled else text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description=__doc__)
    parser.add_argument("scenarios", nargs="*", help="scenario names (default: all)")
    parser.add_argument("--quiet", "-q", action="store_true", help="skip PRD bodies")
    parser.add_argument("--out", type=Path, help="directory to write each PRD into")
    parser.add_argument("--no-color", action="store_true")
    args = parser.parse_args(argv)

    color = sys.stdout.isatty() and not args.no_color
    scenarios = load_scenarios(args.scenarios or None)

    llm = get_llm()
    print(RULE)
    print(f"digital-twin-agent :: {len(scenarios)} scenario(s) :: model = {llm.name}")
    if llm.name == "stub":
        print("NOTE: offline stub model. Set ANTHROPIC_API_KEY for real output.")
    print(RULE)

    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)

    results: list[tuple[Scenario, list[Check]]] = []
    for scenario in scenarios:
        checks = _run_one(scenario, args, color)
        results.append((scenario, checks))

    return _summary(results, color)


def _run_one(scenario: Scenario, args, color: bool) -> list[Check]:
    print(f"\n{RULE}\n{scenario.label}  ({scenario.name})\n{RULE}")

    started = time.perf_counter()
    try:
        state = run_pipeline(scenario.transcript, metadata={"scenario": scenario.name})
    except Exception as exc:
        print(_color(f"  {CROSS}  pipeline raised {type(exc).__name__}: {exc}", "31", color))
        return [Check("pipeline completed", False, f"{type(exc).__name__}: {exc}")]
    elapsed = time.perf_counter() - started

    decision = state.get("decision")
    print(
        f"  decision   : {decision.status if decision else '?'}"
        f"   fit {state.get('fit_score')}   ({elapsed:.2f}s)"
    )
    if decision and decision.rationale:
        print(f"  rationale  : {decision.rationale}")

    if not args.quiet:
        if state.get("prd"):
            print(f"\n{THIN}\n{state['prd']}{THIN}")
        elif decision and decision.referral_note:
            print(f"\n{THIN}\nREFERRAL NOTE\n\n{decision.referral_note}\n{THIN}")

    if args.out:
        body = state.get("prd") or (decision.referral_note if decision else "") or ""
        suffix = "prd" if state.get("prd") else "referral"
        path = args.out / f"{scenario.name}.{suffix}.md"
        path.write_text(body, encoding="utf-8")
        print(f"  written    : {path}")

    checks = run_checklist(state, scenario.expect_decision)
    print("\n  checklist:")
    for check in checks:
        mark = _color(TICK, "32", color) if check.passed else _color(CROSS, "31", color)
        detail = f"  ({check.detail})" if check.detail else ""
        print(f"    {mark}  {check.name}{detail}")

    return checks


def _summary(results: list[tuple[Scenario, list[Check]]], color: bool) -> int:
    print(f"\n{RULE}\nSUMMARY\n{RULE}")

    total_failed = 0
    for scenario, checks in results:
        failed = [c for c in checks if not c.passed]
        total_failed += len(failed)
        mark = _color(TICK, "32", color) if not failed else _color(CROSS, "31", color)
        print(f"  {mark}  {scenario.label:<14} {len(checks) - len(failed)}/{len(checks)} checks")
        for check in failed:
            print(f"          - {check.name}" + (f" ({check.detail})" if check.detail else ""))

    print(RULE)
    if total_failed:
        print(_color(f"{total_failed} check(s) failed.", "31", color))
        return 1
    print(_color("All checks passed.", "32", color))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
