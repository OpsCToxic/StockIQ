from stockpad.connectors.base import RateLimitedClient

BASE_URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp"

# Two small zip files a day: be gentle anyway, one request every 5 seconds.
RATE_PER_SECOND = 0.2


def french_client(user_agent: str) -> RateLimitedClient:
    # The library asks for nothing, but a descriptive User-Agent costs nothing.
    ua = user_agent.strip() or "StockPad personal research"
    return RateLimitedClient(RATE_PER_SECOND, headers={"User-Agent": ua}, timeout=120.0)
