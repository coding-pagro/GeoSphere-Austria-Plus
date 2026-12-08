# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**GeoSphere Austria Plus** is a Home Assistant custom integration that fetches weather data from the Austrian [GeoSphere DataHub API](https://dataset.api.hub.geosphere.at/v1) (no API key required). It exposes current conditions, hourly (48h), and daily (7-day) forecasts via the Home Assistant `WeatherEntity` platform.

Installation is via HACS. There are no build steps and no external Python dependencies beyond Home Assistant's built-in libraries. Tests live in `tests/` and run with `pytest`.

## Architecture

All integration code lives in `custom_components/geosphere_austria_plus/`.

### Data Flow

1. User configures location (lat/lon), an optional **TAWES station ID**, **0–3 forecast models**, and toggles for warnings and air quality in `config_flow.py`
2. `__init__.py` creates up to seven coordinator kinds (current, precipitation_today, precipitation_today_location, forecast×N, warnings, air quality, Open-Meteo) and registers the weather entity plus sensors
3. **`GeoSphereCurrentCoordinator`** (`coordinator.py`) — fetches real-time TAWES station data every **10 minutes**. Optional; only created if a station is configured.
4. **`GeoSpherePrecipitationTodayCoordinator`** (`coordinator.py`) — fetches historical 10-minute TAWES `RR` readings since local midnight every **10 minutes** to compute daily precipitation totals (`state_class=TOTAL` + `last_reset`). Optional; only created if a station is configured. Marks stale readings (> 60 min) as unavailable.
   **Delayed reset (#101):** a value covers the interval **ending** at its timestamp and is published after it, so the last interval of a day (timestamp exactly on local midnight) arrives after midnight. Every request therefore starts at the previous local midnight (`_previous_day_start`, date arithmetic, DST-safe) and the API returns two totals (`previous_total` for `prev_start < ts <= day_start`, `total` for `day_start < ts <= now`) plus `previous_complete` (midnight timestamp present with a valid value). After midnight `_held_previous_day` keeps returning the previous day's total with the previous `day_start` (= `last_reset`) until the day is complete **and** that complete total has been returned once — the recorder closes a `TOTAL` cycle with the last reported state, so switching in the poll that brings the last interval would lose it. If the complete total equals the last reported value, the switch is immediate, provided today already has a value (TAWES keeps holding until the first value after midnight instead of showing `unknown`; INCA's total is `0.0` by then). On the first poll after a start (`_last_good_data` empty) a complete previous day is skipped: reporting it again after a switch before the restart would count the whole day twice. Past `reset_deadline_minutes` (class attribute; `PRECIPITATION_TODAY_RESET_DEADLINE` 30 min, `INCA_RESET_DEADLINE` 90 min) it switches regardless. Once today's data is in `_last_good_data` it never returns to the previous day. `precipitation_day_is_current` is the shared validity rule for the cache (`_cache_expired`) and the sensor (`_current_day_data`): today's data, or yesterday's until the deadline. Nothing happens at `00:00` any more; `start_reset_listener` (registered in `__init__.py`) fires at the deadline and refreshes if the previous day's total is still shown.
   **`GeoSpherePrecipitationLocationCoordinator`** (`coordinator.py`, subclass of the above) — the same daily total at the configured coordinates from the INCA analysis (`inca-v1-1h-1km`, hourly `RR`), polled every **15 minutes**. Independent of the station: without a stored choice (`enable_precipitation_location`) it is on when no station is configured and off otherwise (`precipitation_location_enabled` in `const.py`); the switch exists in the options and reconfigure steps only. It overrides the hooks `_fetch_reading`/`_log_missing_rr` and the class attributes `_source_label`/`_error_translation_key`/`reset_deadline_minutes`/`_empty_day_total`; tests build coordinators without `__init__`, so anything the shared update path reads must stay a class attribute or method. An INCA value covers the hour **ending** at its timestamp and shows up within about 40 minutes, so the sensor holds the previous day's total until the hour ending at local midnight is published (delayed reset above, deadline 01:30). After the switch, before the first hour of the day is published, the total is `0.0`; it turns unavailable when the last published hour is more than 3 h old.
5. **`GeoSphereForecastCoordinator`** (`coordinator.py`) — fetches forecast data for the configured coordinates every **60 minutes**. One instance per selected model (NWP / Ensemble / Nowcast).
6. **`GeoSphereWarningsCoordinator`** (`coordinator.py`) — fetches active weather warnings every **15 minutes** from `warnungen.zamg.at`.
7. **`GeoSphereAirQualityCoordinator`** (`coordinator.py`) — fetches the chemical-forecast model (`chem-v2-1h-3km`) every **60 minutes** for NO₂, O₃, PM10, PM2.5.
8. **`GeoSphereWeatherEntity`** (`weather.py`) — derives HA weather conditions from TAWES data (or first forecast point as fallback) and builds hourly/daily forecast objects.
9. **`TawesSensor`** / **`GeoSpherePrecipitationTodaySensor`** / **`GeoSpherePrecipitationLocationSensor`** / **`AirQualitySensor`** / **`AirQualityIndexSensor`** / **`GeoSphereWarningSensor`** (`sensor.py`) — register one HA sensor entity per relevant data point.

### Resilience layer

All seven coordinator classes inherit a `_RetryMixin` that:
- caches the last-known-good response (`_last_good_data`) so sensors stay at their previous values instead of going `unavailable` on transient API errors
- serves that cache only up to a per-source maximum age (`*_MAX_CACHE_AGE` in `const.py`: TAWES 60 min, warnings 2 h, Nowcast 2 h, INCA 3 h, air quality 6 h, NWP/Ensemble 6 h, Open-Meteo 24 h, counted from `_last_good_time`); past it `_retry_on_failure` returns None, the coordinator raises `UpdateFailed` and its entities go `unavailable`. `coordinator.data` still holds the old value then, so the weather entity reads TAWES, Open-Meteo and forecast data only through `_valid_data` (checks `last_update_success`) and returns `None` from `async_forecast_hourly`/`async_forecast_daily` when its primary coordinator failed. The warning sensor drops warnings whose `end` has passed, the air-quality sensors return None once the series has no current step (index cache keyed by data object and hour)
- on failure, schedules an accelerated retry on a Fibonacci backoff: **1 → 2 → 3 → 5 → 8 → 13 → 21 → 30 min** (capped at 30 min)
- on success, cancels any pending retry and resets the backoff counter

Optional sources (TAWES, INCA, warnings, air quality, Open-Meteo) keep their coordinator when the first refresh at setup fails (`_async_refresh_optional` in `__init__.py`): their entities are created as unavailable and recover on the next regular poll. Dropping the coordinator instead would make the stale-entity cleanup remove those entities until the next reload. Only forecast coordinators abort setup (`ConfigEntryNotReady`, Home Assistant retries).

### Key Files

| File | Responsibility |
|------|---------------|
| `api.py` | Async aiohttp client. Handles three forecast models (NWP, Ensemble, Nowcast), parameter normalisation to internal names/units (`_normalize_v2_params`, `_normalize_nowcast_params`), and 400-error retry with parameter-removal fallback when an API model rejects an unknown parameter. |
| `coordinator.py` | Seven `DataUpdateCoordinator` subclasses + `_RetryMixin` (Fibonacci-backoff retry on transient failures). |
| `weather.py` | `WeatherEntity`, condition logic (TAWES + symbol-code `sy`), hourly/daily forecast building, snowlmt/cape/solar_irradiance forecast attributes. |
| `sensor.py` | 13 raw TAWES sensors (including `soil_temperature_10cm`; TAWES names gust `FFX` and snow depth `SCHNEE` — `FX`/`SH` do not exist), `GeoSpherePrecipitationTodaySensor` (daily `RR` total since local midnight), air-quality sensors, AQI aggregation, warning-level sensor with all-warnings attributes. |
| `config_flow.py` | Config UI, options flow, station validation. |
| `const.py` | API endpoints, parameter lists for each model, ensemble→NWP normalisation map, AQI breakpoints, condition thresholds, polling intervals. |
| `precipitation_phase.py` | Pure (HA-free) psychrometric wet-bulb temperature and the snow/sleet/rain thresholds for the current condition. |
| `daily_window.py` | `in_daily_window`: the 6–21 h local-solar window that daily aggregation uses for both GeoSphere days and Open-Meteo tail days (cloud cover is the window mean on both sides). |
| `forecast_alignment.py` | Pure (HA-free) helpers for the experimental temperature alignment (#92): `temperature_series`, `interpolate`, `compute_alignment` (offset clamped to `ALIGNMENT_MAX_OFFSET`), `decay_weight`, `apply_alignment`. |

### Forecast alignment (experimental, #92)

Off by default (`CONF_FORECAST_ALIGNMENT`). When on, `GeoSphereWeatherEntity._aligned_forecast()` feeds `_build_hourly_forecasts` and `_build_daily_forecasts` (the current condition and `_first_forecast_entry` stay raw). The reference is picked in `current_alignment()`:
1. own HA sensor (`CONF_REFERENCE_SENSOR`) if valid: numeric, −50..50 °C (°F/K converted), `last_reported` ≤ `ALIGNMENT_SENSOR_MAX_AGE` (120 min, since many sensors only report on change); the state counts as the value of now, so the offset is taken against the model at the configured location at the current time
2. else TAWES `TL` at `_time` (set by `_parse_station_geojson` from the response's last timestamp), only through `_valid_data`; offset against `GeoSphereForecastCoordinator.station_forecast`, the same model fetched at the station point in parallel with the home request (`station_point` getter passed from `__init__.py`; reuses the home series when the station is within `ALIGNMENT_SAME_POINT_DEG`; on any failure the previous series stays up to `_max_cache_age` before expiring and `_station_forecast_stale` is set; a TAWES-update listener from `__init__.py` then calls `async_retry_station_forecast` instead of waiting for the next hourly poll). If one TAWES cycle yields no offset, the last one is held for `ALIGNMENT_TAWES_HOLD` minutes from its measurement time
3. else no alignment

The offset is added to `t2m` with weight exp(−lead / `ALIGNMENT_TAU_HOURS`). A measurement up to `ALIGNMENT_EDGE_TOLERANCE` before the first forecast step uses the edge value. With alignment on, TAWES updates go through `_handle_secondary_update`; sensor changes push forecasts at most every `ALIGNMENT_PUSH_INTERVAL` minutes (trailing push via `async_call_later`). `async_setup_entry` in `weather.py` stores the entities under `coordinators["_weather_entities"]` so `diagnostics.py` can show `alignment_diagnostics()`.

### Weather Condition Derivation

**Current conditions** (from TAWES parameters, priority order):
- Precipitation (RR ≥ 0.2 mm/10 min), kind in `_precipitation_condition`:
  1. thunderstorm `sy` (26–32) of the current NWP hour → `lightning-rainy`
  2. Nowcast `pt` 3 (freezing rain) of the step within 15 min of now → `snowy-rainy`
  3. wet-bulb temperature from TL, TP (else RF) and P (`precipitation_phase.py`): ≤ 0.5 °C → `snowy`, ≤ 1.0 °C → `snowy-rainy`
  4. else RR ≥ 1.0 → `pouring`, otherwise `rainy` (also when TL or humidity is missing)

  Thresholds are calibrated on SYNOP `ww` observations (`tools/precipitation_phase/`). Snow depth (`SCHNEE`) is lying snow, not snowfall, and is not used.
- Fog: RF ≥ 97% AND FF < 2 m/s → `fog`
- Overcast / partly cloudy: based on SO (sunshine duration) while the sun is at least 5° high (`_SUNSHINE_MIN_ELEVATION_DEG`); below that SO is 0 under any sky, so the cloud cover of the current forecast hour is used instead. The Nowcast `tcc` blend uses the same rule (`_sunshine_cloud_fraction`).
- Windy: FF ≥ 10 m/s
- Default: `sunny` / `clear-night`

**Forecast conditions** (from NWP/Ensemble model output): the GeoSphere symbol code `sy` is preferred when present (32 codes covering thunderstorms, fog, all rain/snow/mix variants). Falls back to a derived chain over `tcc` (cloud cover), `rain_acc`/`snow_acc` (per-interval precipitation), and `u10m`/`v10m` (wind vector). Daily forecasts upgrade to `lightning-rainy` if any hourly entry carries a thunderstorm `sy` code (26–32).

### Forecast model parameter conventions

The three forecast models use different parameter naming and value semantics. `api.py` normalises everything so `weather.py` can treat them uniformly:

- **NWP (`nwp-v2-1h-1km`, C-LAEF control run)**: requests `2t,2r,10u,10v,10fg,rain,sf,tcc,ssrd,sy,snowlmt,cape,msl`, renamed to internal names via `NWP_PARAM_MAP` (`t2m`, `rh2m`, `u10m`/`v10m`, `wind_gust_speed`, `rain_acc`/`snow_acc`, `tcc`, `grad`, `sy`, `snowlmt`, `cape`, `pressure`). All values are **per interval** (no accumulation since model start → no de-accumulation). Interval parameters (`10fg`, `rain`, `sf`, `ssrd`, `sy` — `V2_INTERVAL_KEYS`) cover the hour **ending** at their timestamp (null at the run's t0); `_normalize_v2_params` moves them one step forward so every entry describes the hour **starting** at its timestamp, and drops the last step. `tcc` is instantaneous but moves with them (`V2_SHIFTED_KEYS`): the cloud classes of `sy` bin `tcc` at `sy`'s own stamp, so condition and `cloud_coverage` of an entry agree. Unit conversions: `tcc` % → fraction 0–1, `msl` Pa → hPa. No `mxt2m`/`mnt2m` → daily extremes come from min/max of hourly `t2m`.
- **Ensemble (`ensemble-v2-1h-1km`)**: requests the `_p50` (median) variants of the same parameters except `sy` (not offered). `ENSEMBLE_PARAM_MAP` is derived from `NWP_PARAM_MAP`; same normalisation as NWP.
- **Legacy v1 models** (`nwp-v1-1h-2500m`, `ensemble-v1-1h-2500m`) were shut down by GeoSphere on 2026-11-04. `async_migrate_entry` (config entry VERSION 1 → 2) rewrites stored model IDs via `LEGACY_FORECAST_MODEL_MAP` and migrates the weather entities' unique IDs (`geosphere_plus_{entry_id}_{model}`) so entity IDs survive.
- **Nowcast (`nowcast-v1-15min-1km`)**: requests `t2m,rh2m,ff,dd,fx,rr,pt`. Wind components are reconstructed from scalar `ff`/`dd`. Precipitation type `pt` (GeoSphere's table: 1 rain, 3 freezing rain, 5 snow, 7 rain and snow, 255 none — see `const.py`) splits the `rr` rate into the `rain_acc`/`snow_acc` slots that downstream code expects; the raw code stays on the entry as `pt`; `_with_freezing_rain` shows pt 3 as `snowy-rainy` in the forecast-based current condition and the hourly Nowcast tiles, matching the TAWES path. `tcc` is unavailable (set to `None`).

### API Endpoints

- **TAWES (current):** `GET /station/current/tawes-v1-10min?station_ids=<id>&parameters=...`
- **TAWES (historical daily rain):** `GET /station/historical/tawes-v1-10min?parameters=RR&station_ids=<id>&start=<utc>&end=<utc>&output_format=geojson`. `start` is the local midnight of the previous day (one request yields yesterday's and today's total, #101).
- **INCA analysis (daily rain at the coordinates):** `GET /timeseries/historical/inca-v1-1h-1km?parameters=RR&lat_lon=<lat>,<lon>&start=<utc>&end=<utc>&output_format=geojson`. The request starts `INCA_QUERY_LEAD_HOURS` before the local midnight of the previous day; `prev_start < ts <= day_start` is summed as yesterday's total and `day_start < ts <= now` as today's. Points outside the INCA domain return HTTP 400.
- **NWP / Ensemble / Nowcast forecast:** `GET /timeseries/forecast/<model-id>?lat=...&lon=...&parameters=...`
- **Air quality:** `GET /timeseries/forecast/chem-v2-1h-3km?lat=...&lon=...&parameters=no2surf,o3surf,pm10surf,pm25surf`
- **Warnings:** `GET https://warnungen.zamg.at/wsapp/api/getWarningsForCoords?lon=...&lat=...&lang=de` (separate base URL, not the DataHub).
- Station metadata (coordinates) is retrieved from the TAWES response and used for forecast queries.

### Forecast Models

| Model | Resolution | Update | Use case |
|-------|-----------|--------|----------|
| NWP (default) | 1h / 1 km | Every 3 h | General-purpose forecast, ~60h |
| Ensemble | 1h / 1 km | Every 3 h | Smoother averaged forecast (median percentile) |
| Nowcast | 15 min / 1 km | Sub-hourly | Radar-extrapolation precipitation, 2–3h horizon, no daily forecast |

### Forecast attributes

Beyond standard HA Forecast fields (`native_temperature`, `native_precipitation`, etc.), the integration adds these typed extras to each hourly/daily entry:

| Attribute | Unit | Hourly | Daily aggregation |
|-----------|------|--------|-------------------|
| `solar_irradiance` | W/m² | from `ssrd` (NWP/Ensemble) | — |
| `snow_altitude` | m | from `snowlmt` | day-minimum |
| `cape` | m²/s² | from `cape` | day-maximum |

## Testing

975 unit tests in `tests/`, run with `pytest`. Test infrastructure mocks Home Assistant modules in `tests/conftest.py` (no real HA installation required). Because the coordinator base class is a stand-in, any type-only stub on a mixin must sit under `if TYPE_CHECKING:` — a runtime method on `_RetryMixin` would shadow `DataUpdateCoordinator` in the MRO (`TestAsyncRefreshReachesBase` guards this). Key test files:

- `test_api.py` — HTTP client, parameter URL building, GeoJSON parsing, v2 + nowcast normalisation (names, units).
- `test_coordinator.py` — Fibonacci-backoff retry, last-known-good caching, cache maximum age, delayed reset of the daily precipitation total (`TestPrecipitationDelayedReset`).
- `test_weather_entity.py` — condition derivation, hourly/daily forecast building, all forecast attributes (snow_altitude, cape, solar_irradiance, wind gust).
- `test_sensor.py` — sensor descriptions, native_value extraction.
- `test_conditions.py` — pure `nwp_to_condition` logic, including sy code mapping.
- `test_precipitation_phase.py` — wet-bulb temperature and phase thresholds.
- `test_forecast_alignment.py` — alignment helpers, reference selection (sensor/TAWES/none), decay, throttled push, station-point forecast, options and diagnostics.
- `test_precipitation_location.py` — INCA daily total at the coordinates: API request and summing, coordinator freshness, sensor, switch default, config/options schemas.
- `test_air_quality.py` — AQI aggregation, EU-index breakpoints.
- `test_warnings.py` — warnings parser, level aggregation.
- `test_init.py` — entry setup, options-flow data flow, v1 → v2 config entry migration.
- `test_config_flow.py` — config UI, station validation.

## Translations

UI strings are in `strings.json` (English source, HA convention) and mirrored in `translations/de.json` and `translations/en.json`. All three files must be kept in sync when adding new config/options fields, sensor translation keys, or error keys.
