import pytest

from stockiq.modules.attribution.daily import PARTS, decompose

BETAS = {"Mkt-RF": 1.5, "SMB": 0.4, "HML": -0.2, "MOM": 0.1}
FACTORS = {"Mkt-RF": 0.01, "SMB": -0.005, "HML": 0.002, "MOM": 0.004}


def test_the_parts_add_up_to_the_return_exactly() -> None:
    parts = decompose(0.03, rf=0.0001, alpha=0.0002, betas=BETAS, factor_day=FACTORS)
    assert set(parts) == set(PARTS)
    assert sum(parts.values()) == pytest.approx(0.03, abs=1e-15)


def test_each_factor_part_is_beta_times_that_days_factor_return() -> None:
    parts = decompose(0.03, rf=0.0001, alpha=0.0002, betas=BETAS, factor_day=FACTORS)
    assert parts["market"] == pytest.approx(0.015)
    assert parts["size"] == pytest.approx(-0.002)
    assert parts["value"] == pytest.approx(-0.0004)
    assert parts["baseline"] == pytest.approx(0.0003)  # risk-free plus alpha


def test_what_the_factors_do_not_explain_is_the_specific_part() -> None:
    parts = decompose(0.03, rf=0.0001, alpha=0.0002, betas=BETAS, factor_day=FACTORS)
    explained = sum(v for k, v in parts.items() if k != "specific")
    assert parts["specific"] == pytest.approx(0.03 - explained)


def test_a_holding_that_only_follows_the_market_has_no_specific_move() -> None:
    betas = {"Mkt-RF": 1.0, "SMB": 0.0, "HML": 0.0, "MOM": 0.0}
    parts = decompose(0.0101, rf=0.0001, alpha=0.0, betas=betas, factor_day=FACTORS)
    assert parts["specific"] == pytest.approx(0.0, abs=1e-12)
