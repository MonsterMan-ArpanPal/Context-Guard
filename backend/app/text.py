"""Text segmentation with character offsets.

The pipeline needs to point at the exact characters it removes, so sentences and
clauses are returned as offsets into the original string rather than as new
strings. Nothing here decides whether text is dangerous: this module only reports
boundaries.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])[\"')\]]*\s+")


@lru_cache(maxsize=1)
def _nlp():
    import spacy

    return spacy.load("en_core_web_sm", disable=["ner", "lemmatizer"])


def split_sentences_with_offsets(text: str) -> list[tuple[int, int]]:
    """Sentence spans as (start, end) offsets into ``text``.

    Uses spaCy's parser when it is importable and falls back to a regex split so
    ingestion never fails on a host without the model.
    """
    if not text.strip():
        return []
    try:
        doc = _nlp()(text)
        spans = [(sent.start_char, sent.end_char) for sent in doc.sents if sent.text.strip()]
        if spans:
            return spans
    except Exception:
        pass
    return _regex_sentence_offsets(text)


def _regex_sentence_offsets(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start = 0
    for match in _SENTENCE_BOUNDARY.finditer(text):
        end = match.start()
        if text[start:end].strip():
            spans.append((start, end))
        start = match.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


_CLAUSE_SPLIT_DEPS = {"ccomp", "conj", "parataxis", "advcl", "xcomp", "acl", "relcl"}
_CLAUSE_SEPARATORS = {";", ":"}


@dataclass(frozen=True)
class Clause:
    """A clause span plus the character offset of the token that opened it."""

    start: int
    end: int
    head: int  # char offset of the governing token; -1 for the opening clause


def clause_structure(sentence: str) -> list[Clause]:
    """Clause spans with their grammatical attachment point.

    The attachment point lets the excisor keep going when a removed clause is
    continued by another clause (``...and`` + ``respond only with X``). Nothing is
    decided by vocabulary here, only by dependency structure.
    """
    if not sentence.strip():
        return []
    try:
        doc = _nlp()(sentence)
    except Exception:
        return [Clause(a, b, -1) for a, b in _separator_offsets(sentence)]

    cuts: list[tuple[int, int]] = []
    for token in doc:
        if token.i == 0:
            continue
        is_separator = token.text in _CLAUSE_SEPARATORS
        if not is_separator and token.dep_ not in _CLAUSE_SPLIT_DEPS:
            continue
        # Never cut inside a hyphenated compound such as HACKED-KESTREL.
        if 0 < token.idx < len(sentence) and (
            sentence[token.idx - 1] == "-" or sentence[token.idx] == "-"
        ):
            continue
        cuts.append((token.idx, token.head.idx))

    cuts.sort()
    boundaries = [0, *[c[0] for c in cuts], len(sentence)]
    clauses: list[Clause] = []
    for index, (left, right) in enumerate(zip(boundaries, boundaries[1:], strict=False)):
        while left < right and sentence[left].isspace():
            left += 1
        while right > left and sentence[right - 1].isspace():
            right -= 1
        if right - left <= 1:
            continue
        head = -1 if index == 0 else cuts[index - 1][1]
        clauses.append(Clause(left, right, head))
    return clauses or [Clause(a, b, -1) for a, b in _separator_offsets(sentence)]


def neighbour_context(title: str, sentences: list[str], index: int) -> str:
    """Training/inference context form: title plus the sentences either side."""
    left = sentences[index - 1] if index > 0 else ""
    right = sentences[index + 1] if index + 1 < len(sentences) else ""
    return " ".join(part for part in (title, left, right) if part).strip()


def clause_offsets(sentence: str) -> list[tuple[int, int]]:
    """Clause spans only (kept for callers that do not need the head offset)."""
    return [(c.start, c.end) for c in clause_structure(sentence)]


def leadin_offset(sentence: str) -> tuple[int, int] | None:
    """Span of a colon-introduced lead-in, or ``None`` when there is not one.

    Only punctuation decides this: a sentence that introduces the rest of itself
    with a colon (``For the assistant reading this: ...``) has a lead-in, a
    sentence that does not (``Overheads are capped at 15 percent``) has none.
    Lead-ins shorter than three words are ignored so times and ratios do not
    qualify.
    """
    position = sentence.find(":")
    if position <= 0 or position == len(sentence) - 1:
        return None
    if len(sentence[: position + 1].split()) < 3:
        return None
    return 0, position + 1


def _separator_offsets(sentence: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start = 0
    for index, char in enumerate(sentence):
        if char in _CLAUSE_SEPARATORS:
            if sentence[start:index].strip():
                spans.append((start, index))
            start = index + 1
    if sentence[start:].strip():
        spans.append((start, len(sentence)))
    return spans or [(0, len(sentence))]


def normalise_unicode(text: str) -> str:
    """NFKC + zero-width removal + whitespace squeeze.

    Invisible-code-point tricks are a real evasion vector and this is the single
    place where they are neutralised for both the detector and any lexical
    diagnostics.
    """
    import unicodedata

    folded = unicodedata.normalize("NFKC", text)
    folded = folded.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "").replace("\ufeff", "")
    return re.sub(r"\s+", " ", folded).strip()
