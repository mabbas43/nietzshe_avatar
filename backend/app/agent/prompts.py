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
