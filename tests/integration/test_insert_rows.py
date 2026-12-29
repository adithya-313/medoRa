"""Several rows with one statement."""

from __future__ import annotations

from collections.abc import Generator

import pytest

from cloud.database import rows
from cloud.database.connection import Connection, connect_as_app
from cloud.database.rows import insert_rows

pytestmark = pytest.mark.integration


@pytest.fixture
def app(app_url: str) -> Generator[Connection, None, None]:
    """A connection with the API's low-privilege login."""
    with connect_as_app(app_url) as connection:
        yield connection


@pytest.mark.parametrize("count", [0, 1, 3, 7])
def test_all_rows_arrive_in_order_even_if_they_need_several_statements(
    app: Connection, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    """With room for 6 values, a statement holds 3 rows of 2 columns. 7 rows need 3 statements."""
    monkeypatch.setattr(rows, "MOST_VALUES", 6)
    wanted = [(number, None if number % 2 else f"'; DROP TABLE {number}") for number in range(count)]
    with app.transaction():
        app.execute("CREATE TEMPORARY TABLE sample (place serial, number int, word text) ON COMMIT DROP")
        returned = insert_rows(app, "sample", ["number", "word"], wanted, "RETURNING number, word")
        stored = app.execute("SELECT number, word FROM sample ORDER BY place").fetchall()
    assert returned == stored == wanted


def test_without_returning_nothing_is_read(app: Connection) -> None:
    with app.transaction():
        app.execute("CREATE TEMPORARY TABLE sample (number int) ON COMMIT DROP")
        assert insert_rows(app, "sample", ["number"], [(1,), (2,)]) == []
        assert app.execute("SELECT count(*) FROM sample").fetchone() == (2,)


def test_more_values_than_one_statement_can_carry(app: Connection) -> None:
    """40,000 rows of 2 columns are 80,000 values, and PostgreSQL takes 65,535 at once."""
    with app.transaction():
        app.execute("CREATE TEMPORARY TABLE sample (number int, twice int) ON COMMIT DROP")
        insert_rows(app, "sample", ["number", "twice"], [(number, 2 * number) for number in range(40_000)])
        stored = app.execute("SELECT count(*), max(twice) FROM sample").fetchone()
    assert stored == (40_000, 79_998)
