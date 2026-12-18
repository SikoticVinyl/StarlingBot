# ✦ Starling

*A modular Discord assistant that learns.*

Starlings are famous mimics: they learn by listening. This bot works the same way. Every time you confirm one of its guesses, it remembers, so it needs to ask less and costs less to run.

Starling is one bot with many modules. Each module is plain Python you can test without Discord. A thin **cog** plugs it into a channel.

```
StarlingBot/
  bot.py                  the station: logs in, loads every cog
  modules/
    budget/               bank CSV → scrubbed → categorized → budget rows
  cogs/
    budget_cog.py         #budget channel: upload a CSV, get rows back
  tests/
    budget/               fake sample statements + tests
```

## Module 1: Budget

Drop a bank CSV in your budget channel. Starling deletes the raw upload, scrubs it, sorts it, and hands back rows ready for a Google Sheets Spending Log.

```
bank CSV ─► scrub ─► dedupe ─► rules ─► Claude (leftovers only) ─► you confirm ─► Spending Log
          (plain code) (ledger)  (free)    (Haiku, cached prompt)     (button)
```

| Step | What it does | Why |
|------|-------------|-----|
| **Scrub** | Deterministic Python, four layers: your own last-4s, labeled codes (CARD, ACCT, ending in, REF), bank half-masks (`XXXX1234`), and 8+ digit runs. Store numbers, zips, dates, and merchant phones are kept. | Raw bank data never reaches an AI, and you still know where you spent. Every mask has a reason, and gray-zone numbers are flagged for review. |
| **Dedupe** | Fingerprints date + amount + merchant into a local ledger | The same charge is never logged twice, even on re-upload. |
| **Rules** | `rules.json` maps merchant keywords to categories | Zero API cost for anything already known. |
| **Claude** | Only unknown merchants, with a cached prompt | Cheap: Haiku + cache hits. |
| **Learn** | Confirmed categories become new rules | Cheaper and smarter every month. That's the memory/RAG idea. |

Supported exports: Wells Fargo (Download Account Activity → comma delimited), Chase checking, Chase credit card.

### Prompt caching, in practice

`modules/budget/classify.py` orders the request **stable first, changing last**:

1. Instructions + categories + known merchants → marked with `cache_control` and cached
2. This batch of transactions → after the breakpoint, so it never breaks the cache

Run with `--show-prompt` to see where the breakpoint sits. With `--classify`, the token line shows `cache_write` on the first call and `cache_read` on calls within the next 5 minutes.

Two honest caveats:
- **Minimum size.** A prefix shorter than the model's minimum cacheable length (512 tokens for Haiku 5.5) is just processed normally. The starter prefix is about 350 tokens, so caching switches on once the rules and examples grow past that.
- **Time window.** The cache lasts 5 minutes (refreshed on each hit). One CSV a month means mostly cache writes. It pays off when calls come in bursts: several CSVs at once, quick-logs, or chatting with the bot.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env        # add your keys

# try the budget module with no Discord and no API key
python -m modules.budget tests/budget/fixtures/wells_fargo_sample.csv --who Dana
python -m modules.budget path/to/real.csv --show-prompt    # see the Claude request, no API call
python -m modules.budget path/to/real.csv --classify       # let Claude sort the leftovers

pytest -q

# run the bot
python bot.py
```

Bot permissions in the budget channel: Read Messages, Send Messages, Attach Files, Manage Messages (to delete raw uploads). Enable the Message Content intent in the Discord developer portal.

## Privacy by design

- Raw CSVs are processed in memory and the Discord upload is deleted immediately
- `.env`, `data/`, `out/`, real statements, and your learned `rules.json` are gitignored
- Personal context for the classifier lives in `BUDGET_HOUSEHOLD_CONTEXT`, not in code
- Only fake sample statements are committed

## Roadmap

- [x] Budget: scrubber, format detection, dedupe ledger, learning rules
- [x] Budget: Claude classifier with prompt caching
- [x] Bot skeleton + budget cog (upload → summary → confirm)
- [ ] Budget: write straight to the Spending Log tab (Google Sheets)
- [ ] Budget: buttons to pick a category for unsure rows, which become new rules
- [ ] Budget: quick log, like "gas 45.20 maverik" or a receipt screenshot
- [ ] Wrap Sheets access as an MCP server so Claude can use the budget as tools
- [ ] Module 2: meal planning
- [ ] Module 3: tasks + reminders

## License

MIT
