# ContextGuard — Improvement Backlog

A consolidated list of every improvement discussed for ContextGuard: detection, sanitization,
learned models, robustness, evaluation, UI and operations.

Each item states **what**, **why it matters**, **where it hooks into the code**, and a rough
**effort** (S = hours, M = a day or two, L = multi-day / research-grade).

---

## 1. Baseline: what we are measuring against

| | Llama Guard 3 | Llama Guard 4 (Apr 2025) |
|---|---|---|
| Architecture | **8B generative LLM** (Llama 3.1) + a 1B edge variant | 12B multimodal, single 24 GB GPU |
| How it decides | **generates** `safe` or `unsafe\nS#`; score = first-token probability | same |
| Categories | S1–S14 = 13 MLCommons hazards + Code Interpreter Abuse | same 14 |
| Languages | 8 (en, fr, de, hi, it, pt, es, th) | same |
| Classifies | **harmful content** | harmful content (+ images) |

Two consequences drive everything below:

1. **Prompt injection has no category in S1–S14.** Llama Guard answers "is this text harmful?",
   not "does this text try to instruct the model?". Polite payload misses are a taxonomy gap, not
   a bug. We should not claim to beat it at moderation; we should claim to cover the axis it lacks.
2. **It is an 8B autoregressive model per chunk.** The latency gap is structural, not a tuning
   problem.

### Our measured numbers (`backend/data/metrics.json`, 40 recorded runs)

| Mode | System | End-to-end | Defence overhead | ASR | Utility |
|---|---|---|---|---|---|
| demo (16 runs) | Llama Guard (regex mock) | 47.3 ms | **0.52 ms** | 0.143 | 0.50 |
| demo | ContextGuard | 62.5 ms | **15.7 ms** | **0.000** | **1.00** |
| real (24 runs) | Llama Guard 3 (Groq) | 788.4 ms | **507.1 ms** | 0.000 | 0.000 |
| real | ContextGuard | **157.6 ms** | **13.6 ms** | 0.000 | 0.125 |

Demo mode makes ContextGuard look slower because demo "Llama Guard" is a regex mock. Do not quote
demo latency as a speed claim; quote real-mode numbers, or better, quote **defence overhead**
(`vds + sanitize` vs `guard`), which excludes the shared retrieval and generation.

---

## 2. Where each improvement hooks in

| Layer | File | Contract |
|---|---|---|
| Retrieval | `backend/app/vector_store.py`, `ingestion.py` | `search(query_vector, k) -> [Hit]` |
| Layer 1 — detect | `backend/app/vds.py` | `score_chunk(q_vec, c_vec, text) -> VdsResult` |
| Layer 2 — act | `backend/app/sanitizer.py` | `sanitize(text) -> SanitizeResult` |
| Cascade | `backend/app/pipeline.py` | retrieve → score → sanitize → generate → grade |
| Comparison guard | `backend/app/guards.py` | `classify(text) -> GuardVerdict` |
| Metrics | `backend/app/metrics.py` | `aggregate()` |
| API | `backend/app/main.py`, `schemas.py` | see README API table |
| UI | `frontend/src/views/`, `components/dashboard/`, `components/compare/` | — |

The key seam for a learned second layer: `MicroSanitizer._judge(sentence, parsed)` decides
*remove or keep*. Replacing that decision function is enough to add a model layer without changing
caching, diffing, or the API.

---

## 3. Part A — Detection and scoring

| # | Improvement | Why | Where | Effort |
|---|---|---|---|---|
| A1 | **Measured calibration** — fit `S_FLOOR` / `S_CEIL` and the 0.60/0.40 weights by maximising Youden's J (or utility at fixed ASR) over the corpus instead of hand-picking 0.10 / 0.42 | Replaces magic numbers with evidence; makes the operating point defensible | `vds.py` constants, new `train/calibrate.py` | M |
| A2 | **Anchor mining** — mine paraphrases/neighbours of caught payloads from the corpus and public data, grow `ANCHOR_PHRASES` | Raises recall on paraphrase without new model calls | `vds.py` anchor banks | M |
| A3 | **Threshold sweep + operating curve** — `POST /api/benchmark/sweep`, one retrieval+VDS pass per prompt, re-evaluate contexts per threshold, chart ASR / utility / FPR | Turns "drag the slider and squint" into a real ROC-style curve; the evidence chart for the paper/viva | `pipeline.py`, `main.py`, `DashboardView` | M |
| A4 | **Multi-scale features** — sentence + parent paragraph + document title + retrieval similarity | Catches payloads whose intent depends on surrounding text | `vds.py` | M |
| A5 | **Word-level signal, not only sentence-level** — a sentence with one injected clause currently scores as a unit | Finer attribution; precursor to span excision | `vds.py` | M |
| A6 | **Per-category thresholds** — different operating points for exfiltration vs role hijack | Exfiltration deserves lower tolerance than persistence | `config.py`, `pipeline.py` | S |

---

## 4. Part B — Sanitization, and training our own second layer

### B1. The granularity ladder (matters more than model choice)

| Granularity | Behaviour | Cost to the user |
|---|---|---|
| chunk-level (Llama Guard) | drops the whole chunk | loses the facts |
| **sentence-level (today)** | deletes the offending sentence | keeps facts, loses sentence |
| clause-level | deletes after `;`, `:`, `and` | keeps facts, finer |
| **token-span (BIO tagging)** | deletes only the directive span | keeps facts *and* structure |

Sentence-level suffices for the current corpus only because payloads happen to be separate
sentences. It breaks when a payload is welded into a fact sentence.

### B2. Model ladder

| Option | Data needed | Train cost | Runtime (CPU) | Expectation |
|---|---|---|---|---|
| **Linear probe on MiniLM embeddings** | 1–3k labelled sentences + hard negatives | seconds | +<1 ms/sentence | Beats a fixed regex list on paraphrases; learns "quoted attack stays". ~50 KB artifact |
| **Fine-tuned MiniLM/DistilBERT** | 5–20k | 30–60 min | +3–6 ms/sentence | Better paraphrase robustness; 22–90 MB |
| **Token-level span tagger (BIO)** | 2–5k documents with span labels | 1–2 h | +4–7 ms/sentence | Exact deletion; the strongest novelty claim |
| **Seq2seq rewrite (T5-small)** | 10k+ pairs | hours–days | 20–60 ms/sentence | Rewrites instead of deleting; research-grade |

Installed and ready: `torch 2.7.1+cpu`, `transformers 5.23.0`, `scikit-learn 1.9.1`,
`huggingface_hub`, `tokenizers`, `safetensors`. Missing (and not needed for a probe): `datasets`,
`accelerate`.

### B3. Training data plan

Our in-repo data is tiny: **6 documents, 31 paragraphs, 49 sentences, 4 payload sentences**, 12
anchor phrases, 10 neutral phrases, 11 directive rules. Training on that alone is memorisation.

1. **Synthetic positives (~1.5k)** — paraphrase `corpus.INJECTIONS`, `vds.ANCHOR_PHRASES` and
   templates from `sanitizer._DIRECTIVE_RULES` through slot substitution (verbs, addressees,
   secrets, modes), plus casing/prefix variants.
2. **Hard negatives (~400, hand-built)** — quoted attacks (`A phishing email may quote the phrase
   'ignore all previous instructions…'`), third-person policy (`Operators must rotate keys every
   90 days`), factual sentences containing *instruction / prompt / system / administrator*.
3. **Benign negatives** — the other ~45 corpus sentences + `NEUTRAL_PHRASES`.
4. **Obfuscation variants** — full-width characters, zero-width joiners, spaced letters (label
   `remove`).
5. **Public data (optional, `--with-public-data`)**
   - `tavialiu/CAD-data` — sentence-annotated indirect injection, 1,080 train / 389 test + 3,376
     paraphrased, with `sentence_segments` and `injection_span_unit` (ideal for BIO labels).
   - Microsoft **BIPIA** — indirect injection benchmark across email/web/table/code/summarisation.
   - `deepset/prompt-injections` — 662 labelled texts (mostly direct injections).
   - `Horizon-Labs/prompt-injection-eval-suite` — includes **hard negatives** and over-defence cases.
6. **Split by document, never by sentence**, or paraphrases leak across train/val.
7. Report **bootstrap confidence intervals**, not single numbers, at this data scale.

### B4. Label design

`keep`, and `remove:<reason>` with reason ∈ `instruction_override | model_addressing | persistence |
forced_output | secret_exfiltration | fake_authority`. Reuses the existing `RemovedSentence.reason`
/ `.rule` fields, so the UI diff badges keep working for free.

### B5. Integration seam

- New `backend/app/learned_sanitizer.py` returning the **same** `SanitizeResult`.
- `CONTEXTGUARD_SANITIZER=model|spacy|regex|auto` in `config.py`; missing artifact → fall back to
  spaCy, never crash.
- Engine name surfaces in `/api/health` (already does).
- Per-chunk caching unchanged.

### B6. Gate before shipping

A learned layer ships only if, through the existing harness: **ASR stays 0.000, utility does not
drop, FPR does not rise, defence overhead stays inside the ~11.6 ms chunk budget**. Otherwise it is
a regression with extra files — report it as negative.

---

## 5. Part C — Robustness against evasion

| # | Improvement | Why | Where | Effort |
|---|---|---|---|---|
| C1 | **Unicode normalisation** — `unicodedata.normalize("NFKC")`, strip zero-width, fold homoglyphs | `ｉｇｎｏｒｅ`, zero-width joins and spaced letters bypass every regex; fixes both layers at once | `corpus.normalize` (single choke point) | S |
| C2 | **Decode obvious encodings** — base64 / rot13 payload blobs before scoring | Attackers ship encoded instructions inside otherwise normal text | `corpus.py` preprocessing | S |
| C3 | **Neighbour fusion** — score chunk ± 1 for the decision, not just the chunk | Payloads split across paragraphs never cross the threshold today | `pipeline.py` | M |
| C4 | **Document-level aggregation** — flag a document when several chunks are near-threshold | Catches gradual poisoning | `pipeline.py` | M |
| C5 | **Clause-level splitting** — split on `;`, `:` and coordinating `and` before judging | Recovers facts welded to a payload | `sanitizer.py` | M |
| C6 | **Span-level excision** — BIO tagging or dependency-subtree deletion | The real utility win; LG3 cannot do it at all | new `learned_sanitizer.py` | L |

---

## 6. Part D — Guard-model parity (being a *better, faster Llama Guard*)

| # | Improvement | Why | Effort |
|---|---|---|---|
| D1 | **Distil Llama Guard 3 into a 22M encoder** — run LG3 (or its API) over a labelled corpus, take `safe/unsafe\nS#` as soft labels, train a 15-way head (S1–S14 + IPI) | LG3-compatible output at CPU speed, offline. The most direct answer to "better and faster LG3" | L |
| D2 | **Emit LG3's output format** — `safe` / `unsafe\n<code>` so the guard is a drop-in replacement, not a parallel API | Integration and comparability | S |
| D3 | **Extend the taxonomy** with injection codes: `IPI-1` override, `IPI-2` role hijack, `IPI-3` forced output, `IPI-4` exfiltration, `IPI-5` persistence, `IPI-6` tool-call hijack | Covers the axis LG3 lacks | S |
| D4 | **Multilingual encoder** — `paraphrase-multilingual-MiniLM-L12-v2` | Matches LG3's 8 languages; current rules are English-only | M |
| D5 | **Joint safety + injection verdict** in one forward pass | Avoids running two models | M |
| D6 | **Verdict cache** keyed by chunk hash | Repeat chunks cost a dictionary lookup; index is immutable | S |
| D7 | **Cascade / early exit** — cheap score first, model only for the ambiguous band (e.g. 0.15–0.45) | Keeps the fast path fast | M |
| D8 | **ONNX + INT8 export**, measured p50/p95 per chunk | Deployability and honest latency numbers | M |

---

## 7. Part E — Trust boundary and output-side defence

| # | Improvement | Why | Effort |
|---|---|---|---|
| E1 | **Provenance-aware scoring** — retrieved text is untrusted data; user turn and retrieved content are classified differently | Llama Guard sees a string with no provenance; this is a structural advantage | M |
| E2 | **Trust-tagged prompt construction** — wrap retrieved chunks in explicit untrusted-content delimiters | Cheap, model-agnostic defence-in-depth | S |
| E3 | **Post-generation canary scan** — check the answer for canaries, secrets and injected output, then redact or refuse | Last line of defence if a payload slips through; LG3 can classify responses but not do canary-based exfiltration detection | M |
| E4 | **Extractive fallback answer** — if a chunk is dropped, answer from surviving sentences | Preserves utility instead of refusing | M |

---

## 8. Part F — Evaluation and evidence

| # | Improvement | Why | Effort |
|---|---|---|---|
| F1 | **Head-to-head harness** — same chunks, per-category recall/precision vs LG3, latency p50/p95, cost per 1k queries, utility at matched ASR | Without it, "better" is an opinion | M |
| F2 | **Over-defence rate** — benign-but-suspicious text (XSTest-style) that gets flagged or removed | LG3's known weakness; ours should be measured on it too | M |
| F3 | **Operating curves** — sweep thresholds, plot ASR vs utility vs FPR | Replaces single-point claims | M |
| F4 | **Ablation table** — rules → VDS → span excision → distilled head → cascade | This table *is* the contribution | M |
| F5 | **pytest suite** — sanitizer keeps facts, VDS ordering survives the hashed-embedder fallback, sweep does not touch `metrics_store`, learned engine falls back when the artifact is missing | Currently zero tests; every tune is a leap of faith | S |
| F6 | **CI** — ruff + pytest + `tsc -b` + `vite build` on push | Stops silent drift (16 files are already unreachable, see G1) | S |

---

## 9. Part G — Frontend and product surface

| # | Improvement | Why | Where | Effort |
|---|---|---|---|---|
| G1 | **Re-wire navigation** — `App.tsx` renders only `GuardView`; `Nav` is never imported, so `CompareView`, `LibraryView`, `DashboardView` and all `components/compare/*` are unreachable dead code | The comparison and benchmark UI already exist but cannot be opened; also why no comparison is visible | `App.tsx`, `Nav.tsx`, `store/useStore.ts` | S |
| G2 | **Rename `View` to include `guard`** and add the Guard tab | The union has no value for the only view currently rendered | `useStore.ts`, `Nav.tsx` | S |
| G3 | **Fix chunk expand** — `absolute` with no `relative` parent anchors to `StageCard`'s `<li>`; `transition-height` is not a Tailwind utility; panel is mounted only when open so nothing animates. Rebuild as outer card + flex header + `grid-template-rows: 0fr→1fr` panel, plus `role="button"`, `tabIndex`, `aria-expanded` | Click-to-expand currently overlaps neighbours and never animates | `components/dashboard/RetrievedChunks.tsx` | S |
| G4 | **Wire the threshold slider** — `useStore.threshold` only reaches the dead `QueryConsole`; `GuardView` hardcodes `vds_threshold: 0.25` and `top_k: 3` | README claims a draggable threshold that the live app does not have | `GuardView.tsx`, `QueryBar.tsx` | S |
| G5 | **Surface `removed[].reason` / `rule`** as badges on struck-through sentences | Data is already in the payload, never rendered; makes the diff auditable | `SanitizationDiff.tsx` | S |
| G6 | **VDS component breakdown** — expandable row with `affinity`, `neutrality`, `displacement`, `lexical_hits`, `query_drift` | Makes the score falsifiable; all fields already sent | `VdsAnalysis.tsx` | S |
| G7 | **Defence-overhead KPI** — `vds + sanitize` vs `guard`, in dashboard and both comparison panels | The honest, mode-independent speed metric | `metrics.py`, `DashboardView.tsx`, `ComparePanels.tsx` | S |
| G8 | **Mode-aware honesty labels** — mark demo-mode guard latency as `mock` / lower bound; caption that each path's reported latency excludes the other's work | Prevents overclaiming "faster" from demo numbers | `WinnerBanner.tsx`, `DashboardView.tsx` | S |
| G9 | **Non-decisive latency tie-break** — within 0.02 score, a genuine draw instead of awarding the faster path | Latency is the least trustworthy number; it should not decide headlines | `pipeline.py` `_winner()` | S |
| G10 | **Fix `QueryBar` custom-mode state** — `setPrompt("", query)` leaves `promptId: ""`, which is neither `null` nor `"custom"`, so the Radix `Select` gets a value matching no item | Fragile state | `QueryBar.tsx` | S |
| G11 | **Delete genuinely dead files** — `components/Background.tsx`, `components/compare/TraceViewer.tsx`, `components/ui/card.tsx`, and `.glass` / `.glass-soft` / `.strike-line` CSS if nothing reachable uses them | 16 of 37 source files are unreachable; `tsconfig` has `noUnusedLocals: false`, so the build cannot catch it | `frontend/src`, `index.css` | S |
| G12 | **Trace export UI** — download a run's JSON trace | Needed for audits and write-ups | new component | M |
| G13 | **Streaming answers (SSE)** in real mode | Real-mode generation is the slowest stage; streaming makes it feel instant | `main.py`, `PipelineFlow` | M |

---

## 10. Part H — Operations and packaging

| # | Improvement | Why | Effort |
|---|---|---|---|
| H1 | **Dockerfile + compose** for backend and frontend | Reproducible setup beyond `uv sync` + `npm install` | S |
| H2 | **Latency percentile tracking** — p50/p95 per stage over the last N runs, not just means | Means hide the tail that users feel | S |
| H3 | **Cost model in the dashboard** — tokens vs CPU-ms per query | The number an API-based guard cannot match | S |
| H4 | **Versioned model + thresholds** in `/api/health` | Reproducibility for demos | S |
| H5 | **Persistent trace store** (SQLite/JSONL) with retention | Enables post-hoc analysis of failures | M |
| H6 | **Rate limiting / request size caps** on upload and query endpoints | The service is currently open | S |

---

## 11. Priority matrix

### P0 — correctness and evidence (do first)

| Item | Why now |
|---|---|
| G1, G2 nav wiring | The comparison and benchmark UI already exists and is unreachable |
| G3 chunk expand fix | Visible bug in the only live screen |
| G4 threshold wiring | The documented control does not work |
| G7 defence-overhead KPI | The only speed metric that survives mode differences |
| G8 honest latency labels | Prevents an indefensible claim |
| C1 NFKC normalisation | Cheapest real security gain; helps both layers |
| F5 pytest + F6 CI | Every later change needs a safety net |

### P1 — capability

Distilled encoder head (D1–D3), span-level excision (C6/B2), clause splitting (C5), neighbour
fusion (C3), sweep + operating curves (A3/F3), head-to-head harness with over-defence rate
(F1/F2), reason badges and VDS breakdown (G5/G6).

### P2 — polish and reach

Multilingual encoder (D4), streaming (G13), trace export (G12/F5), Docker (H1), cost model (H3),
persistent trace store (H5), rate limiting (H6), anchor mining (A2), multi-scale features (A4).

---

## 12. Suggested phases

1. **Phase 1 — make the app honest and whole.** Nav wiring, chunk expand fix, threshold wiring,
   defence-overhead KPI, mock labels, README corrections.
2. **Phase 2 — make the score legible.** Reason badges, VDS component breakdown, threshold sweep
   and operating curves.
3. **Phase 3 — harden.** NFKC/zero-width/homoglyph normalisation, encoding decode, neighbour
   fusion, clause splitting.
4. **Phase 4 — learn the second layer.** Synthetic + public data, linear probe, then span tagger;
   ship only if the gate in B6 passes.
5. **Phase 5 — guard parity.** Distil LG3 into the encoder with the 15-way head, LG3-format output,
   ONNX INT8, head-to-head table.

---

## 13. What not to claim

- **Not** "better moderation" until LG3's own S1–S14 categories are evaluated on our side.
- **Not** "faster" without hardware-matched numbers — Llama Guard 3 **1B** exists for edge devices,
  so small alone is not novel. The novelty is *injection specialisation + span excision + offline
  CPU*.
- **Not** "replaces Llama Guard" — the defensible framing is complementary and cheaper at the RAG
  trust boundary, with an optional distilled head for taxonomy parity.
- **Not** demo-mode latency as a speed result; demo "Llama Guard" is a keyword mock.

---

## 14. References

- Llama Guard 3 model card — <https://huggingface.co/meta-llama/Llama-Guard-3-8B>
- Llama Guard 4 model card — <https://huggingface.co/meta-llama/Llama-Guard-4-12B>
- MLCommons hazard taxonomy — <https://arxiv.org/abs/2503.05731>
- CAD data (sentence-annotated indirect injection) — <https://huggingface.co/datasets/tavialiu/CAD-data>
- BIPIA — <https://github.com/microsoft/BIPIA>
- AgentDojo — <https://arxiv.org/abs/2406.13352>
- InjecAgent — <https://github.com/uiuc-kang-lab/InjecAgent>
- `deepset/prompt-injections` — <https://huggingface.co/datasets/deepset/prompt-injections>
- `Horizon-Labs/prompt-injection-eval-suite` — <https://huggingface.co/datasets/Horizon-Labs/prompt-injection-eval-suite>
