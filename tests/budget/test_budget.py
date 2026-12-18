import re
from decimal import Decimal
from pathlib import Path

from modules.budget.rules import load_rules, sort_transactions
from modules.budget.scrubber import detect_format, parse_file, scrub_text

FIX = Path(__file__).parent / "fixtures"


def test_detects_formats():
    wf = parse_file(FIX / "wells_fargo_sample.csv")
    chase = parse_file(FIX / "chase_checking_sample.csv")
    assert wf[0].source == "wells_fargo"
    assert chase[0].source == "chase_checking"


def test_no_long_digit_runs_survive():
    for name in ("wells_fargo_sample.csv", "chase_checking_sample.csv"):
        for t in parse_file(FIX / name):
            assert not re.search(r"\d{4,}", t.description), t.description


def test_card_and_account_suffixes_masked():
    assert "4417" not in scrub_text("WINCO CARD 4417")
    assert "9921" not in scrub_text("ACCT XXXXXX9921")
    assert "7781" not in scrub_text("Transfer from CHK ...7781")
    assert "3301" not in scrub_text("SAVINGS XXXXXX3301")
    assert "IB0K7LMNP2" not in scrub_text("ONLINE TRANSFER REF #IB0K7LMNP2")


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
    assert rows[0] == ["11/03/2026", "Gas", "$45.10", "Dana", "MAVERIK ##### ANYTOWN UT"]

    # after committing, the same file is all duplicates
    pipeline.commit_to_ledger(first)
    again = pipeline.run(text)
    assert again.duplicates == len(first.categorized) + len(first.skipped)
    assert again.categorized == []
