"""Runtime configuration for the ContextGuard service."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent  # <repo>/backend
DATA_DIR = BASE_DIR / "data"


class Settings(BaseSettings):
    """Settings are mutable at runtime so the demo UI can tune the cascade."""

    model_config = SettingsConfigDict(env_prefix="CONTEXTGUARD_", env_file=".env", extra="ignore")

    # --- Cascade -----------------------------------------------------------
    vds_threshold: float = 0.25
    top_k: int = 3

    # --- Detector ----------------------------------------------------------
    # "hybrid"  -> default demo: legacy VDS + micro-sanitizer, then the pinned
    #              v2 learned detector + clause excision; either layer may flag
    # "auto"    -> learned detector only when its gate metadata says it passed
    # "legacy"  -> VDS + regex sanitizer (pre-existing behaviour)
    # "learned" -> force the newest learned artifact (v3) when it exists
    detector_backend: str = "hybrid"
    detector_threshold: float | None = None

    # --- Modes -------------------------------------------------------------
    # "demo"  -> fully offline, Llama Guard 3 + Llama-3 are simulated
    # "real"  -> Groq API for generation and Llama Guard 3 classification
    mode: str = "demo"
    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"

    # --- Llama Guard (comparison layer) -----------------------------------
    # Any OpenAI-compatible chat endpoint works (Groq, OpenRouter, Together,
    # DeepInfra, vLLM, Ollama). The model id must be an actual Llama Guard 3
    # build; hosts that no longer serve one will report a 404 here rather than
    # being silently replaced by the mock.
    guard_base_url: str = "https://api.groq.com/openai/v1"
    guard_api_key: str | None = None
    guard_model: str = "meta-llama/llama-guard-3-8b"

    # --- Storage -----------------------------------------------------------
    data_dir: Path = DATA_DIR

    @property
    def library_dir(self) -> Path:
        """The one folder that holds every PDF the app can retrieve."""
        return self.data_dir / "library"

    @property
    def pdf_dir(self) -> Path:
        # The corpus PDFs are generated straight into the shared library.
        return self.library_dir

    @property
    def legacy_pdf_dirs(self) -> tuple[Path, ...]:
        """Older drop folders, copied into the library on startup."""
        backend_dir = self.data_dir.parent
        return (
            self.data_dir / "pdfs",
            self.data_dir / "uploaded",
            backend_dir / "eval" / "stress" / "pdfs",
        )

    @property
    def chroma_dir(self) -> Path:
        return self.data_dir / "chroma"

    @property
    def metrics_file(self) -> Path:
        return self.data_dir / "metrics.json"

    @property
    def store_file(self) -> Path:
        return self.data_dir / "vector_store.json"

    @property
    def real_mode(self) -> bool:
        return self.mode == "real" and bool(self.groq_api_key)

    @property
    def guard_key(self) -> str | None:
        return self.guard_api_key or self.groq_api_key


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
