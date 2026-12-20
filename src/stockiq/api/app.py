"""FastAPI app. Run locally: `uvicorn stockiq.api.app:app --host 127.0.0.1 --port 8000`.

Binds to localhost by default. There is no login: expose it only over Tailscale or behind an auth
proxy (docs/architecture.md, "Security"), never directly to the internet.
"""

from fastapi import FastAPI

from stockiq.api.attribution import router as attribution_router
from stockiq.api.filings import router as filings_router
from stockiq.api.holdings import router as holdings_router
from stockiq.api.imports import router as imports_router
from stockiq.api.portfolio import router as portfolio_router
from stockiq.api.review import router as review_router
from stockiq.api.social import router as social_router
from stockiq.api.stream import router as stream_router


def create_app() -> FastAPI:
    app = FastAPI(
        title="StockIQ",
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
    app.include_router(social_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
