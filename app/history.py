from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.timeutil import UTC, from_iso, local_day_bounds, to_iso

RANGES = {
    "hour": {
        "title": "Ultima ora",
        "duration": timedelta(hours=1),
        "step": timedelta(minutes=5),
        "label": "%H:%M",
    },
    "day": {
        "title": "Ultime 24 ore",
        "duration": timedelta(hours=24),
        "step": timedelta(minutes=30),
        "label": "%H:%M",
    },
    "week": {
        "title": "Ultimi 7 giorni",
        "duration": timedelta(days=7),
        "step": timedelta(hours=3),
        "label": "%d/%m %H:%M",
    },
    "month": {
        "title": "Ultimi 30 giorni",
        "duration": timedelta(days=30),
        "step": None,
        "label": "%d/%m",
    },
    "year": {
        "title": "Ultimi 12 mesi",
        "duration": None,
        "step": None,
        "label": "%m/%Y",
    },
    "custom": {
        "title": "Intervallo personalizzato",
        "duration": None,
        "step": None,
        "label": "%d/%m/%Y",
    },
}


@dataclass
class Bucket:
    start: datetime
    end: datetime
    label: str
    indoor_sum: float = 0.0
    indoor_count: int = 0
    outdoor_sum: float = 0.0
    outdoor_count: int = 0
    burner_seconds: int = 0
    starts: int = 0
    burner_on: bool | None = None

    @property
    def indoor(self) -> float | None:
        if not self.indoor_count:
            return None
        return round(self.indoor_sum / self.indoor_count, 1)

    @property
    def outdoor(self) -> float | None:
        if not self.outdoor_count:
            return None
        return round(self.outdoor_sum / self.outdoor_count, 1)


def normalize_range(value: str) -> str:
    return value if value in RANGES else "day"


def _month_buckets(now: datetime, tz: ZoneInfo) -> list[Bucket]:
    local_now = now.astimezone(tz)
    index = local_now.year * 12 + (local_now.month - 1) - 11
    buckets: list[Bucket] = []
    for offset in range(12):
        year, month_index = divmod(index + offset, 12)
        month = month_index + 1
        start_local = datetime(year, month, 1, tzinfo=tz)
        if month == 12:
            next_local = datetime(year + 1, 1, 1, tzinfo=tz)
        else:
            next_local = datetime(year, month + 1, 1, tzinfo=tz)
        buckets.append(
            Bucket(
                start=start_local.astimezone(UTC),
                end=next_local.astimezone(UTC),
                label=start_local.strftime("%m/%Y"),
            )
        )
    return buckets


def _day_buckets(now: datetime, tz: ZoneInfo) -> list[Bucket]:
    start_date = (now - timedelta(days=30)).astimezone(tz).date()
    buckets: list[Bucket] = []
    for offset in range(31):
        day = start_date + timedelta(days=offset)
        start, end = local_day_bounds(day, tz)
        if start >= now:
            break
        buckets.append(
            Bucket(start=start, end=min(end, now), label=day.strftime("%d/%m"))
        )
    return buckets


def _custom_month_buckets(
    start: datetime, end: datetime, tz: ZoneInfo
) -> list[Bucket]:
    local_start = start.astimezone(tz)
    local_end = end.astimezone(tz)
    index = local_start.year * 12 + (local_start.month - 1)
    last_index = local_end.year * 12 + (local_end.month - 1)
    buckets: list[Bucket] = []
    while index <= last_index:
        year, month_index = divmod(index, 12)
        month = month_index + 1
        month_start = datetime(year, month, 1, tzinfo=tz)
        if month == 12:
            month_end = datetime(year + 1, 1, 1, tzinfo=tz)
        else:
            month_end = datetime(year, month + 1, 1, tzinfo=tz)
        bucket_start = max(month_start.astimezone(UTC), start)
        bucket_end = min(month_end.astimezone(UTC), end)
        if bucket_end > bucket_start:
            buckets.append(
                Bucket(
                    start=bucket_start,
                    end=bucket_end,
                    label=month_start.strftime("%m/%Y"),
                )
            )
        index += 1
    return buckets


def make_custom_buckets(
    start_date: date, end_date: date, now: datetime, tz: ZoneInfo
) -> list[Bucket]:
    start, _ = local_day_bounds(start_date, tz)
    _, end = local_day_bounds(end_date, tz)
    end = min(end - timedelta(seconds=1), now)
    if end <= start:
        return []

    span = end - start
    if span <= timedelta(hours=6):
        step = timedelta(minutes=5)
        label_format = "%H:%M"
    elif span <= timedelta(days=2):
        step = timedelta(minutes=30)
        label_format = "%H:%M"
    elif span <= timedelta(days=8):
        step = timedelta(hours=1)
        label_format = "%d/%m %H:%M"
    elif span <= timedelta(days=32):
        step = timedelta(hours=6)
        label_format = "%d/%m %H:%M"
    elif span <= timedelta(days=180):
        step = timedelta(days=1)
        label_format = "%d/%m"
    elif span <= timedelta(days=730):
        step = timedelta(days=7)
        label_format = "%d/%m"
    else:
        return _custom_month_buckets(start, end, tz)

    buckets: list[Bucket] = []
    cursor = start
    while cursor < end:
        bucket_end = min(cursor + step, end)
        buckets.append(
            Bucket(
                start=cursor,
                end=bucket_end,
                label=cursor.astimezone(tz).strftime(label_format),
            )
        )
        cursor = bucket_end
    return buckets


def make_buckets(period: str, now: datetime, tz: ZoneInfo) -> list[Bucket]:
    period = normalize_range(period)
    if period == "year":
        return _month_buckets(now, tz)
    if period == "month":
        return _day_buckets(now, tz)

    config = RANGES[period]
    duration = config["duration"]
    step = config["step"]
    label_format = config["label"]
    assert duration is not None and step is not None

    start = now - duration
    buckets: list[Bucket] = []
    cursor = start
    while cursor < now:
        end = min(cursor + step, now)
        buckets.append(
            Bucket(
                start=cursor,
                end=end,
                label=cursor.astimezone(tz).strftime(label_format),
            )
        )
        cursor = end
    return buckets


def _range_label(value: datetime, period: str, tz: ZoneInfo) -> str:
    local = value.astimezone(tz)
    if period == "year":
        return local.strftime("%m/%Y")
    if period in ("month", "custom"):
        return local.strftime("%d/%m/%Y")
    return local.strftime("%d/%m %H:%M")


def build_history(
    period: str,
    buckets: list[Bucket],
    samples: list[dict],
    events: list[dict],
    now: datetime,
    tz: ZoneInfo,
    end: datetime | None = None,
) -> dict:
    period = normalize_range(period)
    end = end or now
    if not buckets:
        return {
            "period": period,
            "title": RANGES[period]["title"],
            "from": None,
            "to": to_iso(end),
            "from_local": None,
            "to_local": _range_label(end, period, tz),
            "points": [],
            "totals": {"seconds": 0, "starts": 0},
            "indoor_min": None,
            "indoor_max": None,
            "outdoor_min": None,
            "outdoor_max": None,
        }

    starts = [bucket.start.timestamp() for bucket in buckets]
    indoor_values: list[float] = []
    outdoor_values: list[float] = []

    for sample in samples:
        try:
            sampled_at = from_iso(sample["sampled_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if sampled_at < buckets[0].start or sampled_at > end:
            continue
        index = bisect_right(starts, sampled_at.timestamp()) - 1
        if index < 0 or index >= len(buckets):
            continue
        bucket = buckets[index]
        if sampled_at >= bucket.end and index < len(buckets) - 1:
            index += 1
            bucket = buckets[index]

        indoor = sample.get("indoor_temperature")
        if indoor is not None:
            value = float(indoor)
            bucket.indoor_sum += value
            bucket.indoor_count += 1
            indoor_values.append(value)

        outdoor = sample.get("outdoor_temperature")
        if outdoor is not None:
            value = float(outdoor)
            bucket.outdoor_sum += value
            bucket.outdoor_count += 1
            outdoor_values.append(value)

        burner = sample.get("burner_on")
        if burner is not None:
            bucket.burner_on = bool(burner)

    for event in events:
        try:
            event_start = from_iso(event["started_at"])
            event_end = (
                from_iso(event["ended_at"]) if event.get("ended_at") else end
            )
        except (KeyError, TypeError, ValueError):
            continue
        if event_end < event_start:
            continue

        for bucket in buckets:
            overlap_start = max(event_start, bucket.start)
            overlap_end = min(event_end, bucket.end)
            if overlap_end > overlap_start:
                bucket.burner_seconds += int(
                    (overlap_end - overlap_start).total_seconds()
                )

        index = bisect_right(starts, event_start.timestamp()) - 1
        if 0 <= index < len(buckets):
            bucket = buckets[index]
            if bucket.start <= event_start < bucket.end:
                bucket.starts += 1

    points = [
        {
            "ts": int(bucket.start.timestamp() * 1000),
            "label": bucket.label,
            "indoor": bucket.indoor,
            "outdoor": bucket.outdoor,
            "burner_seconds": bucket.burner_seconds,
            "starts": bucket.starts,
            "burner_on": bucket.burner_on,
        }
        for bucket in buckets
    ]

    return {
        "period": period,
        "title": RANGES[period]["title"],
        "from": to_iso(buckets[0].start),
        "to": to_iso(end),
        "from_local": _range_label(buckets[0].start, period, tz),
        "to_local": _range_label(end, period, tz),
        "points": points,
        "totals": {
            "seconds": sum(point["burner_seconds"] for point in points),
            "starts": sum(point["starts"] for point in points),
        },
        "indoor_min": round(min(indoor_values), 1) if indoor_values else None,
        "indoor_max": round(max(indoor_values), 1) if indoor_values else None,
        "outdoor_min": round(min(outdoor_values), 1) if outdoor_values else None,
        "outdoor_max": round(max(outdoor_values), 1) if outdoor_values else None,
    }
