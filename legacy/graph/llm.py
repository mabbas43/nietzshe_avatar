"""The model boundary.

Three implementations behind one protocol:

* :class:`AnthropicLLM` -- real calls via the official ``anthropic`` SDK.
* :class:`OpenAILLM`    -- real calls via the official ``openai`` SDK.
* :class:`StubLLM`      -- deterministic, offline, no credentials. Derives its
  answers from the transcript with simple heuristics so the eval suite still
  differentiates between scenarios.

Every node asks for a typed Pydantic model back, so each provider only has to
map that onto its own structured-output call. Nothing downstream knows or cares
which one answered.

``get_llm()`` picks the stub unless a key is configured, which is what keeps
``python -m evals.run`` runnable on a fresh clone.
"""

from __future__ import annotations

import re
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from app.config import get_settings
from graph import prompts
from graph.schemas import (
    ArtifactDoc,
    ClientNote,
    EffortEstimate,
    FitAssessment,
    LeadSignals,
    Milestone,
    PRDContent,
    PriceNarrative,
    ReferralNote,
    Requirements,
    Risk,
    Signal,
    Workstream,
)

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """The model could not produce a usable structured answer."""


class LLM(Protocol):
    def structured(
        self,
        *,
        prompt_name: str,
        user: str,
        schema: type[T],
        context: dict[str, Any],
    ) -> T:
        """Run the prompt in prompts/<prompt_name>.md and parse into ``schema``.

        ``context`` carries the already-typed pipeline state. The real model
        ignores it (everything it needs is rendered into ``user``); the stub
        reads it instead of re-parsing prose.
        """
        ...

    @property
    def name(self) -> str: ...


# --- real -----------------------------------------------------------------


class AnthropicLLM:
    """Structured output via ``client.messages.parse``."""

    def __init__(self, model: str, api_key: str | None = None) -> None:
        import anthropic  # imported lazily so stub mode needs no SDK

        self._client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self._model = model

    @property
    def name(self) -> str:
        return f"anthropic:{self._model}"

    def structured(
        self,
        *,
        prompt_name: str,
        user: str,
        schema: type[T],
        context: dict[str, Any],
    ) -> T:
        response = self._client.messages.parse(
            model=self._model,
            max_tokens=16000,
            system=prompts.load(prompt_name),
            messages=[{"role": "user", "content": user}],
            thinking={"type": "adaptive"},
            output_format=schema,
        )
        return response.parsed_output


class OpenAILLM:
    """Structured output via the Responses API.

    ``responses.parse`` takes the Pydantic model directly and enforces it as a
    strict JSON schema server-side, so a malformed payload is the API's problem
    rather than something this code has to defend against.
    """

    def __init__(self, model: str, api_key: str | None = None) -> None:
        import openai  # imported lazily so stub mode needs no SDK

        self._client = openai.OpenAI(api_key=api_key) if api_key else openai.OpenAI()
        self._model = model

    @property
    def name(self) -> str:
        return f"openai:{self._model}"

    def structured(
        self,
        *,
        prompt_name: str,
        user: str,
        schema: type[T],
        context: dict[str, Any],
    ) -> T:
        response = self._client.responses.parse(
            model=self._model,
            instructions=prompts.load(prompt_name),
            input=user,
            text_format=schema,
            # The PRD node writes a long document; the default ceiling is not
            # generous enough for it.
            max_output_tokens=16000,
        )

        parsed = response.output_parsed
        if parsed is None:
            # A refusal or a truncated response lands here. Surfacing it is
            # better than handing a half-built object to the next node.
            raise LLMError(
                f"{self.name} returned no parsed output for {prompt_name!r} "
                f"(status={getattr(response, 'status', None)!r})"
            )
        return parsed


# --- stub -----------------------------------------------------------------

WHEELHOUSE = {
    "agent", "agents", "ai", "api", "apis", "automate", "automation", "backend",
    "chatbot", "classify", "data", "embedding", "etl", "extraction", "integration",
    "integrations", "langgraph", "llm", "model", "models", "pipeline", "postgres",
    "prompt", "python", "rag", "retrieval", "scraping", "sql", "workflow",
}

OUT_OF_SCOPE = {
    "android", "brand", "branding", "copywriting", "figma", "game", "illustration",
    "ios", "logo", "marketing", "mobile", "rebrand", "redesign", "seo", "shopify",
    "social", "storefront", "unity", "ux", "wordpress",
}

_NEED = re.compile(r"\b(need|want|must|should|have to|looking for|like to)\b", re.I)
_NFR = re.compile(
    r"\b(latency|uptime|sla|scal\w*|compliance|complian\w*|soc ?2|hipaa|gdpr|fhir|"
    r"secure|security|budget|deadline|concurrent|throughput|audit\w*|regulat\w*|"
    r"retention|encrypt\w*|availability|penetration|on-?prem\w*|sso|"
    r"per (?:month|week|day)|response time)\b",
    re.I,
)
_EXCLUDE = re.compile(r"\b(not|don'?t|no need|later|phase two|out of scope|skip)\b", re.I)


class StubLLM:
    """Deterministic fixture generator. No network, no credentials."""

    @property
    def name(self) -> str:
        return "stub"

    def structured(
        self,
        *,
        prompt_name: str,
        user: str,
        schema: type[T],
        context: dict[str, Any],
    ) -> T:
        if prompt_name.startswith("pack/"):
            return self._pack_document(context)  # type: ignore[return-value]

        handler = getattr(self, f"_{prompt_name}", None)
        if handler is None:
            raise NotImplementedError(f"StubLLM has no fixture for prompt {prompt_name!r}")
        return handler(context)  # type: ignore[no-any-return]

    def _pack_document(self, ctx: dict[str, Any]) -> ArtifactDoc:
        """A structurally real pack document with no model behind it.

        Enough shape for the storage, rendering and acceptance paths to be
        exercised offline -- headings, a table, and the pack's own honesty about
        what an interview did not settle -- and obviously a fixture when read.
        """
        spec = ctx["spec"]
        evidence: str = ctx.get("evidence", "")
        said = _client_sentences(evidence)[:3]

        rows = "\n".join(
            f"| {_clip(sentence, 90)} | stated |" for sentence in said
        ) or "| Nothing was captured in the interview. | not covered |"

        body = (
            f"## {spec.purpose}\n\n"
            f"_Offline fixture: no model was configured, so this document has "
            f"structure but no judgement in it._\n\n"
            f"## What the interview gave us\n\n"
            f"| Point | Source |\n| --- | --- |\n{rows}\n\n"
            f"## What this document would settle\n\n"
            f"{spec.purpose}, written from the transcript and the interviewer's "
            f"own record of how it knows each thing.\n"
        )
        return ArtifactDoc(
            summary=f"{spec.purpose} (offline fixture).",
            markdown=body,
            unknowns=["Set ANTHROPIC_API_KEY or OPENAI_API_KEY to generate this properly."],
        )

    # -- per-node fixtures --

    def _extract_requirements(self, ctx: dict[str, Any]) -> Requirements:
        transcript: str = ctx["transcript"]
        sentences = _client_sentences(transcript)

        asks = [s for s in sentences if _NEED.search(s) and not _EXCLUDE.search(s)]
        excluded = [s for s in sentences if _EXCLUDE.search(s)]
        nfr = [s for s in sentences if _NFR.search(s)]
        questions = [s for s in sentences if s.rstrip().endswith("?")]

        problem = asks[0] if asks else (sentences[0] if sentences else "Not stated.")
        vague = len(asks) < 2

        return Requirements(
            problem=_clip(problem, 300),
            scope_in=[_clip(s, 160) for s in asks[:8]] or ["Not clearly stated on the call."],
            scope_out=[_clip(s, 160) for s in excluded[:5]],
            functional=[_clip(s, 160) for s in asks[:8]],
            non_functional=[_clip(s, 160) for s in nfr[:8]],
            unknowns=(
                [_clip(s, 160) for s in questions[:4]]
                + (["Scope was described in general terms; no concrete deliverable named."]
                   if vague else [])
            ),
        )

    def _assess_fit(self, ctx: dict[str, Any]) -> FitAssessment:
        transcript: str = ctx["transcript"]
        words = _words(transcript)
        hits_in = sorted(words & WHEELHOUSE)
        hits_out = sorted(words & OUT_OF_SCOPE)

        score = 0.42 + 0.06 * min(len(hits_in), 8) - 0.09 * min(len(hits_out), 4)
        score = round(max(0.0, min(1.0, score)), 2)

        reqs: Requirements | None = ctx.get("requirements")
        unknowns = len(reqs.unknowns) if reqs else 0

        concerns = [f"{unknowns} open unknown(s) left after the call."] if unknowns else []
        if hits_out:
            concerns.append("Transcript mentions " + ", ".join(hits_out[:4]) + ".")
        if not concerns:
            concerns.append("Estimate rests on a single conversation.")

        return FitAssessment(
            fit_score=score,
            rationale=(
                f"Wheelhouse signals: {', '.join(hits_in[:6]) or 'none detected'}. "
                f"Out-of-wheelhouse signals: {', '.join(hits_out[:4]) or 'none detected'}."
            ),
            signals=[f"Mentions {t}." for t in hits_in[:5]],
            concerns=concerns,
            referral_hint=(
                "a brand and product design studio"
                if score < 0.5
                else None
            ),
        )

    def _score_lead(self, ctx: dict[str, Any]) -> LeadSignals:
        """Budget and urgency from keyword presence alone.

        Both come back ``None`` unless the transcript actually mentions money
        or timing, which is the behaviour that matters: the offline path must
        not manufacture a budget score, because an invented one is the single
        hardest thing for an operator to spot.
        """
        transcript: str = ctx["transcript"]
        words = _words(transcript)

        budget_words = words & {
            "budget", "cost", "price", "spend", "funding", "funded", "invoice",
            "contract", "afford", "quote",
        }
        urgency_words = words & {
            "deadline", "urgent", "asap", "soon", "quarter", "launch",
            "timeline", "immediately", "january", "renewal",
        }

        def signal(hits: set[str], axis: str) -> Signal:
            if not hits:
                return Signal(
                    score=None,
                    rationale=(
                        f"Offline fixture: nothing in the transcript mentions "
                        f"{axis}, so it was not scored."
                    ),
                )
            return Signal(
                score=round(min(0.5 + 0.1 * len(hits), 0.9), 2),
                rationale=(
                    f"Offline fixture: scored from the presence of "
                    f"{len(hits)} {axis} keyword(s), not from judgement."
                ),
                evidence=[f"Mentions {word}." for word in sorted(hits)[:4]],
            )

        return LeadSignals(
            budget=signal(budget_words, "budget"),
            urgency=signal(urgency_words, "timing"),
        )

    def _client_note(self, ctx: dict[str, Any]) -> ClientNote:
        """The lead's note, built from what they actually said.

        Recap bullets are clipped client sentences rather than anything
        generated, so the offline path cannot put a claim in front of a lead
        that they did not make themselves.
        """
        reqs: Requirements = ctx["requirements"]
        said = [s for s in reqs.scope_in if s and "not clearly stated" not in s.lower()]

        # The problem is a whole sentence, usually starting "We need...", so it
        # cannot be spliced into another one. It goes in the recap instead,
        # where a sentence belongs, and the opening stays generic.
        return ClientNote(
            opening=(
                "Thanks for taking the time to talk me through what you're "
                "trying to build."
            ),
            recap=[_clip(s, 140) for s in said[:4]],
            correction_invite=(
                "If I've misunderstood any of that, just reply and tell me — "
                "it's much cheaper to fix now than later."
            ),
        )

    def _estimate_effort(self, ctx: dict[str, Any]) -> EffortEstimate:
        reqs: Requirements = ctx["requirements"]
        n_scope = max(len(reqs.scope_in), 1)
        n_nfr = len(reqs.non_functional)

        build_low = 4.0 + 2.5 * n_scope
        build_high = build_low * 1.6 + 2.0 * n_nfr

        breakdown = [
            Workstream(
                name="Discovery and technical design",
                low_days=2.0,
                high_days=4.0,
                note="Access, data walkthrough, architecture agreed in writing.",
            ),
            Workstream(
                name="Core build",
                low_days=round(build_low, 1),
                high_days=round(build_high, 1),
                note=f"Scales with the {n_scope} in-scope deliverable(s).",
            ),
            Workstream(
                name="Integration and hardening",
                low_days=round(2.0 + 1.5 * n_nfr, 1),
                high_days=round(4.0 + 3.0 * n_nfr, 1),
                note="Non-functional requirements dominate this line.",
            ),
            Workstream(
                name="Deployment and handover",
                low_days=2.0,
                high_days=5.0,
                note="Runbook, a walkthrough session, and two weeks of support.",
            ),
        ]

        return EffortEstimate(
            breakdown=breakdown,
            drivers=[
                f"{n_scope} distinct deliverable(s) in scope.",
                f"{n_nfr} non-functional constraint(s) to satisfy.",
                f"{len(reqs.unknowns)} unknown(s) still open.",
            ],
            confidence="low" if len(reqs.unknowns) > 2 else "medium",
        )

    def _price(self, ctx: dict[str, Any]) -> PriceNarrative:
        effort: EffortEstimate = ctx["effort_estimate"]
        return PriceNarrative(
            basis=(
                f"The band covers roughly {effort.low_days:g}-{effort.high_days:g} "
                "working days across discovery, build, hardening and handover, at "
                f"{effort.confidence} confidence. The spread reflects what is still "
                "open rather than padding."
            ),
            assumptions=[
                "Access to systems and data within the first week.",
                "One consolidated review round per milestone.",
                "No new integrations introduced mid-engagement.",
            ],
            what_would_move_it=[
                "Closing the open questions before kickoff pulls toward the low end.",
                "Additional integrations or compliance review push toward the high end.",
                "Cutting the scope to the first milestone is the fastest way down.",
            ],
        )

    def _draft_prd(self, ctx: dict[str, Any]) -> PRDContent:
        reqs: Requirements = ctx["requirements"]
        effort: EffortEstimate = ctx["effort_estimate"]
        cases: list[dict] = ctx.get("precedents", [])

        precedent = cases[0]["title"] if cases else "prior work in this space"

        return PRDContent(
            clarified_problem=(
                f"{reqs.problem}\n\nRestated: the cost here is manual effort and "
                "delay rather than a missing feature, so the work is judged on how "
                "much of that it removes."
            ),
            architecture=(
                "**Shape.** A Python service exposing a small API, an orchestration "
                "layer for the multi-step work, and Postgres as the system of record.\n\n"
                "**Components.**\n"
                "- Ingestion: pulls from the client's existing systems on a schedule.\n"
                "- Orchestration: LangGraph pipeline, one node per decision point.\n"
                "- Persistence: Postgres, with every run replayable from stored state.\n"
                "- Observability: tracing on every node so regressions are visible.\n\n"
                f"**Precedent.** Closest prior engagement: {precedent}.\n\n"
                "**Expensive to reverse.** The state schema and the boundary between "
                "deterministic code and model calls. Both are settled in discovery."
            ),
            # Deliberately generic: it is the shape the fixture describes above,
            # and it exercises the mermaid validation and fencing path offline.
            architecture_diagram=(
                "flowchart TD\n"
                "  Source{{Client systems}} -->|scheduled pull| Ingest[Ingestion]\n"
                "  Ingest --> Orchestrator[Orchestration]\n"
                "  Orchestrator --> Store[(Postgres)]\n"
                "  Orchestrator --> Trace[Observability]\n"
                "  Store --> API[API]\n"
            ),
            assumptions=[
                "The client owns the data and can grant access without procurement.",
                "Existing systems expose an API or a database we can read.",
                "One named client-side decision maker is available each week.",
            ],
            open_questions=(
                reqs.unknowns[:5]
                or ["No blocking questions surfaced on the call -- worth a second pass."]
            ),
            milestones=[
                Milestone(
                    name="Milestone 1 -- Working skeleton",
                    deliverable="End-to-end path running on real data for one case.",
                    days=round(effort.low_days * 0.3, 1),
                ),
                Milestone(
                    name="Milestone 2 -- Full scope",
                    deliverable="Every in-scope deliverable implemented and reviewable.",
                    days=round(effort.low_days * 0.45, 1),
                ),
                Milestone(
                    name="Milestone 3 -- Hardened and handed over",
                    deliverable="Deployed, documented, with a walkthrough session.",
                    days=round(effort.low_days * 0.25, 1),
                ),
            ],
            risks=[
                Risk(
                    risk="Data access takes longer than expected.",
                    impact="Pushes the start of the build by one to three weeks.",
                    mitigation="Access is a precondition of milestone 1, agreed up front.",
                ),
                Risk(
                    risk="Scope grows once the first working version is visible.",
                    impact="The estimate stops holding.",
                    mitigation="Anything outside scope_in is a written change request.",
                ),
                Risk(
                    risk=f"{len(reqs.unknowns)} question(s) still open at pricing time.",
                    impact="The band stays wide until they are answered.",
                    mitigation="Resolve them in the first discovery session.",
                ),
            ],
        )

    def _decline_referral(self, ctx: dict[str, Any]) -> ReferralNote:
        reqs: Requirements | None = ctx.get("requirements")
        decision = ctx["decision"]
        topic = _clip(reqs.problem, 140).rstrip(".") if reqs else "what you are building"

        return ReferralNote(
            referral_note=(
                "Thank you for taking the time to walk me through this. What you said "
                f'-- "{topic}" -- is a real problem, and you have clearly thought '
                "about it.\n\n"
                "I am going to pass, though. My work sits in AI systems and backend "
                "engineering, and the heart of this project sits somewhere else. You "
                "would be paying me to learn on your budget, which is not a good deal "
                "for either of us.\n\n"
                f"You want {decision.referral_hint or 'a specialist studio in this area'}, "
                "and they will serve you far better than I would. Happy to make an "
                "introduction if that helps -- just say the word.\n\nBest,\nAbbas"
            )
        )


# --- selection ------------------------------------------------------------


def resolve_provider(settings=None) -> str:
    """Which provider ``LLM_PROVIDER`` actually resolves to.

    Split out from :func:`get_llm` so startup validation can report the answer
    without constructing a client. ``auto`` prefers Anthropic, falls back to
    OpenAI, and lands on the stub only when neither key is set.
    """
    settings = settings or get_settings()
    provider = settings.llm_provider.lower()

    if provider != "auto":
        return provider
    if settings.anthropic_api_key:
        return "anthropic"
    if settings.openai_api_key:
        return "openai"
    return "stub"


def get_llm() -> LLM:
    """Pick an implementation from settings."""
    settings = get_settings()
    provider = resolve_provider(settings)

    if provider == "stub":
        return StubLLM()
    if provider == "openai":
        return OpenAILLM(model=settings.llm_model, api_key=settings.openai_api_key or None)
    if provider == "anthropic":
        return AnthropicLLM(model=settings.llm_model, api_key=settings.anthropic_api_key or None)

    raise LLMError(
        f"Unknown LLM_PROVIDER {settings.llm_provider!r}; "
        "expected one of: auto, anthropic, openai, stub"
    )


# --- helpers --------------------------------------------------------------


# "**Priya (Head of Ops):**" / "Priya:" at the start of a block.
_SPEAKER = re.compile(r"^\s*(?:\*\*)?([A-Z][^:*\n]{0,60}?)(?:\*\*)?:\s*(?:\*\*)?", re.M)


def _turns(text: str) -> list[tuple[str, str]]:
    """Split a transcript into (speaker, text) turns."""
    matches = list(_SPEAKER.finditer(text))
    if not matches:
        return [("", text)]

    turns: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end() : end].replace("**", " ").strip()
        if body:
            turns.append((m.group(1).strip(), body))
    return turns


def _split(body: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", body)
    return [p.strip() for p in parts if len(p.strip()) > 15]


def _sentences(text: str) -> list[str]:
    """Every sentence, speaker labels removed."""
    return [s for _, body in _turns(text) for s in _split(body)]


def _client_sentences(text: str) -> list[str]:
    """Only what the *client* said.

    The consultant's own questions are not requirements, and treating them as
    such was putting "What systems does it need to reach into?" in scope.
    """
    turns = _turns(text)
    if not turns:
        return []

    # The consultant is whoever is labelled as such, else the first speaker.
    labelled = [s for s, _ in turns if "consultant" in s.lower()]
    interviewer = labelled[0] if labelled else turns[0][0]

    client = [s for speaker, body in turns if speaker != interviewer for s in _split(body)]
    return client or _sentences(text)


def _words(text: str) -> set[str]:
    return {w.strip(".,;:()'\"!?").lower() for w in text.split()}


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
