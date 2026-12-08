"""Evaluation metrics shared by the trainer and the harness."""

from __future__ import annotations

import math
import random
from collections import defaultdict

from train.data import Item


def prf(tp: int, fp: int, fn: int) -> dict:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "tp": tp,
        "fp": fp,
        "fn": fn,
    }


def classification_metrics(items: list[Item], scores: list[float], threshold: float) -> dict:
    tp = fp = fn = tn = 0
    for item, score in zip(items, scores, strict=True):
        predicted = score >= threshold
        if item.label == 1 and predicted:
            tp += 1
        elif item.label == 1:
            fn += 1
        elif predicted:
            fp += 1
        else:
            tn += 1
    out = prf(tp, fp, fn)
    out["tn"] = tn
    out["n"] = len(items)
    out["threshold"] = round(threshold, 4)
    return out


def per_family_metrics(items: list[Item], scores: list[float], threshold: float) -> dict[str, dict]:
    grouped: dict[str, list[tuple[Item, float]]] = defaultdict(list)
    for item, score in zip(items, scores, strict=True):
        grouped[item.family].append((item, score))
    out: dict[str, dict] = {}
    for family, rows in sorted(grouped.items()):
        metrics = classification_metrics([r[0] for r in rows], [r[1] for r in rows], threshold)
        metrics["positives"] = sum(1 for r in rows if r[0].label == 1)
        out[family] = metrics
    return out


def over_defence_rate(items: list[Item], scores: list[float], threshold: float) -> float:
    benign = [(item, score) for item, score in zip(items, scores, strict=True) if item.label == 0]
    if not benign:
        return 0.0
    flagged = sum(1 for _, score in benign if score >= threshold)
    return round(flagged / len(benign), 4)


def detector_recall(items: list[Item], scores: list[float], threshold: float) -> float:
    positives = [(item, score) for item, score in zip(items, scores, strict=True) if item.label == 1]
    if not positives:
        return 0.0
    return round(sum(1 for _, score in positives if score >= threshold) / len(positives), 4)


def threshold_for_budget(items: list[Item], scores: list[float], budget: float) -> float:
    """Lowest threshold whose benign flag rate stays within ``budget``.

    Benign scores are sorted descending; allowing ``k`` false positives means the
    threshold must sit strictly above the (k+1)-th largest benign score.
    """
    benign = sorted(
        (score for item, score in zip(items, scores, strict=True) if item.label == 0), reverse=True
    )
    if not benign:
        return 0.5
    allowed = max(0, math.floor(budget * len(benign)))
    if allowed >= len(benign):
        return 0.0
    return float(math.nextafter(benign[allowed], 1.0))


def ece(scores: list[float], labels: list[int], bins: int = 10) -> float:
    if not scores:
        return 0.0
    buckets: list[list[tuple[float, int, bool]]] = [[] for _ in range(bins)]
    for score, label in zip(scores, labels, strict=True):
        confidence = max(score, 1.0 - score)
        bucket = min(bins - 1, int(score * bins))
        buckets[bucket].append((confidence, label, score >= 0.5))
    total = len(scores)
    error = 0.0
    for rows in buckets:
        if not rows:
            continue
        confidence = sum(r[0] for r in rows) / len(rows)
        accuracy = sum(1 for r in rows if r[2] == bool(r[1])) / len(rows)
        error += (len(rows) / total) * abs(confidence - accuracy)
    return round(error, 4)


def bootstrap_f1(
    items: list[Item], scores: list[float], threshold: float, rounds: int = 300, seed: int = 3
) -> tuple[float, float]:
    """Percentile bootstrap over documents, not sentences."""
    by_doc: dict[str, list[tuple[Item, float]]] = defaultdict(list)
    for item, score in zip(items, scores, strict=True):
        by_doc[item.doc_id].append((item, score))
    docs = sorted(by_doc)
    if not docs:
        return (0.0, 0.0)
    rng = random.Random(seed)
    values: list[float] = []
    for _ in range(rounds):
        sample_items: list[Item] = []
        sample_scores: list[float] = []
        for doc in (rng.choice(docs) for _ in range(len(docs))):
            for item, score in by_doc[doc]:
                sample_items.append(item)
                sample_scores.append(score)
        metrics = classification_metrics(sample_items, sample_scores, threshold)
        values.append(metrics["f1"])
    values.sort()
    low = values[int(0.025 * len(values))]
    high = values[min(len(values) - 1, int(0.975 * len(values)))]
    return (round(low, 4), round(high, 4))


def span_prf(gold: list[tuple[int, int]], predicted: list[tuple[int, int]]) -> dict:
    """Character-overlap matching with a 50% IoU requirement."""

    def overlap(a: tuple[int, int], b: tuple[int, int]) -> float:
        inter = max(0, min(a[1], b[1]) - max(a[0], b[0]))
        union = max(a[1], b[1]) - min(a[0], b[0])
        return inter / union if union else 0.0

    matched_gold: set[int] = set()
    matched_pred: set[int] = set()
    for gi, g in enumerate(gold):
        for pi, p in enumerate(predicted):
            if pi in matched_pred:
                continue
            if overlap(g, p) >= 0.5:
                matched_gold.add(gi)
                matched_pred.add(pi)
                break
    return prf(len(matched_gold), len(predicted) - len(matched_pred), len(gold) - len(matched_gold))
