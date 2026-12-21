"""Print and store each holding's factor loadings: `python -m stockpad.factors`.

Uses only what is known now. The window ends on the newest day the factor library covers, which
trails today by its publication lag.
"""

from datetime import UTC, datetime

from sqlalchemy import text

from stockpad.core.db import get_engine
from stockpad.modules.attribution.loadings import (
    FACTORS,
    MIN_OBS,
    estimate_loadings,
    store_loadings,
)


def main() -> None:
    as_of = datetime.now(UTC)
    with get_engine().begin() as conn:
        held = conn.execute(
            text(
                "SELECT DISTINCT e.id, e.name FROM holding h JOIN entity e ON e.id = h.security_id "
                "ORDER BY e.name"
            )
        ).all()
        for security_id, name in held:
            result = estimate_loadings(conn, security_id, as_of)
            if result is None:
                print(f"{name}: not enough history (needs {MIN_OBS} days with prices and factors)")
                continue
            store_loadings(conn, result)
            print(
                f"{name} ({result.ticker}): {result.n} days, "
                f"{result.window_start} to {result.window_end}, R2 {result.r_squared:.2f}"
            )
            for factor in FACTORS:
                beta, se = result.betas[factor], result.stderr[factor]
                print(f"  {factor:<7} {beta:+.2f}  (+/- {1.96 * se:.2f}, 95% interval)")
    print("Past relationships, not predictions. Betas move with the sample window.")


if __name__ == "__main__":
    main()
