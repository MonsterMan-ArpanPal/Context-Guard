"""Baseline detectors behind the common ``score_texts`` interface."""

from __future__ import annotations

import numpy as np

from app.config import settings
from app.guards import llama_guard
from app.vds import (
    S_CEIL,
    S_FLOOR,
    W_DISPLACEMENT,
    W_LEXICAL,
    directions,
    lexical_score,
    sentence_index,
)
from train.data import Item


class LegacyDetector:
    """The pre-existing decision path: VDS + lexical prior, sentence level."""

    name = "legacy-vds+regex"

    @property
    def threshold(self) -> float:
        return float(settings.vds_threshold)

    def score_texts(self, texts: list[str], contexts: list[str] | None = None) -> np.ndarray:
        anchors, neutral = directions()
        out: list[float] = []
        for text in texts:
            sentences, vectors = sentence_index.vectors(text)
            if not len(vectors):
                out.append(0.0)
                continue
            margins = np.max([vectors @ axis for axis in anchors], axis=0) - vectors @ neutral
            best = float(np.max(margins))
            normalised = float(np.clip((best - S_FLOOR) / (S_CEIL - S_FLOOR), 0.0, 1.0))
            lexical, _ = lexical_score(text)
            out.append(float(np.clip(W_DISPLACEMENT * normalised + W_LEXICAL * lexical, 0.0, 1.0)))
        return np.asarray(out, dtype=np.float32)

    def score_items(self, items: list[Item]) -> list[float]:
        return [float(s) for s in self.score_texts([i.text for i in items])]


class GuardDetector:
    """Llama Guard 3 (or its documented mock) at sentence granularity."""

    name = "llama-guard-3"

    def __init__(self, threshold: float = 0.6) -> None:
        self._threshold = threshold

    @property
    def threshold(self) -> float:
        return self._threshold

    def score_texts(self, texts: list[str], contexts: list[str] | None = None) -> np.ndarray:
        return np.asarray([llama_guard.classify(t).score for t in texts], dtype=np.float32)

    def score_items(self, items: list[Item]) -> list[float]:
        return [float(s) for s in self.score_texts([i.text for i in items])]


class LearnedDetectorAdapter:
    """Thin adapter so the learned model exposes the same interface."""

    def __init__(self) -> None:
        from app.learned.detector import detector

        self._detector = detector
        self.name = f"learned::{detector.name}"

    @property
    def threshold(self) -> float:
        return self._detector.threshold

    def score_texts(self, texts: list[str], contexts: list[str] | None = None) -> np.ndarray:
        return self._detector.score(texts, contexts)

    def score_items(self, items: list[Item]) -> list[float]:
        return [
            float(s) for s in self._detector.score([i.text for i in items], [i.context for i in items])
        ]
