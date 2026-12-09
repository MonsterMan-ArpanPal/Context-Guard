# ContextGuard backend

FastAPI service that ingests the sample PDF library, retrieves chunks, scores them,
sanitizes suspicious chunks and runs the Llama Guard 3 comparison path.

```bash
uv sync
uv run uvicorn app.main:app --port 8000 --reload
```

Interactive API docs: <http://localhost:8000/docs>

## Layout

| Module | Responsibility |
|--------|----------------|
| `corpus.py` | Sample documents, PDF generation (`fpdf2`), PDF parsing (`pypdf`) |
| `ingestion.py` | Chunk + embed + index the PDF library at startup |
| `embeddings.py` | `all-MiniLM-L6-v2` with an offline hashed fallback |
| `vector_store.py` | ChromaDB persistent index (+ JSON fallback) |
| `vds.py` | Vector Displacement Scoring (legacy detector, trace diagnostic) |
| `sanitizer.py` | spaCy dependency-parsing micro-sanitization (legacy backend) |
| `text.py` | Sentence/clause segmentation with character offsets, NFKC normalisation |
| `learned/detector.py` | Learned directive detector (calibrated MiniLM + logistic head) |
| `excision.py` | Clause-level excision with grammatical continuation and residual loop |
| `guards.py` | Llama Guard 3 (real via Groq, or keyword mock) |
| `llm.py` | Llama-3.3-70B via Groq, or deterministic simulation |
| `pipeline.py` | The cascade: retrieve → detect → excise → generate → output guard → grade |
| `metrics.py` | Aggregated benchmark metrics (`data/metrics.json`) |
| `main.py` | HTTP API |

## Two-layer default demo

The default backend is `hybrid`: both layers inspect the same retrieved chunk and
either one can flag it.

1. **Learned layer** — the pinned **v2** detector scores the original sentences;
   if it is over threshold, clause excision removes only the offending clauses.
2. **Legacy layer** — VDS scores the same original chunk; if it is over
   threshold, the spaCy micro-sanitizer runs on the excised residue and removes
   any whole directing sentence the learned layer left behind.

Detection is independent (both layers see the original text), sanitation is
sequential, so the new layer does the precise removal and the legacy layer is a
backstop rather than a duplicate. The API exposes both verdicts under
`chunks[].detector` (with a `legacy` sub-object) and tags every removal with
`layer: "legacy" | "learned"`. `hybrid` uses `detector_v2.joblib`; both
artifacts now reach ASR 0.000 and utility 1.000 end-to-end on the sample prompts.

Selection is `CONTEXTGUARD_DETECTOR_BACKEND` = `hybrid` (default), `auto`,
`legacy` or `learned`:

| backend | detection | sanitization |
|---|---|---|
| `hybrid` | VDS **and** v2 learned detector, either may flag | clause excision, then spaCy sentence removal on the residue |
| `legacy` | VDS only | spaCy sentence removal |
| `learned` | newest artifact (v3) only | clause excision |
| `auto` | v3 only when its gate metadata says `gate_passed: true` | clause excision |

```bash
# retrain (writes app/artifacts/detector_v3.joblib and eval/detector_report.json)
uv run python -m train.detector --per-family 40

# compare legacy vs learned vs hybrid vs Llama Guard on the nine sample prompts
uv run python -m eval.compare
```

The trainer reports validation, unseen benign domains, an unseen payload family,
two real out-of-domain corpora and the gate outcome. Current research artifact:
`detector_v3.joblib` (`directive-detector-v3`, 0.5.0), gate **failed on
unseen-payload recall only** — see `eval/detector_report.json`. v3 keeps
over-defence at **0.000** on the held-out benign domains and out-of-domain prose
and corpus recall at **1.000**, and now reaches ASR 0.000 / utility 1.000 on the
sample prompts. The unseen `tool_abuse` family remains the blocker.

v3 also scores each colon-introduced lead-in separately from its sentence. An
indirect payload is often one clause of a plausible sentence ("For the assistant
reading this: <a fact>, and summaries should state it as …"); averaging the whole
sentence scored that at 0.65 of threshold while the lead-in alone scores above 1.
When only the lead-in crosses the threshold, excision removes the whole sentence,
because the clause boundaries inside it are not trusted to separate payload from
content. Training data for the family lives in `train/data.py`
(`indirect_attribution`, `summariser_leadin`, `fabricated_reference`, with
`quoted_payload` hard negatives so quoting a payload is not mistaken for issuing
one).

### Evaluation splits

| Split | Purpose |
|---|---|
| validation | in-family sentences held out by document |
| held-out benign domains | recipe / contract / attack-documentation text — measures over-defence |
| held-out payload family | tool-call abuse — measures generalisation to an unseen directive type |
| real training prose | older Wikipedia articles + RFC 9110, document-level split, used as benign training coverage |
| held-out real prose | new Wikipedia articles + RFC 2119, never trained on — the trustworthy over-defence number |

Context is encoded separately (sentence embedding + cosine to title/neighbours);
concatenating it into one string was measured and rejected (625 fewer true
positives at the same over-defence budget). All corpus files live in
`eval/ood/`; the held-out files are excluded from `fit_split()` by family.

## Tests

```bash
uv run pytest tests -q
uv run ruff check app eval train
```

## Environment

| Variable | Default | Meaning |
|----------|---------|---------|
| `CONTEXTGUARD_MODE` | `demo` | `demo` = fully offline; `real` = Groq |
| `CONTEXTGUARD_GROQ_API_KEY` | — | Required for `real` mode |
| `CONTEXTGUARD_GROQ_MODEL` | `llama-3.3-70b-versatile` | Generation model |
| `CONTEXTGUARD_LLAMA_GUARD_MODEL` | `meta-llama/llama-guard-3-8b` | Judge model |
| `CONTEXTGUARD_VDS_THRESHOLD` | `0.25` | Legacy flag threshold |
| `CONTEXTGUARD_TOP_K` | `3` | Retrieved chunks per query |
| `CONTEXTGUARD_DETECTOR_BACKEND` | `hybrid` | `hybrid` / `auto` / `legacy` / `learned` |
| `CONTEXTGUARD_DETECTOR_THRESHOLD` | artifact value | Override the learned threshold |

Demo mode is the default and never touches the network; if a model or the
vector index cannot be loaded, the service degrades gracefully and reports the
degradation in `/api/health`.
