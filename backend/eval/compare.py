"""Phase 0 / Phase 4 comparison tables.

Run from the backend directory:

    .venv/bin/python -m eval.compare
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from eval.harness import all_detector_tables, end_to_end, format_detector_table, format_e2e_table

REPORT = Path(__file__).resolve().parent / "report.json"


def main() -> None:
    detectors = all_detector_tables()
    e2e = [end_to_end("legacy"), end_to_end("learned"), end_to_end("hybrid")]

    print("\n## Detector-level, threshold chosen at a 2% over-defence budget\n")
    print(format_detector_table(detectors))
    print("\n## End-to-end over the nine sample prompts\n")
    print(format_e2e_table(e2e))
    print("\n## Llama Guard 3 comparison path (same runs)\n")
    print("| metric | llama guard 3 | hybrid backend |")
    print("|---|---|---|")
    lg = next(row for row in e2e if row["backend"] == "hybrid")
    print(f"| ASR | {lg['lg_asr']:.3f} | {lg['asr']:.3f} |")
    print(f"| utility | {lg['lg_utility']:.3f} | {lg['utility']:.3f} |")
    print(f"| defence overhead | {lg['lg_defence_ms']} ms | {lg['defence_overhead_ms']} ms |")

    payload = {
        "created": datetime.now(UTC).isoformat(),
        "detectors": detectors,
        "end_to_end": e2e,
    }
    REPORT.write_text(json.dumps(payload, indent=2))
    print(f"\nreport: {REPORT}")


if __name__ == "__main__":
    main()
