"""The whole budget flow in one function, shared by the CLI and the Discord cog.

    scrub -> dedupe -> rules -> (Claude for leftovers) -> Spending Log rows
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .rules import load_rules, sort_transactions
from .scrubber import Transaction, parse_csv

LEDGER = Path("data/budget_logged_keys.json")  # dedupe memory, gitignored


@dataclass
class PipelineResult:
    total: int
    duplicates: int
    categorized: list[tuple[Transaction, str]] = field(default_factory=list)
    skipped: list[tuple[Transaction, str]] = field(default_factory=list)
    unknown: list[Transaction] = field(default_factory=list)
    claude_notes: list[str] = field(default_factory=list)

    def log_rows(self, who: str) -> list[list[str]]:
        """Rows shaped exactly like the Spending Log tab: Date, Category, Amount, Who, Note."""
        return [
            [t.date, cat, f"${abs(t.amount):.2f}", who, t.note]
            for t, cat in sorted(self.categorized, key=lambda x: x[0].date)
        ]

    masked: int = 0                                   # identifiers hidden
    review: list[str] = field(default_factory=list)   # gray-zone numbers kept

    def scrub_report(self) -> str:
        line = f"🛡️ {self.masked} account/card/reference numbers hidden"
        if self.review:
            line += f" · kept for your review: {', '.join(sorted(set(self.review)))}"
        return line

    def summary(self) -> str:
        return (f"{self.total} rows read | {self.duplicates} already logged | "
                f"{len(self.categorized)} categorized | {len(self.skipped)} skipped | "
                f"{len(self.unknown)} need you")


def load_ledger() -> set[str]:
    return set(json.loads(LEDGER.read_text())) if LEDGER.exists() else set()


def commit_to_ledger(result: PipelineResult) -> None:
    keys = load_ledger()
    keys |= {t.dedupe_key() for t, _ in result.categorized}
    keys |= {t.dedupe_key() for t, _ in result.skipped}
    LEDGER.parent.mkdir(exist_ok=True)
    LEDGER.write_text(json.dumps(sorted(keys), indent=2))


def run(csv_text: str, use_claude: bool = False) -> PipelineResult:
    txns = parse_csv(csv_text)
    ledger = load_ledger()
    fresh = [t for t in txns if t.dedupe_key() not in ledger]

    rules = load_rules()
    categorized, skipped, unknown = sort_transactions(fresh, rules)
    result = PipelineResult(len(txns), len(txns) - len(fresh), categorized, skipped, unknown,
                            masked=sum(len(t.masked) for t in txns),
                            review=[n for t in txns for n in t.review])

    if use_claude and unknown:
        from .classify import classify
        # Match answers by id, not position. If Claude skips or reorders a row,
        # that transaction stays "unknown" instead of silently disappearing.
        answers = {r.get("id"): r for r in classify(unknown, rules)}
        still_unknown = []
        for i, t in enumerate(unknown):
            r = answers.get(i, {"category": "UNSURE"})
            if r["category"] == "UNSURE":
                still_unknown.append(t)
            elif r["category"] == "SKIP":
                result.skipped.append((t, "claude: skip"))
            else:
                result.categorized.append((t, r["category"]))
                result.claude_notes.append(f"{t.note[:40]} → {r['category']}")
        result.unknown = still_unknown

    return result
