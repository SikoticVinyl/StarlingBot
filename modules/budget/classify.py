"""Step 3: ask Claude about the leftovers the rules couldn't place.

This file is also the prompt-caching lesson in code form.

The prompt has two parts:
  1. STABLE  - instructions, categories, your rules, examples. Identical on
               every call, so it gets cached. You pay full price once, then
               a fraction of it on every call within the cache window.
  2. CHANGING - this batch of scrubbed transactions. Always goes LAST,
               after the cache breakpoint, so it never breaks the cache.

Rule of thumb: stable first, changing last. Anything that changes per call
(timestamps, the month name, the CSV rows) must come after the breakpoint.

Note: a prompt shorter than the model's minimum cacheable length is just
processed normally, no error. As your rules file and examples grow, the
stable part crosses that line and caching kicks in on its own.
"""

from __future__ import annotations

import json
import os

from .rules import CATEGORIES, SKIP
from .scrubber import Transaction

# Haiku is plenty for sorting receipts and much cheaper than Opus.
MODEL = os.getenv("BUDGET_BOT_MODEL", "claude-haiku-5-5")

# Optional personal context (where you live, how you shop) lives in an env var,
# not in the repo. Part of the stable, cached prefix.
HOUSEHOLD = os.getenv("BUDGET_HOUSEHOLD_CONTEXT", "a household")

INSTRUCTIONS = f"""You sort bank transactions into budget categories for {HOUSEHOLD}.

Valid categories (use the exact spelling):
{chr(10).join(f"- {c}" for c in CATEGORIES)}
- {SKIP}  (bills, subscriptions, loan or card payments, transfers between accounts: these are tracked elsewhere)

Rules:
- Gas stations count as Gas only if it's plausibly fuel. Gas-station food under $15 is Eating out.
- Restaurants, fast food, coffee shops, food delivery: Eating out.
- Grocery stores and big-box stores where the purchase is mostly food: Groceries.
- Games, movies, hobbies, events: Fun funds.
- Anything else that is real day-to-day spending: Misc spending.
- If you genuinely can't tell, use "UNSURE" and the human will decide.

Respond with ONLY a JSON array, one object per transaction, in the same order:
[{{"id": <id>, "category": "<category or UNSURE>", "merchant_keyword": "<short lowercase merchant name>", "confidence": <0-1>}}]
"""


def build_request(txns: list[Transaction], rules: dict[str, str]) -> dict:
    """Build the Messages API request. Separate from sending it, so you can
    print it and SEE where the cache breakpoint sits."""
    known = "\n".join(f"{k} -> {v}" for k, v in sorted(rules.items()))
    batch = "\n".join(
        f'{i}. {t.date} | ${abs(t.amount):.2f} | {t.description}' for i, t in enumerate(txns)
    )
    return {
        "model": MODEL,
        "max_tokens": 2000,
        "system": [
            {"type": "text", "text": INSTRUCTIONS},
            {
                "type": "text",
                "text": f"Merchants this household has already categorized:\n{known}",
                # Cache breakpoint: everything up to and including this block is cached.
                "cache_control": {"type": "ephemeral"},
            },
        ],
        "messages": [
            # The changing part. Always after the breakpoint.
            {"role": "user", "content": f"Categorize these transactions:\n{batch}"}
        ],
    }


def classify(txns: list[Transaction], rules: dict[str, str]) -> list[dict]:
    if not txns:
        return []
    import anthropic  # imported here so the scrubber works without it installed

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    resp = client.messages.create(**build_request(txns, rules))

    u = resp.usage
    print(
        f"[tokens] input={u.input_tokens} "
        f"cache_write={getattr(u, 'cache_creation_input_tokens', 0)} "
        f"cache_read={getattr(u, 'cache_read_input_tokens', 0)} "
        f"output={u.output_tokens}"
    )

    text = resp.content[0].text.strip()
    text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    results = json.loads(text)
    valid = set(CATEGORIES) | {SKIP, "UNSURE"}
    for r in results:
        if r.get("category") not in valid:
            r["category"] = "UNSURE"
    return results
