"""Step 1 of the pipeline: read a bank CSV, normalize it, and scrub it.

This is plain, deterministic code on purpose. No AI touches the raw file.
Only the scrubbed output ever gets sent to Claude.

Supported exports:
  - Wells Fargo  (no header row: date, amount, *, check #, description)
  - Chase checking  (Details, Posting Date, Description, Amount, Type, Balance, ...)
  - Chase credit card  (Transaction Date, Post Date, Description, Category, Type, Amount, Memo)
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

# Any run of 4+ digits in a description gets masked. That catches account
# numbers, card last-fours, reference numbers and confirmation codes.
# Store numbers ("MAVERIK 0423") get masked too, which is harmless and
# actually makes merchant matching more consistent.
LONG_DIGITS = re.compile(r"\d{4,}")
# "x1234", "XX1234", "...1234", "*1234" style suffixes
MASKED_SUFFIX = re.compile(r"(?i)(?:x{1,}|\*{1,}|\.{2,})\s?\d{2,}")
# card / acct / ref labels followed by digits, even short ones
# (also catches alphanumeric reference codes like "REF #IB0K7LMNP2")
LABELED_NUMBER = re.compile(
    r"(?i)\b(card|acct|account|ref|conf|confirmation|id|trace|ach|transaction)\b"
    r"\s*[#:]*\s*[A-Z0-9]*\d[A-Z0-9]*"
)
# Bank boilerplate that adds nothing to the Note column
BOILERPLATE = re.compile(
    r"(?i)^(recurring payment|purchase) authorized on \d{1,2}/\d{1,2}\s+|\s+card\s+####$|\s+S####"
)

MASK = "####"


@dataclass
class Transaction:
    date: str          # MM/DD/YYYY, matches the sheet
    amount: Decimal    # negative = money out
    description: str   # scrubbed
    source: str        # "wells_fargo" | "chase_checking" | "chase_credit"

    @property
    def is_spending(self) -> bool:
        return self.amount < 0

    def dedupe_key(self) -> str:
        """Stable fingerprint so the same charge is never logged twice."""
        raw = f"{self.date}|{abs(self.amount):.2f}|{normalize_merchant(self.description)}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    @property
    def note(self) -> str:
        """Short, human-friendly version for the sheet's Note column."""
        return BOILERPLATE.sub("", self.description).strip()

    def to_dict(self) -> dict:
        d = asdict(self)
        d["amount"] = f"{self.amount:.2f}"
        return d


def scrub_text(text: str) -> str:
    """Remove anything that looks like an account, card or reference number."""
    text = LABELED_NUMBER.sub(lambda m: f"{m.group(1).upper()} {MASK}", text)
    text = MASKED_SUFFIX.sub(MASK, text)
    text = LONG_DIGITS.sub(MASK, text)
    return re.sub(r"\s{2,}", " ", text).strip()


def normalize_merchant(description: str) -> str:
    """Lowercase, drop masks and bank boilerplate so 'MAVERIK #### ANYTOWN UT'
    and 'Maverik #### Anytown' compare equal."""
    d = description.lower()
    d = re.sub(r"purchase authorized on \d{1,2}/\d{1,2}", "", d)
    d = re.sub(r"recurring payment authorized on \d{1,2}/\d{1,2}", "", d)
    d = d.replace(MASK.lower(), "")
    d = re.sub(r"[^a-z ]", " ", d)
    return re.sub(r"\s+", " ", d).strip()


def _parse_amount(value: str) -> Decimal:
    cleaned = value.replace("$", "").replace(",", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Not an amount: {value!r}") from exc


def _parse_date(value: str) -> str:
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), fmt).strftime("%m/%d/%Y")
        except ValueError:
            continue
    raise ValueError(f"Not a date: {value!r}")


def detect_format(rows: list[list[str]]) -> str:
    header = [c.strip().lower() for c in rows[0]] if rows else []
    if "posting date" in header and "balance" in header:
        return "chase_checking"
    if "transaction date" in header and "post date" in header:
        return "chase_credit"
    # Wells Fargo has no header: first cell is a date, second an amount
    try:
        _parse_date(rows[0][0])
        _parse_amount(rows[0][1])
        return "wells_fargo"
    except (ValueError, IndexError):
        pass
    raise ValueError("Unrecognized CSV format. Supported: Wells Fargo, Chase checking, Chase credit.")


def parse_csv(text: str) -> list[Transaction]:
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    fmt = detect_format(rows)
    txns: list[Transaction] = []

    if fmt == "wells_fargo":
        for r in rows:
            txns.append(Transaction(_parse_date(r[0]), _parse_amount(r[1]), scrub_text(r[4]), fmt))
    else:
        header = [c.strip().lower() for c in rows[0]]
        col = {name: i for i, name in enumerate(header)}
        date_col = col["posting date"] if fmt == "chase_checking" else col["transaction date"]
        for r in rows[1:]:
            txns.append(Transaction(
                _parse_date(r[date_col]),
                _parse_amount(r[col["amount"]]),
                scrub_text(r[col["description"]]),
                fmt,
            ))
    return txns


def parse_file(path: str | Path) -> list[Transaction]:
    return parse_csv(Path(path).read_text(encoding="utf-8-sig"))
