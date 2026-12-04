from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.history import build_history, make_buckets, make_custom_buckets

UTC_TZ = ZoneInfo("UTC")


def test_day_buckets_and_aggregation():
    now = datetime(2026, 1, 2, 12, 0, tzinfo=UTC_TZ)
    buckets = make_buckets("day", now, UTC_TZ)
    assert len(buckets) == 48

    samples = [
        {
            "sampled_at": "2026-01-02T10:00:00+00:00",
            "burner_on": 0,
            "indoor_temperature": 20.0,
            "outdoor_temperature": 5.0,
        },
        {
            "sampled_at": "2026-01-02T10:10:00+00:00",
            "burner_on": 1,
            "indoor_temperature": 22.0,
            "outdoor_temperature": 7.0,
        },
        {
            "sampled_at": "2026-01-02T10:20:00+00:00",
            "indoor_temperature": None,
            "outdoor_temperature": None,
        },
    ]
    events = [
        {
            "started_at": "2026-01-02T10:00:00+00:00",
            "ended_at": "2026-01-02T10:30:00+00:00",
        }
    ]

    history = build_history("day", buckets, samples, events, now, UTC_TZ)
    assert history["totals"] == {"seconds": 1800, "starts": 1}
    assert history["indoor_min"] == 20.0
    assert history["indoor_max"] == 22.0
    assert history["outdoor_min"] == 5.0
    assert history["outdoor_max"] == 7.0

    point = next(p for p in history["points"] if p["label"] == "10:00")
    assert point["indoor"] == 21.0
    assert point["outdoor"] == 6.0
    assert point["burner_seconds"] == 1800
    assert point["starts"] == 1
    assert point["burner_on"] is True


def test_open_event_counts_until_now():
    now = datetime(2026, 1, 2, 12, 0, tzinfo=UTC_TZ)
    buckets = make_buckets("hour", now, UTC_TZ)
    events = [
        {
            "started_at": "2026-01-02T11:40:00+00:00",
            "ended_at": None,
        }
    ]

    history = build_history("hour", buckets, [], events, now, UTC_TZ)
    assert history["totals"]["seconds"] == 1200
    assert history["totals"]["starts"] == 1
    assert history["indoor_min"] is None
    assert history["outdoor_min"] is None
    assert history["outdoor_max"] is None


def test_month_and_year_ranges():
    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC_TZ)
    month = make_buckets("month", now, UTC_TZ)
    year = make_buckets("year", now, UTC_TZ)

    assert 30 <= len(month) <= 31
    assert len(year) == 12
    assert year[0].label == "01/2026"
    assert year[-1].label == "12/2026"


def test_week_buckets():
    now = datetime(2026, 1, 8, 12, 0, tzinfo=UTC_TZ)
    buckets = make_buckets("week", now, UTC_TZ)
    assert len(buckets) == 56
    assert buckets[-1].end == now
    assert buckets[-1].start < buckets[-1].end


def test_invalid_period_falls_back_to_day():
    now = datetime(2026, 1, 8, 12, 0, tzinfo=UTC_TZ)
    buckets = make_buckets("bogus", now, UTC_TZ)
    assert len(buckets) == 48


def test_custom_range_buckets_respect_dates():
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC_TZ)
    buckets = make_custom_buckets(
        date(2026, 1, 8), date(2026, 1, 9), now, UTC_TZ
    )

    assert buckets[0].start == datetime(2026, 1, 8, 0, 0, tzinfo=UTC_TZ)
    assert buckets[-1].end == datetime(2026, 1, 9, 23, 59, 59, tzinfo=UTC_TZ)
    assert buckets[-1].end <= now
    assert len(buckets) > 0


def test_custom_range_limits_open_event_to_end_date():
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC_TZ)
    buckets = make_custom_buckets(
        date(2026, 1, 8), date(2026, 1, 9), now, UTC_TZ
    )
    events = [
        {
            "started_at": "2026-01-09T22:00:00+00:00",
            "ended_at": None,
        }
    ]

    history = build_history(
        "custom", buckets, [], events, now, UTC_TZ,
        end=buckets[-1].end,
    )
    assert history["totals"]["seconds"] == 7199
    assert history["totals"]["starts"] == 1
    assert history["to"] == "2026-01-09T23:59:59+00:00"
    assert history["to_local"] == "09/01/2026"


def test_custom_range_in_the_future_is_empty():
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC_TZ)
    buckets = make_custom_buckets(
        date(2026, 2, 1), date(2026, 2, 5), now, UTC_TZ
    )
    assert buckets == []
