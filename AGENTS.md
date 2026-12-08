# AGENTS.md

Shared instructions for AI coding agents (Antigravity, Claude Code, Codex) working in this repository.

## Project Overview

**GeoSphere Austria Plus** is a Home Assistant custom integration (installed via HACS) fetching weather, warning, air-quality, and precipitation data from the Austrian GeoSphere DataHub API (no API key required) plus optional Open-Meteo tail forecasts. No build steps and no external runtime dependencies beyond Home Assistant's built-in libraries.

## Commands & Verification

Run both checks before finishing code changes (see `CONTRIBUTING.md` for local venv setup, Python ≥ 3.14.2):

```bash
# Unit tests (HA is mocked in tests/conftest.py; no HA install needed, 80% coverage floor)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest tests/ -p asyncio -p pytest_cov

# Strict type checking (uses pinned HA typing install via requirements_typing.txt)
mypy custom_components/geosphere_austria_plus
```

- **Never weaken `[tool.mypy]` in `pyproject.toml`** (`strict = true`, Platinum quality scale). Missing `homeassistant.*` stubs locally are an environment issue (`pip install --no-deps -r requirements_typing.txt`), not a config issue.
- CI also runs **Hassfest** and **HACS validation** (`.github/workflows/validate.yml`).

## Repository Map

All integration code lives in `custom_components/geosphere_austria_plus/`:

| Path | Responsibility |
|------|---------------|
| `__init__.py` | Sets up up to 7 coordinator kinds, registers weather/sensor entities, handles v1 → v2 config migration, reset/alignment listeners. |
| `api.py` | Async aiohttp client for GeoSphere DataHub + warnings; NWP/Ensemble/Nowcast parameter normalisation and 400-error parameter fallback. |
| `open_meteo_api.py` | Optional Open-Meteo fallback/tail forecast client. |
| `coordinator.py` | Seven `DataUpdateCoordinator` subclasses + `_RetryMixin` (cache, max cache age, Fibonacci backoff). |
| `weather.py` | `GeoSphereWeatherEntity`: current condition logic, hourly/daily forecasts, typed forecast extras (`solar_irradiance`, `snow_altitude`, `cape`). |
| `sensor.py` | 13 TAWES sensors (gust = `FFX`, snow depth = `SCHNEE` — `FX`/`SH` do not exist), daily precipitation (TAWES & INCA), air quality + AQI, warnings. |
| `config_flow.py` | Config, options, and reconfigure UI flows; station validation. |
| `const.py` | Endpoints, model parameter maps, AQI breakpoints, condition thresholds, cache ages, polling intervals. |
| `precipitation_phase.py` | Pure (HA-free) wet-bulb temperature and snow/sleet/rain thresholds. |
| `daily_window.py` | Pure 6–21 h local-solar window helper shared by GeoSphere and Open-Meteo daily aggregation. |
| `forecast_alignment.py` | Pure (HA-free) experimental temperature alignment helpers (`#92`). |
| `diagnostics.py`, `system_health.py` | HA diagnostics (incl. `alignment_diagnostics()`) and system health reporting. |
| `tests/` | Unit tests mirroring module/feature names (`test_api.py`, `test_coordinator.py`, `test_weather_entity.py`, `test_precipitation_location.py`, `test_forecast_alignment.py`, etc.). |
| `tools/` | Offline calibration/logging utilities (`forecast_log/`, `precipitation_phase/`). |

## Critical Invariants & Gotchas

- **Translations sync:** `strings.json` (English source, HA convention), `translations/en.json`, and `translations/de.json` must all stay in sync whenever config/options fields, sensor translation keys, or error keys change.
- **`_RetryMixin` MRO trap:** `tests/conftest.py` provides a stand-in `DataUpdateCoordinator`. Any type-only stub on a mixin **must** live under `if TYPE_CHECKING:` — a runtime method on `_RetryMixin` shadows `DataUpdateCoordinator` (`TestAsyncRefreshReachesBase` guards this).
- **Optional sources at setup:** Never drop optional coordinators (TAWES, INCA, warnings, air quality, Open-Meteo) when their first refresh fails (`_async_refresh_optional` in `__init__.py`); entities must be created unavailable so stale-entity cleanup does not delete them. Only forecast coordinators abort setup (`ConfigEntryNotReady`).
- **Stale cache handling:** When cache age expires, `coordinator.data` still holds the old payload. Always read coordinator data through `_valid_data` (checks `last_update_success`) in `weather.py`.
- **Coordinator subclasses tested without `__init__`:** Anything read by shared update paths (e.g., `GeoSpherePrecipitationLocationCoordinator`) must remain a class attribute or method, not `__init__`-only instance state.

## Deep-Dive Docs (Read Only When Relevant)

Do **not** preload these for unrelated tasks; read the relevant file only when working in that subsystem:

- `docs/architecture/coordinators_and_resilience.md` — Coordinator data flow, `_RetryMixin` cache ages & Fibonacci backoff, daily precipitation delayed reset (`#101`), and INCA location precipitation.
- `docs/architecture/api_and_models.md` — API endpoints, NWP/Ensemble/Nowcast parameter normalisation & v1→v2 migration, weather condition derivation, and typed forecast attributes.
- `docs/architecture/forecast_alignment.md` — Experimental temperature alignment (`#92`), reference selection, decay weighting, station-point forecasts, and throttled pushes.
