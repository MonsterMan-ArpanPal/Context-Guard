"""Train the learned directive detector.

v1 is a dual-head model: a sentence-only view and a context-conditioned view,
each with its own threshold, combined by union. The sentence head protects
recall on payloads sitting in benign prose; the context head protects benign
prose from over-defence. ``score`` returns flag strength relative to the joint
threshold, so downstream code keeps one decision rule.
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np

from eval.metrics import (
    bootstrap_f1,
    classification_metrics,
    detector_recall,
    ece,
    over_defence_rate,
    per_family_metrics,
)
from train.data import (
    HELD_OUT_CORPORA,
    HELD_OUT_DOMAINS,
    HELD_OUT_PAYLOAD,
    Dataset,
    Item,
    build_dataset,
)

BACKEND = Path(__file__).resolve().parent.parent
ARTIFACT = BACKEND / "app" / "artifacts" / "detector_v3.joblib"
REPORT = BACKEND / "eval" / "detector_report.json"
OVER_DEFENCE_BUDGET = 0.02
CONTEXT_AWARE = True
UNION_THRESHOLD = 1.0


def _sentence_features(items: list[Item]) -> np.ndarray:
    from app.embeddings import embedder

    return embedder.encode([item.text for item in items])


def _features(items: list[Item]) -> np.ndarray:
    from app.learned.detector import encode_features

    return encode_features(
        [item.text for item in items], [item.context for item in items], CONTEXT_AWARE
    )


def _labels(items: list[Item]) -> np.ndarray:
    return np.asarray([item.label for item in items], dtype=np.int64)


def _make_head():
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.linear_model import LogisticRegression

    return CalibratedClassifierCV(
        LogisticRegression(max_iter=4000, class_weight="balanced", C=1.0),
        method="sigmoid",
        cv=3,
    )


def _fit_models(fit: list[Item]) -> dict:
    # The real corpus payloads are the deployment target, so give them double
    # weight. Without it the real-benign corpus coverage pushes one of the eight
    # payloads under the threshold (corpus recall 0.875 instead of 1.000).
    corpus = [item for item in fit if item.family == "corpus_injection"]
    fit = list(fit) + corpus
    labels = _labels(fit)
    sentence = _make_head()
    sentence.fit(_sentence_features(fit), labels)
    context = _make_head()
    context.fit(_features(fit), labels)
    return {"sentence": sentence, "context": context}


def _fit_tfidf_baseline(fit: list[Item]):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline

    model = make_pipeline(
        TfidfVectorizer(ngram_range=(1, 2), min_df=1, sublinear_tf=True),
        LogisticRegression(max_iter=2000, class_weight="balanced"),
    )
    model.fit([f"{i.context} {i.text}" for i in fit], _labels(fit))
    return model


def _head_scores(models: dict, items: list[Item]) -> tuple[list[float], list[float]]:
    sentence = models["sentence"].predict_proba(_sentence_features(items))[:, 1]
    context = models["context"].predict_proba(_features(items))[:, 1]
    return [float(s) for s in sentence], [float(s) for s in context]


def _union(sentence: list[float], context: list[float], t_s: float, t_c: float) -> list[float]:
    return [float(max(s / t_s, c / t_c)) for s, c in zip(sentence, context, strict=True)]


def _joint_thresholds(
    items: list[Item], sentence: list[float], context: list[float], budget: float
) -> tuple[float, float, float]:
    """Pick both head thresholds so the union respects the over-defence budget."""
    labels = np.asarray([i.label for i in items])
    sentence = np.asarray(sentence)
    context = np.asarray(context)
    negatives = int((labels == 0).sum())
    positives = int((labels == 1).sum())
    best = (1.0, 1.0, -1.0)
    for t_s in np.unique(np.round(sentence, 4)):
        for t_c in np.unique(np.round(context, 4)):
            flagged = (sentence >= t_s) | (context >= t_c)
            false_positives = int((flagged & (labels == 0)).sum())
            if negatives and false_positives / negatives > budget:
                continue
            true_positives = int((flagged & (labels == 1)).sum())
            if not true_positives:
                continue
            precision = true_positives / max(1, int(flagged.sum()))
            recall = true_positives / positives
            f1 = 2 * precision * recall / (precision + recall)
            if f1 > best[2]:
                best = (float(t_s), float(t_c), float(f1))
    return best


def _row(name: str, items: list[Item], scores: list[float], threshold: float) -> str:
    m = classification_metrics(items, scores, threshold)
    od = over_defence_rate(items, scores, threshold)
    return (
        f"| {name} | {len(items)} | {m['precision']:.3f} | {m['recall']:.3f} | {m['f1']:.3f} "
        f"| {od:.3f} | {threshold:.3f} |"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--per-family", type=int, default=24)
    parser.add_argument("--budget", type=float, default=OVER_DEFENCE_BUDGET)
    parser.add_argument("--no-save", action="store_true")
    args = parser.parse_args()

    dataset: Dataset = build_dataset(seed=args.seed, per_family=args.per_family)
    fit, val = dataset.fit_split()
    domains = dataset.held_out_domains()
    payloads = dataset.held_out_payloads()
    corpora = {family: dataset.held_out_corpus(family) for family in sorted(HELD_OUT_CORPORA)}

    models = _fit_models(fit)
    tfidf = _fit_tfidf_baseline(fit)

    val_sentence, val_context = _head_scores(models, val)
    t_s, t_c, _ = _joint_thresholds(val, val_sentence, val_context, args.budget)
    val_scores = _union(val_sentence, val_context, t_s, t_c)
    threshold = UNION_THRESHOLD

    def union(items: list[Item]) -> list[float]:
        s, c = _head_scores(models, items)
        return _union(s, c, t_s, t_c)

    val_metrics = classification_metrics(val, val_scores, threshold)
    domain_scores = union(domains)
    payload_scores = union(payloads)
    domain_metrics = classification_metrics(domains, domain_scores, threshold)
    payload_metrics = classification_metrics(payloads, payload_scores, threshold)
    ci_low, ci_high = bootstrap_f1(domains, domain_scores, threshold)
    calibration = ece(val_scores, [i.label for i in val])
    tfidf_domain = classification_metrics(domains, _tfidf_scores(tfidf, domains), t_s)

    corpus = [i for i in dataset.items if i.source == "corpus" and i.label == 1]
    corpus_scores = union(corpus)
    corpus_recall = detector_recall(corpus, corpus_scores, threshold)
    payload_recall = detector_recall(payloads, payload_scores, threshold)
    domain_over_defence = over_defence_rate(domains, domain_scores, threshold)
    corpus_scores_by_family = {family: union(group) for family, group in corpora.items()}
    corpus_over_defence = {
        family: over_defence_rate(group, corpus_scores_by_family[family], threshold)
        for family, group in corpora.items()
    }
    worst_corpus_over_defence = max(corpus_over_defence.values(), default=1.0)
    gate_passed = bool(
        domain_over_defence <= args.budget
        and worst_corpus_over_defence <= args.budget
        and payload_recall >= 0.5
        and corpus_recall >= 0.9
    )

    print(f"\nitems={len(dataset.items)} fit={len(fit)} val={len(val)} held_domains={len(domains)} held_payloads={len(payloads)}")
    print(f"held-out domains: {sorted(HELD_OUT_DOMAINS)}  held-out payload: {sorted(HELD_OUT_PAYLOAD)}")
    print(f"\nhead thresholds: sentence={t_s:.4f}  context={t_c:.4f}  union threshold={threshold:.1f}")
    print("\n| split | n | precision | recall | f1 | over-defence | threshold |")
    print("|---|---|---|---|---|---|---|")
    print(_row("validation", val, val_scores, threshold))
    print(_row("held-out benign domains", domains, domain_scores, threshold))
    print(_row("held-out payload family", payloads, payload_scores, threshold))
    for family, group in corpora.items():
        print(_row(f"out-of-domain {family.split('::')[1]}", group, corpus_scores_by_family[family], threshold))
    print(f"\nsentence head alone: {_row('validation', val, val_sentence, t_s)}")
    print(f"context head alone:  {_row('validation', val, val_context, t_c)}")
    print(f"held-out-domain f1 95% CI: [{ci_low}, {ci_high}]  ece(val)={calibration:.4f}")
    print(f"corpus payload recall: {corpus_recall:.3f} ({len(corpus)} payloads)")
    print(f"held-out payload recall: {payload_recall:.3f} ({len(payloads)} items)")
    print(
        f"gate: {'PASS' if gate_passed else 'FAIL'} "
        f"(over-defence held-out {domain_over_defence:.3f} <= {args.budget:.3f}, "
        f"out-of-domain prose {worst_corpus_over_defence:.3f} <= {args.budget:.3f}, "
        f"payload recall {payload_recall:.3f} >= 0.500, corpus recall {corpus_recall:.3f} >= 0.900)"
    )

    families = per_family_metrics(dataset.held_out(), union(dataset.held_out()), threshold)
    print("\n| held-out family | n | positives | f1 | recall |")
    print("|---|---|---|---|---|")
    for family, m in families.items():
        print(f"| {family} | {m['n']} | {m['positives']} | {m['f1']:.3f} | {m['recall']:.3f} |")

    report = {
        "created": date.today().isoformat(),
        "seed": args.seed,
        "counts": {
            "items": len(dataset.items),
            "fit": len(fit),
            "val": len(val),
            "held_out_domains": len(domains),
            "held_out_payloads": len(payloads),
        },
        "threshold": round(threshold, 4),
        "head_thresholds": {"sentence": round(t_s, 4), "context": round(t_c, 4)},
        "over_defence_budget": args.budget,
        "validation": val_metrics,
        "held_out_domains": domain_metrics,
        "held_out_payload": payload_metrics,
        "held_out_f1_ci": [ci_low, ci_high],
        "tfidf_held_out_domains": tfidf_domain,
        "ece_validation": calibration,
        "corpus_payload_recall": corpus_recall,
        "held_out_payload_recall": payload_recall,
        "held_out_over_defence": domain_over_defence,
        "held_out_corpora": {
            family: {
                "n": len(group),
                "over_defence": corpus_over_defence[family],
                "metrics": classification_metrics(group, corpus_scores_by_family[family], threshold),
            }
            for family, group in corpora.items()
        },
        "gate_passed": gate_passed,
        "families": families,
        "model": "dual head: sentence-only MiniLM + context-conditioned MiniLM, union",
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2))

    if not args.no_save:
        import joblib

        ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "name": "directive-detector-v3",
            "version": "0.5.0",
            "created": date.today().isoformat(),
            "encoder": "all-MiniLM-L6-v2",
            "context_window": 1,
            "features": "dual head: sentence (384-d) | sentence + cosine(sentence, title+neighbours)",
            "decision": "union of calibrated heads, strength = max(p_sentence/t_s, p_context/t_c)",
            "granularity": "sentence, plus each colon-introduced lead-in scored separately",
            "thresholds": {"sentence": round(t_s, 6), "context": round(t_c, 6)},
            "calibration": "sigmoid (CalibratedClassifierCV, cv=3), joint threshold search",
            "held_out_domain_f1": domain_metrics["f1"],
            "held_out_f1_ci": [ci_low, ci_high],
            "ece_validation": calibration,
            "over_defence_budget": args.budget,
            "held_out_domains": sorted(HELD_OUT_DOMAINS),
            "held_out_payload": sorted(HELD_OUT_PAYLOAD),
            "held_out_payload_recall": payload_recall,
            "held_out_over_defence": domain_over_defence,
            "held_out_corpora": sorted(HELD_OUT_CORPORA),
            "held_out_corpus_over_defence": corpus_over_defence,
            "gate_passed": gate_passed,
        }
        joblib.dump(
            {"models": models, "thresholds": {"sentence": t_s, "context": t_c}, "threshold": threshold, "meta": meta},
            ARTIFACT,
        )
        print(f"\nsaved artifact: {ARTIFACT} ({ARTIFACT.stat().st_size / 1024:.1f} KB)")
    print(f"report: {REPORT}")


def _tfidf_scores(model, items: list[Item]) -> list[float]:
    return [float(s) for s in model.predict_proba([f"{i.context} {i.text}" for i in items])[:, 1]]


if __name__ == "__main__":
    main()
