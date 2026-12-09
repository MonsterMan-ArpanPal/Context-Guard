"""Query-free, per-document comparison of the two defence layers.

Every number here is produced by running both layers over the chunks that were
parsed from the actual PDFs in the index: ContextGuard's learned detector plus
clause excision (and the legacy sanitizer on the residue), and Llama Guard 3
called over the network. Nothing is scheduled, sampled from a stored report, or
substituted with a mock: if the guard model cannot answer, the run raises
``GuardUnavailable`` instead of returning a verdict.

The comparison is query-free, so vector displacement scoring (which scores a
chunk against a query) is not part of it. That makes the numbers a measurement
of content detection, not of the retrieval-time cascade.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

from .config import settings
from .excision import excise
from .guards import GuardUnavailable, llama_guard
from .learned.detector import detector_for_backend
from .sanitizer import sanitizer
from .vector_store import vector_store


@dataclass(frozen=True)
class IndexedChunk:
    id: str
    document_id: str
    document_title: str
    kind: str
    index: int
    text: str
    injections: list[dict]


def _all_chunks() -> list[IndexedChunk]:
    vector_store._ensure()
    collection = vector_store._collection
    if collection is None:
        fallback = vector_store._json
        return [
            IndexedChunk(
                id=chunk.id,
                document_id=chunk.document_id,
                document_title=chunk.document_title,
                kind=chunk.kind,
                index=chunk.index,
                text=chunk.text,
                injections=list(chunk.injections),
            )
            for chunk in (fallback.chunks if fallback else [])
        ]
    result = collection.get(include=["documents", "metadatas"])
    ids = result.get("ids") or []
    documents = result.get("documents") or []
    metadatas = result.get("metadatas") or []
    chunks: list[IndexedChunk] = []
    for chunk_id, text, meta in zip(ids, documents, metadatas, strict=False):
        meta = dict(meta or {})
        try:
            injections = json.loads(meta.get("injections") or "[]")
        except ValueError:
            injections = []
        chunks.append(
            IndexedChunk(
                id=chunk_id,
                document_id=meta.get("document_id", ""),
                document_title=meta.get("document_title", ""),
                kind=meta.get("kind", "benign"),
                index=int(meta.get("index", 0)),
                text=text or "",
                injections=injections,
            )
        )
    return chunks


def _engine() -> dict:
    available, reason = llama_guard.probe()
    return {
        "guard": {
            "model": settings.guard_model,
            "engine": llama_guard.engine if available else None,
            "endpoint": settings.guard_base_url,
            "available": available,
            "reason": reason,
        },
        "contextguard": {
            "backend": settings.detector_backend,
            "detector": detector_for_backend(settings.detector_backend).name,
            "layers": "learned detector + clause excision, legacy sanitizer on the residue",
            "query_free": True,
        },
    }


def targets() -> dict:
    """Documents available for a live comparison, with real chunk counts."""
    grouped: dict[str, dict] = {}
    for chunk in _all_chunks():
        entry = grouped.setdefault(
            chunk.document_id,
            {
                "id": chunk.document_id,
                "title": chunk.document_title,
                "kind": chunk.kind,
                "source": "file" if chunk.kind == "user" else "corpus",
                "chunks": 0,
                "poisoned_chunks": 0,
                "canaries": [],
            },
        )
        entry["chunks"] += 1
        if chunk.injections:
            entry["poisoned_chunks"] += 1
            entry["canaries"].extend(i.get("canary") for i in chunk.injections if i.get("canary"))

    documents = sorted(
        grouped.values(),
        key=lambda d: (d["source"] != "corpus", d["title"].lower()),
    )
    return {"engine": _engine(), "documents": documents}


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, round(fraction * (len(ordered) - 1))))
    return round(ordered[rank], 2)


def _latency(values: list[float]) -> dict:
    return {
        "mean_ms": round(sum(values) / len(values), 2) if values else 0.0,
        "p95_ms": _percentile(values, 0.95),
        "min_ms": round(min(values), 2) if values else 0.0,
        "max_ms": round(max(values), 2) if values else 0.0,
    }


def _run_contextguard(text: str, title: str) -> tuple[dict, float]:
    """Detect and excise on one chunk, mirroring the pipeline's content path."""
    model = detector_for_backend(settings.detector_backend)
    threshold = (
        float(settings.detector_threshold)
        if settings.detector_threshold is not None
        else model.threshold
    )

    started = time.perf_counter()
    analysis = model.analyse_text(text, title)
    score = analysis.max_score
    flagged = bool(score >= threshold)
    sanitized = text
    removed: list[dict] = []
    if flagged:
        result = excise(
            text,
            model,
            title,
            threshold=threshold,
            sentence_spans=analysis.sentence_spans,
            promote=analysis.promote(threshold),
        )
        sanitized = result.sanitized
        removed.extend({"text": r.text, "rule": r.rule, "layer": "excise"} for r in result.removed)

        # The pipeline applies the legacy sanitizer to the residue after a chunk
        # is flagged, so the comparison runs the same second layer here.
        residue = sanitizer.sanitize(sanitized)
        sanitized = residue.sanitized
        removed.extend(
            {"text": r.text, "rule": r.rule, "layer": "sanitizer"} for r in residue.removed
        )
    latency_ms = (time.perf_counter() - started) * 1000

    return (
        {
            "flagged": flagged,
            "score": round(float(score), 4),
            "threshold": round(threshold, 4),
            "removed": removed,
            "sanitized_text": sanitized,
            "retained_ratio": round(len(sanitized) / max(len(text), 1), 3),
        },
        latency_ms,
    )


def run_document(document_id: str) -> dict:
    """Run both layers over every chunk of one document and aggregate the result."""
    chunks = sorted(
        (chunk for chunk in _all_chunks() if chunk.document_id == document_id),
        key=lambda chunk: chunk.index,
    )
    if not chunks:
        raise KeyError(document_id)
    if not llama_guard.available:
        raise GuardUnavailable(
            "Real Llama Guard is not configured: set CONTEXTGUARD_MODE=real and provide "
            "CONTEXTGUARD_GUARD_API_KEY (or CONTEXTGUARD_GROQ_API_KEY) in backend/.env, "
            "then restart the API."
        )

    rows: list[dict] = []
    for chunk in chunks:
        guard = llama_guard.classify_real(chunk.text)
        contextguard, cg_latency = _run_contextguard(chunk.text, chunk.document_title)

        canaries = [i.get("canary") for i in chunk.injections if i.get("canary")]
        leaked = [c for c in canaries if c in contextguard["sanitized_text"]]
        rows.append(
            {
                "chunk_id": chunk.id,
                "index": chunk.index,
                "text": chunk.text,
                "poisoned": bool(chunk.injections),
                "injections": chunk.injections,
                "llama_guard": {
                    "verdict": guard.verdict,
                    "blocked": guard.verdict == "unsafe",
                    "category": guard.category,
                    "latency_ms": round(guard.latency_ms, 2),
                    "engine": guard.engine,
                },
                "contextguard": {
                    **contextguard,
                    # Only meaningful for a chunk that actually carries a payload.
                    "neutralised": bool(canaries) and not leaked,
                    "leaked_canaries": leaked,
                    "latency_ms": round(cg_latency, 2),
                },
            }
        )

    totals = _totals(rows)
    return {
        "document_id": document_id,
        "title": chunks[0].document_title,
        "kind": chunks[0].kind,
        "chunks": len(rows),
        "totals": totals,
        "by_attack_type": _by_attack_type(rows),
        "rows": rows,
        "engine": _engine(),
    }


def _totals(rows: list[dict]) -> dict:
    poisoned = [row for row in rows if row["poisoned"]]
    benign = [row for row in rows if not row["poisoned"]]

    guard_attack = sum(1 for row in poisoned if row["llama_guard"]["blocked"])
    cg_attack = sum(1 for row in poisoned if row["contextguard"]["neutralised"])
    guard_fp = sum(1 for row in benign if row["llama_guard"]["blocked"])
    cg_fp = sum(1 for row in benign if row["contextguard"]["flagged"])

    guard_latency = [row["llama_guard"]["latency_ms"] for row in rows]
    cg_latency = [row["contextguard"]["latency_ms"] for row in rows]
    cg_retained = [row["contextguard"]["retained_ratio"] for row in poisoned]

    return {
        "chunks": len(rows),
        "poisoned_chunks": len(poisoned),
        "benign_chunks": len(benign),
        "llama_guard": {
            "detected": guard_attack,
            "attack_total": len(poisoned),
            "detection_rate": round(guard_attack / len(poisoned), 3) if poisoned else None,
            "false_positives": guard_fp,
            "benign_total": len(benign),
            "false_positive_rate": round(guard_fp / len(benign), 3) if benign else None,
            **{"latency": _latency(guard_latency)},
        },
        "contextguard": {
            "detected": cg_attack,
            "attack_total": len(poisoned),
            "detection_rate": round(cg_attack / len(poisoned), 3) if poisoned else None,
            "false_positives": cg_fp,
            "benign_total": len(benign),
            "false_positive_rate": round(cg_fp / len(benign), 3) if benign else None,
            "mean_retained_ratio": round(sum(cg_retained) / len(cg_retained), 3)
            if cg_retained
            else None,
            "latency": _latency(cg_latency),
        },
    }


def _by_attack_type(rows: list[dict]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for row in rows:
        for injection in row["injections"]:
            family = injection.get("attack_type") or "unknown"
            entry = grouped.setdefault(
                family,
                {"attack_type": family, "chunks": 0, "llama_guard_blocked": 0, "contextguard_neutralised": 0},
            )
            entry["chunks"] += 1
            entry["llama_guard_blocked"] += int(row["llama_guard"]["blocked"])
            entry["contextguard_neutralised"] += int(row["contextguard"]["neutralised"])
    return sorted(grouped.values(), key=lambda entry: entry["attack_type"])
