"""Render a stored pack as one self-contained page.

The operator's copy of what the lead would receive: ten documents, the
provenance legend that makes them readable, and the honest header saying how
much of it rests on a conversation of the length it was.

Markdown is rendered in the browser rather than here, so the stored document is
the only copy of the text and the page carries no server-side Markdown
dependency.
"""

from __future__ import annotations

import html
import json
from typing import Any

from db.models import Artifact, Interview, Lead, Proposal

MARKED = "https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js"

STYLE = """
:root {
  --paper:#fbfbf9; --card:#fff; --ink:#1b2220; --body:#3d4744; --mute:#6b7772;
  --hair:#e0e2dd; --hair-soft:#eceeea; --accent:#1f4e6b;
  --stated:#2c6a4f; --inferred:#8f6410; --assumed:#6b7772;
  --code-bg:#f2f3ef; --code-ink:#23302c; color-scheme: light;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --paper:#141917; --card:#1a201e; --ink:#eef1ee; --body:#c4ccc8; --mute:#8d9994;
  --hair:#2b3330; --hair-soft:#222927; --accent:#7fb5d6;
  --stated:#6cc39a; --inferred:#e0aa4b; --assumed:#8d9994;
  --code-bg:#121816; --code-ink:#cfdad5; color-scheme: dark;
} }
:root[data-theme="dark"] {
  --paper:#141917; --card:#1a201e; --ink:#eef1ee; --body:#c4ccc8; --mute:#8d9994;
  --hair:#2b3330; --hair-soft:#222927; --accent:#7fb5d6;
  --stated:#6cc39a; --inferred:#e0aa4b; --assumed:#8d9994;
  --code-bg:#121816; --code-ink:#cfdad5; color-scheme: dark;
}
* { box-sizing: border-box; }
body { margin:0; background:var(--paper); color:var(--body);
  font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
  font-size:15.5px; line-height:1.68; -webkit-font-smoothing:antialiased; }
a { color:var(--accent); }
.wrap { max-width:48rem; margin:0 auto; padding:0 1.5rem 5rem; }
.rail { position:sticky; top:0; z-index:5; background:var(--paper);
  border-bottom:1px solid var(--hair); }
.rail-inner { max-width:48rem; margin:0 auto; padding:.55rem 1.5rem; display:flex; gap:.3rem; }
.rail a { font-family:ui-monospace,Menlo,monospace; font-size:.68rem; padding:.35rem .4rem;
  color:var(--mute); text-decoration:none; border-bottom:2px solid transparent; }
.rail a:hover { color:var(--ink); }
.cover { padding:3rem 0 .5rem; }
.eyebrow { font-family:ui-monospace,Menlo,monospace; font-size:.7rem; letter-spacing:.13em;
  text-transform:uppercase; color:var(--accent); margin:0 0 .8rem; }
h1 { font-family:ui-serif,Georgia,serif; font-weight:500; font-size:clamp(2rem,5vw,2.9rem);
  line-height:1.08; color:var(--ink); margin:0 0 .8rem; letter-spacing:-.015em; }
.lede { font-family:ui-serif,Georgia,serif; font-size:1.12rem; line-height:1.6; margin:0 0 1.8rem; }
.ledger { display:grid; grid-template-columns:repeat(auto-fit,minmax(8rem,1fr));
  border:1px solid var(--hair); border-radius:3px; background:var(--card);
  margin:0 0 1.3rem; padding:0; list-style:none; }
.ledger > li { padding:.9rem 1.05rem; border-right:1px solid var(--hair-soft); }
.ledger > li:last-child { border-right:0; }
.ledger .fig { font-family:ui-serif,Georgia,serif; font-size:1.8rem; line-height:1;
  color:var(--ink); display:block; margin-bottom:.25rem; font-variant-numeric:tabular-nums; }
.ledger .lab { font-family:ui-monospace,Menlo,monospace; font-size:.64rem; letter-spacing:.1em;
  text-transform:uppercase; color:var(--mute); }
.ledger li.is-stated .fig { color:var(--stated); }
.ledger li.is-inferred .fig { color:var(--inferred); }
.legend { font-size:.85rem; color:var(--mute); border-left:2px solid var(--accent);
  padding:.1rem 0 .1rem 1rem; margin:0; }
.legend p { margin:0 0 .5rem; } .legend p:last-child { margin:0; }
.doc { padding-top:2.5rem; scroll-margin-top:3.2rem; }
.doc + .doc { border-top:1px solid var(--hair); margin-top:3rem; }
.doc-num { font-family:ui-monospace,Menlo,monospace; font-size:.72rem; letter-spacing:.12em;
  color:var(--accent); display:block; margin-bottom:.5rem; }
.doc > h2 { font-family:ui-serif,Georgia,serif; font-weight:500;
  font-size:clamp(1.5rem,3.2vw,2rem); line-height:1.14; color:var(--ink); margin:0 0 .4rem; }
.doc .summary { color:var(--mute); margin:0 0 1.5rem; }
.prose > *:first-child { margin-top:0; }
.prose h2 { font-size:1.02rem; font-weight:600; color:var(--ink); margin:2.3rem 0 .8rem;
  padding-top:.8rem; border-top:1px solid var(--hair-soft); }
.prose h3 { font-family:ui-monospace,Menlo,monospace; font-size:.76rem; font-weight:500;
  letter-spacing:.09em; text-transform:uppercase; color:var(--mute); margin:1.7rem 0 .5rem; }
.prose p { margin:0 0 1rem; }
.prose ul,.prose ol { margin:0 0 1.1rem; padding-left:1.15rem; }
.prose li { margin-bottom:.3rem; } .prose li::marker { color:var(--mute); }
.prose strong { color:var(--ink); }
.prose blockquote { margin:0 0 1.2rem; padding:.2rem 0 .2rem 1.1rem;
  border-left:2px solid var(--accent); font-family:ui-serif,Georgia,serif; color:var(--ink); }
.prose code { font-family:ui-monospace,Menlo,monospace; font-size:.85em; background:var(--code-bg);
  color:var(--code-ink); padding:.1em .32em; border-radius:2px; }
.prose pre { background:var(--code-bg); border:1px solid var(--hair-soft); border-radius:3px;
  padding:1rem; overflow-x:auto; margin:0 0 1.3rem; }
.prose pre code { background:none; padding:0; font-size:.76rem; line-height:1.5; white-space:pre; }
.scroller { overflow-x:auto; margin:0 0 1.4rem; }
.prose table { border-collapse:collapse; width:100%; min-width:28rem; font-size:.875rem;
  font-variant-numeric:tabular-nums; }
.prose thead th { text-align:left; font-family:ui-monospace,Menlo,monospace; font-size:.66rem;
  font-weight:500; letter-spacing:.1em; text-transform:uppercase; color:var(--mute);
  border-bottom:1px solid var(--hair); padding:0 .9rem .5rem 0; white-space:nowrap; }
.prose tbody td { border-bottom:1px solid var(--hair-soft); padding:.58rem .9rem .58rem 0;
  vertical-align:top; }
.prose tbody td:first-child { color:var(--ink); }
.chip { display:inline-block; font-family:ui-monospace,Menlo,monospace; font-size:.66rem;
  letter-spacing:.07em; text-transform:uppercase; padding:.14rem .45rem; border-radius:2px;
  white-space:nowrap; border:1px solid; }
.chip.stated { color:var(--stated); border-color:var(--stated); }
.chip.inferred { color:var(--inferred); border-color:var(--inferred); }
.chip.assumed { color:var(--assumed); border-color:var(--hair); }
.chip.unconfirmed { color:var(--inferred); border-color:var(--inferred); font-weight:600; }
.gaps { background:var(--card); border:1px solid var(--hair); border-radius:3px;
  padding:1.1rem 1.3rem; margin:2.5rem 0 0; }
.gaps h2 { font-size:1rem; color:var(--ink); margin:0 0 .6rem; }
.gaps ol { margin:0; padding-left:1.15rem; font-size:.9rem; }
.failed { color:var(--inferred); font-size:.85rem; }
footer.end { margin:3.5rem 0 0; padding:1.5rem 0 0; border-top:1px solid var(--hair);
  font-size:.82rem; color:var(--mute); }
@media print { .rail { display:none; } .doc { break-inside:avoid-page; } }
html { scroll-behavior:smooth; }
"""

SCRIPT = """
marked.setOptions({ gfm: true, breaks: false, headerIds: false, mangle: false });
var PROVENANCE = { stated:1, inferred:1, assumed:1, unconfirmed:1, "not covered":1 };
document.querySelectorAll(".prose[data-md]").forEach(function (node) {
  var src = document.getElementById("md-" + node.dataset.md);
  if (!src) return;
  node.innerHTML = marked.parse(src.textContent.trim());
  node.querySelectorAll("table").forEach(function (t) {
    var w = document.createElement("div"); w.className = "scroller";
    t.parentNode.insertBefore(w, t); w.appendChild(t);
  });
  node.querySelectorAll("td").forEach(function (cell) {
    var word = cell.textContent.trim().toLowerCase();
    if (PROVENANCE[word]) {
      cell.innerHTML = '<span class="chip ' + word.replace(" ", "-") + '">' + word + "</span>";
    }
  });
});
"""


def render(
    *,
    interview: Interview,
    lead: Lead | None,
    proposal: Proposal | None,
    documents: list[Artifact],
) -> str:
    """One HTML page carrying the whole pack."""
    raw: dict[str, Any] = interview.raw_payload or {}
    discovery = raw.get("discovery") or {}
    coverage = discovery.get("coverage") or {}
    findings = discovery.get("findings") or []

    stated = sum(1 for f in findings if f.get("confidence") in {"stated", "estimated"})
    inferred = sum(1 for f in findings if f.get("confidence") == "inferred")

    # Coverage used to be a bare boolean per stage, before the interviewer
    # recorded *how* it knew each one. An old row must not be read as nine
    # stages answered when three of them were guesses, so the findings -- which
    # always carried a confidence -- are the authority when they exist.
    if findings:
        covered = stated
    else:
        covered = sum(
            1 for value in coverage.values()
            if isinstance(value, str) and value not in {"", "inferred", "unconfirmed"}
        )
    unknowns = [u for doc in documents for u in (doc.unknowns or [])]

    who = (lead.company or lead.name or lead.email) if lead else None
    title = f"Scoping pack — {who}" if who else "Scoping pack"
    duration = raw.get("duration_seconds")
    length = f"{int(duration) // 60}:{int(duration) % 60:02d}" if duration else "—"

    ledger = [
        ("is-stated", stated, "stated by them"),
        ("is-inferred", inferred, "inferred"),
        ("", len(unknowns), "questions open"),
        ("", length, "interview length"),
    ]
    ledger_html = "\n".join(
        f'<li class="{cls}"><span class="fig">{html.escape(str(value))}</span>'
        f'<span class="lab">{html.escape(label)}</span></li>'
        for cls, value, label in ledger
    )

    rail = "\n".join(
        f'<a href="#doc-{doc.number:02d}" title="{html.escape(doc.title)}">{doc.number:02d}</a>'
        for doc in documents
    )

    sections = []
    for doc in documents:
        body = (doc.body or "").replace("</script", "<\\/script")
        failed = (
            f'<p class="failed">This document failed to generate: '
            f'{html.escape(doc.error or "")}</p>' if doc.error else ""
        )
        sections.append(
            f'<section class="doc" id="doc-{doc.number:02d}">'
            f'<span class="doc-num">Document {doc.number:02d}</span>'
            f"<h2>{html.escape(doc.title)}</h2>"
            f'<p class="summary">{html.escape(doc.summary or "")}</p>'
            f"{failed}"
            f'<div class="prose" data-md="{doc.number:02d}"></div>'
            f"</section>"
            f'<script type="text/markdown" id="md-{doc.number:02d}">\n{body}\n</script>'
        )

    gaps = ""
    if unknowns:
        items = "\n".join(f"<li>{html.escape(u)}</li>" for u in unknowns[:20])
        gaps = (
            '<section class="gaps"><h2>What this pack could not settle</h2>'
            f"<ol>{items}</ol></section>"
        )

    band = ""
    if proposal and proposal.price_low:
        band = (
            f"<p><strong>Indicative range: {html.escape(proposal.currency or 'USD')} "
            f"{proposal.price_low:,} – {proposal.price_high:,}</strong> over "
            f"{proposal.effort_low_days:.0f}–{proposal.effort_high_days:.0f} working days. "
            "An estimate from one conversation — not an offer, and not issued until "
            "it has been reviewed.</p>"
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>{STYLE}</style>
</head>
<body>
<nav class="rail"><div class="rail-inner">{rail}</div></nav>
<div class="wrap">
  <header class="cover">
    <p class="eyebrow">Scoping pack · generated from interview {html.escape(str(interview.id)[:8])}</p>
    <h1>{html.escape(title)}</h1>
    <p class="lede">Ten documents written from your interview: what we heard, what
    we would build, and — just as important — what a conversation of this length
    could not settle.</p>
    <ul class="ledger">{ledger_html}</ul>
    <div class="legend">
      <p><span class="chip stated">stated</span> you said it &middot;
         <span class="chip inferred">inferred</span> we worked it out &middot;
         <span class="chip assumed">assumed</span> our experience of similar work</p>
      <p>{covered} of {len(coverage) or 9} discovery stages were established from your
      own words; the rest were inferred or never reached. Nothing marked inferred
      or assumed should be built on before it is confirmed.</p>
    </div>
  </header>
  <main>
    {"".join(sections)}
    {gaps}
  </main>
  <footer class="end">
    {band}
    <p>Written by an AI consultant from a recorded interview, and reviewed by a
    human before anything in it is acted on.</p>
  </footer>
</div>
<script src="{MARKED}"></script>
<script>{SCRIPT}</script>
</body>
</html>"""
