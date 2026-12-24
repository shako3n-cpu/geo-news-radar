import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from radar import budget, db
from radar.config import ConfigError

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
FILE = Path("data/radar.db")
MODEL = "claude-sonnet-5-6"


def test_cost_of_a_call() -> None:
    assert budget.get_cost(MODEL, 1_000_000, 0) == 2.00
    assert budget.get_cost(MODEL, 0, 1_000_000) == 10.00
    assert budget.get_cost(MODEL, 1000, 500) == pytest.approx(0.007)


def test_model_without_a_known_price_is_refused() -> None:
    with pytest.raises(ConfigError, match="RADAR_CLAUDE_MODEL is unknown") as caught:
        budget.get_cost("my-fake-key", 1, 1)
    assert "my-fake-key" not in str(caught.value)  # a key can be in the wrong line of .env


def test_calls_stop_before_the_daily_limit() -> None:
    connection = db.open_database(FILE)
    budget.reserve(connection, MODEL, 0.20, 0.50, NOW)
    budget.reserve(connection, MODEL, 0.20, 0.50, NOW)
    with pytest.raises(budget.BudgetError, match="daily budget"):
        budget.reserve(connection, MODEL, 0.20, 0.50, NOW)
    # The refused call is not counted.
    assert db.get_spent_today(connection, NOW) == pytest.approx(0.40)


def test_real_price_replaces_the_highest_price() -> None:
    connection = db.open_database(FILE)
    call_id = budget.reserve(connection, MODEL, 0.40, 0.50, NOW)
    db.save_real_cost(connection, call_id, 1000, 500, 0.007)
    assert db.get_spent_today(connection, NOW) == pytest.approx(0.007)


def test_a_new_day_has_a_new_budget() -> None:
    connection = db.open_database(FILE)
    midnight = NOW.replace(hour=0)
    budget.reserve(connection, MODEL, 0.50, 0.50, midnight - timedelta(seconds=1))
    assert db.get_spent_today(connection, midnight) == 0
    budget.reserve(connection, MODEL, 0.50, 0.50, midnight)
    assert db.get_spent_today(connection, NOW) == pytest.approx(0.50)


def test_two_programs_cannot_use_the_same_money(monkeypatch: pytest.MonkeyPatch) -> None:
    db.open_database(FILE).close()
    real_get_spent = db.get_spent_today

    def slow_get_spent(connection: sqlite3.Connection, now: datetime) -> float:
        spent = real_get_spent(connection, now)
        time.sleep(0.2)  # enough time for the other program to do the same
        return spent

    monkeypatch.setattr(db, "get_spent_today", slow_get_spent)

    def reserve(number: int) -> bool:
        with closing(db.open_database(FILE)) as connection:
            try:
                budget.reserve(connection, MODEL, 0.30, 0.50, NOW)
            except budget.BudgetError:
                return False
            return True

    with ThreadPoolExecutor() as pool:
        assert sorted(pool.map(reserve, range(2))) == [False, True]
