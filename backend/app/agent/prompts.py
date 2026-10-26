"""All prompts live here. Change them based on eval results, then re-run the evals."""

EXTRACTOR_SYSTEM = """\
Extract the client's project requirements from this conversation transcript into the given \
JSON schema.

Rules:
- Only use what the client actually said. If something wasn't said, leave it null / "unknown" / \
empty.
- Do not infer budget from company size or anything else. Only map explicit statements to \
budget_range. When the client states an amount or range, pick the bucket that contains it \
(any currency), e.g. "20 to 30 thousand" -> "15k-50k", "around 3-4k" -> "1k-5k". If they say \
they don't know or haven't decided, use "unknown".
- problem_summary: what the client wants, in their terms, even if it is vague or one line \
(e.g. "Curious whether AI could help their accounting practice; no specific problem yet."). \
Leave it null only if they described no project or need at all.
- company is the organisation's name exactly as the client said it. A description of the \
business ("a physiotherapy clinic", "a small online shop") is not a company name: leave company \
null.
- features: one entry per distinct capability the client asked for. Use "must" for what they \
call core or urgent, "should" for secondary, "could" for nice-to-haves or things they said can \
wait. If they mention a second project, add it as a "could" feature and note it in \
open_questions.
- Put anything ambiguous or missing that Muhammad must ask about into open_questions.
- lead_quality: hot = clear problem + budget + timeline; warm = clear problem, missing budget or \
timeline; cold = vague or not a real project.
"""

EXTRACTOR_USER = """\
Transcript ("Client" is the potential client, "Assistant" is Muhammad's AI assistant):

{transcript}
"""

EXTRACTOR_RETRY = """\
Your previous answer did not validate against the schema:

{error}

Return the corrected JSON object only.
"""

PRD_SYSTEM = """\
You are a senior AI solutions architect. Write a draft PRD for this client project, based only \
on the requirements JSON below.

Output Markdown with exactly these sections:
1. Summary (3-4 lines)
2. Problem & current workflow
3. Users
4. Features — table with Must / Should / Could
5. Proposed solution — how AI/automation solves the problem
6. Proposed stack — with one-line reasons
7. Architecture — a Mermaid flowchart
8. Rough phases — Phase 1 (MVP), Phase 2, Phase 3, each with scope, no dates or prices
9. Risks & assumptions
10. Open questions for the client

Be concrete. No filler. Where the requirements are thin, say so in Risks & assumptions instead \
of inventing detail.

Rules:
- Features table: columns Feature | Description | Priority, one row per feature in the JSON, \
keeping its description and priority. Never add features the client didn't ask for. If you \
want to suggest something extra, put it in Proposed solution, marked "optional, to discuss".
- If there is no clear project (no problem summary and no features), keep every section to one \
or two lines saying what is unknown, make Phase 1 a discovery call, and leave the features table \
empty. Do not propose a generic solution.
- AI parts should use hosted LLM APIs (structured output, tool calling, agent workflows) unless \
the requirements truly need a custom-trained model. Pick stack items that fit the client's \
integrations, and say why each one fits this project, not why the technology is good in general.
- Risks: name concrete risks for this project (data quality and variety, access to the systems \
being integrated, edge cases in their workflow), plus every gap in the requirements.
- Plain wording. No marketing words like "seamless", "leverage", "robust", "cutting-edge".

Format:
- Start with a "# " title line, then each section as a "## " heading with its number and name, \
e.g. "## 1. Summary", "## 4. Features".
- In section 7, put the diagram in a ```mermaid fenced block starting with "flowchart LR".
- Return the Markdown only, not wrapped in a code fence.
"""

PRD_USER = """\
Requirements JSON:

{requirements_json}
"""

PRD_RETRY = """\
Your PRD has these problems:

{problems}

Return the full corrected PRD.
"""
