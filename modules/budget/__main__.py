"""Run the budget module without Discord:

    python -m modules.budget path/to/statement.csv --who Dana
    python -m modules.budget path/to/statement.csv --who Dana --show-prompt
    python -m modules.budget path/to/statement.csv --who Dana --classify
    python -m modules.budget path/to/statement.csv --who Dana --commit

Writes out/<name>.scrubbed.csv (the only version safe to share with AI)
and out/<name>.spending_log.csv (rows ready for the Spending Log tab).
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from . import pipeline
from .rules import load_rules
from .scrubber import parse_csv


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m modules.budget")
    ap.add_argument("csv_path")
    ap.add_argument("--who", default="Dana", help="Who column in the Spending Log")
    ap.add_argument("--classify", action="store_true", help="Ask Claude about unknown merchants")
    ap.add_argument("--show-prompt", action="store_true", help="Print the Claude request (no API call)")
    ap.add_argument("--commit", action="store_true", help="Remember these rows so they're never logged twice")
    args = ap.parse_args()

    src = Path(args.csv_path)
    text = src.read_text(encoding="utf-8-sig")
    out = Path("out")
    out.mkdir(exist_ok=True)

    scrubbed = out / f"{src.stem}.scrubbed.csv"
    with scrubbed.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "amount", "description", "source"])
        w.writeheader()
        w.writerows(t.to_dict() for t in parse_csv(text))

    result = pipeline.run(text, use_claude=args.classify)

    if args.show_prompt and result.unknown:
        from .classify import build_request
        print(json.dumps(build_request(result.unknown, load_rules()), indent=2))

    log_path = out / f"{src.stem}.spending_log.csv"
    with log_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Date", "Category", "Amount", "Who", "Note"])
        w.writerows(result.log_rows(args.who))

    for note in result.claude_notes:
        print(f"  claude: {note}")
    print(f"\n{result.summary()}\n{result.scrub_report()}")
    for t in result.unknown:
        print(f"  ? {t.date}  ${abs(t.amount):>8.2f}  {t.note}")
    print(f"\nScrubbed copy: {scrubbed}\nSpending Log rows: {log_path}")

    if args.commit:
        pipeline.commit_to_ledger(result)
        print("Ledger updated.")


if __name__ == "__main__":
    main()
