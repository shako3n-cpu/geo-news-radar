"""Keeps the money spent on Claude under a daily limit.

Before each call we save the highest price it could have. After the call we replace
it with the real price. So if the program stops in the middle, the money is still counted.
"""

import sqlite3
from datetime import datetime

from radar import db
from radar.config import ConfigError

# US dollars per million tokens: (input, output). Thinking is billed as output.
# Checked on 24 December 2026: https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-opus-5-6": (4.00, 20.00),
}


class BudgetError(Exception):
    """The next call could pass the daily limit."""


def get_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Return the price of a call in US dollars."""
    if model not in PRICES:
        # The wrong name is not repeated: it could be a key in the wrong line of .env.
        raise ConfigError(f"RADAR_CLAUDE_MODEL is unknown. Use: {', '.join(PRICES)}")
    input_price, output_price = PRICES[model]
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000


def reserve(
    connection: sqlite3.Connection, model: str, max_cost: float, limit: float, now: datetime
) -> int:
    """Save the highest possible price of the next call, or stop at the daily limit."""
    # From here until save_call(), other programs cannot write. So two runs at the same moment
    # cannot both use the last part of the budget.
    connection.execute("BEGIN IMMEDIATE")
    spent = db.get_spent_today(connection, now)
    if spent + max_cost > limit:
        connection.rollback()
        raise BudgetError(
            f"Stopped by the daily budget: ${spent:.4f} of ${limit:.2f} is spent, "
            f"and the next call could cost up to ${max_cost:.4f}"
        )
    return db.save_call(connection, model, max_cost, now)
