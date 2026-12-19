from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from stockiq.connectors.positions_csv.connector import parse_rows

FIXTURE = Path(__file__).parents[2] / "fixtures" / "positions_csv" / "positions.csv"
AS_OF = datetime(2026, 11, 8, 15, 0, tzinfo=UTC)


def test_parse_header_file_with_values_costs_and_cash() -> None:
    p = parse_rows(FIXTURE.read_bytes(), AS_OF)
    assert [r.symbol for r in p.rows] == ["AAPL", "MSFT", "VOO"]
    aapl, msft, voo = p.rows
    assert (aapl.qty, aapl.value, aapl.cost_basis) == (10, Decimal("2000.00"), 1500)
    assert msft.value is None and msft.cost_basis == 1521  # priced at import
    assert voo.value == Decimal("1800.00") and voo.cost_basis is None
    assert p.cash == 100
    assert p.as_of == AS_OF
    assert p.account_name == "Imported positions"


def test_parse_bare_rows_without_header() -> None:
    p = parse_rows(b"aapl, 10\n$tsla,2.5\n", AS_OF, "Robinhood")
    assert [(r.symbol, r.qty) for r in p.rows] == [("AAPL", 10), ("TSLA", Decimal("2.5"))]
    assert all(r.value is None for r in p.rows)
    assert p.account_name == "Robinhood"


def test_refuses_empty_duplicate_and_non_positive() -> None:
    with pytest.raises(ValueError, match="no rows"):
        parse_rows(b"\n\n", AS_OF)
    with pytest.raises(ValueError, match="twice"):
        parse_rows(b"AAPL,1\nAAPL,2\n", AS_OF)
    with pytest.raises(ValueError, match="positive"):
        parse_rows(b"AAPL,0\n", AS_OF)
    with pytest.raises(ValueError, match="quantity column"):
        parse_rows(b"symbol,price\nAAPL,1\n", AS_OF)
    with pytest.raises(ValueError, match="not a number"):
        parse_rows(b"AAPL,ten\n", AS_OF)
