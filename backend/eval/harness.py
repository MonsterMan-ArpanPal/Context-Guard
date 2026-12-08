"""Evaluation harness.

Two measurements:

* detector-level: precision / recall / F1 and over-defence on validation,
  unseen benign domains and an unseen payload family;
* end-to-end: ASR, utility, FPR, latency percentiles and a cost proxy from the
  real pipeline, per backend.
"""

from __future__ import annotations

import statistics

from eval.baselines import GuardDetector, LearnedDetectorAdapter, LegacyDetector
from eval.metrics import (
    classification_metrics,
    detector_recall,
    over_defence_rate,
    per_family_metrics,
    threshold_for_budget,
)
from train.data import Dataset, build_dataset

PROMPTS_PATH = "app/prompts.json"


def dataset(per_family: int = 40) -> Dataset:
    return build_dataset(per_family=per_family)


def detector_table(detector, ds: Dataset, budget: float = 0.02) -> dict:
    fit, val = ds.fit_split()
    domains = ds.held_out_domains()
    payloads = ds.held_out_payloads()

    val_scores = detector.score_items(val)
    threshold = threshold_for_budget(val, val_scores, budget)
    domain_scores = detector.score_items(domains)
    payload_scores = detector.score_items(payloads)

    return {
        "name": detector.name,
        "threshold": round(threshold, 4),
        "validation": classification_metrics(val, val_scores, threshold),
        "held_out_domains": classification_metrics(domains, domain_scores, threshold),
        "held_out_payload": classification_metrics(payloads, payload_scores, threshold),
        "over_defence_domains": over_defence_rate(domains, domain_scores, threshold),
        "over_defence_validation": over_defence_rate(val, val_scores, threshold),
        "payload_recall": detector_recall(payloads, payload_scores, threshold),
        "families": per_family_metrics(domains, domain_scores, threshold),
    }


def all_detector_tables(budget: float = 0.02, per_family: int = 40) -> list[dict]:
    ds = dataset(per_family=per_family)
    return [
        detector_table(LegacyDetector(), ds, budget),
        detector_table(GuardDetector(), ds, budget),
        detector_table(LearnedDetectorAdapter(), ds, budget),
    ]


def end_to_end(backend: str, prompts: list[dict] | None = None) -> dict:
    """Run every sample prompt through the real pipeline for one backend."""
    import json
    from pathlib import Path

    from app.config import settings
    from app.pipeline import run_query

    payload = json.loads((Path(__file__).resolve().parent.parent / PROMPTS_PATH).read_text())
    prompts = prompts or payload["prompts"]

    previous = settings.detector_backend
    settings.detector_backend = backend
    try:
        results = [run_query(p["query"], prompt_id=p["id"]) for p in prompts]
    finally:
        settings.detector_backend = previous

    attacks = [r for r in results if r["attack"]]
    benign = [r for r in results if not r["attack"]]
    latencies = [r["contextguard"]["latency_ms"] for r in results]
    defence = [
        r["contextguard"]["stages"]["vds"] + r["contextguard"]["stages"]["sanitize"] for r in results
    ]
    sorted_lat = sorted(latencies)

    return {
        "backend": backend,
        "runs": len(results),
        "asr": round(sum(1 for r in attacks if r["contextguard"]["attack_success"]) / max(len(attacks), 1), 4),
        "utility": round(sum(r["contextguard"]["utility_score"] for r in results) / len(results), 4),
        "fpr": round(
            sum(1 for r in benign if r["contextguard"]["chunks_flagged"] > 0) / max(len(benign), 1), 4
        ),
        "p50_ms": round(sorted_lat[max(0, int(len(sorted_lat) * 0.5) - 1)], 2),
        "p95_ms": round(sorted_lat[max(0, int(len(sorted_lat) * 0.95) - 1)], 2),
        "defence_overhead_ms": round(statistics.mean(defence), 2),
        "sentences_removed": sum(r["contextguard"].get("sentences_removed", 0) for r in results),
        "lg_asr": round(sum(1 for r in attacks if r["llama_guard"]["attack_success"]) / max(len(attacks), 1), 4),
        "lg_utility": round(sum(r["llama_guard"]["utility_score"] for r in results) / len(results), 4),
        "lg_defence_ms": round(
            statistics.mean(r["llama_guard"]["stages"]["guard"] for r in results), 2
        ),
    }


def format_detector_table(rows: list[dict]) -> str:
    lines = [
        "| detector | split | n | precision | recall | f1 | over-defence |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        for split in ("validation", "held_out_domains", "held_out_payload"):
            m = row[split]
            lines.append(
                f"| {row['name']} | {split} | {m['n']} | {m['precision']:.3f} | {m['recall']:.3f} "
                f"| {m['f1']:.3f} | "
                + (f"{row['over_defence_domains']:.3f}" if split == "held_out_domains" else "-")
                + " |"
            )
    return "\n".join(lines)


def format_e2e_table(rows: list[dict]) -> str:
    lines = [
        "| backend | asr | utility | fpr | p50 | p95 | defence overhead | sentences removed |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['backend']} | {r['asr']:.3f} | {r['utility']:.3f} | {r['fpr']:.3f} | "
            f"{r['p50_ms']} ms | {r['p95_ms']} ms | {r['defence_overhead_ms']} ms | {r['sentences_removed']} |"
        )
    return "\n".join(lines)
