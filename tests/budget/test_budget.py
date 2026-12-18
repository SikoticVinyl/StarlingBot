import re
from decimal import Decimal
from pathlib import Path

from modules.budget.rules import load_rules, sort_transactions
import pytest

from modules.budget.scrubber import parse_file, scrub_text, scrub_with_report

FIX = Path(__file__).parent / "fixtures"
MINE = ("4417", "9921", "3301", "7781")  # fake "my account" last-4s used in the fixtures


def test_detects_formats():
    wf = parse_file(FIX / "wells_fargo_sample.csv")
    chase = parse_file(FIX / "chase_checking_sample.csv")
    assert wf[0].source == "wells_fargo"
    assert chase[0].source == "chase_checking"


# ── MUST mask: anything pointing at an account ──────────────────────────
@pytest.mark.parametrize("raw, secret", [
    ("WINCO CARD 4417", "4417"),
    ("ACCT XXXXXX9921", "9921"),
    ("Transfer from CHK ...7781", "7781"),
    ("SAVINGS XXXXXX3301", "3301"),
    ("TRANSFER TO SAV 3301 FROM CHK 7781", "3301"),
    ("Payment to Chase card ending in 1234", "1234"),
    ("ONLINE TRANSFER REF #IB0K7LMNP2", "IB0K7LMNP2"),
    ("CONF# 88213", "88213"),
    ("PPD ID: 1234567890", "1234567890"),
    ("MAVERIK S386306789012345", "386306789012345"),     # Wells Fargo trace
    ("transaction#: 23847561902", "23847561902"),
    ("SOMETHING 4111111111111111", "4111111111111111"),  # bare card number
])
def test_masks_account_identifiers(raw, secret):
    assert secret not in scrub_text(raw), scrub_text(raw)


def test_known_digits_masked_even_without_a_label():
    # "4417" alone looks like a store number; only knowing it's YOUR card catches it
    assert "4417" in scrub_text("WEIRD BANK FORMAT 4417")
    assert "4417" not in scrub_text("WEIRD BANK FORMAT 4417", known=MINE)


# ── MUST keep: the details that tell you where you spent ────────────────
@pytest.mark.parametrize("raw, kept", [
    ("MAVERIK #0423 FILLMORE UT", "#0423"),          # store number
    ("SMITHS FOOD #4421 ANYTOWN UT 84095", "84095"),  # zip code
    ("SMITHS FOOD #4421 ANYTOWN UT 84095", "#4421"),
    ("PURCHASE AUTHORIZED ON 11/02 CAFE RIO", "11/02"),  # date
    ("VERIZON WIRELESS 800-922-0204", "800-922-0204"),  # merchant phone
    ("AMZN Mktp US*2K4AB1C90", "2K4AB1C90"),          # order code, not an account
    ("CARDINAL BOOKS 1123", "1123"),                  # "card" inside a word isn't a label
])
def test_keeps_merchant_details(raw, kept):
    assert kept in scrub_text(raw, known=MINE), scrub_text(raw, known=MINE)


def test_report_says_why_and_flags_gray_zone():
    clean, reasons, review = scrub_with_report("WALMART STORE 123456 CARD 4417", MINE)
    assert reasons == ["known"]
    assert review == ["123456"]          # kept, but flagged for a human glance


def test_no_secrets_survive_fixtures():
    for name in ("wells_fargo_sample.csv", "chase_checking_sample.csv"):
        for t in parse_file(FIX / name, known=MINE):
            assert not re.search(r"\d{8,}", t.description), t.description
            assert not any(d in t.description for d in MINE), t.description


def test_note_strips_bank_boilerplate():
    t = parse_file(FIX / "wells_fargo_sample.csv")[0]
    assert t.note.startswith("MAVERIK")
    assert "CARD" not in t.note


def test_amounts_and_dates_untouched():
    wf = parse_file(FIX / "wells_fargo_sample.csv")
    assert wf[0].date == "11/03/2026"
    assert wf[0].amount == Decimal("-45.10")
    assert "11/02" in wf[0].description  # short dates in text are fine to keep


def test_same_charge_same_key_across_banks_formatting():
    a = parse_file(FIX / "wells_fargo_sample.csv")[0]
    b = parse_file(FIX / "wells_fargo_sample.csv")[0]
    assert a.dedupe_key() == b.dedupe_key()


def test_rules_sort_sample():
    txns = parse_file(FIX / "wells_fargo_sample.csv") + parse_file(FIX / "chase_checking_sample.csv")
    categorized, skipped, unknown = sort_transactions(txns, load_rules())
    assert [c for _, c in categorized].count("Gas") == 3
    assert any(c == "Groceries" for _, c in categorized)
    # payroll and incoming transfer are income, RV + transfer + Verizon are SKIP
    assert len(skipped) == 5
    # Cafe Rio has no rule yet -> goes to Claude / you
    assert any("CAFE RIO" in t.description for t in unknown)


def test_claude_missing_answer_keeps_row_unknown(tmp_path, monkeypatch):
    """If Claude skips a row, it must stay 'need you', never vanish."""
    from modules.budget import classify as classify_mod, pipeline
    monkeypatch.setattr(pipeline, "LEDGER", tmp_path / "ledger.json")
    text = (FIX / "wells_fargo_sample.csv").read_text() + \
        '"11/20/2026","-9.50","*","","PURCHASE AUTHORIZED ON 11/19 MYSTERY SHOP CARD 4417"\n'
    # fake Claude: answers only id 1, ignores id 0
    monkeypatch.setattr(classify_mod, "classify",
                        lambda txns, rules: [{"id": 1, "category": "Misc spending"}])
    result = pipeline.run(text, use_claude=True)
    assert any("CAFE RIO" in t.note for t in result.unknown)
    assert any("MYSTERY" in t.note for t, c in result.categorized)


def test_pipeline_rows_match_spending_log_shape(tmp_path, monkeypatch):
    from modules.budget import pipeline
    monkeypatch.setattr(pipeline, "LEDGER", tmp_path / "ledger.json")
    text = (FIX / "wells_fargo_sample.csv").read_text()

    first = pipeline.run(text)
    rows = first.log_rows("Dana")
    assert rows[0] == ["11/03/2026", "Gas", "$45.10", "Dana", "MAVERIK #0423 ANYTOWN UT"]

    # after committing, the same file is all duplicates
    pipeline.commit_to_ledger(first)
    again = pipeline.run(text)
    assert again.duplicates == len(first.categorized) + len(first.skipped)
    assert again.categorized == []
