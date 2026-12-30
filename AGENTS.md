# AGENTS.md

Shared instructions for AI coding agents (Antigravity, Claude Code, Codex) working in this repository.

## Project Overview

**GeoSphere Austria Plus** is a Home Assistant custom integration (installed via HACS) fetching weather, warning, air-quality, and precipitation data from the Austrian GeoSphere DataHub API (no API key required) plus optional Open-Meteo tail forecasts. No build steps and no external runtime dependencies beyond Home Assistant's built-in libraries.

## Commands & Verification

Run both checks before finishing code changes (see `CONTRIBUTING.md` for local venv setup, Python ≥ 3.14.2):

```bash
# Unit tests (HA is mocked in tests/conftest.py; no HA install needed, 95% coverage floor)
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
| `__init__.py` | Sets up up to 9 coordinator kinds, registers weather/sensor/binary_sensor entities, handles v1 → v2 config migration, reset/quarter-hour/alignment listeners. |
| `api.py` | Async aiohttp client for GeoSphere DataHub + warnings; NWP/Ensemble/Nowcast parameter normalisation and 400-error parameter fallback. |
| `open_meteo_api.py` | Optional Open-Meteo fallback/tail forecast client. |
| `coordinator.py` | Nine `DataUpdateCoordinator` subclasses + `_RetryMixin` (cache, max cache age, Fibonacci backoff). |
| `weather.py` | `GeoSphereWeatherEntity`: current condition logic, hourly/daily forecasts, typed forecast extras (`solar_irradiance`, `snow_altitude`, `cape`). |
| `conditions.py` | Pure (HA-free) `nwp_to_condition` and the `sy` code mapping. |
| `daily_forecast.py` | Pure (HA-free) daily values and day condition from hourly entries (`#156`). |
| `forecast_history.py` | Stored forecast hours of today per entry and model (`#156`). |
| `sensor.py` | 13 TAWES sensors (gust = `FFX`, snow depth = `SCHNEE` — `FX`/`SH` do not exist), INCA current values at the location, daily precipitation (TAWES & INCA), air quality + AQI, warnings (all, current, upcoming). |
| `binary_sensor.py` | "Rain expected" from the rain nowcast (`#131`). |
| `config_flow.py` | Config, options, and reconfigure UI flows; station validation. |
| `request_limit.py` | HA-free limiter shared by all DataHub requests, waits after HTTP 429 (`#174`). |
| `const.py` | Endpoints, model parameter maps, AQI breakpoints, condition thresholds, cache ages, polling intervals. |
| `precipitation_phase.py` | Pure (HA-free) wet-bulb temperature and snow/sleet/rain thresholds. |
| `precipitation_total.py` | Pure (HA-free) booking logic of the running precipitation total (`#116`). |
| `rain_nowcast.py` | Pure (HA-free) rain start, end, 60-min amount and rain-expected rules from nowcast steps (`#131`). |
| `daily_window.py` | Pure local calendar days (`Europe/Vienna`) and the 6–21 h local-solar window, shared by GeoSphere and Open-Meteo daily aggregation. |
| `wind.py` | Pure (HA-free) wind speed and direction from u/v components. |
| `runtime.py` | `GeoSphereRuntimeData` in `entry.runtime_data`: typed coordinators and shared state of an entry (`#174`). |
| `forecast_alignment.py` | Pure (HA-free) experimental temperature alignment helpers (`#92`). |
| `diagnostics.py`, `system_health.py` | HA diagnostics (incl. `alignment_diagnostics()`) and system health reporting. |

Outside the integration, at the repository root:

| Path | Responsibility |
|------|---------------|
| `tests/` | Unit tests mirroring module/feature names; HA is mocked in `tests/conftest.py`. |
| `tools/` | Offline calibration/logging utilities (`forecast_log/`, `inca_current/`, `precipitation_phase/`). |
| `README.md` | Short German landing page (about 1000 words) with links to `docs/`. No details, measurements or version history here. |
| `docs/*.md` | German user documentation, one topic per file. Update it whenever behaviour, options, defaults or entities change. |
| `docs/architecture/` | Deep-dive docs (see below). |

### Test Files

- `test_api.py` — HTTP client, parameter URL building, GeoJSON parsing, v2 + Nowcast normalisation (names, units).
- `test_coordinator.py` — Fibonacci-backoff retry, last-known-good caching, cache maximum age, delayed precipitation reset (`TestPrecipitationDelayedReset`), `TestAsyncRefreshReachesBase`.
- `test_weather_entity.py` — condition derivation, hourly/daily forecast building, forecast attributes (`snow_altitude`, `cape`, `solar_irradiance`, wind gust).
- `test_weather_current_source.py` — source of the current values: station, INCA or model (#128), attributes, listener.
- `test_weather_running_step.py` — running time step, step boundary timer (#155), unknown cloud cover, Nowcast cloud cover from NWP or Ensemble (#158).
- `test_conditions.py` — pure `nwp_to_condition` logic incl. `sy` code mapping.
- `test_precipitation_phase.py` — wet-bulb temperature and phase thresholds.
- `test_precipitation_total.py` — running total: booking, baseline, stored state, `day_sums`, total sensors.
- `test_precipitation_location.py` — INCA daily total at the coordinates: request/summing, freshness, sensor, switch default, config/options schemas.
- `test_location_current.py` — INCA current values at the coordinates (#113): request/conversion, coordinator states, sensors, diagnostics.
- `test_rain_nowcast.py` — rain nowcast rules (#131): grid, gaps, start, end, amount, rain expected.
- `test_rain_nowcast_coordinator.py`, `test_rain_nowcast_entities.py` — rain nowcast (#131): request/parsing, run age, older runs; entity states, diagnostics.
- `test_wind.py` — wind speed and direction from u/v.
- `test_forecast_alignment.py` — alignment helpers, reference selection, decay, throttled push, station-point forecast, options, diagnostics.
- `test_daily_window.py` — local day boundaries incl. clock changes, 6–21 h local-solar window.
- `test_daily_forecast.py` — daily values, complete days, day condition (#156); modules stay HA-free.
- `test_forecast_history.py` — stored hours (#156): merging, discarding, writing/closing, coordinator requests.
- `test_request_limit.py` — DataHub request limit across entries, waiting after 429 (#174).
- `test_open_meteo_api.py` — Open-Meteo daily client (`fetch_open_meteo_daily`).
- `test_sensor.py` — sensor descriptions, `native_value` extraction.
- `test_air_quality.py` — AQI aggregation, EU-index breakpoints.
- `test_warnings.py` — warnings parser, level aggregation, current/upcoming selection.
- `test_warning_boundaries.py` — warnings switch at begin/end (#138): timer, API outage, unload.
- `test_init.py` — entry setup, options data flow, v1 → v2 migration.
- `test_config_flow.py` — config/options/reconfigure UI, station validation.
- `test_translations.py` — same keys in all translation files, texts for sensors and switches.
- `test_log_privacy.py` — no exact coordinates in logs, error texts and exception chains (#162).
- `test_location_move.py` — `unique_id` and collisions when an entry moves (#162): options, reconfigure, setup, overlapping flows.
- `test_setup_cleanup.py` — retries from the first failure on, nothing left after a failed setup or unload (#162), slow or failing forecast models (#167).
- `test_diagnostics.py`, `test_system_health.py` — diagnostics and system health output.
- `test_forecast_log.py` — `tools/forecast_log`: file version 6, INCA publication delay and retroactive changes, first-step evaluation (#112).
- `test_inca_current.py` — `tools/inca_current`: INCA v2 against TAWES and NWP, default and freshness rules (#111).
- `live_integration_test.py` — against the real API (`.github/workflows/live-api.yml`), not part of the unit run.

## Critical Invariants & Gotchas

- **Translations sync:** `strings.json` (English source, HA convention), `translations/en.json`, and `translations/de.json` must all stay in sync whenever config/options fields, sensor translation keys, or error keys change.
- **`_RetryMixin` MRO trap:** `tests/conftest.py` provides a stand-in `DataUpdateCoordinator`. Any type-only stub on a mixin **must** live under `if TYPE_CHECKING:` — a runtime method on `_RetryMixin` shadows `DataUpdateCoordinator` (`TestAsyncRefreshReachesBase` guards this).
- **Failed sources at setup:** Never drop a coordinator (TAWES, INCA, rain nowcast, forecast models, warnings, air quality, Open-Meteo) when its first refresh fails (`_async_refresh_optional` and, for forecasts, `async_first_refresh`); entities must be created unavailable so stale-entity cleanup does not delete them. Setup aborts (`ConfigEntryNotReady`) only if forecast models are selected and no source at all delivers data (`#167`).
- **No exact coordinates in logs:** Raise `GeoSphereApiError` with `from None`, log exceptions through `describe_error()`, and log or name a location through `rounded_location()` (HA logs coordinator names and, on debug, whole exception chains).
- **Setup cleanup:** Put a coordinator into `GeoSphereRuntimeData` before its first refresh; `async_setup_entry` stops everything in there when setup fails.
- **Stale cache handling:** When cache age expires, `coordinator.data` still holds the old payload. Always read coordinator data through `_valid_data` (checks `last_update_success`) in `weather.py`.
- **Coordinator subclasses tested without `__init__`:** Anything read by shared update paths (e.g., `GeoSpherePrecipitationLocationCoordinator`) must remain a class attribute or method, not `__init__`-only instance state.
- **DataHub requests go through `GeoSphereApi._get`:** It applies the limit shared by all entries. Never call `self._session.get` directly for `API_BASE`.

## Deep-Dive Docs (Read Only When Relevant)

Do **not** preload these for unrelated tasks; read the relevant file only when working in that subsystem:

- `docs/architecture/coordinators_and_resilience.md` — Coordinator data flow, `_RetryMixin` cache ages & Fibonacci backoff, daily precipitation delayed reset (`#101`), INCA location precipitation, INCA current values (`#113`), rain nowcast (`#131`), stored forecast hours (`#156`), and current/upcoming warnings (`#138`).
- `docs/architecture/api_and_models.md` — API endpoints, INCA current-value mapping, NWP/Ensemble/Nowcast parameter normalisation & v1→v2 migration, weather condition derivation, daily forecast (`#156`), and typed forecast attributes.
- `docs/architecture/forecast_alignment.md` — Experimental temperature alignment (`#92`), reference selection, decay weighting, station-point forecasts, and throttled pushes.

Keep `AGENTS.md` lean: document detailed behavior of new features or subsystems under `docs/architecture/` and add only a one-line pointer here.
