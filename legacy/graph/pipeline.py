"""Graph assembly.

    extract_requirements -> assess_fit -> [fit < 0.5] -> decline_referral -> END
                                       \\-> score_lead -> estimate_effort -> price
                                           -> draft_prd -> draft_client_note -> END

``score_lead`` and ``draft_client_note`` sit on the proceed branch only. A lead
we are declining gets a referral note, not a budget score nobody will act on
and not a "thanks, I'll be in touch" for work that is not being taken.
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from graph.nodes import (
    FIT_THRESHOLD,
    assess_fit,
    decline_referral,
    draft_client_note,
    draft_prd,
    estimate_effort,
    extract_requirements,
    price,
    route_on_fit,
    score_lead,
)
from graph.state import PipelineState
from graph.tracing import trace_run


def build_graph() -> StateGraph:
    """Wire the nodes. Returns the uncompiled graph so callers can add checkpointers."""
    builder = StateGraph(PipelineState)

    builder.add_node("extract_requirements", extract_requirements)
    builder.add_node("assess_fit", assess_fit)
    builder.add_node("score_lead", score_lead)
    builder.add_node("estimate_effort", estimate_effort)
    builder.add_node("price", price)
    builder.add_node("draft_prd", draft_prd)
    builder.add_node("draft_client_note", draft_client_note)
    builder.add_node("decline_referral", decline_referral)

    builder.add_edge(START, "extract_requirements")
    builder.add_edge("extract_requirements", "assess_fit")

    # The one conditional edge: below the threshold we pass politely and stop.
    builder.add_conditional_edges(
        "assess_fit",
        route_on_fit,
        {"score_lead": "score_lead", "decline_referral": "decline_referral"},
    )

    builder.add_edge("score_lead", "estimate_effort")
    builder.add_edge("estimate_effort", "price")
    builder.add_edge("price", "draft_prd")
    builder.add_edge("draft_prd", "draft_client_note")
    builder.add_edge("draft_client_note", END)
    builder.add_edge("decline_referral", END)

    return builder


def compile_graph():
    return build_graph().compile()


def run(transcript: str, *, metadata: dict[str, Any] | None = None) -> PipelineState:
    """Run one transcript through the pipeline, traced end to end."""
    app = compile_graph()

    with trace_run(
        "digital-twin-agent",
        input={"transcript_chars": len(transcript)},
        metadata={"fit_threshold": FIT_THRESHOLD, **(metadata or {})},
    ) as span:
        result: PipelineState = app.invoke({"transcript": transcript})

        if span is not None:
            decision = result.get("decision")
            span.update(
                output={
                    "status": decision.status if decision else None,
                    "fit_score": result.get("fit_score"),
                    "has_prd": bool(result.get("prd")),
                }
            )

    return result
