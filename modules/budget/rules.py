"""Step 2: sort transactions with your own rules before asking Claude anything.

rules.json maps merchant keywords to a sheet category. Anything a rule
catches costs zero API calls. Only the leftovers go to Claude, and when
you confirm Claude's answer in Discord, that merchant becomes a new rule.
Over time the bot gets cheaper and smarter: that's the "memory" half
(the RAG-ish part) of the system.
"""

from __future__ import annotations

import json
from pathlib import Path

from .scrubber import Transaction, normalize_merchant

# Must match the DAY-TO-DAY SPENDING rows in the Monthly Budget tab
CATEGORIES = ["Groceries", "Gas", "Misc spending", "Fun funds", "Eating out"]
SKIP = "SKIP"  # bills, transfers, card payments: tracked elsewhere in the sheet

# rules.json is YOUR learned rules: gitignored, since it's a map of where you shop.
# rules.example.json is the public starter set it's created from.
HERE = Path(__file__).resolve().parent
DEFAULT_RULES = HERE / "rules.json"
EXAMPLE_RULES = HERE / "rules.example.json"


def _ensure_rules_file(path: Path) -> Path:
    if not path.exists() and path == DEFAULT_RULES:
        path.write_text(EXAMPLE_RULES.read_text())
    return path


def load_rules(path: str | Path = DEFAULT_RULES) -> dict[str, str]:
    rules = json.loads(_ensure_rules_file(Path(path)).read_text())
    bad = {k: v for k, v in rules.items() if v not in CATEGORIES + [SKIP]}
    if bad:
        raise ValueError(f"Rules point at categories not in the sheet: {bad}")
    # longest keyword first so "maverik market" beats "maverik"
    return dict(sorted(rules.items(), key=lambda kv: -len(kv[0])))


def match(txn: Transaction, rules: dict[str, str]) -> str | None:
    merchant = normalize_merchant(txn.description)
    for keyword, category in rules.items():
        if keyword.lower() in merchant:
            return category
    return None


def sort_transactions(txns: list[Transaction], rules: dict[str, str]):
    """Returns (categorized, skipped, unknown)."""
    categorized, skipped, unknown = [], [], []
    for t in txns:
        if not t.is_spending:
            skipped.append((t, "income/refund"))
            continue
        cat = match(t, rules)
        if cat == SKIP:
            skipped.append((t, "rule: skip"))
        elif cat:
            categorized.append((t, cat))
        else:
            unknown.append(t)
    return categorized, skipped, unknown


def add_rule(keyword: str, category: str, path: str | Path = DEFAULT_RULES) -> None:
    """Called when you confirm a category in Discord. The bot learns."""
    if category not in CATEGORIES + [SKIP]:
        raise ValueError(f"Unknown category: {category}")
    p = _ensure_rules_file(Path(path))
    rules = json.loads(p.read_text())
    rules[keyword.lower()] = category
    p.write_text(json.dumps(dict(sorted(rules.items())), indent=2) + "\n")
