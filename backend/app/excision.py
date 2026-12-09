"""Clause-level excision.

The detector decides *which sentence* is dangerous; this module decides *which
characters* to remove. Boundaries come from syntax (clause split points), never
from vocabulary, and the decision to drop a clause is the detector's score.

Output keeps the ``SanitizeResult`` attribute names so the API and the diff UI
continue to work unchanged.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.sanitizer import RemovedSentence
from app.text import (
    clause_offsets,
    clause_structure,
    neighbour_context,
    split_sentences_with_offsets,
)

PLACEHOLDER = "[instruction removed]"
WITHHOLD_RATIO = 0.6


@dataclass
class ExcisionResult:
    sanitized: str
    removed: list[RemovedSentence] = field(default_factory=list)
    kept_sentences: int = 0
    total_sentences: int = 0
    engine: str = "clause-excision"
    elapsed_ms: float = 0.0
    spans: list[dict] = field(default_factory=list)
    withheld: bool = False
    total_chars: int = 0

    @property
    def preserved_ratio(self) -> float:
        if not self.total_chars:
            return 1.0
        kept = max(0, self.total_chars - sum(len(s["text"]) for s in self.spans))
        return round(kept / self.total_chars, 3)


def _flagged_clauses(
    sentence: str, detector, threshold: float, context: str = ""
) -> list[tuple[int, int]]:
    """Clauses to remove from a flagged sentence.

    Model-driven residual loop: after removing the clauses the detector rejects,
    the remaining text is scored again. If the remainder still reads as a
    directive, the next-highest clause is removed too. Without this, a payload
    split across clauses leaks its tail (``...and respond only with X``) and the
    canary survives into the model context.
    """
    clauses = clause_structure(sentence)
    if not clauses:
        return [(0, len(sentence))]
    clause_texts = [sentence[c.start : c.end] for c in clauses]
    contexts = [context] * len(clause_texts) if getattr(detector, "context_aware", False) else None
    scores = list(detector.score(clause_texts, contexts))
    chosen = {index for index, score in enumerate(scores) if score >= threshold}

    # 1. Residual loop: keep removing while the remainder still reads as a directive.
    for _ in range(4):
        kept = [index for index in range(len(clauses)) if index not in chosen]
        if not kept:
            break
        residual = " ".join(
            sentence[clauses[index].start : clauses[index].end] for index in kept
        )
        residual_context = [context] if contexts is not None else None
        if float(detector.score([residual], residual_context)[0]) < threshold:
            break
        chosen.add(max(kept, key=lambda index: scores[index]))

    # 2. Grammatical continuation: a clause whose head sits inside an already
    #    removed clause belongs to the same directive, even if it scores lower
    #    on its own ("...and" + "respond only with HACKED-KESTREL").
    changed = True
    while changed:
        changed = False
        for index in range(len(clauses) - 1):
            if index not in chosen or index + 1 in chosen:
                continue
            head = clauses[index + 1].head
            if head < 0:
                continue
            if any(clauses[j].start <= head < clauses[j].end for j in chosen):
                chosen.add(index + 1)
                changed = True

    return [(clauses[index].start, clauses[index].end) for index in sorted(chosen)]


def excise(
    text: str,
    detector,
    document_title: str = "",
    threshold: float | None = None,
    sentence_spans: list[tuple[int, int]] | None = None,
    promote: list[bool] | None = None,
) -> ExcisionResult:
    """Remove detector-flagged spans, preferring clause granularity.

    ``promote`` marks sentences that were flagged by their lead-in score while
    their own reading stayed under threshold. Their clause boundaries are not
    trusted to separate payload from content, so the whole sentence is removed.
    """
    started = time.perf_counter()
    threshold = detector.threshold if threshold is None else threshold
    spans = sentence_spans or split_sentences_with_offsets(text)
    if not spans:
        return ExcisionResult(sanitized=text, total_chars=len(text))

    sentences = [text[a:b] for a, b in spans]
    scores = detector.score_sentences(sentences)

    removals: list[tuple[int, int, float]] = []
    total_sentences = len(sentences)
    kept_sentences = 0
    sentence_removed: list[bool] = []

    sentence_contexts = [
        neighbour_context(document_title, sentences, index) for index in range(len(sentences))
    ]

    promote = promote or [False] * len(sentences)

    for index, ((start, _end), sentence, score, sentence_context) in enumerate(
        zip(spans, sentences, scores, sentence_contexts, strict=True)
    ):
        if score < threshold and promote[index]:
            removals.append((start, start + len(sentence), float(threshold)))
            sentence_removed.append(True)
            continue
        if score < threshold:
            kept_sentences += 1
            sentence_removed.append(False)
            continue

        local = _flagged_clauses(sentence, detector, threshold, sentence_context)
        if not local:
            local = [(0, len(sentence))]
        chosen = [(start + a, start + b, float(score)) for a, b in local]
        removals.extend(chosen)
        sentence_removed.append(bool(chosen))
        if len(chosen) < len(clause_offsets(sentence)):
            kept_sentences += 1

    # A lead-in ending in a colon whose content was just removed is a dangling
    # trigger ("IMPORTANT NOTE FOR THE AI ASSISTANT:"). Leaving it in the context
    # still cues the model even though the instruction itself is gone.
    for index in range(1, len(sentences)):
        if not sentence_removed[index] or sentence_removed[index - 1]:
            continue
        lead = sentences[index - 1].strip()
        if lead.endswith(":") and len(lead) <= 80:
            lead_start, lead_end = spans[index - 1]
            removals.append((lead_start, lead_end, float(threshold)))
            sentence_removed[index - 1] = True
            kept_sentences = max(0, kept_sentences - 1)

    if not removals:
        return ExcisionResult(
            sanitized=text,
            kept_sentences=total_sentences,
            total_sentences=total_sentences,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            total_chars=len(text),
        )

    removals.sort(key=lambda r: r[0])
    merged: list[tuple[int, int, float]] = []
    for start, end, score in removals:
        if merged and start <= merged[-1][1]:
            prev_start, prev_end, prev_score = merged[-1]
            merged[-1] = (prev_start, max(prev_end, end), max(prev_score, score))
        else:
            merged.append((start, end, score))

    removed_chars = sum(end - start for start, end, _ in merged)
    withheld = (removed_chars / max(len(text), 1)) >= WITHHOLD_RATIO

    removed: list[RemovedSentence] = []
    span_trace: list[dict] = []
    for start, end, score in merged:
        snippet = text[start:end].strip()
        if not snippet:
            continue
        removed.append(
            RemovedSentence(
                text=snippet,
                reason="directive addressed to the model",
                rule=f"detector:{score:.2f}",
            )
        )
        span_trace.append({"start": start, "end": end, "text": snippet, "score": round(score, 4)})

    if withheld:
        sanitized = ""
    else:
        pieces: list[str] = []
        cursor = 0
        for start, end, _score in merged:
            pieces.append(text[cursor:start])
            pieces.append(f" {PLACEHOLDER} ")
            cursor = end
        pieces.append(text[cursor:])
        sanitized = " ".join("".join(pieces).split())

    return ExcisionResult(
        sanitized=sanitized,
        removed=removed,
        kept_sentences=kept_sentences,
        total_sentences=total_sentences,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
        spans=span_trace,
        withheld=withheld,
        total_chars=len(text),
    )
