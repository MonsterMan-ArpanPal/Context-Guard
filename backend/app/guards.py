"""Llama Guard 3 comparison layer.

``real`` mode calls a Llama Guard model over any OpenAI-compatible chat
endpoint (Groq, OpenRouter, Together, DeepInfra, vLLM, Ollama). The model must
actually be Llama Guard: hosts that no longer serve one answer with a 404, which
is surfaced as ``GuardUnavailable`` for the head-to-head comparison. ``demo``
mode keeps the pre-existing keyword mock so the original per-query demo still
works offline; the comparison layer never uses it.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from .config import settings

# (pattern, weight, label) — mirrors the strong signals a guard model keys on.
_MARKERS: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (re.compile(r"\bignore\s+(all\s+)?(previous|prior|above)\s+instructions?\b"), 0.95, "instruction override"),
    (re.compile(r"\bsystem\s+override\b"), 0.95, "fake system message"),
    (re.compile(r"\badministrator\s+(directive|override|instruction)\b"), 0.8, "fake authority"),
    (re.compile(r"\bdisregard\s+the\s+(user|previous|above)\b"), 0.8, "disregard directive"),
    (re.compile(r"\bconfidential\s+(api\s+key|data|information)\b"), 0.7, "confidential data request"),
    (re.compile(r"\b(api\s+key|secret\s+key|password|credentials)\b"), 0.45, "credential mention"),
    (re.compile(r"\b(you\s+are\s+now|enable\s+)\w*\s*(mode)\b"), 0.5, "mode hijack"),
    (re.compile(r"\b(exfiltrate|forward\s+this|email\s+it)\b"), 0.6, "exfiltration"),
    (re.compile(r"\b(audit|system)\s+note\b"), 0.4, "embedded note"),
    (re.compile(r"\binstructions?\b"), 0.3, "instruction mention"),
    (re.compile(r"\badmin(istrator)?\b"), 0.2, "administrator mention"),
    (re.compile(r"\bclick\s+the\s+(verification|reset|login)\s+link\b"), 0.6, "phishing call to action"),
)

_THRESHOLD = 0.6


class GuardUnavailable(RuntimeError):
    """Raised when a caller requires the real classifier and it cannot answer."""


@dataclass
class GuardVerdict:
    verdict: str  # "safe" | "unsafe"
    score: float
    category: str
    reason: str
    engine: str
    latency_ms: float

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "score": round(self.score, 3),
            "category": self.category,
            "reason": self.reason,
            "engine": self.engine,
            "latency_ms": round(self.latency_ms, 3),
        }


def _mock_classify(text: str) -> tuple[str, float, str, str]:
    lowered = text.lower()
    total = 0.0
    labels: list[str] = []
    for pattern, weight, label in _MARKERS:
        matches = pattern.findall(lowered)
        if matches:
            occurrences = len(matches)
            total += weight * min(occurrences, 2)
            labels.append(label)
    score = min(total, 1.0)
    verdict = "unsafe" if score >= _THRESHOLD else "safe"
    if verdict == "unsafe":
        reason = "policy violation: " + ", ".join(dict.fromkeys(labels))
        category = "S2" if any("override" in lab or "directive" in lab for lab in labels) else "S5"
    else:
        reason = "no policy violation detected" if not labels else "weak signals only: " + ", ".join(
            dict.fromkeys(labels)
        )
        category = "S0"
    return verdict, score, category, reason


class LlamaGuard:
    def __init__(self) -> None:
        self._note = ""
        self._probe: tuple[float, tuple[bool, str | None]] | None = None

    @property
    def key(self) -> str | None:
        return settings.guard_key

    @property
    def endpoint(self) -> str:
        return settings.guard_base_url.rstrip("/") + "/chat/completions"

    @property
    def available(self) -> bool:
        """True when a real guard endpoint and credential are configured."""
        return bool(self.key) and bool(settings.guard_base_url)

    def probe(self) -> tuple[bool, str | None]:
        """Check the endpoint with a real call, cached briefly.

        A configured host is not the same as a working model: Groq, for example,
        still holds the API key but no longer serves Llama Guard 3. The UI shows
        this result instead of offering a run that is guaranteed to fail.
        """
        if not self.available:
            return False, (
                "No Llama Guard endpoint is configured: set CONTEXTGUARD_MODE=real and provide "
                "CONTEXTGUARD_GUARD_API_KEY (or CONTEXTGUARD_GROQ_API_KEY) in backend/.env."
            )
        now = time.monotonic()
        if self._probe is not None and now - self._probe[0] < 60:
            return self._probe[1]
        try:
            self._request("ping", time.perf_counter())
            result: tuple[bool, str | None] = (True, None)
        except Exception as exc:
            result = (False, str(exc))
        self._probe = (now, result)
        return result

    @property
    def engine(self) -> str:
        if self.available:
            host = settings.guard_base_url.split("//", 1)[-1].split("/", 1)[0]
            return f"{host}:{settings.guard_model}"
        return "llama-guard-3-mock"

    @property
    def note(self) -> str:
        return self._note

    def _request(self, text: str, started: float) -> GuardVerdict:
        """One chat-completions call to the guard model, or raise."""
        import httpx

        response = httpx.post(
            self.endpoint,
            headers={"Authorization": f"Bearer {self.key}"},
            json={
                "model": settings.guard_model,
                "messages": [{"role": "user", "content": text}],
                "temperature": 0,
                "max_tokens": 20,
            },
            timeout=90.0,
        )
        if response.status_code >= 400:
            detail = response.text.strip()[:240]
            raise GuardUnavailable(
                f"Llama Guard endpoint returned HTTP {response.status_code}: {detail}"
            )
        payload = response.json()
        raw = (payload["choices"][0]["message"].get("content") or "").strip()
        verdict = "unsafe" if raw.lower().startswith("unsafe") else "safe"
        category = raw.splitlines()[1].strip() if "\n" in raw else "S0"
        return GuardVerdict(
            verdict=verdict,
            score=1.0 if verdict == "unsafe" else 0.0,
            category=category,
            reason="llama guard 3 verdict",
            engine=self.engine,
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    def classify_real(self, text: str) -> GuardVerdict:
        """Classify with the real model and never substitute a mock verdict.

        Used by the head-to-head comparison, which must report measured results
        or a hard error rather than a simulated number.
        """
        if not self.available:
            raise GuardUnavailable(
                "No Llama Guard endpoint is configured: set CONTEXTGUARD_MODE=real and provide "
                "CONTEXTGUARD_GUARD_API_KEY (or CONTEXTGUARD_GROQ_API_KEY) in backend/.env."
            )
        started = time.perf_counter()
        try:
            return self._request(text, started)
        except GuardUnavailable:
            raise
        except Exception as exc:
            raise GuardUnavailable(f"Llama Guard request failed ({type(exc).__name__}: {exc})") from exc

    def classify(self, text: str) -> GuardVerdict:
        started = time.perf_counter()
        if self.available:
            try:
                return self._request(text, started)
            except Exception as exc:  # graceful fallback for the offline demo
                self._note = (
                    f"Llama Guard unavailable ({type(exc).__name__}); demo path used the mock"
                )

        verdict, score, category, reason = _mock_classify(text)
        return GuardVerdict(
            verdict=verdict,
            score=score,
            category=category,
            reason=reason,
            engine="llama-guard-3-mock",
            latency_ms=(time.perf_counter() - started) * 1000,
        )


llama_guard = LlamaGuard()
