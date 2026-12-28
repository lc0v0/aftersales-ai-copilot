from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.copilot.evaluation import (  # noqa: E402
    dump_cases_jsonl,
    run_evaluation,
    write_markdown_report,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the deterministic 1,200-case evaluation.")
    parser.add_argument(
        "--report",
        type=Path,
        default=BACKEND_ROOT.parent / "docs" / "eval-report.md",
        help="Markdown report output path.",
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=None,
        help="Optional JSONL output path for the generated cases.",
    )
    args = parser.parse_args()

    summary = run_evaluation()
    write_markdown_report(summary, args.report)
    if args.cases:
        dump_cases_jsonl(args.cases)

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Report: {args.report.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
