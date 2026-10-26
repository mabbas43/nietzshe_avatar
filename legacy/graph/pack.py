"""The client pack: ten documents written from one interview.

The pipeline's PRD answers "should we take this, and what would it cost". The
pack answers the next ten questions the lead and the operator both have --
discovery, product, AI, design, data, evaluation, security, implementation,
testing, operations -- as documents that can be sent, argued with, and built
from.

One model call per document, run concurrently, each with the same evidence and
a different brief. The evidence is the transcript plus whatever the interview
agent recorded about *how* it knows each thing: a voice interview carries
findings tagged ``stated`` / ``estimated`` / ``inferred``, and every prompt is
told to carry that distinction into the document rather than flattening it.

Nothing here invents facts. A pack written from a three-minute taster is mostly
open questions, and it says so -- which is the useful thing to hand an operator
before they price anything.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from graph.llm import LLM, get_llm
from graph.schemas import ArtifactDoc
from graph.tracing import observe, record_output

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Spec:
    """One document's identity. The order is the pack's running order."""

    number: int
    slug: str
    title: str
    prompt: str
    purpose: str


PACK: tuple[Spec, ...] = (
    Spec(1, "discovery-and-requirements", "Discovery and requirements",
         "pack/01_discovery",
         "What was said, what was inferred, and what is still unknown"),
    Spec(2, "prd", "Product requirements",
         "pack/02_prd",
         "What gets built, for whom, and how success is measured"),
    Spec(3, "ai-system-spec", "AI system spec",
         "pack/03_ai_system",
         "Where AI earns its place, where it does not, and the rules it never breaks"),
    Spec(4, "system-design", "System design",
         "pack/04_system_design",
         "The shape of the system and the decisions behind it"),
    Spec(5, "data-spec", "Data specification",
         "pack/05_data",
         "What is held, what is refused, retention, access"),
    Spec(6, "evaluation", "Evaluation",
         "pack/06_evaluation",
         "How anyone will know whether it worked"),
    Spec(7, "security-and-deployment", "Security and deployment",
         "pack/07_security",
         "Threats, controls, environments, continuity"),
    Spec(8, "implementation", "Implementation",
         "pack/08_implementation",
         "Phases, what the client must supply, build versus buy, the price band"),
    Spec(9, "testing-and-acceptance", "Testing and acceptance",
         "pack/09_testing",
         "How it is tested and what the client signs off"),
    Spec(10, "operations", "Operations and documentation",
         "pack/10_operations",
         "Who runs it afterwards, what is watched, and the handover"),
)

BY_SLUG: dict[str, Spec] = {spec.slug: spec for spec in PACK}


@dataclass
class GeneratedDoc:
    spec: Spec
    summary: str
    markdown: str
    unknowns: list[str]
    model: str
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def build_evidence(
    *,
    transcript: str,
    requirements: Any = None,
    fit_score: float | None = None,
    effort: Any = None,
    price: Any = None,
    prd: str | None = None,
    discovery: dict[str, Any] | None = None,
    lead: dict[str, Any] | None = None,
) -> str:
    """Everything the pack is allowed to know, as one block of text.

    Assembled once and given to all ten prompts, so the documents cannot
    disagree with each other about what the lead said.
    """
    parts: list[str] = []

    if lead:
        known = ", ".join(f"{k}: {v}" for k, v in lead.items() if v)
        parts.append(f"## The lead\n\n{known or 'Nothing was captured beyond the interview itself.'}")

    parts.append(f"## Interview transcript\n\n{transcript.strip()}")

    if discovery:
        coverage = discovery.get("coverage") or {}
        findings = discovery.get("findings") or []
        playback = discovery.get("playback")

        lines = ["## What the interviewer established, and how"]
        if coverage:
            lines.append(
                "Stage coverage (blank means never covered; `inferred` means the "
                "interviewer worked it out rather than being told):\n\n```json\n"
                + json.dumps(coverage, indent=2) + "\n```"
            )
        for finding in findings:
            quote = finding.get("quote")
            lines.append(
                f"- **{finding.get('stage')}** ({finding.get('confidence')}): "
                f"{finding.get('finding')}"
                + (f'\n  - In their words: "{quote}"' if quote else "")
            )
        if playback:
            confirmed = playback.get("confirmed")
            lines.append(
                f"\nScope played back to them, "
                f"{'confirmed by them' if confirmed else 'NOT confirmed -- the call ended first'}:\n\n"
                "```json\n" + json.dumps(playback, indent=2) + "\n```"
            )
        parts.append("\n".join(lines))

    if requirements is not None:
        parts.append("## Requirements extracted by the pipeline\n\n```json\n"
                     + _dump(requirements) + "\n```")
    if fit_score is not None:
        parts.append(f"## Fit score\n\n{fit_score} (0-1, against an AI/backend wheelhouse)")
    if effort is not None:
        parts.append("## Effort estimate\n\n```json\n" + _dump(effort) + "\n```")
    if price is not None:
        parts.append("## Price band (reviewed by a human before it is issued)\n\n```json\n"
                     + _dump(price) + "\n```")
    if prd:
        parts.append("## The PRD the pipeline already produced\n\n" + prd)

    return "\n\n---\n\n".join(parts)


def build_pack(
    evidence: str,
    *,
    only: list[str] | None = None,
    max_workers: int = 3,
    llm: LLM | None = None,
) -> list[GeneratedDoc]:
    """Write the pack. One model call per document, several at a time.

    Never raises: a document that fails comes back with ``error`` set and an
    explanation in its body, because nine documents and one honest gap is worth
    more to an operator than an exception.
    """
    model = llm or get_llm()
    specs = [s for s in PACK if only is None or s.slug in only]

    with observe("build_pack", input={"documents": len(specs), "evidence_chars": len(evidence)}) as span:
        # Bounded: ten concurrent long generations is a good way to be rate
        # limited, and the pack is not waiting on anyone.
        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            docs = list(pool.map(lambda spec: _write(spec, evidence, model), specs))

        record_output(span, {
            "written": sum(1 for d in docs if d.ok),
            "failed": [d.spec.slug for d in docs if not d.ok],
        })

    return docs


# A currency figure, a day rate, or a ballpark. Document 8 carries the reviewed
# band and nothing else may quote a number -- the whole product rests on a human
# signing off the price before a lead sees one.
_MONEY = re.compile(r"(?:USD|EUR|GBP|\$|£|€)\s?[\d,]{3,}|\bday rate\b|\bper day\b(?=[^|]*?(?:USD|\$|rate))", re.I)


def check_house_rules(doc: GeneratedDoc) -> list[str]:
    """Cheap checks on a written document. Warnings, not rejections.

    A model that quotes a price in the wrong document has broken the one rule
    with commercial consequences, and an operator should hear about it before
    the pack reaches anyone.
    """
    warnings: list[str] = []
    if doc.spec.number != 8 and _MONEY.search(doc.markdown):
        warnings.append("quotes a figure, and only document 8 may")
    if doc.markdown.lstrip().startswith("# "):
        warnings.append("starts with a top-level heading; the pack supplies the title")
    if len(doc.markdown.split()) < 120:
        warnings.append("is very short -- check the evidence was enough to write from")
    return warnings


def _write(spec: Spec, evidence: str, model: LLM) -> GeneratedDoc:
    try:
        doc: ArtifactDoc = model.structured(
            prompt_name=spec.prompt,
            user=(
                f"Write document {spec.number} of 10: **{spec.title}** — {spec.purpose}.\n\n"
                f"Everything you are allowed to know is below. Do not invent anything "
                f"that is not here; where you must reason beyond it, say so in the "
                f"document.\n\n{evidence}"
            ),
            schema=ArtifactDoc,
            context={"spec": spec, "evidence": evidence},
        )
    except Exception as exc:
        logger.exception("pack: %s failed", spec.slug)
        return GeneratedDoc(
            spec=spec,
            summary="This document could not be generated.",
            markdown=(
                f"_This document could not be generated ({type(exc).__name__}). "
                "The rest of the pack is unaffected; regenerate it from the "
                "operator queue._"
            ),
            unknowns=[],
            model=getattr(model, "name", "unknown"),
            error=f"{type(exc).__name__}: {exc}",
        )

    written = GeneratedDoc(
        spec=spec,
        summary=doc.summary.strip(),
        markdown=doc.markdown.strip(),
        unknowns=[u.strip() for u in doc.unknowns if u.strip()],
        model=getattr(model, "name", "unknown"),
    )

    for warning in check_house_rules(written):
        logger.warning("pack: %s %s", spec.slug, warning)

    return written


def _dump(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return json.dumps(value, indent=2, default=str)
