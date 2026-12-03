from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

VALID_BURNER_MODES = ("auto", "explicit", "derived")


@dataclass(frozen=True)
class Settings:
    username: str
    password: str
    brand: str
    country: str
    poll_interval: int
    full_data_interval: int
    backup_interval: int
    backup_keep: int
    backup_dir: str
    snapshot_keep_days: int
    timezone: str
    database_path: str
    burner_mode: str
    api_timeout: float
    derive_cooling: bool


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int_env(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} deve essere un numero intero: {raw!r}") from exc
    return max(minimum, value)


def _float_env(name: str, default: float, minimum: float) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} deve essere un numero: {raw!r}") from exc
    return max(minimum, value)


def load_settings() -> Settings:
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.exists():
        load_dotenv(env_file)

    burner_mode = os.getenv("BURNER_MODE", "auto").strip().lower()
    if burner_mode not in VALID_BURNER_MODES:
        burner_mode = "auto"

    return Settings(
        username=os.getenv("VAILLANT_USERNAME", ""),
        password=os.getenv("VAILLANT_PASSWORD", ""),
        brand=os.getenv("VAILLANT_BRAND", "vaillant").strip().lower(),
        country=os.getenv("VAILLANT_COUNTRY", "italy").strip().lower(),
        poll_interval=_int_env("POLL_INTERVAL", 300, 10),
        full_data_interval=_int_env("FULL_DATA_INTERVAL", 3600, 60),
        backup_interval=_int_env("BACKUP_INTERVAL", 21600, 60),
        backup_keep=_int_env("BACKUP_KEEP", 30, 1),
        backup_dir=os.getenv("BACKUP_DIR", "").strip(),
        snapshot_keep_days=_int_env("SNAPSHOT_KEEP_DAYS", 0, 0),
        timezone=os.getenv("TIMEZONE", "Europe/Rome").strip(),
        database_path=os.getenv("DATABASE_PATH", "/data/vaillant.db").strip(),
        burner_mode=burner_mode,
        api_timeout=_float_env("API_TIMEOUT", 120, 5),
        derive_cooling=_bool_env("DERIVE_COOLING", False),
    )
