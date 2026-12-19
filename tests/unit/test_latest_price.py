"""Which price Home shows as the latest, and the last close its change is measured from."""

from datetime import UTC, date, datetime
from decimal import Decimal

from stockiq.api.holdings import MinuteBar, pick_latest

FRI = (date(2026, 12, 18), Decimal("670"))
THU = (date(2026, 12, 17), Decimal("660"))


def test_after_hours_the_change_is_since_that_days_close() -> None:
    # Saturday, reading Friday 7:31 PM New York: Friday's close is the last close.
    after_hours = MinuteBar(datetime(2026, 12, 19, 0, 31, tzinfo=UTC), Decimal("672"))
    latest = pick_latest(FRI, THU, after_hours)
    assert latest is not None and latest.delayed and not latest.provisional
    assert (latest.price, latest.prev_close, latest.since) == (Decimal("672"), 670, FRI[0])


def test_during_the_session_the_change_is_since_the_day_before() -> None:
    # Monday 10:31 AM New York; Friday's close is the last one.
    monday_morning = MinuteBar(datetime(2026, 12, 21, 15, 31, tzinfo=UTC), Decimal("675"))
    monday_open = (date(2026, 12, 21), Decimal("674"))  # Monday's session has not ended
    latest = pick_latest(FRI, THU, monday_morning, monday_open)
    assert latest is not None and not latest.provisional
    assert (latest.prev_close, latest.since) == (Decimal("670"), FRI[0])


def test_on_a_weekday_evening_the_sessions_last_minute_stands_in_for_its_close() -> None:
    # Monday 6 PM New York: Monday's official close is only served after midnight.
    monday_evening = MinuteBar(datetime(2026, 12, 21, 23, 1, tzinfo=UTC), Decimal("676"))
    monday_last_minute = (date(2026, 12, 21), Decimal("675.5"))
    latest = pick_latest(FRI, THU, monday_evening, monday_last_minute)
    assert latest is not None and latest.provisional
    assert (latest.prev_close, latest.since) == (Decimal("675.5"), date(2026, 12, 21))


def test_a_close_newer_than_the_minute_bars_wins() -> None:
    # The worker was off on Friday: Thursday's bars are older than Friday's close.
    thursday_noon = MinuteBar(datetime(2026, 12, 17, 17, 1, tzinfo=UTC), Decimal("661"))
    latest = pick_latest(FRI, THU, thursday_noon)
    assert latest is not None and not latest.delayed
    assert (latest.price, latest.prev_close, latest.since) == (Decimal("670"), 660, THU[0])
    assert latest.at == datetime(2026, 12, 18, 21, 0, tzinfo=UTC)  # 4 PM New York


def test_either_alone_and_neither() -> None:
    bar_only = pick_latest(None, None, MinuteBar(datetime(2026, 12, 18, tzinfo=UTC), Decimal(1)))
    assert bar_only is not None and bar_only.delayed and bar_only.since is None
    close_only = pick_latest(FRI, None, None)
    assert close_only is not None and close_only.prev_close is None
    assert pick_latest(None, None, None) is None
