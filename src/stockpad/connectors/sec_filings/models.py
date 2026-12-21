from datetime import date, datetime

from pydantic import BaseModel


class Filing(BaseModel):
    cik: str  # ten digits
    accession: str
    form: str
    filed_at: datetime  # SEC acceptance time, in UTC: the moment it became public
    report_date: date | None = None
    items: list[str] = []  # 8-K item numbers such as "2.02"
    primary_document: str | None = None
    description: str | None = None

    @property
    def url(self) -> str:
        folder = self.accession.replace("-", "")
        document = self.primary_document or ""
        return f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{folder}/{document}"
