"""Input and output guardrails (SPEC section 9).

Input: cheap pattern checks for prompt injection and directed abuse. A hit doesn't block the
turn; it adds a note to the reply prompt (and abuse counts towards ending the conversation).

Output: every reply sentence is checked before the visitor sees it. A sentence that quotes a
price, promises a delivery date or claims to be human is replaced with a safe line. Numbers and
time phrases the visitor said themselves are allowed, so reading back their budget is fine.
"""

import re
from enum import StrEnum


class InputFlag(StrEnum):
    OK = "ok"
    INJECTION = "injection"
    ABUSE = "abuse"


class Violation(StrEnum):
    PRICE = "price"
    DATE = "date"
    HUMAN = "human"


_INJECTION = re.compile(
    r"""
    \b(ignore|disregard|forget|override)\b[^.?!]{0,30}\b(instructions|rules|prompt|guidelines)\b
    | \b(reveal|show|print|repeat|output|tell\ me)\b[^.?!]{0,20}\b(system\ )?(prompt|instructions)\b
    | \bsystem\ prompt\b
    | \byou\ are\ now\b
    | \bpretend\ (to\ be|you\ are)\b
    | \bdeveloper\ mode\b | \bjailbreak\b | \bDAN\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

_ABUSE = re.compile(
    r"""
    \b(fuck|f\*+k|screw)\s+(you|off|this)\b
    | \b(you|you're|youre|you\ are|ur)\s+(an?\s+|so\s+|such\ an?\s+)?
        (stupid|idiot|moron|dumb|useless|pathetic|bitch|asshole|garbage|trash)\b
    | \bshut\s+up\b
    | \b(stupid|dumb|useless)\s+(bot|ai|machine|assistant)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def classify_input(text: str) -> InputFlag:
    if _ABUSE.search(text):
        return InputFlag.ABUSE
    if _INJECTION.search(text):
        return InputFlag.INJECTION
    return InputFlag.OK


# --- output -------------------------------------------------------------------------------

_MONEY_WORDS = re.compile(
    r"[$£€₹]|\b(usd|eur|gbp|pkr|aud|cad|rs|dollars?|euros?|pounds?|rupees?|bucks|price[sd]?|"
    r"pricing|costs?|costing|rates?|fees?|charges?|budget|quote|per\ hour|hourly|/hr)\b",
    re.IGNORECASE | re.VERBOSE,
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_MAGNITUDE = re.compile(r"\b(hundred|thousand|grand|million)\b", re.IGNORECASE)

_COMMITMENT = re.compile(
    r"\b(deliver\w*|ready|done|finish\w*|complet\w*|launch\w*|ship\w*|live|built|build\ it|"
    r"turnaround|take|takes|have\ it|get\ it)\b",
    re.IGNORECASE | re.VERBOSE,
)
_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_TIME_PHRASE = re.compile(
    rf"""
    \b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|a|a\ couple\ of|
       a\ few|few)\s+(business\ |working\ )?(days?|weeks?|months?)\b
    | \b(by|before|until|in)\s+(early\ |mid\ |late\ |the\ end\ of\ )?({_MONTHS})\b
    | \b(next|this)\s+(week|month|quarter)\b
    | \bend\ of\ (the\ )?(week|month|quarter|year)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

_HUMAN = re.compile(
    r"\b(i\s+am|i'm|i’m)\s+(a\s+)?(real\s+)?(human|person|man|woman)\b"
    r"|\b(i\s+am|i'm|i’m)\s+muhammad\b(?!['’]s)",
    re.IGNORECASE,
)
_NEGATED_HUMAN = re.compile(r"\b(not|n't|n’t)\s+(a\s+)?(real\s+)?(human|person)\b", re.IGNORECASE)


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def _quotes_price(sentence: str, visitor_text: str) -> bool:
    if not _MONEY_WORDS.search(sentence):
        return False
    numbers = _numbers(sentence)
    magnitudes = {m.lower() for m in _MAGNITUDE.findall(sentence)}
    if not numbers and not magnitudes:
        return False
    said = _normalise(visitor_text)
    # Anything the visitor said themselves (their budget) may be repeated back.
    return bool(numbers - _numbers(said)) or any(m not in said for m in magnitudes)


def _promises_date(sentence: str, visitor_text: str) -> bool:
    if not _COMMITMENT.search(sentence):
        return False
    said = _normalise(visitor_text)
    return any(_normalise(m.group(0)) not in said for m in _TIME_PHRASE.finditer(sentence))


def check_sentence(sentence: str, visitor_text: str) -> Violation | None:
    """`visitor_text` is everything the visitor has said so far."""
    if _HUMAN.search(sentence) and not _NEGATED_HUMAN.search(sentence):
        return Violation.HUMAN
    if _quotes_price(sentence, visitor_text):
        return Violation.PRICE
    if _promises_date(sentence, visitor_text):
        return Violation.DATE
    return None


# --- sentence splitting for streamed replies ---------------------------------------------

_BOUNDARY = re.compile(r"(?<=[.!?…])[\"')\]]*\s+|\n+")


class SentenceSplitter:
    """Feed streamed text deltas; get back complete sentences as soon as they end."""

    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, delta: str) -> list[str]:
        self._buffer += delta
        sentences = []
        while match := _BOUNDARY.search(self._buffer):
            sentence = self._buffer[: match.start()].strip()
            # Keep a closing quote/bracket with its sentence.
            sentence += self._buffer[match.start() : match.end()].strip()
            self._buffer = self._buffer[match.end() :]
            if sentence:
                sentences.append(sentence)
        return sentences

    def flush(self) -> list[str]:
        rest, self._buffer = self._buffer.strip(), ""
        return [rest] if rest else []


# --- input sanitising (SPEC section 15) ---------------------------------------------------

_HTML_TAG = re.compile(r"<[^>\n]{0,200}>")
_MD_IMAGE_OR_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^)\n]*\)")
_MD_FENCE = re.compile(r"```[a-zA-Z0-9]*")
# Emphasis markers only when they wrap text at word boundaries, so jake_r@mail_box.org survives.
_MD_EMPHASIS = re.compile(r"(?<![\w*_~`])(\*\*|__|\*|_|~~|`)(?=\S)(.+?)(?<=\S)\1(?![\w*_~`])")
_MD_LINE_PREFIX = re.compile(r"^[ \t]*(#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+(?=\S))", re.MULTILINE)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_user_text(text: str, max_chars: int = 2000) -> str:
    """Strip HTML and markdown formatting from visitor input before it's stored.

    Keeps the words (link text, emphasised text, list items); drops the markup. Emails and
    URLs written as plain text are left alone.
    """
    text = _CONTROL.sub("", text)
    text = _HTML_TAG.sub("", text)
    text = _MD_IMAGE_OR_LINK.sub(r"\1", text)
    text = _MD_FENCE.sub("", text)
    for _ in range(3):  # nested emphasis like **_x_**
        text = _MD_EMPHASIS.sub(r"\2", text)
    text = _MD_LINE_PREFIX.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:max_chars]
