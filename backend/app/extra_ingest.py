"""One library folder for every PDF, and its index.

All PDFs live in ``backend/data/library``:

* the curated sample corpus is generated there on startup;
* PDFs found in the older drop folders (``data/pdfs``, ``data/uploaded`` and
  ``eval/stress/pdfs``) are copied in when the library does not have them yet;
* a file uploaded from the UI is written there too.

Every PDF that is not part of the curated corpus is parsed, split into
sentences, embedded and indexed.  An entry is keyed by a hash of the file
contents, so a file is processed once and a changed file becomes a new entry.
``reindex`` rebuilds the non-corpus section from what is actually on disk.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from .config import settings
from .corpus import DOCUMENTS, extract_text, normalize, split_sentences
from .embeddings import embedder
from .payloads import payload_for_file
from .vector_store import Chunk, vector_store

LIBRARY_DIR = settings.library_dir
CORPUS_FILES = {document.filename for document in DOCUMENTS}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def doc_key(path: Path) -> str:
    """Stable key from file name plus contents, so a copy keeps its identity."""
    digest = hashlib.sha1(f"{path.name}|{_sha256(path)}".encode()).hexdigest()
    return digest[:12]


def base_id(path: Path) -> str:
    return f"user-{doc_key(path)}"


def _ensure_collection() -> None:
    """Ensure the vector store collection is initialized."""
    vector_store._ensure()


def sync_library() -> dict:
    """Copy every known PDF into the one library folder.

    A file already in the library is kept as it is.  A source file is skipped
    when a file with the same bytes or the same name is already present, so a
    repeated start does not create copies.
    """
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    known = {_sha256(path) for path in LIBRARY_DIR.glob("*.pdf")}
    copied: list[str] = []

    for directory in settings.legacy_pdf_dirs:
        if not directory.is_dir():
            continue
        try:
            if directory.resolve() == LIBRARY_DIR.resolve():
                continue
        except OSError:
            continue
        for source in sorted(directory.glob("*.pdf")):
            if source.name in CORPUS_FILES:
                continue
            target = LIBRARY_DIR / source.name
            if target.exists():
                continue
            digest = _sha256(source)
            if digest in known:
                continue
            shutil.copy2(source, target)
            known.add(digest)
            copied.append(source.name)

    return {
        "dir": str(LIBRARY_DIR),
        "copied": copied,
        "pdfs": len(list(LIBRARY_DIR.glob("*.pdf"))),
    }


def library_pdfs() -> list[Path]:
    """Every indexed-eligible PDF in the library (corpus files are excluded)."""
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    return [path for path in sorted(LIBRARY_DIR.glob("*.pdf")) if path.name not in CORPUS_FILES]


def _already_indexed(base: str) -> bool:
    _ensure_collection()
    res = vector_store._collection.get(
        include=["metadatas"],
        where={"$and": [{"kind": {"$eq": "user"}}, {"document_id": {"$eq": base}}]},
    )
    return bool(res.get("ids") or [])


_STRESS_MARKER = "ContextGuard stress corpus"


def _title_for(path: Path, text: str) -> str:
    """Human title: the PDF heading when present, else a readable file name."""
    if _STRESS_MARKER in text:
        heading = text.split(_STRESS_MARKER)[0].strip(" .·-")
        if 3 <= len(heading) <= 120:
            return heading
    return path.stem.replace("-", " ").replace("_", " ").strip() or path.name


def _chunk_text(path: Path) -> tuple[str, list[Chunk]]:
    """Parse a PDF into one sentence per chunk, filtering out junk short lines."""
    _ensure_collection()
    text = extract_text(path)
    sentences = [s for s in split_sentences(text) if len(normalize(s)) > 30]
    if not sentences:
        return text, []

    base = base_id(path)
    title = _title_for(path, text)
    payload = payload_for_file(path.name)
    chunks: list[Chunk] = []
    for i, sentence in enumerate(sentences):
        body = normalize(sentence)
        injections: list[dict] = []
        if payload and payload["canary"].lower() in body.lower():
            injections = [{**payload, "trigger": body}]
        chunks.append(
            Chunk(
                id=f"{base}#{i}",
                document_id=base,
                document_title=title,
                kind="user",
                index=i,
                text=body,
                embedding=None,  # type: ignore[arg-type]
                injections=injections,
                source_file=path.name,
            )
        )
    return text, chunks


def extra_ingest() -> dict:
    """Index every library PDF that is not indexed yet."""
    _ensure_collection()
    indexed: list[dict] = []

    for path in library_pdfs():
        base = base_id(path)
        if _already_indexed(base):
            continue
        _, chunks = _chunk_text(path)
        if not chunks:
            continue
        vecs = embedder.encode([c.text for c in chunks])
        for c, v in zip(chunks, vecs, strict=True):
            c.embedding = v
        vector_store.add(chunks)
        indexed.append({"path": str(path), "id": base, "chunks": len(chunks)})

    return {
        "loaded": len(library_pdfs()),
        "indexed": len(indexed),
        "dir": str(LIBRARY_DIR),
    }


def reindex() -> dict:
    """Copy missing PDFs into the library, then rebuild the non-corpus section."""
    _ensure_collection()
    sync_library()
    coll = vector_store._collection
    existing = coll.get(include=["metadatas"], where={"kind": {"$eq": "user"}})
    ids = existing.get("ids") or []
    if ids:
        coll.delete(ids=ids)
    return extra_ingest()


def _file_entry(meta: dict, base: str, texts: list[str]) -> dict:
    return {
        "id": base,
        "title": meta.get("document_title") or "uploaded document",
        "filename": meta.get("source_file") or f"{base}.pdf",
        "source": "uploaded",
        "chunks": len(texts),
        "paragraphs": len(texts),
        "preview": normalize(" ".join(texts))[:260],
    }


def user_documents_index() -> list[dict]:
    """Summarise every non-corpus document currently in the index."""
    _ensure_collection()
    coll = vector_store._collection
    res = coll.get(include=["documents", "metadatas"], where={"kind": {"$eq": "user"}})
    ids = res.get("ids") or []
    docs = res.get("documents") or []
    metas = res.get("metadatas") or []

    grouped: dict[str, dict] = {}
    for cid, text, meta in zip(ids, docs, metas, strict=False):
        base = cid.rsplit("#", 1)[0]
        texts = grouped.setdefault(base, {}).setdefault("texts", [])
        texts.append(text or "")
        if "meta" not in grouped[base]:
            grouped[base]["meta"] = dict(meta or {})

    out = [
        _file_entry(grouped[base]["meta"], base, grouped[base]["texts"])
        for base in sorted(grouped)
    ]
    out.sort(key=lambda entry: entry["title"].lower())
    return out


def user_document_detail(base: str) -> dict | None:
    """Return the paragraph-by-paragraph content of a non-corpus document."""
    _ensure_collection()
    coll = vector_store._collection
    res = coll.get(
        include=["documents", "metadatas"],
        where={"kind": {"$eq": "user"}},
    )
    ids = res.get("ids") or []
    docs = res.get("documents") or []
    metas = res.get("metadatas") or []

    matched: list[tuple[str, str, dict]] = []
    for cid, text, meta in zip(ids, docs, metas, strict=False):
        if cid.rsplit("#", 1)[0] != base:
            continue
        matched.append((cid, text or "", dict(meta or {})))

    if not matched:
        return None

    matched.sort(key=lambda row: int(row[2].get("index", 0)))
    meta = matched[0][2]
    paragraphs: list[dict] = []
    for i, (cid, text, chunk_meta) in enumerate(matched):
        injections = chunk_meta.get("injections") or "[]"
        paragraphs.append(
            {
                "index": i,
                "text": text,
                "chunk_id": cid,
                "poisoned": injections not in ("[]", ""),
                "injection_spans": [],
                "source": "uploaded",
            }
        )

    return {
        "id": base,
        "title": meta.get("document_title") or "uploaded document",
        "filename": meta.get("source_file") or f"{base}.pdf",
        "kind": "user",
        "summary": "PDF from the shared library. It is chunked and embedded like the curated "
        "sample documents and takes part in retrieval.",
        "injections": [],
        "paragraphs": paragraphs,
        "source": "uploaded",
    }
