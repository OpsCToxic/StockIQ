"""FastAPI app. Run locally: `uvicorn stockpad.api.app:app --host 127.0.0.1 --port 8000`.

Binds to localhost by default. There is no login: expose it only over Tailscale or behind an auth
proxy (docs/architecture.md, "Security"), never directly to the internet.
"""

from fastapi import FastAPI

from stockpad.api.attribution import router as attribution_router
from stockpad.api.breaking import router as breaking_router
from stockpad.api.calendar import router as calendar_router
from stockpad.api.company import router as company_router
from stockpad.api.filings import router as filings_router
from stockpad.api.holdings import router as holdings_router
from stockpad.api.imports import router as imports_router
from stockpad.api.market import router as market_router
from stockpad.api.movers import router as movers_router
from stockpad.api.portfolio import router as portfolio_router
from stockpad.api.review import router as review_router
from stockpad.api.social import router as social_router
from stockpad.api.stream import router as stream_router
from stockpad.api.year import router as year_router


def create_app() -> FastAPI:
    app = FastAPI(
        title="StockPad",
        version="0.1.0",
        description="Personal portfolio intelligence: holdings, look-through exposure, "
        "attribution, news.",
    )
    app.include_router(portfolio_router)
    app.include_router(attribution_router)
    app.include_router(filings_router)
    app.include_router(review_router)
    app.include_router(holdings_router)
    app.include_router(imports_router)
    app.include_router(stream_router)
    app.include_router(calendar_router)
    app.include_router(social_router)
    app.include_router(company_router)
    app.include_router(market_router)
    app.include_router(movers_router)
    app.include_router(breaking_router)
    app.include_router(year_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
