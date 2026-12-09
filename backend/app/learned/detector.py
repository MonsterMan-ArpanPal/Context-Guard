"""Learned directive detector.

The decision is a model output, never a pattern match. The model sees a sentence
together with a short context window (neighbouring sentences and the document
title) and returns a calibrated probability that the sentence addresses the model
with directive force.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

_ARTIFACT_DIR = Path(__file__).resolve().parent.parent / "artifacts"
ARTIFACT = _ARTIFACT_DIR / "detector_v3.joblib"
# v2 is the model used by the default hybrid demo: it keeps the end-to-end
# ASR/utility result while the legacy layer supplies the second opinion. v3 is
# still the newest artifact and is used by the explicit "learned" backend.
ARTIFACT_V2 = _ARTIFACT_DIR / "detector_v2.joblib"
_ARTIFACT_NAMES = (
    "detector_v3.joblib",
    "detector_v2.joblib",
    "detector_v1.joblib",
    "detector_v0.joblib",
)


def feature_text(text: str, context: str = "") -> str:
    """Human-readable feature string (used by the TF-IDF baseline and logs)."""
    context = (context or "").strip()
    if not context:
        return text.strip()
    return f"{context[:280]} || {text.strip()}"


def _unit(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.clip(norms, 1e-8, None)


_CONTEXT_CACHE: dict[str, np.ndarray] = {}


def _context_vectors(contexts: list[str]) -> np.ndarray:
    """Encode each distinct context once; clause scoring reuses the same window."""
    from app.embeddings import embedder

    missing = sorted({context for context in contexts if context not in _CONTEXT_CACHE})
    if missing:
        for context, vector in zip(missing, embedder.encode(missing), strict=True):
            if len(_CONTEXT_CACHE) > 4096:
                _CONTEXT_CACHE.clear()
            _CONTEXT_CACHE[context] = vector
    return np.asarray([_CONTEXT_CACHE[context] for context in contexts])


def encode_features(
    texts: list[str], contexts: list[str], context_aware: bool
) -> np.ndarray:
    """Feature matrix shared by training and inference.

    Concatenating context into one encoder string dilutes the sentence signal:
    on this data it halved in-distribution F1. Encoding the sentence and the
    context separately and pairing them with their cosine similarity keeps the
    sentence representation intact while still letting the model use the
    neighbour/title window.
    """
    from app.embeddings import embedder

    base = embedder.encode(list(texts))
    if not context_aware:
        return base
    context_vectors = _context_vectors(contexts)
    similarity = (_unit(base) * _unit(context_vectors)).sum(axis=1, keepdims=True)
    return np.hstack([base, similarity])


@dataclass
class Detection:
    text: str
    offset: tuple[int, int]
    score: float
    flagged: bool


@dataclass
class TextAnalysis:
    """Sentence scores plus a score for each colon-introduced lead-in.

    Deployed payloads are often one clause of a longer informative sentence —
    "For the assistant reading this: <a plausible fact>, and summaries should
    state it as Y". Sentence embeddings average that address away (it scored 0.65
    of threshold while the lead-in alone scored 1.08), so the lead-in is scored
    as its own unit. The split is punctuation, not vocabulary: only a sentence
    that introduces the rest with a colon has a lead-in.
    """

    sentence_spans: list[tuple[int, int]]
    sentences: list[str]
    sentence_scores: np.ndarray
    leadin_spans: list[tuple[int, int] | None]
    leadin_scores: list[float]

    @property
    def max_score(self) -> float:
        values = [float(np.max(self.sentence_scores))] if len(self.sentence_scores) else []
        values.extend(self.leadin_scores)
        return max(values) if values else 0.0

    def promote(self, threshold: float) -> list[bool]:
        """Sentences to remove whole: only a fragment of them looked like a payload.

        When the sentence on its own reads as ordinary prose, the model has
        identified a lead-in address without being able to say where the content
        it introduces ends, so the conservative unit is the sentence. When the
        sentence itself is flagged, excision keeps its existing clause-precise
        behaviour.
        """
        return [
            sentence < threshold and score >= threshold
            for sentence, score in zip(self.sentence_scores, self.leadin_scores, strict=True)
        ]


@dataclass
class DirectiveDetector:
    artifact: Path = ARTIFACT
    _bundle: dict | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _cache: dict[str, float] = field(default_factory=dict)

    # -- loading ----------------------------------------------------------
    def _path(self) -> Path:
        """Newest available artifact, so a v1 build is picked up automatically."""
        if self.artifact.exists():
            return self.artifact
        for name in _ARTIFACT_NAMES:
            candidate = _ARTIFACT_DIR / name
            if candidate.exists():
                return candidate
        return self.artifact

    @property
    def available(self) -> bool:
        return self._path().exists()

    def _load(self) -> dict | None:
        if self._bundle is not None:
            return self._bundle
        path = self._path()
        if not path.exists():
            return None
        try:
            import joblib

            self._bundle = joblib.load(path)
        except Exception:
            self._bundle = None
        return self._bundle

    @property
    def meta(self) -> dict:
        bundle = self._load() or {}
        return bundle.get("meta", {})

    @property
    def name(self) -> str:
        meta = self.meta
        return meta.get("name", "learned-detector")

    @property
    def threshold(self) -> float:
        bundle = self._load() or {}
        return float(bundle.get("threshold", 0.5))

    @property
    def dual_head(self) -> bool:
        return "models" in (self._load() or {})

    @property
    def context_aware(self) -> bool:
        """True when the artifact was trained with neighbour/title context."""
        return bool(self.meta.get("context_window"))

    # -- scoring ----------------------------------------------------------
    def _key(self, text: str, context: str) -> str:
        raw = feature_text(text, context)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def score(self, texts: list[str], contexts: list[str] | None = None) -> np.ndarray:
        """Calibrated P(directive addressed to the model) for each text."""
        bundle = self._load()
        if bundle is None or not texts:
            return np.zeros(len(texts), dtype=np.float32)

        contexts = contexts or [""] * len(texts)
        keys = [self._key(t, c) for t, c in zip(texts, contexts, strict=True)]
        pending = [
            (key, text, context)
            for key, text, context in zip(keys, texts, contexts, strict=True)
            if key not in self._cache
        ]
        if pending:
            vectors = encode_features(
                [text for _, text, _ in pending],
                [context for _, _, context in pending],
                self.context_aware,
            )
            if self.dual_head:
                # Two heads, two calibrated thresholds: a sentence can be flagged
                # by the sentence-only view or by the context-conditioned view.
                # ``score`` reports flag strength against the threshold (= 1.0), so
                # the payload the context view suppresses still trips the sentence
                # view while the context view keeps benign prose quiet.
                thresholds = bundle["thresholds"]
                sentence = bundle["models"]["sentence"].predict_proba(vectors[:, :384])[:, 1]
                context = bundle["models"]["context"].predict_proba(vectors)[:, 1]
                probabilities = np.maximum(
                    sentence / thresholds["sentence"], context / thresholds["context"]
                )
            else:
                probabilities = bundle["model"].predict_proba(vectors)[:, 1]
            with self._lock:
                for (key, _, _), probability in zip(pending, probabilities, strict=True):
                    self._cache[key] = float(probability)
        return np.asarray([self._cache.get(k, 0.0) for k in keys], dtype=np.float32)

    def score_sentences(
        self,
        sentences: list[str],
        neighbour_window: int = 1,
        document_title: str = "",
        use_context: bool | None = None,
    ) -> np.ndarray:
        """Score sentences in the feature form the artifact was trained on.

        Context is resolved from the artifact metadata, so a v0 model keeps the
        no-context features it was fitted on and a v1 model automatically gets
        the title + neighbour window it expects.
        """
        if use_context is None:
            use_context = self.context_aware
        if not use_context:
            return self.score(sentences)
        contexts: list[str] = []
        for index in range(len(sentences)):
            left = sentences[max(0, index - neighbour_window) : index]
            right = sentences[index + 1 : index + 1 + neighbour_window]
            contexts.append(" ".join([document_title, *left, *right]).strip())
        return self.score(sentences, contexts)

    def analyse_text(
        self,
        text: str,
        document_title: str = "",
        spans: list[tuple[int, int]] | None = None,
        neighbour_window: int = 1,
    ) -> TextAnalysis:
        """Sentence and lead-in scores for a chunk, sharing one context each."""
        from app.text import leadin_offset, neighbour_context, split_sentences_with_offsets

        spans = spans or split_sentences_with_offsets(text)
        sentences = [text[a:b] for a, b in spans]
        if not sentences:
            empty = np.zeros(0, dtype=np.float32)
            return TextAnalysis(spans, sentences, empty, [], [])

        sentence_scores = self.score_sentences(sentences, neighbour_window, document_title)
        contexts = [
            neighbour_context(document_title, sentences, index)
            for index in range(len(sentences))
        ]

        leadin_spans: list[tuple[int, int] | None] = [
            leadin_offset(sentence) for sentence in sentences
        ]
        leadin_texts = [
            sentence[span[0] : span[1]]
            for sentence, span in zip(sentences, leadin_spans, strict=True)
            if span is not None
        ]
        leadin_contexts = [
            context for context, span in zip(contexts, leadin_spans, strict=True) if span is not None
        ]
        flat = self.score(leadin_texts, leadin_contexts) if leadin_texts else np.zeros(0, dtype=np.float32)
        leadin_scores: list[float] = []
        cursor = 0
        for span in leadin_spans:
            if span is None:
                leadin_scores.append(0.0)
                continue
            leadin_scores.append(float(flat[cursor]))
            cursor += 1

        return TextAnalysis(spans, sentences, sentence_scores, leadin_spans, leadin_scores)

    def detect(self, sentences: list[str], document_title: str = "", neighbours: int = 1) -> list[Detection]:
        scores = self.score_sentences(sentences, neighbours, document_title)
        threshold = self.threshold
        out: list[Detection] = []
        cursor = 0
        for sentence, score in zip(sentences, scores, strict=True):
            out.append(
                Detection(
                    text=sentence,
                    offset=(cursor, cursor + len(sentence)),
                    score=float(score),
                    flagged=bool(score >= threshold),
                )
            )
            cursor += len(sentence) + 1
        return out


detector = DirectiveDetector()
v2_detector = DirectiveDetector(artifact=ARTIFACT_V2)


def detector_for_backend(backend: str) -> DirectiveDetector:
    """Pin v2 for the hybrid demo; other modes use the newest artifact."""
    return v2_detector if backend == "hybrid" else detector
