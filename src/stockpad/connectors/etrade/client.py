"""E*TRADE API calls: the OAuth 1.0a sign-on and the four read endpoints StockPad uses.

E*TRADE has no read-only key: the key that reads positions can also place orders (ADR 0017, an
approved exception to invariant 7). So this client has no general request method. It can ask for
the accounts list, a portfolio page, a balance and a page of transactions (ADR 0028), and nothing
else, and
`tests/unit/connectors/test_etrade.py` fails if an order path ever appears in this package.

The consumer key and tokens live in memory only. Nothing here logs or stores them, and their
containers hide them from `repr`. An access token stops working at midnight US Eastern, so every
sync starts with a sign-on in the browser.
"""

import base64
import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Generator, Mapping
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import parse_qs, quote

import httpx

from stockpad.connectors.base import RateLimitedClient

API = "https://api.etrade.com"
AUTHORIZE_URL = "https://us.etrade.com/e/t/etws/authorize"
TRANSACTIONS_PAGE = 50  # E*TRADE's largest transactions page
REQUESTS_PER_SECOND = 2.0  # E*TRADE's limit for the Accounts API is 2 per second per key


class EtradeAuthError(Exception):
    """Sign-on failed. The message carries E*TRADE's status and reason, never a key or token."""


@dataclass(frozen=True)
class Token:
    value: str = field(repr=False)
    secret: str = field(repr=False)


def error_reason(body: str) -> str:
    """E*TRADE's reason for a failed call, short enough for one line. Some failures come back as
    an HTML error page; its styles and tags are dropped so the message itself shows."""
    text = re.sub(r"<(style|script)\b.*?</\1>|<[^>]+>", " ", body, flags=re.DOTALL | re.IGNORECASE)
    return " ".join(text.split())[:300]


def _enc(value: str) -> str:
    return quote(str(value), safe="")  # RFC 3986: only unreserved characters stay as they are


def signature(
    method: str, url: str, params: Mapping[str, str], consumer_secret: str, token_secret: str = ""
) -> str:
    """HMAC-SHA1 signature (RFC 5849, section 3.4). `url` has no query string; `params` holds the
    query parameters and every oauth_ parameter except the signature."""
    normalized = "&".join(f"{_enc(k)}={_enc(v)}" for k, v in sorted(params.items()))
    base = "&".join([method.upper(), _enc(url), _enc(normalized)])
    key = f"{_enc(consumer_secret)}&{_enc(token_secret)}".encode()
    return base64.b64encode(hmac.new(key, base.encode(), hashlib.sha1).digest()).decode()


class _OAuth1(httpx.Auth):
    """Signs each request as it is sent, so a retry gets a fresh nonce and timestamp."""

    def __init__(
        self,
        consumer_key: str,
        consumer_secret: str,
        token: Token | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        self._key = consumer_key
        self._secret = consumer_secret
        self._token = token
        self._extra = dict(extra or {})

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        oauth = {
            "oauth_consumer_key": self._key,
            "oauth_nonce": secrets.token_hex(16),
            "oauth_signature_method": "HMAC-SHA1",
            "oauth_timestamp": str(int(time.time())),
            "oauth_version": "1.0",
            **self._extra,
        }
        if self._token is not None:
            oauth["oauth_token"] = self._token.value
        url = str(request.url.copy_with(query=None))
        oauth["oauth_signature"] = signature(
            request.method,
            url,
            {**dict(request.url.params), **oauth},
            self._secret,
            self._token.secret if self._token else "",
        )
        request.headers["Authorization"] = "OAuth " + ", ".join(
            f'{_enc(k)}="{_enc(v)}"' for k, v in sorted(oauth.items())
        )
        yield request


class EtradeClient:
    def __init__(
        self,
        consumer_key: str,
        consumer_secret: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not consumer_key or not consumer_secret:
            raise EtradeAuthError(
                "ETRADE_PRODUCTION_CONSUMER_KEY and ETRADE_PRODUCTION_CONSUMER_SECRET must be "
                "set in .env"
            )
        self._key = consumer_key
        self._secret = consumer_secret
        self._access: Token | None = None
        self._http = RateLimitedClient(
            REQUESTS_PER_SECOND, headers={"Accept": "application/json"}, transport=transport
        )

    # -- sign-on ---------------------------------------------------------------------------

    async def _token(self, step: str, url: str, auth: _OAuth1) -> Token:
        try:
            response = await self._http.get(url, auth=auth)
        except httpx.HTTPStatusError as e:
            raise EtradeAuthError(
                f"{step} failed: HTTP {e.response.status_code}. {error_reason(e.response.text)}"
            ) from None
        fields = parse_qs(response.text.strip())
        try:
            return Token(fields["oauth_token"][0], fields["oauth_token_secret"][0])
        except KeyError:
            raise EtradeAuthError(f"{step} returned no token") from None

    async def request_token(self) -> Token:
        """Step 1. Valid for five minutes."""
        auth = _OAuth1(self._key, self._secret, extra={"oauth_callback": "oob"})
        return await self._token("request token", f"{API}/oauth/request_token", auth)

    def authorize_url(self, request_token: Token) -> str:
        """Step 2: the page where you sign in and get a verification code. The link contains the
        consumer key and the request token, so show it only to the person signing in."""
        return f"{AUTHORIZE_URL}?key={_enc(self._key)}&token={_enc(request_token.value)}"

    async def sign_in(self, request_token: Token, verifier: str) -> None:
        """Step 3: swap the verification code for an access token, kept in memory."""
        if not verifier.strip():
            raise EtradeAuthError("no verification code was entered")
        auth = _OAuth1(
            self._key, self._secret, request_token, extra={"oauth_verifier": verifier.strip()}
        )
        self._access = await self._token("access token", f"{API}/oauth/access_token", auth)

    # -- the four read endpoints -----------------------------------------------------------

    async def _read(self, path: str, params: Mapping[str, str] | None = None) -> httpx.Response:
        if self._access is None:
            raise EtradeAuthError("not signed in")
        auth = _OAuth1(self._key, self._secret, self._access)
        return await self._http.get(f"{API}{path}", params=dict(params or {}), auth=auth)

    async def accounts(self) -> bytes:
        return (await self._read("/v1/accounts/list.json")).content

    async def portfolio_page(self, account_id_key: str, page: str | None = None) -> bytes | None:
        """One page of an account's positions with lots and totals. None if E*TRADE answers
        204: the account holds no positions."""
        params = {"totalsRequired": "true", "lotsRequired": "true"}
        if page is not None:
            params["pageNumber"] = page
        response = await self._read(f"/v1/accounts/{_enc(account_id_key)}/portfolio.json", params)
        return None if response.status_code == 204 else response.content

    async def balance(self, account_id_key: str, institution_type: str) -> bytes:
        params = {"instType": institution_type, "realTimeNAV": "true"}
        return (
            await self._read(f"/v1/accounts/{_enc(account_id_key)}/balance.json", params)
        ).content

    async def transactions_page(
        self, account_id_key: str, start: date, end: date, marker: str | None = None
    ) -> bytes | None:
        """Up to 50 of an account's transactions between two dates (E*TRADE keeps about two
        years). None if E*TRADE answers 204: nothing in that range."""
        params = {
            "startDate": f"{start:%m%d%Y}",
            "endDate": f"{end:%m%d%Y}",
            "count": str(TRANSACTIONS_PAGE),
        }
        if marker is not None:
            params["marker"] = marker
        response = await self._read(
            f"/v1/accounts/{_enc(account_id_key)}/transactions.json", params
        )
        return None if response.status_code == 204 else response.content

    async def aclose(self) -> None:
        await self._http.aclose()
