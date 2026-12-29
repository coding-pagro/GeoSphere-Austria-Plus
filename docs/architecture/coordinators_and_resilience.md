# Coordinators, Resilience & Daily Precipitation Reset

Detailed reference for `coordinator.py`, `__init__.py`, and daily precipitation sensors.

## Data Flow

1. User configures location (lat/lon), an optional **TAWES station ID**, **0–3 forecast models**, and toggles for warnings, air quality, the rain nowcast and the Open-Meteo tail in `config_flow.py`. The initial setup creates no entry until GeoSphere has answered once in the dialog (station list, error `cannot_connect`, retried on submit); options and reconfigure still save during an outage.
2. `__init__.py` creates up to nine coordinator kinds (`current`, `precipitation_today`, `precipitation_today_location`, `location_current`, `rain_nowcast`, `forecast×N`, `warnings`, `air_quality`, `open_meteo`) and registers the weather entity plus sensors.
3. **`GeoSphereCurrentCoordinator`** (`coordinator.py`) — fetches real-time TAWES station data every **10 minutes**. Optional; only created if a station is configured.
4. **`GeoSpherePrecipitationTodayCoordinator`** (`coordinator.py`) — fetches historical 10-minute TAWES `RR` readings since the **previous** local midnight every **10 minutes** (see delayed reset below) to compute daily precipitation totals (`state_class=TOTAL` + `last_reset`). Optional; only created if a station is configured. Marks stale readings (> 60 min) as unavailable.
5. **`GeoSpherePrecipitationLocationCoordinator`** (`coordinator.py`, subclass of `GeoSpherePrecipitationTodayCoordinator`) — daily precipitation total at the configured coordinates from the INCA analysis (`inca-v2-1h-1km`, hourly `tp` = `INCA_PRECIPITATION_PARAM`; `inca-v1-1h-1km` with `RR` until GeoSphere shuts it down at the end of December 2026), polled every **15 minutes**.
6. **`GeoSphereForecastCoordinator`** (`coordinator.py`) — fetches forecast data for the configured coordinates every **60 minutes** (NWP, Ensemble) or **15 minutes** (Nowcast, which publishes a run every 15 minutes, `#155`). One instance per selected model. NWP and Ensemble are requested from local midnight and completed with stored hours (`#156`, see below).
7. **`GeoSphereWarningsCoordinator`** (`coordinator.py`) — fetches active weather warnings every **15 minutes** from `warnungen.zamg.at`.
8. **`GeoSphereAirQualityCoordinator`** (`coordinator.py`) — fetches the chemical-forecast model (`chem-v2-1h-3km`) every **60 minutes** for NO₂, O₃, PM10, PM2.5.
9. **`GeoSphereOpenMeteoDailyCoordinator`** (`coordinator.py`, client in `open_meteo_api.py`) — fetches the Open-Meteo daily forecast every **60 minutes** to extend the daily forecast beyond the GeoSphere horizon (tail days). Optional; only created when Open-Meteo is enabled (`enable_open_meteo`).
10. **`GeoSphereLocationCurrentCoordinator`** (`coordinator.py`) — current values at the configured coordinates from the INCA analysis, polled every **15 minutes** (`#113`, see below).
11. **`GeoSphereWeatherEntity`** (`weather.py`) — derives HA weather conditions from TAWES data (or the running forecast step as fallback), takes its current values from TAWES, without a station from the INCA record (`#128`, see `api_and_models.md`), and builds hourly/daily forecast objects. At every step boundary (`async_track_utc_time_change`: full hour, Nowcast every quarter-hour) it rewrites its state and pushes the forecast to subscribers without a fetch, so an ended step does not stay until the next poll (`#155`).
12. **`CurrentValueSensor`** (TAWES station and INCA location values), **`LocationAnalysisTimeSensor`**, **`GeoSpherePrecipitationTodaySensor`**, **`GeoSpherePrecipitationLocationSensor`**, their running totals (see below), **`AirQualitySensor`**, **`AirQualityIndexSensor`**, **`GeoSphereWarningSensor`** (`sensor.py`) — register one HA sensor entity per relevant data point.

## Delayed Daily Precipitation Reset (`#101`)

A value covers the interval **ending** at its timestamp and is published after it, so the last interval of a day (timestamp exactly on local midnight) arrives after midnight:

- Every request starts at the previous local midnight (`_previous_day_start`, date arithmetic, DST-safe) and the API returns two totals (`previous_total` for `prev_start < ts <= day_start`, `total` for `day_start < ts <= now`) plus `previous_complete` (midnight timestamp present with a valid value).
- After midnight, `_held_previous_day` keeps returning the previous day's total with the previous `day_start` (= `last_reset`) until the day is complete **and** that complete total has been returned once — the recorder closes a `TOTAL` cycle with the last reported state, so switching in the poll that brings the last interval would lose it.
- If the complete total equals the last reported value, the switch is immediate, provided today already has a value (TAWES keeps holding until the first value after midnight instead of showing `unknown`; INCA's total is `0.0` by then).
- On the first poll after a start (`_last_good_data` empty), a complete previous day is skipped: reporting it again after a switch before the restart would count the whole day twice.
- Past `reset_deadline_minutes` (class attribute; `PRECIPITATION_TODAY_RESET_DEADLINE` = 30 min, `INCA_RESET_DEADLINE` = 90 min), it switches regardless. If the complete total had not been reported by then, `_warn_incomplete_previous_day` logs one WARNING per day change (source label, deadline, incomplete total): an interval published later is not booked, so the previous day stays short by it. Logging only; the sensor behaviour is unchanged.
- Once today's data is in `_last_good_data`, it never returns to the previous day.
- `precipitation_day_is_current` is the shared validity rule for the cache (`_cache_expired`) and the sensor (`_current_day_data`): today's data, or yesterday's until the deadline.
- Nothing happens at `00:00` any more; `start_reset_listener` (registered in `__init__.py`) fires at the deadline and refreshes if the previous day's total is still shown.

### INCA Location Precipitation (`GeoSpherePrecipitationLocationCoordinator`)

- Independent of the TAWES station: without a stored choice (`enable_precipitation_location`), it is on when no station is configured and off otherwise (`inca_location_enabled` in `const.py`, shared with `enable_location_current`). The switch exists in the options and reconfigure steps only.
- When at least one of the two INCA switches would be active, submitting the location triggers one short probe (5 s timeout). Only an HTTP 400 explicitly identifying a point outside the dataset disables INCA. Initial setup stores both switches as off. Options and reconfiguration show the submitted values with both switches off for confirmation. Empty results and transient errors preserve the selection.
- For existing entries, the first confirmed bounds error logs one warning and stops polling until reload. The INCA guard also blocks manual, retry and reset requests. Both location sensors become unavailable, retaining the running counter. Other API failures still use the normal retry policy.
- Overrides the hooks `_fetch_reading` / `_log_missing_rr` and the class attributes `_source_label` / `_error_translation_key` / `reset_deadline_minutes` / `_empty_day_total`. Because tests build coordinators without `__init__`, anything the shared update path reads must stay a class attribute or method.
- An INCA value covers the hour **ending** at its timestamp and usually shows up 28–38 minutes after it (v2, forecast log), so the sensor holds the previous day's total until the hour ending at local midnight is published (delayed reset above, deadline `01:30`).
- After the switch, before the first hour of the day is published, the total is `0.0`; it turns unavailable when the last published hour is more than 3 h old.

## INCA Current Values at the Location (`#113`)

`GeoSphereLocationCurrentCoordinator` returns the same flat record as the TAWES coordinator (TAWES parameter names and units, conversion in `api_and_models.md`). `LOCATION_SENSORS` derives its descriptions from `SENSORS`, and both groups use `CurrentValueSensor`.

- Switch `enable_location_current`: same rule, steps and domain probe as the daily total above. The domain guard works per coordinator, so an existing entry outside the domain logs one warning per active INCA coordinator on each load.
- The age limit (`INCA_MAX_CACHE_AGE`) counts from the analysis timestamp, not from the fetch. It is checked on each run only, so values can outlive it by up to one poll interval (15 min). Every run ends in one of three states:

| State | Trigger | Result |
|-------|---------|--------|
| fresh | analysis within the limit | record is returned and cached |
| stale | API answered, but the window is empty or the analysis is too old | empty record, all value sensors unavailable together; no accelerated retries; one warning per phase |
| failed | API error | cached record until the limit, then `UpdateFailed`; Fibonacci retries while a cache exists |

- A stale run calls `_reset_retry_state` instead of `_retry_on_success`: it ends the error phase and drops the cache but leaves `_last_good_time` alone, so diagnostics report neither cached data nor a fresh fetch.
- A `null` parameter stays in the record as `None` (`unknown`); an empty record means `unavailable`.
- `LocationAnalysisTimeSensor.available` deliberately skips `CoordinatorEntity.available`: the timestamp explains missing values, so it stays available during stale and failed runs once any analysis has arrived.
- The weather entity and the forecast alignment do not read this record.

## Rain Nowcast (`#131`)

Experimental and off by default (`DEFAULT_ENABLE_RAIN_NOWCAST`): in autumn and winter it is hardly better than the hourly NWP forecast (see below). Convective summer rain is not measured yet; decide then whether to enable it by default or remove it.

`GeoSphereRainNowcastCoordinator` fetches `rr` of `nowcast-v1-15min-1km` at the configured coordinates every **15 minutes** (`get_rain_nowcast` in `api.py`), independent of the forecast models and of `GeoSphereForecastCoordinator`. That path turns a missing `rr` into `0.0`; here it stays `None`. Consumers are `RainNowcastSensor` (`sensor.py`) and `RainExpectedBinarySensor` (`binary_sensor.py`). The rules live in `rain_nowcast.py` (HA-free).

- A step stamped `t` covers `(t - 15 min, t]`. GeoSphere does not document this. It is measured for the value at the run start only (238 TAWES stations, five runs on 2026-12-28: r = 0.97 for the 15 minutes before, 0.81 for the 15 minutes after) and assumed for the forecast steps. A check of those on 2026-12-29 (one morning, six runs, 396 points) speaks against start stamps: the +15 min step fits the analysis with the same stamp (r = 0.62) better than the next one (0.39), the +30 min step likewise (0.45 against 0.38). It is no proof of end stamps, because the analysis 15 minutes earlier fits better still (0.71 and 0.47), probably due to persistence.
- `rain_outlook` evaluates a fixed UTC quarter-hour grid from the running step, which comes from the clock and not from the data. It looks steps up by timestamp and never builds the whole grid: one wrong timestamp far in the future would make it arbitrarily long. Gaps stay gaps, off-grid timestamps are ignored, contradicting duplicates count as missing. Amount and "rain expected" always look at four positions; positions past the last delivered step are missing.
- A step is wet from `WET_THRESHOLD_MM` = 0.02 mm. The nowcast often announces rain as traces only. Measured with the forecast log (25 stations, 2026-10-25 to 2026-12-27, no convective season), "rain expected" against TAWES `RR` >= 0.1 mm in the same 60 minutes. Cases overlap, runs at :00 and :30 only:

| Threshold per step | Detected, dry before (30 min) | of these >= 0.5 mm | False alarms | Wrongly on in dry hours | Detected, all situations | False alarms, all |
|---|---|---|---|---|---|---|
| 0.01 mm | 72 % | 89 % | 64 % | 6.6 % | 92 % | 28 % |
| **0.02 mm** | **58 %** | **80 %** | **58 %** | **4.3 %** | **88 %** | **22 %** |
| 0.05 mm | 41 % | 59 % | 53 % | 2.4 % | 81 % | 17 % |
| 0.10 mm | 26 % | 38 % | 47 % | 1.2 % | 71 % | 11 % |

  The start time stays imprecise at any threshold: with 0.02 mm, rain followed within 3 h in 49 % of the announcements, and 24 % were right to within 30 minutes.

  Compared with NWP `tp` >= 0.1 mm for the same hour (runs at :00 only, dry before): nowcast 55 % detected and 57 % false alarms, NWP 52 % and 58 %. For the hour after that: 56 % / 76 % against 43 % / 71 %.
- A phase starts at `WET_THRESHOLD_MM` and ends with the first step below `END_THRESHOLD_MM` = 0.1 mm. Measured while it rains, end = first 30 dry minutes within 2 h: this rule announces 61 % of the ends (41 % of its announcements within 30 minutes), 0.02 mm for both only 18 %, 0.1 mm for both 42 %.
- The age limit (`RAIN_NOWCAST_MAX_CACHE_AGE`, 90 min, `>=`) counts from `reference_time`. `usable` is the single check for cache and entities. A listener on the coordinator (`start_quarter_listener`, no HTTP) updates the entities every quarter hour, so a run also expires between two fetches.
- Order for an answer without API error:
  1. `reference_time` more than 15 min ahead or off the quarter-hour grid → `GeoSphereApiError`, nothing is remembered. Otherwise one bad future run would block all following ones.
  2. Older than the newest accepted run → discarded. The newer run stays valid until its own limit; `_last_good_time` is not renewed.
  3. Otherwise accepted. At or past the limit it is stale: empty list, no accelerated retries, one warning per phase (as for the INCA current values).
- Switch `enable_rain_nowcast`: options and reconfigure only, off without a stored value, with or without a station. It is not in `_INCA_SWITCHES`: no station-dependent default and no domain probe. Outside the dataset only the nowcast answer stops the polling (`IncaDomainMixin`, `_domain_label`).
- The amount has no `state_class`: it is a forecast, not a measurement.

## Current and Upcoming Warnings (`#138`)

Three sensors share `GeoSphereWarningsCoordinator`: `warning_level` counts every valid warning, `current_warning_level` those that have begun, `upcoming_warning_level` the rest. A warning is valid until `end > now` fails; without `begin` it has begun, without `end` it stays valid while the API returns it. So `warning_level` is always the maximum of the other two.

`native_value` is the number 0–3. The state machine stores it as the string `"0"`–`"3"`: `numeric_state` triggers convert it, templates need `| int`. The frontend shows it as text through the `state` translations. That only works without `unit_of_measurement` and `state_class`: with either, Home Assistant formats the state as a number.

- **Switching without a request:** a one-shot timer (`async_track_point_in_utc_time`) fires at the next `begin` or `end` of a valid warning and only calls `async_update_listeners()`. That method is overridden to plan the next boundary, so every fetch replaces the timer. It also works while the retry cache is served.
- **Same moment for all:** `evaluation_time` is fixed during a notification, otherwise value and attributes could differ at a boundary. The next boundary is planned from that moment: one that passes during the notification fires right afterwards.
- **`finally`:** HA 2025.4 passes on the exception of a listener and skips the remaining ones. Planning still happens; a failed sensor is updated with the next notification.
- **No timer** before `start_boundary_listener()`, after `cancel_boundary_listener()` (a running fetch cannot plan a new one) and while `last_update_success` is false.

## Running Precipitation Total (`#116`)

`GeoSpherePrecipitationTotalSensor` / `GeoSpherePrecipitationLocationTotalSensor` (`sensor.py`, `TOTAL_INCREASING`) sit on the same coordinator as the daily sensor. The booking logic is `PrecipitationTotal` in `precipitation_total.py` (HA-free).

- The coordinator delivers `day_sums` (`{local ISO date: mm or None}` for the previous and the current day of the request) and `has_rr` in **every** result, independent of the delayed reset: while the daily sensor still shows yesterday, `day_start` points to yesterday, but `day_sums` carries both days.
- A day sum is `None` without a valid measurement timestamp. This also filters the synthetic `0.0` INCA returns right after midnight.
- The counter stores the booked amount per date (the two newest) and adds increases only. Downward corrections are ignored, otherwise the statistics could read them as a reset. A date older than the booked ones is ignored; a newer one starts at 0.
- Baseline (nothing booked yet, or `source_key` = station / coordinates + HA time zone changed): the present sums count as booked, a missing one is stored as `None` (= adopt its first value without counting). The total is kept.
- State is stored as `ExtraStoredData` (total, booked, source key) and validated on load.
- `available` deliberately skips `CoordinatorEntity.available`: unavailable until sums have been booked since the entity was added (HA dumps restore states only every 15 min, a stale smaller total after a crash must not be shown), then it keeps its value during outages. `has_rr=False` → unavailable.
- Cached and repeated results book nothing twice.

## Stored Forecast Hours (`#156`)

The API returns past hours only back to the start of the newest run. `ForecastHistory` (`forecast_history.py`) keeps the earlier ones, so that today stays a whole day in the daily forecast, also after a restart.

- **One `Store` per config entry** (`geosphere_austria_plus.<entry_id>.forecast_hours`), shared by NWP and Ensemble. The Nowcast has no daily forecast and no history. Content: coordinates and, per model, the finished entries from `api.py`: raw model values without alignment, interval values already moved to the start of their hour. Merging must not move them again.
- **Merging** (`merge_hours`): stored hours from local midnight up to the first fresh one, then the fresh run. The day start is determined again after the request, which may have crossed midnight.
- **The whole series is stored**, not only today. After an outage across midnight, the first hours of the new day come from the last run before it.
- **Discarding:** Another location or a deselected model is removed from the file on load, not only at the next successful fetch. Ended days go with the next merge, for all models. `async_remove_entry` deletes the file.
- **Reading fails** (also a newer storage version): a warning, and nothing is written until the next reload.
- **Writing:** HA writes in an executor thread that a cancelled fetch does not stop. Each write is therefore its own shielded task. `async_close` (unload, failed setup) blocks further writes and waits for the running one, even if it is cancelled itself. Otherwise it could overwrite the file of the reloaded entry or recreate a deleted one. While HA is stopping, nothing is written: HA would postpone the write beyond `async_close`, and the file from the last fetch is sufficient.
- **Fetches of a forecast coordinator run one after the other** (`_update_lock`), including the retry of the station series. HA 2025.4 does not prevent parallel ones, and a late answer of an older run would replace newer hours.
- **An answer without a running or future hour is an error** (NWP, Ensemble), so cache and retry apply instead of an empty forecast.

## Resilience Layer (`_RetryMixin`)

All nine coordinator classes inherit `_RetryMixin`:

- Caches the last-known-good response (`_last_good_data`) so sensors stay at their previous values instead of going `unavailable` on transient API errors.
- Serves that cache only up to a per-source maximum age (`*_MAX_CACHE_AGE` in `const.py`, counted from `_last_good_time`):
  - TAWES: **60 min**
  - Warnings: **2 h**
  - Nowcast: **2 h**
  - INCA: **3 h** (current values: from the analysis timestamp)
  - Rain nowcast: **90 min** (from the start of the model run)
  - Air quality: **6 h**
  - NWP / Ensemble: **6 h**
  - Open-Meteo: **24 h**
- Past the max cache age, `_retry_on_failure` returns `None`, the coordinator raises `UpdateFailed`, and its entities go `unavailable`. Because `coordinator.data` still holds the old value then:
  - The weather entity reads TAWES, Open-Meteo, and forecast data only through `_valid_data` (checks `last_update_success`) and returns `None` from `async_forecast_hourly` / `async_forecast_daily` when its primary coordinator failed.
  - The warning sensor drops warnings whose `end` has passed.
  - The air-quality sensors return `None` once the series has no current step (index cache keyed by data object and hour).
- On failure, schedules an accelerated retry on a Fibonacci backoff: **1 → 2 → 3 → 5 → 8 → 13 → 21 → 30 min** (capped at 30 min). This also applies without a cache (`#162`): after the first failed fetch, and when INCA current values or the rain nowcast dropped their cache because the data was too old. An answered request with stale data is not a failure and schedules nothing.
- A malformed answer counts as a failure: every API method parses inside its `try` and turns `RESPONSE_ERRORS` into `GeoSphereApiError`. An empty but well-formed answer stays valid.
- The retry runs as a background task, because a fetch can take 2 minutes with its second request and would otherwise delay the start of Home Assistant.
- `stop_retries()` is final (unload, failed setup): a regular fetch that is still running and fails afterwards schedules nothing. `_cancel_pending_retry()` only drops the pending retry.
- On success, cancels any pending retry and resets the backoff counter.
- An outage bridged by the cache is logged once as a warning, further failed attempts on debug, and its end once on info. When the cache expires, one more warning follows; from then on Home Assistant itself reports the recovery.
- **Startup behavior:** Optional sources (TAWES, INCA, rain nowcast, warnings, air quality, Open-Meteo) keep their coordinator when the first refresh at setup fails (`_async_refresh_optional` in `__init__.py`): their entities are created as unavailable and recover with one of the accelerated retries. Dropping the coordinator instead would make the stale-entity cleanup remove those entities until the next reload.
  - **Forecast models (`#167`)** do not abort setup either. `GeoSphereForecastCoordinator.async_first_refresh` runs the first fetch as a background task and waits at most `FORECAST_SETUP_WAIT` (15 s) per model. A model that has not answered by then is marked as failed, its fetch goes on and its answer is used. `stop_retries()` cancels the task on unload or a failed setup. If it fails after the wait, the coordinator logs the cause itself, because HA logs nothing once `last_update_success` is false. The models still start one after the other.
  - **No source at all:** With forecast models selected, setup raises `ConfigEntryNotReady` only if not a single coordinator delivered data; Home Assistant then retries the setup. Before that it waits for first fetches that are still running, until one of them delivers. Otherwise a slow model that is the only source would be cancelled and started again forever.
- **Failed setup:** `async_setup_entry` cleans up itself, because HA skips the unload callbacks on cancellation and unexpected exceptions. It stops retries, own timers and the TAWES listener (`_stop_coordinators`, shared with unload), shuts the coordinators down, unloads platforms that were already forwarded (their entities have own timers) and closes the forecast history. A failing step is logged and does not stop the others; the original exception is the one raised, unless the cleanup itself is cancelled. A coordinator must therefore be in `GeoSphereRuntimeData` (`runtime.py`) before its first refresh. The object becomes `entry.runtime_data` right before the platforms are set up and is removed again if that fails.

## Request Limit (`#174`)

The DataHub allows [5 requests per second and 240 per hour](https://dataset.api.hub.geosphere.at/v1/docs/user-guide/request-limit.html). `request_limit.py` keeps all entries together below the first limit:

- `GeoSphereApi._get` takes a slot from the one `DATAHUB_LIMIT` before every DataHub request, at most 4 in any second. Only requests that are really released count, so a stalled event loop causes no burst and a cancelled request leaves no gap. Weather warnings and Open-Meteo use other servers and are not counted.
- **HTTP 429** holds all DataHub requests for `Retry-After` or `RateLimit-Reset` seconds (documented is only the latter; 1 s without either, at most 1 h). The rejected request is repeated once.
- **Longer blocks:** If the next slot is more than 10 s after a request began to wait, it fails without being sent (`RequestLimitError`), however often the block is extended. A slot that is free on a late wake-up is still used. The coordinator then serves its cache and retries as in any outage.
- The hourly limit is not counted in advance. One entry with every option needs about 35 requests per hour.

## Log Privacy (`#162`)

Logs never contain coordinates more precise than 2 decimals (about 1 km), not even on debug level.

- `redact_location()` (`api.py`) drops the query of URLs and leaves numbers at most 2 decimals. Digits after a decimal comma are cut instead of rounded, because in `48,207,16,374` it is not clear where a number ends. `GeoSphereApiError` and `describe_error()` apply it to every text. A number that could be a coordinate is shortened even if it is something else (`Version 3.123` becomes `Version 3.12`, `1,234,567` becomes `1,23,56`): privacy comes first, and only log and error texts are affected, never values.
- API errors are raised with `from None`: HA logs the whole exception chain on debug, and aiohttp exceptions contain the full URL.
- `rounded_location()` (`coordinator.py`) is used for coordinator names, which HA writes into every "Error fetching …" line, and for own messages.
- `source_id` of the precipitation total keeps the exact coordinates. It is only stored, never logged, and a change would reset the booking.
