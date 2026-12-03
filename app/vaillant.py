from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Iterator

from myPyllant.api import MyPyllantAPI
from myPyllant.enums import CircuitState, EnergyManagerState, ZoneHeatingState
from myPyllant.models import System

from app.config import Settings

logger = logging.getLogger(__name__)

QUOTA_REPLENISH_RE = re.compile(
    r"replenished in\s+(\d+):(\d{2}):(\d{2})", re.IGNORECASE
)
QUOTA_FALLBACK_SECONDS = 3 * 60 * 60
QUOTA_BUFFER_SECONDS = 30


def quota_cooldown_seconds(exc: BaseException) -> float | None:
    message = str(exc)
    if "quota" not in message.lower():
        return None
    match = QUOTA_REPLENISH_RE.search(message)
    if match is None:
        return float(QUOTA_FALLBACK_SECONDS)
    hours, minutes, seconds = (int(part) for part in match.groups())
    total = hours * 3600 + minutes * 60 + seconds
    return float(total + QUOTA_BUFFER_SECONDS)


class BurnerDetectionError(RuntimeError):
    def __init__(self, message: str, diagnostics: dict) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics

EXPLICIT_HINTS = ("burner", "flame", "combustion", "fire", "ignition")

TRUE_VALUES = {
    "on",
    "true",
    "1",
    "yes",
    "active",
    "running",
    "enabled",
    "detected",
    "present",
}
FALSE_VALUES = {
    "off",
    "false",
    "0",
    "no",
    "inactive",
    "stopped",
    "disabled",
    "absent",
    "none",
}


def normalize_bool(value: Any) -> bool | None:
    """Convert common ON/OFF representations to a boolean, else None."""
    if isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        value = str(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in TRUE_VALUES:
            return True
        if normalized in FALSE_VALUES:
            return False
    return None


def iter_scalars(obj: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(obj, dict):
        for key, value in obj.items():
            child = f"{path}.{key}" if path else str(key)
            yield from iter_scalars(value, child)
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from iter_scalars(value, f"{path}[{index}]")
    else:
        yield path, obj


def find_explicit(document: dict) -> tuple[bool | None, list[dict]]:
    """Look for an unambiguous burner/flame ON/OFF field in the API payload."""
    matches: list[dict] = []
    for path, value in iter_scalars(document):
        lowered = path.lower()
        if not any(hint in lowered for hint in EXPLICIT_HINTS):
            continue
        normalized = normalize_bool(value)
        if normalized is not None:
            matches.append({"path": path, "value": normalized})

    values = {match["value"] for match in matches}
    if len(values) > 1:
        raise RuntimeError(
            "Campi bruciatore/fiamma discordanti: "
            + ", ".join(f"{m['path']}={m['value']}" for m in matches)
        )
    if not matches:
        return None, []
    return values.pop(), matches


def detect_derived(
    system: System, derive_cooling: bool
) -> tuple[bool | None, list[dict]]:
    """Approximate the burner from heating/DHW demand signals.

    This is not a flame reading: it is used only as a clearly labelled
    fallback when the API does not expose an explicit burner field.
    """
    signals: list[dict] = []

    for index, circuit in enumerate(system.circuits):
        state = circuit.circuit_state
        if state is None:
            continue
        active = state == CircuitState.HEATING or (
            derive_cooling and state == CircuitState.COOLING
        )
        signals.append(
            {
                "source": f"circuits[{index}].circuit_state",
                "value": str(state),
                "active": active,
            }
        )

    for index, zone in enumerate(system.zones):
        state = zone.heating_state
        if state is None:
            continue
        active = state == ZoneHeatingState.HEATING_UP or (
            derive_cooling and state == ZoneHeatingState.COOLING_DOWN
        )
        signals.append(
            {
                "source": f"zones[{index}].heating_state",
                "value": str(state),
                "active": active,
            }
        )

    energy_state = system.energy_manager_state
    if energy_state is not None:
        active = energy_state in (EnergyManagerState.HEATING, EnergyManagerState.DHW) or (
            derive_cooling and energy_state == EnergyManagerState.COOLING
        )
        signals.append(
            {
                "source": "state.system.energy_manager_state",
                "value": str(energy_state),
                "active": active,
            }
        )

    system_off = system.state.get("system", {}).get("system_off")
    if system_off is True:
        signals.append(
            {
                "source": "state.system.system_off",
                "value": "true",
                "active": False,
            }
        )

    if not signals:
        return None, []

    return any(signal["active"] for signal in signals), signals


def describe_system(system: System) -> dict:
    devices = []
    for device in system.devices:
        devices.append(
            {
                "type": device.type,
                "product_name": device.product_name,
                "operational_data_keys": sorted((device.operational_data or {}).keys()),
            }
        )
    return {
        "id": system.id,
        "name": system.system_name,
        "control_identifier": str(system.control_identifier),
        "device_count": len(system.devices),
        "devices": devices,
    }


def extract_climate(system: System) -> dict:
    outdoor = getattr(system, "outdoor_temperature", None)
    zones = list(getattr(system, "zones", []) or [])
    zone = next(
        (
            candidate
            for candidate in zones
            if getattr(candidate, "current_room_temperature", None) is not None
            or getattr(candidate, "current_room_humidity", None) is not None
        ),
        zones[0] if zones else None,
    )
    return {
        "outdoor_temperature": outdoor,
        "indoor_temperature": getattr(zone, "current_room_temperature", None)
        if zone
        else None,
        "indoor_humidity": getattr(zone, "current_room_humidity", None)
        if zone
        else None,
        "indoor_zone": getattr(zone, "name", None) if zone else None,
    }


def build_diagnostics(
    system: System,
    burner_mode: str,
    explicit_matches: list[dict],
    derived_signals: list[dict],
    document: dict,
) -> dict:
    boolean_fields: list[dict] = []
    for path, value in iter_scalars(document):
        normalized = normalize_bool(value)
        if normalized is not None:
            boolean_fields.append({"path": path, "value": normalized})
            if len(boolean_fields) >= 250:
                break

    state = system.state if isinstance(system.state, dict) else {}
    state_system = state.get("system", {}) if isinstance(state, dict) else {}
    return {
        "burner_mode": burner_mode,
        "explicit_candidates": explicit_matches,
        "derived_signals": derived_signals,
        "state_system_keys": sorted(state_system.keys())
        if isinstance(state_system, dict)
        else [],
        "boolean_fields": boolean_fields,
        "climate": extract_climate(system),
        "system": describe_system(system),
    }


def detect_state(
    system: System, burner_mode: str, derive_cooling: bool
) -> dict:
    document = system.prepare_dict()
    explicit = None
    explicit_matches: list[dict] = []
    explicit_error = None
    if burner_mode in ("auto", "explicit"):
        try:
            explicit, explicit_matches = find_explicit(document)
        except RuntimeError as exc:
            explicit_error = str(exc)

    derived, derived_signals = detect_derived(system, derive_cooling)
    diagnostics = build_diagnostics(
        system, burner_mode, explicit_matches, derived_signals, document
    )

    strategy: str | None = None
    if explicit_error is not None:
        raise BurnerDetectionError(explicit_error, diagnostics)

    if burner_mode == "explicit":
        if explicit is None:
            raise BurnerDetectionError(
                "Nessun campo ON/OFF esplicito del bruciatore trovato. "
                "Usa BURNER_MODE=auto per il fallback sulla richiesta di calore, "
                "oppure consulta /api/diagnostics.",
                diagnostics,
            )
        strategy = "explicit"
        on = explicit
        signals = explicit_matches
    elif burner_mode == "derived":
        if derived is None:
            raise BurnerDetectionError(
                "Nessun segnale di richiesta calore trovato per la modalità derived.",
                diagnostics,
            )
        strategy = "derived"
        on = derived
        signals = derived_signals
    else:
        if explicit is not None:
            strategy = "explicit"
            on = explicit
            signals = explicit_matches
        elif derived is not None:
            strategy = "derived"
            on = derived
            signals = derived_signals
        else:
            raise BurnerDetectionError(
                "Nessun campo bruciatore/fiamma né segnale di richiesta calore "
                "trovato nella risposta Vaillant. Consulta /api/diagnostics.",
                diagnostics,
            )

    warning = None
    if strategy == "derived":
        warning = (
            "Lo stato non è una lettura diretta della fiamma: è derivato dalla "
            "richiesta di riscaldamento/acqua calda esposta dall'API."
        )

    return {
        "on": bool(on),
        "strategy": strategy,
        "source": [signal.get("path") or signal.get("source") for signal in signals],
        "signals": signals,
        "warning": warning,
        "climate": diagnostics["climate"],
        "system": diagnostics["system"],
        "diagnostics": diagnostics,
        "snapshot": document,
    }


async def _first_system(
    api: MyPyllantAPI, full: bool, homes: list | None = None
) -> System | None:
    kwargs = {}
    if full:
        kwargs = {
            "include_connection_status": True,
            "include_diagnostic_trouble_codes": True,
            "include_rts": True,
            "include_mpc": True,
            "include_ambisense_rooms": True,
            "include_energy_management": True,
            "include_eebus": True,
            "include_ambisense_capability": True,
        }
    async for system in api.get_systems(homes=homes, **kwargs):
        return system
    return None


class VaillantClient:
    """Sessione myPyllant persistente, con cache di case e token."""

    def __init__(self, settings: Settings, api_factory=MyPyllantAPI) -> None:
        self.settings = settings
        self._api_factory = api_factory
        self._api: MyPyllantAPI | None = None
        self._homes: list | None = None

    async def close(self) -> None:
        api, self._api = self._api, None
        self._homes = None
        if api is not None and not api.aiohttp_session.closed:
            await api.aiohttp_session.close()

    async def _login(self) -> None:
        await self.close()
        api = self._api_factory(
            self.settings.username,
            self.settings.password,
            self.settings.brand,
            self.settings.country,
        )
        try:
            await api.login()
        except Exception:
            if not api.aiohttp_session.closed:
                await api.aiohttp_session.close()
            raise
        self._api = api

    def _token_expiring(self) -> bool:
        if self._api is None or self._api.oauth_session_expires is None:
            return True
        return self._api.oauth_session_expires <= (
            datetime.now(timezone.utc) + timedelta(seconds=60)
        )

    async def _ensure_session(self) -> None:
        if self._api is None or self._api.aiohttp_session.closed:
            await self._login()
            return
        if self._token_expiring():
            try:
                await self._api.refresh_token()
            except Exception:
                logger.warning(
                    "Refresh sessione Vaillant fallito, nuovo login", exc_info=True
                )
                await self._login()

    async def _get_homes(self) -> list:
        await self._ensure_session()
        assert self._api is not None
        if self._homes is None:
            self._homes = [home async for home in self._api.get_homes()]
            logger.debug("Case Vaillant in cache: %s", len(self._homes))
        return self._homes

    async def _first_system(self, full: bool) -> System | None:
        api = self._api
        assert api is not None
        homes = await self._get_homes()
        system = await _first_system(api, full=full, homes=homes)
        if system is None:
            self._homes = None
        return system

    async def _fetch_system(self, full: bool) -> System | None:
        for attempt in range(2):
            await self._ensure_session()
            try:
                return await self._first_system(full)
            except Exception as exc:
                status = getattr(exc, "status", None)
                if attempt == 0 and status == 401:
                    logger.warning("Sessione Vaillant scaduta, nuovo login")
                    await self._login()
                    continue
                raise
        return None

    async def get_status(self, full: bool = False) -> dict:
        if not self.settings.username or not self.settings.password:
            raise RuntimeError(
                "VAILLANT_USERNAME e VAILLANT_PASSWORD devono essere impostate."
            )

        system = None
        if full:
            try:
                system = await self._fetch_system(full=True)
            except Exception as exc:
                message = str(exc).lower()
                if getattr(exc, "status", None) == 403 and "quota" in message:
                    raise
                logger.warning(
                    "Dati estesi Vaillant non disponibili, uso la lettura base: %s",
                    exc,
                )
        if system is None:
            system = await self._fetch_system(full=False)
        if system is not None:
            logger.debug("Impianto Vaillant trovato: %s", system.id)
            return detect_state(
                system, self.settings.burner_mode, self.settings.derive_cooling
            )

        raise RuntimeError("Nessun impianto Vaillant trovato per questo account.")


async def read_burner(settings: Settings, full: bool = False) -> dict:
    client = VaillantClient(settings)
    try:
        return await client.get_status(full=full)
    finally:
        await client.close()
