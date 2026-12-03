import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from myPyllant.enums import CircuitState, EnergyManagerState, ZoneHeatingState

from app.vaillant import (
    VaillantClient,
    detect_derived,
    detect_state,
    extract_climate,
    find_explicit,
    normalize_bool,
    quota_cooldown_seconds,
)


def test_normalize_bool_variants():
    assert normalize_bool(True) is True
    assert normalize_bool(False) is False
    assert normalize_bool("ON") is True
    assert normalize_bool(" off ") is False
    assert normalize_bool("active") is True
    assert normalize_bool(1) is True
    assert normalize_bool(0) is False
    assert normalize_bool(2) is None
    assert normalize_bool("qualcosa") is None


def test_quota_cooldown_parses_replenish_time():
    exc = RuntimeError(
        '403: {"statusCode":403,"message":"Out of call volume quota. '
        'Quota will be replenished in 00:32:19."}'
    )
    assert quota_cooldown_seconds(exc) == 32 * 60 + 19 + 30


def test_quota_cooldown_without_time_uses_fallback():
    exc = RuntimeError("Quota Exceeded")
    assert quota_cooldown_seconds(exc) == 3 * 60 * 60


def test_quota_cooldown_ignores_other_errors():
    assert quota_cooldown_seconds(RuntimeError("Connection reset")) is None


def test_find_explicit_burner_field():
    value, matches = find_explicit(
        {"devices": [{"operational_data": {"burner_active": True}}]}
    )
    assert value is True
    assert matches[0]["path"].endswith("burner_active")


def test_find_explicit_nested_value():
    value, _ = find_explicit({"flame": {"state": "OFF"}})
    assert value is False


def test_find_explicit_is_ambiguous():
    with pytest.raises(RuntimeError):
        find_explicit({"burner_state": "ON", "flame_state": "OFF"})


def fake_system(**overrides):
    data = {
        "prepare_dict": lambda: {},
        "circuits": [],
        "zones": [],
        "energy_manager_state": None,
        "state": {},
        "devices": [],
        "outdoor_temperature": None,
        "id": "system-1",
        "system_name": "ecoTEC intro",
        "control_identifier": "tli",
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def test_derived_from_circuit_heating():
    system = fake_system(
        circuits=[SimpleNamespace(circuit_state=CircuitState.HEATING)]
    )
    on, signals = detect_derived(system, derive_cooling=False)
    assert on is True
    assert signals[0]["source"] == "circuits[0].circuit_state"


def test_derived_from_zone_heating_up():
    system = fake_system(
        zones=[SimpleNamespace(heating_state=ZoneHeatingState.HEATING_UP)]
    )
    on, _ = detect_derived(system, derive_cooling=False)
    assert on is True


def test_derived_from_energy_manager_dhw():
    system = fake_system(energy_manager_state=EnergyManagerState.DHW)
    on, _ = detect_derived(system, derive_cooling=False)
    assert on is True


def test_derived_no_signals():
    on, signals = detect_derived(fake_system(), derive_cooling=False)
    assert on is None
    assert signals == []


def test_detect_state_prefers_explicit():
    system = fake_system(
        prepare_dict=lambda: {"burner_state": "ON"},
        circuits=[SimpleNamespace(circuit_state=CircuitState.STANDBY)],
    )
    result = detect_state(system, "auto", derive_cooling=False)
    assert result["on"] is True
    assert result["strategy"] == "explicit"


def test_detect_state_uses_derived_fallback():
    system = fake_system(
        circuits=[SimpleNamespace(circuit_state=CircuitState.HEATING)]
    )
    result = detect_state(system, "auto", derive_cooling=False)
    assert result["on"] is True
    assert result["strategy"] == "derived"
    assert result["warning"]


def test_explicit_mode_fails_without_field():
    with pytest.raises(RuntimeError):
        detect_state(fake_system(), "explicit", derive_cooling=False)

def test_extract_climate_from_zone():
    system = fake_system(
        outdoor_temperature=8.5,
        zones=[
            SimpleNamespace(
                name="Soggiorno",
                heating_state=None,
                current_room_temperature=20.4,
                current_room_humidity=48.0,
            )
        ],
    )
    climate = extract_climate(system)
    assert climate == {
        "outdoor_temperature": 8.5,
        "indoor_temperature": 20.4,
        "indoor_humidity": 48.0,
        "indoor_zone": "Soggiorno",
    }


def test_extract_climate_without_zones():
    climate = extract_climate(fake_system(outdoor_temperature=-2.0))
    assert climate["outdoor_temperature"] == -2.0
    assert climate["indoor_temperature"] is None
    assert climate["indoor_humidity"] is None


def test_detect_state_includes_full_snapshot():
    document = {"burner_state": "OFF", "zones": [{"name": "Casa"}]}
    result = detect_state(
        fake_system(prepare_dict=lambda: document), "auto", derive_cooling=False
    )
    assert result["snapshot"] == document


def test_detect_state_includes_climate():
    system = fake_system(
        prepare_dict=lambda: {"burner_state": "OFF"},
        outdoor_temperature=7.0,
        zones=[
            SimpleNamespace(
                name="Casa",
                heating_state=None,
                current_room_temperature=19.5,
                current_room_humidity=45.0,
            )
        ],
    )
    result = detect_state(system, "auto", derive_cooling=False)
    assert result["climate"]["outdoor_temperature"] == 7.0
    assert result["climate"]["indoor_temperature"] == 19.5
    assert result["climate"]["indoor_humidity"] == 45.0


class FakeSession:
    closed = False

    async def close(self):
        self.closed = True


class FakeAPI:
    def __init__(self, *_args, **_kwargs):
        self.aiohttp_session = FakeSession()
        self.oauth_session_expires = datetime.now(timezone.utc) + timedelta(hours=1)
        self.login_count = 0
        self.refresh_count = 0
        self.homes_count = 0
        self.systems_calls = []

    async def login(self):
        self.login_count += 1

    async def refresh_token(self):
        self.refresh_count += 1
        self.oauth_session_expires = datetime.now(timezone.utc) + timedelta(hours=1)

    async def get_homes(self):
        self.homes_count += 1
        yield SimpleNamespace(system_id="system-1", timezone=timezone.utc)

    async def get_systems(self, homes=None, **kwargs):
        self.systems_calls.append((homes, kwargs))
        yield fake_system(prepare_dict=lambda: {"burner_state": "ON"})


def client_settings():
    return SimpleNamespace(
        username="user",
        password="pass",
        brand="vaillant",
        country="italy",
        burner_mode="auto",
        derive_cooling=False,
    )


def test_client_reuses_login_and_caches_homes():
    api = FakeAPI()
    client = VaillantClient(client_settings(), api_factory=lambda *a, **k: api)

    async def run():
        first = await client.get_status()
        second = await client.get_status()
        await client.close()
        return first, second

    first, second = asyncio.run(run())

    assert first["on"] is True
    assert second["on"] is True
    assert api.login_count == 1
    assert api.homes_count == 1
    assert len(api.systems_calls) == 2
    assert all(homes is not None for homes, _ in api.systems_calls)
    assert api.aiohttp_session.closed is True


def test_client_refreshes_expiring_token():
    api = FakeAPI()
    api.oauth_session_expires = datetime.now(timezone.utc) - timedelta(seconds=1)
    client = VaillantClient(client_settings(), api_factory=lambda *a, **k: api)

    asyncio.run(client.get_status())

    assert api.login_count == 1
    assert api.refresh_count == 1


def test_client_full_read_requests_extra_data():
    api = FakeAPI()
    client = VaillantClient(client_settings(), api_factory=lambda *a, **k: api)

    asyncio.run(client.get_status(full=True))

    _, kwargs = api.systems_calls[0]
    assert kwargs["include_rts"] is True
    assert kwargs["include_mpc"] is True
    assert kwargs["include_eebus"] is True
