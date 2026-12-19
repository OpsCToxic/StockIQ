import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from stockiq.connectors.etrade.client import EtradeAuthError, EtradeClient, Token, signature
from stockiq.connectors.etrade.connector import (
    EtradeConnector,
    account_key,
    build_bundle,
    parse_bundle,
)

FIXTURES = Path(__file__).parents[2] / "fixtures" / "etrade"
PACKAGE = Path(__file__).parents[3] / "src" / "stockiq" / "connectors" / "etrade"
FETCHED_AT = datetime(2026, 11, 8, 21, 0, tzinfo=UTC)


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def bundle(**replace: bytes) -> bytes:
    """The fixture responses as one sync. `replace` swaps a response by its fixture name."""
    files = {
        name: replace.get(name, _fixture(f"{name}.json"))
        for name in (
            "accounts",
            "portfolio_brokerage",
            "portfolio_ira",
            "balance_brokerage",
            "balance_ira",
        )
    }
    return build_bundle(
        FETCHED_AT,
        files["accounts"],
        {"keyBrokerage1": [files["portfolio_brokerage"]], "keyIra2": [files["portfolio_ira"]]},
        {"keyBrokerage1": files["balance_brokerage"], "keyIra2": files["balance_ira"]},
    )


def test_signature_matches_a_published_oauth_example() -> None:
    # The worked example in Twitter's "Creating a signature" guide (OAuth 1.0a, HMAC-SHA1).
    params = {
        "status": "Hello Ladies + Gentlemen, a signed OAuth request!",
        "include_entities": "true",
        "oauth_consumer_key": "xvz1evFS4wEEPTGEFPHBog",
        "oauth_nonce": "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg",
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": "1318622958",
        "oauth_token": "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
        "oauth_version": "1.0",
    }
    signed = signature(
        "post",
        "https://api.twitter.com/1.1/statuses/update.json",
        params,
        "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
        "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE",
    )
    assert signed == "hCtSmYh+iHYCEqBWrE7C7hYmtUk="


def test_tokens_do_not_show_up_in_repr() -> None:
    assert "abc" not in repr(Token("abc", "def")) and "def" not in repr(Token("abc", "def"))


def test_the_package_can_only_reach_three_read_endpoints() -> None:
    """E*TRADE keys cannot be made read-only (ADR 0017), so the code must be."""
    source = "\n".join(p.read_text(encoding="utf-8") for p in PACKAGE.glob("*.py"))
    assert "/order" not in source.lower()
    paths = set(re.findall(r"/v1/[A-Za-z0-9_/.]*", source))
    assert paths == {"/v1/accounts/list.json", "/v1/accounts/"}
    assert set(re.findall(r"/(\w+)\.json", source)) == {"list", "portfolio", "balance"}
    assert set(re.findall(r"/oauth/\w+", source)) == {"/oauth/request_token", "/oauth/access_token"}


def test_parse_accounts_positions_cash_and_lots() -> None:
    sync = parse_bundle(bundle())
    assert sync.fetched_at == FETCHED_AT
    brokerage, ira = sync.accounts
    assert brokerage.name == "Individual Brokerage ...0001"
    assert ira.name == "Rollover IRA ...0002"
    assert [(p.symbol, p.qty, p.market_value, p.cost_basis) for p in brokerage.positions] == [
        ("AAPL", Decimal(10), Decimal("2000.0"), Decimal("1500.0")),
        ("VOO", Decimal(5), Decimal("2500.0"), Decimal("2100.0")),
    ]
    # The portfolio page's cash when it gives totals, otherwise the balance's.
    assert (brokerage.cash, brokerage.cash_source) == (
        Decimal("100.0"),
        "portfolio Totals.cashBalance",
    )
    assert (ira.cash, ira.cash_source) == (Decimal("50.25"), "balance Computed.cashBalance")
    assert ira.total_value == ira.reported_total == Decimal("2150.25")
    # Two AAPL lots; the VOO lot has no acquisition date and is counted, not stored.
    assert [(lot.symbol, lot.lot_id, lot.qty, lot.cost_basis) for lot in brokerage.lots] == [
        ("AAPL", "500011", Decimal(6), Decimal("840.0")),
        ("AAPL", "500012", Decimal(4), Decimal("660.0")),
    ]
    assert brokerage.lots[0].acquired_at == datetime(2022, 4, 21, 4, 0, tzinfo=UTC)
    assert brokerage.lots_without_date == 1 and ira.lots == []


def test_closed_accounts_are_reported_not_imported() -> None:
    sync = parse_bundle(bundle())
    assert sync.closed == [(account_key("84010003"), "Old Brokerage ...0003")]


def test_account_identity_is_stable_and_is_not_the_account_number() -> None:
    brokerage = parse_bundle(bundle()).accounts[0]
    assert brokerage.external_id == account_key("84010001") == account_key("84010001")
    assert "84010001" not in brokerage.external_id
    assert account_key("84010001") != account_key("84010002")


def test_refuses_an_account_that_does_not_add_up() -> None:
    off = _fixture("balance_ira.json").replace(
        b'"totalAccountValue": 2150.25', b'"totalAccountValue": 2950.25'
    )
    with pytest.raises(ValueError, match="does not add up"):
        parse_bundle(bundle(balance_ira=off))


def test_refuses_an_account_without_a_total_to_check_against() -> None:
    body = json.loads(_fixture("balance_ira.json"))
    del body["BalanceResponse"]["Computed"]["RealTimeValues"]
    with pytest.raises(ValueError, match="no total account value"):
        parse_bundle(bundle(balance_ira=json.dumps(body).encode()))


def test_refuses_an_option_rather_than_counting_it_as_stock() -> None:
    option = _fixture("portfolio_ira.json").replace(
        b'"symbol": "MSFT", "securityType": "EQ"', b'"symbol": "MSFT", "securityType": "OPTN"'
    )
    with pytest.raises(ValueError, match=r"MSFT \(OPTN\)"):
        parse_bundle(bundle(portfolio_ira=option))


def test_one_symbol_listed_twice_in_an_account_is_one_position() -> None:
    twice = _fixture("portfolio_ira.json").replace(b'"symbol": "MSFT"', b'"symbol": "AAPL"')
    (position,) = parse_bundle(bundle(portfolio_ira=twice)).accounts[1].positions
    assert (position.symbol, position.qty, position.market_value, position.cost_basis) == (
        "AAPL",
        Decimal(6),
        Decimal("2100.0"),
        Decimal("1901.0"),
    )


def _api(requests: list[httpx.Request]) -> httpx.MockTransport:
    """E*TRADE, answering from the fixtures. The IRA's portfolio comes in two pages."""
    ira = json.loads(_fixture("portfolio_ira.json"))
    first, second = json.loads(json.dumps(ira)), json.loads(json.dumps(ira))
    portfolio = first["PortfolioResponse"]["AccountPortfolio"][0]
    portfolio["Position"], portfolio["nextPageNo"] = portfolio["Position"][:1], "2"
    portfolio = second["PortfolioResponse"]["AccountPortfolio"][0]
    portfolio["Position"] = portfolio["Position"][1:]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/oauth/request_token":
            return httpx.Response(200, text="oauth_token=req%2Btok&oauth_token_secret=req%3Dsec")
        if path == "/oauth/access_token":
            return httpx.Response(200, text="oauth_token=acc%2Ftok&oauth_token_secret=accsec")
        if path == "/v1/accounts/list.json":
            return httpx.Response(200, content=_fixture("accounts.json"))
        if path == "/v1/accounts/keyBrokerage1/portfolio.json":
            return httpx.Response(200, content=_fixture("portfolio_brokerage.json"))
        if path == "/v1/accounts/keyIra2/portfolio.json":
            page = second if request.url.params.get("pageNumber") == "2" else first
            return httpx.Response(200, json=page)
        if path == "/v1/accounts/keyBrokerage1/balance.json":
            return httpx.Response(200, content=_fixture("balance_brokerage.json"))
        if path == "/v1/accounts/keyIra2/balance.json":
            return httpx.Response(200, content=_fixture("balance_ira.json"))
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def _sync(requests: list[httpx.Request]) -> EtradeConnector:
    client = EtradeClient("ckey", "csecret", transport=_api(requests))
    request_token = await client.request_token()
    assert client.authorize_url(request_token).endswith("?key=ckey&token=req%2Btok")
    await client.sign_in(request_token, " V3RIF ")
    connector = EtradeConnector(client)
    await connector.fetch({})
    await client.aclose()
    return connector


def test_a_live_sync_signs_every_call_and_follows_the_pages() -> None:
    requests: list[httpx.Request] = []
    connector = asyncio.run(_sync(requests))
    paths = [r.url.path for r in requests]
    assert paths == [
        "/oauth/request_token",
        "/oauth/access_token",
        "/v1/accounts/list.json",
        "/v1/accounts/keyBrokerage1/portfolio.json",
        "/v1/accounts/keyBrokerage1/balance.json",
        "/v1/accounts/keyIra2/portfolio.json",
        "/v1/accounts/keyIra2/portfolio.json",
        "/v1/accounts/keyIra2/balance.json",
    ]  # the closed account is never asked about
    assert {r.method for r in requests} == {"GET"}
    headers = [r.headers["Authorization"] for r in requests]
    assert 'oauth_callback="oob"' in headers[0]
    assert 'oauth_verifier="V3RIF"' in headers[1] and 'oauth_token="req%2Btok"' in headers[1]
    assert all('oauth_token="acc%2Ftok"' in h and "oauth_signature=" in h for h in headers[2:])
    assert len({re.search(r'oauth_nonce="(\w+)"', h).group(1) for h in headers}) == len(headers)  # type: ignore[union-attr]

    assert connector.raw is not None
    sync = parse_bundle(connector.raw.body)
    assert [p.symbol for p in sync.accounts[1].positions] == ["MSFT", "AAPL"]
    assert connector.raw.published_at == connector.raw.fetched_at == sync.fetched_at


def test_a_replay_is_the_same_document_as_the_sync_it_replays() -> None:
    body = bundle()
    first, second = EtradeConnector(body), EtradeConnector(body)
    asyncio.run(first.fetch({}))
    asyncio.run(second.fetch({}))
    assert first.raw is not None and second.raw is not None
    assert first.raw.source_id == second.raw.source_id
    assert first.raw.fetched_at == FETCHED_AT  # known_at stays the original fetch time
    assert first.parse(first.raw)[0] == parse_bundle(body)


def test_a_rejected_key_fails_without_echoing_it() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(401, text="oauth_problem=consumer_key_rejected")
    )
    client = EtradeClient("ckey", "csecret", transport=transport)
    with pytest.raises(EtradeAuthError, match="consumer_key_rejected") as failure:
        asyncio.run(client.request_token())
    assert "ckey" not in str(failure.value) and "csecret" not in str(failure.value)


def test_an_html_error_page_is_reduced_to_its_message() -> None:
    page = (
        "<!doctype html><html><head><title>HTTP Status 401 – Unauthorized</title>"
        "<style type='text/css'>body {font-family:Tahoma;}</style></head><body>"
        "<h1>HTTP Status 401 – Unauthorized</h1><p><b>Message</b> token rejected</p></body></html>"
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(401, text=page))
    client = EtradeClient("ckey", "csecret", transport=transport)
    with pytest.raises(EtradeAuthError) as failure:
        asyncio.run(client.sign_in(Token("rtoken", "rsecret"), "ABC12"))
    message = str(failure.value)
    assert "Message token rejected" in message
    assert "<" not in message and "font-family" not in message


def test_an_empty_verification_code_is_refused_before_any_call() -> None:
    requests: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(200))
    client = EtradeClient("ckey", "csecret", transport=transport)
    with pytest.raises(EtradeAuthError, match="no verification code"):
        asyncio.run(client.sign_in(Token("rtoken", "rsecret"), "  "))
    assert requests == []


def test_a_missing_key_is_reported_before_any_call() -> None:
    with pytest.raises(EtradeAuthError, match="ETRADE_PRODUCTION_CONSUMER_KEY"):
        EtradeClient("", "")
