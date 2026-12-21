from datetime import datetime

from pydantic import BaseModel


class CurrentFiling(BaseModel):
    """One entry of EDGAR's latest-filings feed: who filed what, and when it was accepted."""

    cik: str  # ten digits
    form: str
    accession: str
    accepted_at: datetime  # the feed's `updated`, US Eastern with its offset
