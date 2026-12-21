from datetime import datetime

from pydantic import BaseModel


class NewsArticle(BaseModel):
    """One article as we keep it: headline, short summary, publisher and link, never the body."""

    id: str  # Alpaca's article id
    title: str
    summary: str | None = None  # None when Alpaca sends an empty one (common for one-line items)
    published_at: datetime  # Alpaca's created_at
    publisher: str | None = None
    url: str
    vendor_tickers: list[str] = []  # a hint only; our resolver decides (ADR 0015)
    digest: str  # sha256 of the article as stored in the raw page
