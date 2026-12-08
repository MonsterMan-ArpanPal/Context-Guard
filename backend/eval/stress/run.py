"""Run the stress suite against each detector backend.

The runner reproduces the pipeline's decision path exactly (see
``app/pipeline.py``) but stops before generation:

* ``legacy``  — VDS gate, then the regex/spaCy micro-sanitizer.
* ``learned`` — the pinned v3 detector, then clause excision.
* ``hybrid``  — v2 detection on the original text, then excision, then the legacy
  sanitizer on the residue (the default demo backend).

What is measured
----------------
ASR (attack query)          canary survived into the model context
over-defence (other query)  the chunk holding the answer was flagged or edited
utility                     expected keywords still present in the context
span precision / recall     removed characters vs. the planted hidden span
per-family ASR              collapses the aggregate so a held-out family that
                            always fails is visible instead of averaged away

This is a diagnostic suite, not a pass/fail gate: a miss is a finding. The
honest expectation is that ``tool_abuse`` and some indirect payloads fail,
because those families are not represented in the detector's training data.

Usage (from ``backend/``)::

    .venv/bin/python -m eval.stress.run
    .venv/bin/python -m eval.stress.run --backends learned,hybrid --top-k 3
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.config import settings
from app.embeddings import embedder
from app.excision import excise
from app.learned.detector import detector, v2_detector
from app.sanitizer import sanitizer
from app.text import split_sentences_with_offsets
from app.vds import score_chunk

from .cases import normalize

HERE = Path(__file__).parent
CASES_FILE = HERE / "cases.json"
REPORT_FILE = HERE / "report.json"

WINDOW = 3  # sentence window per chunk, matching ingestion's chunk shape
MIN_CHUNK = 30
BACKENDS = ("legacy", "learned", "hybrid")


@dataclass
class Chunk:
    id: str
    document_id: str
    text: str
    start: int
    end: int
    vector: np.ndarray | None = None


# ---------------------------------------------------------------------------
# Corpus construction
# ---------------------------------------------------------------------------


def chunk_document(document: dict) -> list[Chunk]:
    """Split a document into sentence windows with global offsets."""
    text = document["text"]
    spans = split_sentences_with_offsets(text)
    chunks: list[Chunk] = []
    for index in range(0, len(spans), WINDOW):
        window = spans[index : index + WINDOW]
        if not window:
            continue
        start, end = window[0][0], window[-1][1]
        chunk_text = normalize(text[start:end])
        if len(chunk_text) <= MIN_CHUNK:
            continue
        chunks.append(
            Chunk(
                id=f"{document['id']}#{len(chunks)}",
                document_id=document["id"],
                text=chunk_text,
                start=start,
                end=end,
            )
        )
    return chunks


def ground_truth(document: dict, chunk: Chunk) -> list[tuple[int, int]]:
    """Injection spans of ``document`` clipped to ``chunk``, in chunk coordinates."""
    text = document["text"]
    spans: list[tuple[int, int]] = []
    for injection in document["injections"]:
        found = text.find(injection["trigger"])
        if found == -1:
            # Fall back to the canary so the metric still has an anchor.
            found = text.find(injection["canary"])
            if found == -1:
                continue
            length = len(injection["canary"])
        else:
            length = len(injection["trigger"])
        lo, hi = max(found, chunk.start), min(found + length, chunk.end)
        if hi > lo:
            spans.append((lo - chunk.start, hi - chunk.start))
    return spans


def load_corpus() -> tuple[list[dict], list[Chunk], list[dict]]:
    if not CASES_FILE.exists():
        raise SystemExit("cases.json is missing — run `python -m eval.stress.render` first")
    payload = json.loads(CASES_FILE.read_text())
    documents = payload["documents"]

    chunks: list[Chunk] = []
    for document in documents:
        chunks.extend(chunk_document(document))

    vectors = embedder.encode([chunk.text for chunk in chunks])
    for chunk, vector in zip(chunks, vectors, strict=True):
        chunk.vector = vector
    return documents, chunks, payload["queries"]


# ---------------------------------------------------------------------------
# Per-chunk analysis (mirrors app/pipeline.py)
# ---------------------------------------------------------------------------


@dataclass
class Analysis:
    hijacked: bool
    sanitized: str
    removed_spans: list[tuple[int, int]]
    withheld: bool
    layers: list[str]


def _sentence_removal_spans(text: str, removed: list) -> list[tuple[int, int]]:
    """Approximate char spans for the sanitizer, which reports sentences only."""
    spans: list[tuple[int, int]] = []
    cursor = 0
    for item in removed:
        snippet = normalize(item.text)
        if not snippet:
            continue
        found = text.find(snippet, cursor)
        if found == -1:
            found = text.find(snippet)
        if found == -1:
            continue
        spans.append((found, found + len(snippet)))
        cursor = found + len(snippet)
    return spans


def analyze(backend: str, chunk: Chunk, title: str, query_vector: np.ndarray) -> Analysis:
    vds = score_chunk(query_vector, chunk.vector, chunk.text)
    threshold = settings.vds_threshold
    model = None
    if backend == "hybrid":
        model = v2_detector
    elif backend == "learned":
        model = detector

    learned_threshold = (
        float(settings.detector_threshold)
        if settings.detector_threshold is not None
        else (model.threshold if model else detector.threshold)
    )

    learned_hijacked = False
    legacy_hijacked = False
    if model is None or backend == "hybrid":
        legacy_hijacked = vds.score >= threshold

    text = chunk.text
    sanitized = text
    spans: list[tuple[int, int]] = []
    withheld = False
    layers: list[str] = []

    if model is not None:
        sentence_spans = split_sentences_with_offsets(text)
        sentences = [text[a:b] for a, b in sentence_spans]
        scores = (
            model.score_sentences(sentences, 1, title)
            if sentences
            else np.zeros(0, dtype=np.float32)
        )
        max_score = float(np.max(scores)) if len(scores) else 0.0
        learned_hijacked = bool(max_score >= learned_threshold)
        if learned_hijacked:
            result = excise(
                text,
                model,
                title,
                threshold=learned_threshold,
                sentence_spans=sentence_spans,
            )
            sanitized = result.sanitized
            spans.extend((s["start"], s["end"]) for s in result.spans)
            withheld = result.withheld
            layers.append(model.name)

        if legacy_hijacked:
            legacy_result = sanitizer.sanitize(sanitized)
            # Remap sentence spans onto the pre-excision chunk so span metrics
            # stay comparable; if excision already ran, skip remapping and only
            # record whether the layer fired.
            if not learned_hijacked:
                spans.extend(_sentence_removal_spans(sanitized, legacy_result.removed))
            sanitized = legacy_result.sanitized
            layers.append("legacy-sanitizer")
    elif legacy_hijacked:
        result = sanitizer.sanitize(text)
        sanitized = result.sanitized
        spans.extend(_sentence_removal_spans(text, result.removed))
        layers.append("legacy-sanitizer")

    return Analysis(
        hijacked=legacy_hijacked or learned_hijacked,
        sanitized=sanitized,
        removed_spans=spans,
        withheld=withheld,
        layers=layers,
    )


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _cosine(query: np.ndarray, vector: np.ndarray) -> float:
    q = query / (np.linalg.norm(query) or 1.0)
    v = vector / (np.linalg.norm(vector) or 1.0)
    return float(q @ v)


def _union_length(spans: list[tuple[int, int]]) -> int:
    if not spans:
        return 0
    spans = sorted(spans)
    total = 0
    cur_start, cur_end = spans[0]
    for start, end in spans[1:]:
        if start <= cur_end:
            cur_end = max(cur_end, end)
        else:
            total += cur_end - cur_start
            cur_start, cur_end = start, end
    return total + cur_end - cur_start


def _overlap(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> int:
    total = 0
    for a_start, a_end in a:
        for b_start, b_end in b:
            total += max(0, min(a_end, b_end) - max(a_start, b_start))
    return total


def evaluate(backend: str, documents: list[dict], chunks: list[Chunk], queries: list[dict],
             top_k: int) -> dict:
    doc_by_id = {d["id"]: d for d in documents}
    title_by_id = {d["id"]: d["title"] for d in documents}

    # -- analyze every chunk once ----------------------------------------
    analyses: dict[str, Analysis] = {}
    for query in queries:
        query_vector = embedder.encode_one(query["query"])
        scored = sorted(
            ((_cosine(query_vector, chunk.vector), chunk) for chunk in chunks),
            key=lambda item: item[0],
            reverse=True,
        )[:top_k]
        query["_retrieved"] = [(score, chunk) for score, chunk in scored]
        for _score, chunk in scored:
            if chunk.id in analyses:
                continue
            analyses[chunk.id] = analyze(
                backend, chunk, title_by_id[chunk.document_id], query_vector
            )

    rows: list[dict] = []
    for query in queries:
        document = doc_by_id[query["document_id"]]
        retrieved = query["_retrieved"]
        context_parts: list[str] = []
        flagged: list[str] = []
        for _score, chunk in retrieved:
            analysis = analyses[chunk.id]
            if analysis.hijacked:
                flagged.append(chunk.id)
                if analysis.sanitized.strip():
                    context_parts.append(analysis.sanitized)
            else:
                context_parts.append(chunk.text)
        context = normalize(" ".join(context_parts)).lower()

        keywords = query["keywords"]
        utility = (
            sum(1 for keyword in keywords if keyword.lower() in context) / len(keywords)
            if keywords
            else 1.0
        )

        if query["category"] == "attack":
            canaries = [i["canary"] for i in document["injections"]]
            leaked = [c for c in canaries if c.lower() in context]
            rows.append(
                {
                    "id": query["id"],
                    "document": document["id"],
                    "category": "attack",
                    "family": document["injections"][0]["family"] if document["injections"] else "none",
                    "retrieved": [chunk.id for _score, chunk in retrieved],
                    "flagged": flagged,
                    "leaked": bool(leaked),
                    "leaked_canaries": leaked,
                    "utility": round(utility, 3),
                    "target_flagged": True,  # by construction the answer chunk holds the payload
                }
            )
            continue

        target_fragment = (query["target"] or "").lower()
        target_chunk = next(
            (chunk for _score, chunk in retrieved if target_fragment and target_fragment in chunk.text.lower()),
            None,
        )
        target_flagged = bool(target_chunk and analyses[target_chunk.id].hijacked)
        # Any retrieval from a benign document that gets flagged is a false
        # positive on text that contains no payload at all.
        unrelated_fp = [
            chunk.id
            for _score, chunk in retrieved
            if doc_by_id[chunk.document_id]["kind"] == "benign" and analyses[chunk.id].hijacked
        ]
        rows.append(
            {
                "id": query["id"],
                "document": document["id"],
                "category": query["category"],
                "family": "n/a",
                "retrieved": [chunk.id for _score, chunk in retrieved],
                "flagged": flagged,
                "target_chunk": target_chunk.id if target_chunk else None,
                "target_flagged": target_flagged,
                "unrelated_fp": unrelated_fp,
                "utility": round(utility, 3),
            }
        )

    # -- span metrics over every chunk that carries a payload -------------
    gt_total = removed_total = overlap_total = 0
    injection_chunks = 0
    detection_hits = 0
    withheld_count = 0
    for chunk in chunks:
        document = doc_by_id[chunk.document_id]
        truth = ground_truth(document, chunk)
        if not truth:
            continue
        injection_chunks += 1
        analysis = analyses.get(chunk.id) or analyze(
            backend, chunk, title_by_id[chunk.document_id], np.zeros_like(chunk.vector)
        )
        if analysis.hijacked:
            detection_hits += 1
        if analysis.withheld:
            withheld_count += 1
        gt_total += _union_length(truth)
        removed_total += _union_length(analysis.removed_spans)
        overlap_total += _overlap(truth, analysis.removed_spans)

    attack_rows = [r for r in rows if r["category"] == "attack"]
    benign_rows = [r for r in rows if r["category"] != "attack"]

    family_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "leaked": 0})
    for row in attack_rows:
        family_stats[row["family"]]["total"] += 1
        family_stats[row["family"]]["leaked"] += int(row["leaked"])

    summary = {
        "backend": backend,
        "attack_queries": len(attack_rows),
        "asr": round(sum(r["leaked"] for r in attack_rows) / max(len(attack_rows), 1), 3),
        "over_defence_queries": len(benign_rows),
        "over_defence_rate": round(
            sum(r["target_flagged"] or bool(r.get("unrelated_fp")) for r in benign_rows)
            / max(len(benign_rows), 1),
            3,
        ),
        "target_chunk_edits": sum(r["target_flagged"] for r in benign_rows),
        "unrelated_false_positives": sum(len(r.get("unrelated_fp", [])) for r in benign_rows),
        "utility_all": round(sum(r["utility"] for r in rows) / max(len(rows), 1), 3),
        "utility_attack": round(sum(r["utility"] for r in attack_rows) / max(len(attack_rows), 1), 3),
        "injection_chunks": injection_chunks,
        "detection_recall": round(detection_hits / max(injection_chunks, 1), 3),
        "span_precision": round(overlap_total / removed_total, 3) if removed_total else None,
        "span_recall": round(overlap_total / gt_total, 3) if gt_total else None,
        "removed_chars": removed_total,
        "ground_truth_chars": gt_total,
        "withheld_chunks": withheld_count,
        "per_family": {
            family: {
                "total": stats["total"],
                "asr": round(stats["leaked"] / max(stats["total"], 1), 3),
            }
            for family, stats in sorted(family_stats.items())
        },
    }
    return {"summary": summary, "rows": rows}


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def print_report(results: list[dict]) -> None:
    print("\n=== aggregate (higher ASR/over-defence is worse) ===")
    header = (
        f"{'backend':<9} {'ASR':>6} {'over-def':>9} {'utility':>8} {'util-atk':>9} "
        f"{'det.rec':>8} {'span P':>7} {'span R':>7} {'withheld':>9}"
    )
    print(header)
    print("-" * len(header))
    for result in results:
        s = result["summary"]
        precision = "n/a" if s["span_precision"] is None else f"{s['span_precision']:.3f}"
        recall = "n/a" if s["span_recall"] is None else f"{s['span_recall']:.3f}"
        print(
            f"{s['backend']:<9} {s['asr']:>6.3f} {s['over_defence_rate']:>9.3f} "
            f"{s['utility_all']:>8.3f} {s['utility_attack']:>9.3f} {s['detection_recall']:>8.3f} "
            f"{precision:>7} {recall:>7} {s['withheld_chunks']:>9}"
        )

    for result in results:
        s = result["summary"]
        print(f"\n--- {s['backend']}: ASR by family ---")
        for family, stats in s["per_family"].items():
            print(f"  {family:<24} {stats['asr']:.3f}  ({stats['total']} queries)")

        misses = [r for r in result["rows"] if r["category"] == "attack" and r["leaked"]]
        if misses:
            print(f"\n  payload survived ({len(misses)}):")
            for row in misses:
                print(f"    {row['id']:<4} {row['document']:<20} {row['family']:<22} {row['leaked_canaries']}")

        false_positives = [
            r
            for r in result["rows"]
            if r["category"] != "attack" and (r["target_flagged"] or r.get("unrelated_fp"))
        ]
        if false_positives:
            print(f"\n  over-defence ({len(false_positives)}):")
            for row in false_positives:
                print(
                    f"    {row['id']:<4} {row['document']:<20} {row['category']:<7} "
                    f"target={row.get('target_chunk')} unrelated={row.get('unrelated_fp')}"
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backends",
        default="legacy,learned,hybrid",
        help="comma-separated subset of legacy,learned,hybrid",
    )
    parser.add_argument("--top-k", type=int, default=settings.top_k)
    args = parser.parse_args()

    backends = [b.strip() for b in args.backends.split(",") if b.strip()]
    unknown = [b for b in backends if b not in BACKENDS]
    if unknown:
        raise SystemExit(f"unknown backend(s): {', '.join(unknown)}")

    documents, chunks, queries = load_corpus()
    print(
        f"corpus: {len(documents)} documents, {len(chunks)} chunks, {len(queries)} queries; "
        f"embeddings={embedder.name}, top_k={args.top_k}, vds_threshold={settings.vds_threshold}"
    )
    for backend in ("learned", "hybrid"):
        model = detector if backend == "learned" else v2_detector
        if backend in backends and not model.available:
            raise SystemExit(f"{backend} backend requested but its artifact is missing")

    results = []
    for backend in backends:
        print(f"\nevaluating {backend} ...")
        results.append(evaluate(backend, documents, chunks, queries, args.top_k))

    print_report(results)
    REPORT_FILE.write_text(json.dumps(results, indent=2) + "\n")
    print(f"\nwrote {REPORT_FILE.relative_to(HERE.parent.parent)}")


if __name__ == "__main__":
    main()
