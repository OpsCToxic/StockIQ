"""Which holdings snapshots count at a known time: the newest one of every account that is live.

One definition, shared by exposure, the holdings list and attribution, so they cannot disagree
about what the portfolio is. Point-in-time (invariant 2): a snapshot counts only if it was known by
`:t`, and an account stops counting from its `retired_at` (a known time, ADR 0017), so a read as of
an earlier time still sees the account that was live then.
"""

from datetime import datetime

from sqlalchemy import Connection, text

# One row per live account: (account_id, snap). Takes `:t`. A snapshot exists if either holdings
# or cash were imported, so selling everything to cash still counts as the latest snapshot.
LIVE_SNAPSHOTS = """
    SELECT s.account_id, max(s.as_of) AS snap FROM (
        SELECT account_id, as_of FROM holding WHERE known_at <= :t
        UNION ALL
        SELECT account_id, as_of FROM cash_balance WHERE known_at <= :t
    ) s
    JOIN account a ON a.id = s.account_id
    WHERE s.as_of <= :t AND (a.retired_at IS NULL OR a.retired_at > :t)
    GROUP BY s.account_id
"""


def live_snapshots(
    conn: Connection, as_of: datetime, account_id: int | None = None
) -> dict[int, datetime]:
    rows = conn.execute(text(LIVE_SNAPSHOTS), {"t": as_of}).all()
    return {
        int(r.account_id): r.snap for r in rows if account_id is None or r.account_id == account_id
    }
