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
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

MASK = "####"

# ── What gets masked, and why ────────────────────────────────────────────
# The goal is to hide identifiers that point at YOUR accounts while keeping
# the details that tell you WHERE you spent: store numbers (#0423), zip
# codes, short dates, merchant phone numbers.
#
#   1. KNOWN   your own card/account digits, listed in .env. Masked anywhere,
#              labeled or not. This is the precise layer: it knows your numbers.
#   2. LABELED a code right after a word that means "identifier follows":
#              CARD 4417, ACCT ####, ending in 1234, REF #IB0K7LMNP2
#   3. HALF-MASKED  the bank's own partial masks: XXXXXX9921, ...7781, **4417
#   4. LONG    8+ digits in a row. Never a store number; always a card,
#              account, routing or trace number.
#
# Anything else is kept. 6-7 digit runs that survive are kept but flagged
# for review, since they're the gray zone.

LABELED = re.compile(
    r"(?i)\b(card|acct|account|chk|checking|sav|savings|ref|conf|confirmation|"
    r"transaction|trace|id|ending in|ending)\b(\s*[#:]*\s*)([A-Z0-9-]*\d[A-Z0-9-]*)"
)
HALF_MASKED = re.compile(r"(?i)(?<![A-Z])(?:x{2,}|\*{2,}|\.{2,})\s?\d{2,}")
LONG_RUN = re.compile(r"\d{8,}")
GRAY_ZONE = re.compile(r"(?<!\d)\d{6,7}(?!\d)")

# Bank boilerplate that adds nothing to the Note column
BOILERPLATE = re.compile(
    r"(?i)^(recurring payment|purchase) authorized on \d{1,2}/\d{1,2}\s+|\s+card\s+####$|\s+S####"
)


def known_digits_from_env() -> tuple[str, ...]:
    """STARLING_KNOWN_ACCOUNT_DIGITS=4417,9921,3301  (last-4s of your cards/accounts)."""
    raw = os.getenv("STARLING_KNOWN_ACCOUNT_DIGITS", "")
    digits = tuple(d.strip() for d in raw.split(",") if d.strip())
    bad = [d for d in digits if not d.isdigit() or len(d) < 4]
    if bad:
        raise ValueError(f"STARLING_KNOWN_ACCOUNT_DIGITS needs 4+ digit numbers, got {bad}")
    return digits


@dataclass
class Transaction:
    date: str          # MM/DD/YYYY, matches the sheet
    amount: Decimal    # negative = money out
    description: str   # scrubbed
    source: str        # "wells_fargo" | "chase_checking" | "chase_credit"
    masked: tuple[str, ...] = ()   # reasons, e.g. ("known", "labeled:card")
    review: tuple[str, ...] = ()   # gray-zone numbers kept, worth a glance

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
        d.pop("masked")
        d.pop("review")
        return d


def scrub_with_report(text: str, known: tuple[str, ...] = ()) -> tuple[str, list[str], list[str]]:
    """Returns (clean_text, reasons_masked, gray_zone_numbers_kept)."""
    reasons: list[str] = []

    def mask(reason):
        def _sub(m):
            reasons.append(reason)
            return MASK
        return _sub

    # 1. your own numbers, anywhere: the digit run that contains/ends with them
    if known:
        pattern = re.compile(r"(?<!\d)\d*(?:" + "|".join(map(re.escape, known)) + r")(?!\d)")
        text = pattern.sub(mask("known"), text)

    # 2. labeled identifiers: keep the label, mask the code
    def _labeled(m):
        if m.group(3) == MASK or MASK in m.group(3):
            return m.group(0)
        reasons.append(f"labeled:{m.group(1).lower()}")
        return f"{m.group(1)}{m.group(2)}{MASK}"
    text = LABELED.sub(_labeled, text)

    # 3. the bank's half-masks, 4. long runs
    text = HALF_MASKED.sub(mask("half-masked"), text)
    text = LONG_RUN.sub(mask("long"), text)

    text = re.sub(r"#{5,}", MASK, text)          # tidy "#" + "####" → "####"
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text, reasons, GRAY_ZONE.findall(text)


def scrub_text(text: str, known: tuple[str, ...] = ()) -> str:
    return scrub_with_report(text, known)[0]


def normalize_merchant(description: str) -> str:
    """Lowercase, drop masks and bank boilerplate so 'MAVERIK #0423 ANYTOWN UT'
    and 'Maverik #423 Anytown' compare equal."""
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


def parse_csv(text: str, known: tuple[str, ...] | None = None) -> list[Transaction]:
    known = known_digits_from_env() if known is None else known
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    fmt = detect_format(rows)

    def make(date: str, amount: str, desc: str) -> Transaction:
        clean, reasons, review = scrub_with_report(desc, known)
        return Transaction(_parse_date(date), _parse_amount(amount), clean, fmt,
                           tuple(reasons), tuple(review))

    if fmt == "wells_fargo":
        return [make(r[0], r[1], r[4]) for r in rows]

    header = [c.strip().lower() for c in rows[0]]
    col = {name: i for i, name in enumerate(header)}
    date_col = col["posting date"] if fmt == "chase_checking" else col["transaction date"]
    return [make(r[date_col], r[col["amount"]], r[col["description"]]) for r in rows[1:]]


def parse_file(path: str | Path, known: tuple[str, ...] | None = None) -> list[Transaction]:
    return parse_csv(Path(path).read_text(encoding="utf-8-sig"), known)
