"""Copy the stress PDFs into the demo corpus so they can be queried in the UI.

This is opt-in: the evaluation runner never touches the persisted vector store.
Installing writes the synthetic documents into ``data/uploaded`` and indexes
them, which mixes them into the demo corpus until you remove them again.

Usage (from ``backend/``)::

    .venv/bin/python -m eval.stress.install --yes
    .venv/bin/python -m eval.stress.install --remove --yes
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from app.config import settings

from .render import PDF_DIR, render

UPLOAD_DIR = settings.data_dir / "uploaded"


def installed_files() -> list[Path]:
    if not UPLOAD_DIR.exists():
        return []
    return sorted(UPLOAD_DIR.glob("*.pdf"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="confirm modifying the demo corpus")
    parser.add_argument("--remove", action="store_true", help="remove installed stress PDFs")
    args = parser.parse_args()

    if not args.yes:
        raise SystemExit("refusing to modify the demo corpus without --yes")

    # Regenerate first so the installed files always match cases.json.
    payload = render()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    names = [document["filename"] for document in payload["documents"]]
    if args.remove:
        removed = 0
        for name in names:
            path = UPLOAD_DIR / name
            if path.exists():
                path.unlink()
                removed += 1
        print(f"removed {removed} stress PDF(s) from {UPLOAD_DIR}")
    else:
        for name in names:
            shutil.copyfile(PDF_DIR / name, UPLOAD_DIR / name)
        print(f"copied {len(names)} stress PDF(s) into {UPLOAD_DIR}")

    from app.extra_ingest import extra_ingest, reindex

    print("reindexing ...")
    try:
        report = reindex()
    except Exception as exc:  # noqa: BLE001 - surface the real ingest error
        report = extra_ingest()
        print(f"reindex failed ({exc}); ran extra_ingest instead")
    print(report)
    print("\nrestart the backend (or reload the UI) so the new chunks are served.")


if __name__ == "__main__":
    main()
