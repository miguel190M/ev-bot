"""Slow mode for the Philippines trip: hourly full scans between two Sydney dates."""
from datetime import datetime, timedelta, timezone
from src import scheduling

U = timezone.utc


def test_window_uses_sydney_time():
    s, e = "2026-12-22 13:00", "2027-01-12"
    assert not scheduling.in_slow_mode(s, e, datetime(2026, 12, 22, 1, 50, tzinfo=U))    # 12:50pm 22 Dec Sydney
    assert scheduling.in_slow_mode(s, e, datetime(2026, 12, 22, 2, 0, tzinfo=U))         # 1:00pm 22 Dec Sydney
    assert not scheduling.in_slow_mode(s, e, datetime(2026, 12, 21, 13, 30, tzinfo=U))   # 12:30am 22 Dec Sydney
    assert scheduling.in_slow_mode(s, e, datetime(2027, 1, 12, 12, 0, tzinfo=U))         # 11pm 12 Jan Sydney
    assert not scheduling.in_slow_mode(s, e, datetime(2027, 1, 12, 13, 30, tzinfo=U))    # 12:30am 13 Jan Sydney
    assert scheduling.in_slow_mode("2026-12-22", "2027-01-12", datetime(2026, 12, 21, 13, 30, tzinfo=U))  # date-only start = 00:00
    assert not scheduling.in_slow_mode("", "", datetime(2026, 12, 25, tzinfo=U))         # blank = off


def test_hourly_with_slack_for_trigger_jitter():
    now = datetime(2026, 12, 25, 3, 0, tzinfo=U)
    iso = lambda m: (now - timedelta(minutes=m)).isoformat()
    assert scheduling.slow_mode_skip(iso(30), 60, now)        # the half-hourly trigger: skip
    assert not scheduling.slow_mode_skip(iso(59), 60, now)    # slightly early hourly trigger: run
    assert not scheduling.slow_mode_skip(iso(61), 60, now)
    assert not scheduling.slow_mode_skip(None, 60, now)       # no record yet: run
    assert not scheduling.slow_mode_skip("garbage", 60, now)


if __name__ == "__main__":
    test_window_uses_sydney_time(); test_hourly_with_slack_for_trigger_jitter(); print("all passed")
