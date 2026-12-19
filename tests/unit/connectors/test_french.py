import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockiq.connectors.french.connector import (
    DATASETS,
    FrenchFactorsConnector,
    known_at_for,
    parse_zip,
)

FIX = Path(__file__).parents[2] / "fixtures" / "french"
FF5 = (FIX / "F-F_Research_Data_5_Factors_2x3_daily_CSV.zip").read_bytes()
MOM = (FIX / "F-F_Momentum_Factor_daily_CSV.zip").read_bytes()
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


def test_the_five_factor_file_gives_six_series_as_fractions() -> None:
    records = parse_zip(FF5)
    assert {r.factor for r in records} == {"Mkt-RF", "SMB", "HML", "RMW", "CMA", "RF"}
    assert len(records) == 6 * 8
    last = {r.factor: r.ret for r in records if r.date == date(2026, 9, 30)}
    # The file says -0.26, 0.10, -0.88, -0.35, 0.19, 0.01 percent.
    assert last["Mkt-RF"] == Decimal("-0.0026")
    assert last["HML"] == Decimal("-0.0088")
    assert last["RF"] == Decimal("0.0001")


def test_the_momentum_file_is_named_mom_like_the_rest_of_the_platform() -> None:
    records = parse_zip(MOM)
    assert {r.factor for r in records} == {"MOM"}
    assert {r.ret for r in records if r.date == date(2026, 9, 30)} == {Decimal("0.0032")}


def test_a_file_without_a_header_row_is_refused() -> None:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "19630701,   -0.67,    0.00\n")
    with pytest.raises(ValueError, match="before the header"):
        parse_zip(buf.getvalue())


def test_a_file_with_no_rows_is_refused() -> None:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "nothing here\n")
    with pytest.raises(ValueError, match="no factor rows"):
        parse_zip(buf.getvalue())


def test_a_return_is_known_45_days_after_its_month_ends() -> None:
    long_ago = datetime(2026, 11, 9, tzinfo=UTC)
    assert known_at_for(date(2024, 3, 15), long_ago) == datetime(2024, 5, 15, tzinfo=UTC)


def test_a_return_is_never_known_after_we_fetched_it() -> None:
    # September's rule date (mid November) is after this fetch, so the fetch time wins.
    assert known_at_for(date(2026, 9, 30), NOW) == NOW


class FakeResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content


class FakeClient:
    def __init__(self) -> None:
        self.urls: list[str] = []

    async def get(self, url: str, **_: Any) -> FakeResponse:
        self.urls.append(url)
        return FakeResponse(MOM if "Momentum" in url else FF5)


def test_fetch_downloads_both_files_with_content_based_ids() -> None:
    client = FakeClient()
    payloads, _ = asyncio.run(FrenchFactorsConnector(client, now=NOW).fetch({}))
    assert len(client.urls) == len(DATASETS) == 2
    assert {p.ext for p in payloads} == {"zip"}
    again, _ = asyncio.run(FrenchFactorsConnector(FakeClient(), now=NOW).fetch({}))
    assert [p.source_id for p in again] == [p.source_id for p in payloads]
