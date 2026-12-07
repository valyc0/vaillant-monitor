from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.config import load_settings
from app.database import Database
from app.history import (
    Bucket,
    build_history,
    make_buckets,
    make_custom_buckets,
)
from app.timeutil import UTC, format_local, from_iso, local_day_bounds, to_iso
from app.vaillant import (
    BurnerDetectionError,
    VaillantClient,
    quota_cooldown_seconds,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("vaillant")

# Retention degli snapshot: basta controllare una volta al giorno.
SNAPSHOT_PRUNE_INTERVAL = 86400

# Il blocco per quota Vaillant viene salvato nel database: un riavvio del
# container non deve consumare di nuovo la quota (la 403 su /homes ne concede
# pochissime chiamate).
QUOTA_RESUME_KEY = "quota_resume_at"
QUOTA_MESSAGE_KEY = "quota_message"
QUOTA_ERROR_AT_KEY = "quota_error_at"

settings = load_settings()
try:
    TZ = ZoneInfo(settings.timezone)
except Exception as exc:  # pragma: no cover - configuration error
    raise RuntimeError(f"Timezone non valido: {settings.timezone!r}") from exc

db = Database(settings.database_path)
backup_dir = settings.backup_dir or str(
    Path(settings.database_path).parent / "backups"
)
templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent / "templates")
)
client = VaillantClient(settings)

monitor: dict = {
    "connected": False,
    "last_error": None,
    "last_check": None,
    "last_success": None,
    "strategy": None,
    "source": [],
    "signals": [],
    "warning": None,
    "climate": None,
    "system": None,
    "diagnostics": None,
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def quota_resume_at() -> datetime | None:
    stored = db.get_metadata(QUOTA_RESUME_KEY)
    if not stored:
        return None
    try:
        return from_iso(stored)
    except ValueError:
        return None


def clear_quota_state() -> None:
    for key in (QUOTA_RESUME_KEY, QUOTA_MESSAGE_KEY, QUOTA_ERROR_AT_KEY):
        db.clear_metadata(key)


def restore_quota_state() -> float:
    """Reload a persisted quota block and expose it to the dashboard.

    Returns the seconds left before the next attempt (0 when not blocked).
    """
    resume_at = quota_resume_at()
    if resume_at is None:
        return 0.0

    remaining = (resume_at - utc_now()).total_seconds()
    if remaining <= 0:
        clear_quota_state()
        return 0.0

    monitor.update(
        {
            "connected": False,
            "last_error": db.get_metadata(QUOTA_MESSAGE_KEY),
            "last_check": db.get_metadata(QUOTA_ERROR_AT_KEY),
        }
    )
    logger.info(
        "Quota Vaillant ancora esaurita, riprovo tra %s",
        timedelta(seconds=round(remaining)),
    )
    return remaining


async def polling_loop() -> None:
    last_full_fetch = 0.0
    last_backup = 0.0
    last_prune: float | None = None
    while True:
        started = asyncio.get_running_loop().time()
        if settings.snapshot_keep_days > 0 and (
            last_prune is None or started - last_prune >= SNAPSHOT_PRUNE_INTERVAL
        ):
            last_prune = started
            try:
                removed = await asyncio.to_thread(
                    db.prune_snapshots, settings.snapshot_keep_days
                )
            except Exception:
                logger.exception("Pulizia snapshot non riuscita")
            else:
                if removed:
                    logger.info(
                        "Eliminati %s snapshot più vecchi di %s giorni",
                        removed,
                        settings.snapshot_keep_days,
                    )


        if started - last_backup >= settings.backup_interval:
            last_backup = started
            try:
                backup_path = await asyncio.to_thread(
                    db.backup, backup_dir, settings.backup_keep
                )
            except Exception:
                logger.exception("Backup database non riuscito")
            else:
                logger.info("Backup database creato: %s", backup_path)

        cooldown = quota_resume_at()
        if cooldown is not None:
            remaining = (cooldown - utc_now()).total_seconds()
            if remaining > 0:
                await asyncio.sleep(remaining)
                continue

        full = (started - last_full_fetch) >= settings.full_data_interval
        if full:
            last_full_fetch = started
        retry_delay = None
        try:
            result = await asyncio.wait_for(
                client.get_status(full=full), timeout=settings.api_timeout
            )
            timestamp = utc_now()
            action = db.update_state(result["on"], timestamp)
            db.record_sample(
                result["on"],
                timestamp,
                result["strategy"],
                result["source"],
                result["climate"],
            )
            db.record_snapshot(
                timestamp,
                result["system"]["id"] if result.get("system") else None,
                result["on"],
                result["strategy"],
                result["snapshot"],
            )

            monitor.update(
                {
                    "connected": True,
                    "last_error": None,
                    "last_check": to_iso(timestamp),
                    "last_success": to_iso(timestamp),
                    "strategy": result["strategy"],
                    "source": result["source"],
                    "signals": result["signals"],
                    "warning": result["warning"],
                    "climate": result["climate"],
                    "system": result["system"],
                    "diagnostics": result["diagnostics"],
                }
            )
            if quota_resume_at() is not None:
                clear_quota_state()

            if action in ("started", "stopped"):
                logger.info(
                    "Bruciatore %s (%s: %s)",
                    "ON" if result["on"] else "OFF",
                    result["strategy"],
                    ", ".join(result["source"]),
                )
            else:
                logger.debug(
                    "Bruciatore %s (%s)",
                    "ON" if result["on"] else "OFF",
                    action,
                )
        except asyncio.CancelledError:
            raise
        except BurnerDetectionError as exc:
            timestamp = utc_now()
            monitor.update(
                {
                    "connected": False,
                    "last_error": str(exc),
                    "last_check": to_iso(timestamp),
                    "strategy": None,
                    "source": [],
                    "signals": [],
                    "warning": None,
                    "climate": exc.diagnostics.get("climate"),
                    "system": exc.diagnostics.get("system"),
                    "diagnostics": exc.diagnostics,
                }
            )
            logger.error("Rilevamento bruciatore non riuscito: %s", exc)
        except Exception as exc:
            timestamp = utc_now()
            monitor.update(
                {
                    "connected": False,
                    "last_error": str(exc),
                    "last_check": to_iso(timestamp),
                    "strategy": None,
                    "source": [],
                    "signals": [],
                    "warning": None,
                }
            )
            logger.error("Errore monitoraggio Vaillant: %s", exc)
            logger.debug("Dettaglio errore monitoraggio", exc_info=True)
            retry_delay = quota_cooldown_seconds(exc)
            if retry_delay is not None:
                db.set_metadata(
                    QUOTA_RESUME_KEY,
                    to_iso(timestamp + timedelta(seconds=retry_delay)),
                )
                db.set_metadata(QUOTA_MESSAGE_KEY, str(exc))
                db.set_metadata(QUOTA_ERROR_AT_KEY, to_iso(timestamp))
                logger.warning(
                    "Quota Vaillant esaurita, nuovo tentativo tra %s",
                    timedelta(seconds=round(retry_delay)),
                )

        elapsed = asyncio.get_running_loop().time() - started
        sleep_for = max(1.0, settings.poll_interval - elapsed)
        if retry_delay is not None:
            sleep_for = max(sleep_for, retry_delay)
        await asyncio.sleep(sleep_for)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    db.reconcile()
    restore_quota_state()
    task = asyncio.create_task(polling_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await client.close()


app = FastAPI(
    title="Vaillant Ignition Monitor",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def no_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


def serialize_event(event: dict) -> dict:
    start = from_iso(event["started_at"])
    end = from_iso(event["ended_at"]) if event["ended_at"] else None
    duration = event["duration_seconds"]
    if duration is None and end is None:
        duration = max(0, int((utc_now() - start).total_seconds()))
    return {
        "id": event["id"],
        "started_at": event["started_at"],
        "ended_at": event["ended_at"],
        "duration_seconds": duration,
        "open": event["ended_at"] is None,
        "started_at_local": format_local(start, TZ),
        "ended_at_local": format_local(end, TZ) if end else None,
    }


def serialize_sample(sample: dict) -> dict:
    sampled_at = from_iso(sample["sampled_at"])
    return {
        **sample,
        "sampled_at_local": format_local(sampled_at, TZ),
    }


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/api/status")
async def status():
    state = db.get_state()
    return {
        **monitor,
        "burner_on": bool(state["burner_on"]) if state else None,
        "checked_at": state["checked_at"] if state else None,
        "poll_interval": settings.poll_interval,
        "full_data_interval": settings.full_data_interval,
        "timezone": settings.timezone,
        "burner_mode": settings.burner_mode,
    }


@app.get("/api/summary")
async def summary():
    today = utc_now().astimezone(TZ).date()
    start, end = local_day_bounds(today, TZ)
    data = db.summary(start, end, utc_now())
    state = db.get_state()
    latest = db.get_events(1)

    return {
        "date": today.isoformat(),
        "starts_today": data["starts"],
        "seconds_today": data["seconds"],
        "average_seconds": data["average_seconds"],
        "active": bool(state["burner_on"]) if state else False,
        "last_event": serialize_event(latest[0]) if latest else None,
    }


PERIOD_PATTERN = "^(hour|day|week|month|year|custom)$"


def resolve_range(
    period: str, start: str | None, end: str | None, now: datetime
) -> tuple[list[Bucket], datetime, datetime]:
    """Translate a dashboard filter into chart buckets and UTC bounds."""
    if period == "custom":
        if not start or not end:
            raise HTTPException(
                status_code=400,
                detail="Per un intervallo personalizzato servono start ed end (YYYY-MM-DD)",
            )
        try:
            start_date = date.fromisoformat(start)
            end_date = date.fromisoformat(end)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Formato data non valido, usa YYYY-MM-DD",
            ) from exc
        if end_date < start_date:
            raise HTTPException(
                status_code=400,
                detail="La data finale deve essere successiva a quella iniziale",
            )
        buckets = make_custom_buckets(start_date, end_date, now, TZ)
    else:
        buckets = make_buckets(period, now, TZ)

    range_start = buckets[0].start if buckets else now
    range_end = min(buckets[-1].end, now) if buckets else now
    return buckets, range_start, range_end


def table_range(
    period: str | None, start: str | None, end: str | None
) -> tuple[datetime | None, datetime | None]:
    """Bounds for the tables; without a period nothing is filtered."""
    if period is None:
        return None, None
    buckets, range_start, range_end = resolve_range(
        period, start, end, utc_now()
    )
    if not buckets:  # intervallo nel futuro: nessun risultato
        range_start = range_end = datetime.max.replace(tzinfo=UTC)
    return range_start, range_end


@app.get("/api/events")
async def events(
    response: Response,
    limit: int = Query(default=100, ge=1, le=2000),
    page: int = Query(default=1, ge=1, le=1_000_000),
    period: str | None = Query(default=None, pattern=PERIOD_PATTERN),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
):
    since, until = table_range(period, start, end)
    response.headers["X-Total-Count"] = str(db.count_events(since, until))
    rows = db.get_events(limit, (page - 1) * limit, since, until)
    return [serialize_event(event) for event in rows]


@app.get("/api/samples")
async def samples(
    response: Response,
    limit: int = Query(default=100, ge=1, le=5000),
    page: int = Query(default=1, ge=1, le=1_000_000),
    period: str | None = Query(default=None, pattern=PERIOD_PATTERN),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
):
    since, until = table_range(period, start, end)
    response.headers["X-Total-Count"] = str(db.count_samples(since, until))
    rows = db.get_samples(limit, (page - 1) * limit, since, until)
    return [serialize_sample(sample) for sample in rows]


@app.get("/api/history")
async def history(
    period: str = Query(default="day", pattern=PERIOD_PATTERN),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
):
    now = utc_now()
    buckets, range_start, range_end = resolve_range(period, start, end, now)
    samples = db.get_samples_between(range_start, range_end)
    events = db.get_events_between(range_start, range_end)
    return build_history(
        period, buckets, samples, events, now, TZ, end=range_end
    )


@app.get("/api/daily")
async def daily(days: int = Query(default=14, ge=1, le=90)):
    now = utc_now()
    today = now.astimezone(TZ).date()
    first_day = today - timedelta(days=days - 1)
    range_start, _ = local_day_bounds(first_day, TZ)
    _, range_end = local_day_bounds(today, TZ)

    buckets = {
        (first_day + timedelta(days=offset)).isoformat(): {
            "date": (first_day + timedelta(days=offset)).isoformat(),
            "starts": 0,
            "seconds": 0,
        }
        for offset in range(days)
    }

    for event in db.get_events_between(range_start, range_end):
        start = from_iso(event["started_at"])
        end = from_iso(event["ended_at"]) if event["ended_at"] else now

        local_start = start.astimezone(TZ).date().isoformat()
        if local_start in buckets:
            buckets[local_start]["starts"] += 1

        cursor = max(start, range_start)
        stop = min(end, range_end)
        while cursor < stop:
            local_date = cursor.astimezone(TZ).date()
            _, day_end = local_day_bounds(local_date, TZ)
            segment_end = min(stop, day_end)
            if segment_end <= cursor:
                break
            key = local_date.isoformat()
            if key in buckets:
                buckets[key]["seconds"] += int(
                    (segment_end - cursor).total_seconds()
                )
            cursor = segment_end

    return [buckets[(first_day + timedelta(days=offset)).isoformat()] for offset in range(days)]


@app.get("/api/snapshots")
async def snapshots(limit: int = Query(default=20, ge=1, le=500)):
    return db.get_snapshots(limit)


@app.get("/api/snapshots/latest")
async def latest_snapshot():
    snapshot = db.get_latest_snapshot()
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Nessuno snapshot disponibile")
    return snapshot


@app.get("/api/diagnostics")
async def diagnostics():
    return {
        "burner_mode": settings.burner_mode,
        "poll_interval": settings.poll_interval,
        "timezone": settings.timezone,
        "last_check": monitor["last_check"],
        "last_success": monitor["last_success"],
        "last_error": monitor["last_error"],
        "diagnostics": monitor["diagnostics"],
        "samples_stored": db.count_samples(),
        "snapshots_stored": db.count_snapshots(),
        "quota_resume_at": db.get_metadata(QUOTA_RESUME_KEY),
        "latest_snapshot": db.get_latest_snapshot(),
    }


@app.get("/api/health")
async def health():
    db.get_state()
    return {
        "status": "ok",
        "monitor_connected": monitor["connected"],
    }
