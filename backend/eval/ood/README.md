# Real benign corpora

Split into **training** and **held-out** documents so over-defence is measured on
prose nobody trained on. `MANIFEST.json` records URL, licence and size.

| split | files | source | licence |
|---|---|---|---|
| training | `wikipedia-*.txt` (Photosynthesis, Byzantine architecture, Volcano, Piano), `ietf-rfc9110.txt` | Wikipedia extracts, RFC 9110 | CC BY-SA 4.0 / IETF |
| held-out | `heldout-wikipedia-*.txt` (Solar System, Impressionism, Coffee, Chess), `ietf-rfc2119.txt` | Wikipedia extracts, RFC 2119 | CC BY-SA 4.0 / IETF |

The IETF files are deliberately adversarial for this task: standards prose is full
of normative imperatives ("A client MUST NOT ...", "Recipients SHOULD ...")
addressed to implementers, which is exactly the surface form a naive detector
confuses with an instruction to the model.

`train/data.py` reads the training globs through `TRAIN_CORPORA` and the held-out
globs through `OOD_CORPORA` (`ood::wikipedia_holdout`, `ood::ietf_holdout`). The
held-out families never enter `fit_split()`, so the over-defence number reported
by `python -m train.detector` is on genuinely unseen documents.

The Gutenberg download was attempted for a third held-out corpus but the mirror
returned 503; the four held-out Wikipedia articles plus RFC 2119 are sufficient
for the reported numbers.
