# API Endpoints, Forecast Models & Weather Condition Derivation

Detailed reference for `api.py`, `const.py`, `weather.py`, `conditions.py`, `daily_forecast.py`, `precipitation_phase.py`, and `daily_window.py`.

## API Endpoints

Base URL for GeoSphere DataHub: `https://dataset.api.hub.geosphere.at/v1`

- **TAWES (current):** `GET /station/current/tawes-v1-10min?station_ids=<id>&parameters=...`
- **TAWES (historical daily rain):** `GET /station/historical/tawes-v1-10min?parameters=RR&station_ids=<id>&start=<utc>&end=<utc>&output_format=geojson`. `start` is the local midnight of the previous day (one request yields yesterday's and today's total, `#101`).
- **INCA analysis (daily rain at coordinates):** `GET /timeseries/historical/inca-v2-1h-1km?parameters=tp&lat_lon=<lat>,<lon>&start=<utc>&end=<utc>&output_format=geojson` (`tp` in kg m-2 = mm, same stamping as `RR` from `inca-v1-1h-1km`, which GeoSphere shuts down at the end of December 2026; `_parse_precipitation_history` takes the parameter name, `RR` for TAWES). Starts `INCA_QUERY_LEAD_HOURS` before the local midnight of the previous day; `prev_start < ts <= day_start` is summed as yesterday's total and `day_start < ts <= now` as today's. Points outside the INCA domain return HTTP 400.
- **INCA analysis (current values at coordinates, `#113`):** same endpoint with `parameters=2t,2r,2d,10u,10v,msl,ssrd` and a window of `INCA_CURRENT_WINDOW_HOURS`. The newest hour with a finite `2t` is used and all values come from that hour. An empty window is an empty record, not an error.
- **NWP / Ensemble / Nowcast forecast:** `GET /timeseries/forecast/<model-id>?lat=...&lon=...&parameters=...`
- **Air quality:** `GET /timeseries/forecast/chem-v2-1h-3km?lat=...&lon=...&parameters=no2surf,o3surf,pm10surf,pm25surf`
- **Warnings:** `GET https://warnungen.zamg.at/wsapp/api/getWarningsForCoords?lon=...&lat=...&lang=...` (separate base URL, not DataHub). `lang` is `de` when Home Assistant runs in German, otherwise `en`; it is read on every fetch. Any text can be `null` (`empfehlungen` and `meteotext` in the English sample) and is then left out of the attributes. `meteotext` becomes `reason`. The answer nests the fields of each warning in `properties`, although the published API description shows them flat; both forms are read. Only an explicit empty `warnings` list means "no warning"; the API always sends it. A warning without a level of at least 1 is unreadable: it is skipped with one log warning while others are readable. If none is, the fetch fails, and a cache without a valid warning is dropped, so the sensors become unavailable instead of showing "no warning".
- Station metadata (coordinates) is retrieved from the TAWES response and used for forecast queries.

### INCA v2 → Current-Value Record

`_inca_current_record` maps the analysis to TAWES parameter names and units, so station and location share one sensor class:

| INCA | Unit | Record key | Conversion | Stamping |
|------|------|------------|------------|----------|
| `2t` | °C | `TL` | — | instantaneous |
| `2r` | % (metadata say `1`) | `RF` | 100–105 → 100, above or negative → `None` | instantaneous |
| `2d` | °C | `TP` | — | instantaneous |
| `10u`, `10v` | m/s, towards east / north | `FF`, `DD` | speed and direction (`wind.py`); calm → `DD` is `None` | about 10–20 min before the stamp |
| `msl` | Pa | `PRED` | ÷ 100 → hPa | instantaneous |
| `ssrd` | W/m² | `GLOW` | −5–0 → 0, below → `None` | instantaneous (not an hourly mean) |

Stamping and value ranges were measured in `tools/inca_current/` (`#111`). INCA offers neither gusts nor station pressure.

### Current Values of the Weather Entity (`#128`)

`GeoSphereWeatherEntity` keeps two roles apart:

- **Station (`_current`):** the TAWES record, `{}` without a station or without valid data (`_valid_data`: during an outage the cached record stays valid until the cache age limit). Condition, precipitation type, sunshine proxy, alignment, gusts and precipitation read only this.
- **Values (`_observed`):** `_current`, or without a configured station the INCA record (`_location_current`). Temperature, dew point, humidity, pressure, wind speed and direction read this. A missing field falls back to the running forecast step (`_running_forecast_entry`, `#155`); the models have no dew point and Nowcast has no pressure, so these stay empty.

Never feed the INCA record into `_current`: `condition` would take the station path, which needs `RR` and `SO`. INCA does not replace a station without valid data. `current_source` (`tawes`, `inca`, `model`) names the record that is asked first, not the origin of every field; `current_analysis_time` exists only with `inca`.

## Forecast Models

| Model | Resolution | Update | Use case |
|-------|-----------|--------|----------|
| NWP (default) | 1h / 1 km | Every 3 h | General-purpose forecast, ~60 h |
| Ensemble | 1h / 1 km | Every 3 h | Smoother averaged forecast (median percentile) |
| Nowcast | 15 min / 1 km | Every 15 min | Radar-extrapolation precipitation, 2–3 h horizon, no daily forecast |

### Parameter Normalisation Conventions

The three forecast models use different parameter naming and value semantics. `api.py` normalises everything so `weather.py` can treat them uniformly (with 400-error retry + parameter-removal fallback when an API model rejects an unknown parameter):

- **NWP (`nwp-v2-1h-1km`, C-LAEF control run):** Requests `2t,2r,10u,10v,10fg,rain,sf,tcc,ssrd,sy,snowlmt,cape,msl`, renamed via `NWP_PARAM_MAP` (`t2m`, `rh2m`, `u10m`/`v10m`, `wind_gust_speed`, `rain_acc`/`snow_acc`, `tcc`, `grad`, `sy`, `snowlmt`, `cape`, `pressure`). All values are **per interval** (no accumulation since model start → no de-accumulation).
  - Interval parameters (`10fg`, `rain`, `sf`, `ssrd`, `sy` — `V2_INTERVAL_KEYS`) cover the hour **ending** at their timestamp (null at the run's `t0`); `_normalize_v2_params` moves them one step forward so every entry describes the hour **starting** at its timestamp, and drops the last step.
  - `tcc` is instantaneous but moves with them (`V2_SHIFTED_KEYS`): the cloud classes of `sy` bin `tcc` at `sy`'s own stamp, so condition and `cloud_coverage` of an entry agree.
  - Unit conversions: `tcc` % → fraction `0–1`, `msl` Pa → hPa. No `mxt2m`/`mnt2m` → daily extremes come from min/max of hourly `t2m`.
- **Ensemble (`ensemble-v2-1h-1km`):** Requests `_p50` (median) variants of the same parameters except `sy` (not offered). `ENSEMBLE_PARAM_MAP` is derived from `NWP_PARAM_MAP`; same normalisation as NWP.
- **Legacy v1 models (`nwp-v1-1h-2500m`, `ensemble-v1-1h-2500m`):** Shut down by GeoSphere on 2026-11-04. `async_migrate_entry` (config entry VERSION 1 → 2) rewrites stored model IDs via `LEGACY_FORECAST_MODEL_MAP` and migrates weather entities' unique IDs (`geosphere_plus_{entry_id}_{model}`) so entity IDs survive.
- **Nowcast (`nowcast-v1-15min-1km`):** Requests `t2m,rh2m,ff,dd,fx,rr,pt`. Wind components are reconstructed from scalar `ff`/`dd`. Precipitation type `pt` (GeoSphere's table: `1` rain, `3` freezing rain, `5` snow, `7` rain and snow, `255` none — see `const.py`) splits `rr` into `rain_acc`/`snow_acc`; the raw code stays on the entry as `pt`. `_with_freezing_rain` shows `pt == 3` as `snowy-rainy` in the forecast-based current condition and hourly Nowcast tiles, matching the TAWES path. `tcc` is unavailable (`None`); see [Running Step and Cloud Cover](#running-step-and-cloud-cover-155-158).

### Typed Forecast Attributes

Beyond standard HA `Forecast` fields (`native_temperature`, `native_precipitation`, etc.), each hourly/daily entry includes:

| Attribute | Unit | Hourly | Daily aggregation |
|-----------|------|--------|-------------------|
| `solar_irradiance` | W/m² | from `ssrd` (NWP/Ensemble) | — |
| `snow_altitude` | m | from `snowlmt` | day-minimum |
| `cape` | m²/s² | from `cape` | day-maximum |

Cloud cover is the mean over `daily_window.in_daily_window` (6–21 h local-solar window) for both GeoSphere days and Open-Meteo tail days.

## Daily Forecast (`#156`)

`daily_forecast.summarize_days` (HA-free) turns the hourly entries into `DaySummary` objects; `weather._build_daily_forecasts` only converts them and mixes in Open-Meteo.

- **A day is the calendar day in `Europe/Vienna`**, fixed and independent of the Home Assistant time zone (`daily_window.local_day` / `day_start`). Boundaries are computed from dates, never as ± 24 h, so clock-change days have 23 or 25 hours.
- **Today covers the whole day**, including ended hours. They come from the request with `start` and from the stored hours (see `coordinators_and_resilience.md`). Missing hours at the start of the day are not checked: on the day of installation the values cover the hours there are.
- **A future day needs all of its 23, 24 or 25 hours** (`_is_complete`), with and without Open-Meteo. Today appears with the hours there are. A run has 60 usable hours, so the day after tomorrow is complete from the 12 UTC run on.
- **Day condition**, first match wins: any thunderstorm `sy` of the day (also at night) → total of rain and snow ≥ `WET_DAY_MM` (1 mm; mixed if the smaller share is at least 1 mm or a third) → highest daytime `sy` ≥ 8, even below 1 mm → mean daytime cloud cover. Totals are rounded to 6 digits only to remove float residue. Open-Meteo days use the same function (`day_condition`): `WMO_TO_SY_MAP` translates their WMO codes into `sy`, and `snowfall_sum` (0.7 cm = 1 mm) splits `precipitation_sum`. The daily `weather_code` is the highest of all 24 hours. That finds any thunderstorm, but a little rain at night would make a rainy day, so the daytime rule reads the hourly codes; below 1 mm the daily code is used only when every hourly code inside the daytime window is missing.
- **`datetime` stays `<local day>T00:00:00+00:00`.** The date in the text is the local day. Local midnight in UTC would carry the previous date and break templates that cut it off.
- **Mixing:** per local day GeoSphere first, then Open-Meteo. If a day is missing in both, the forecast ends there instead of showing a gap.
- **Open-Meteo** is requested with `timezone=Europe/Vienna`. It applies the UTC offset of the request to all days, so days behind an upcoming clock change are shifted by one hour. `utc_offset_seconds` converts the hourly stamps for the daily window and `sunrise`/`sunset` back to naive UTC; a missing offset is an error.

## Weather Condition Derivation

### Current Conditions (TAWES parameters, priority order)

1. **Precipitation (`RR >= 0.2` mm/10 min)**, resolved in `_precipitation_condition`:
   1. Thunderstorm `sy` (26–32) of the current NWP hour → `lightning-rainy`
   2. Nowcast `pt == 3` (freezing rain) of the step within 15 min of now → `snowy-rainy`
   3. Wet-bulb temperature from `TL`, `TP` (else `RF`) and `P` (`precipitation_phase.py`): `<= 0.5 °C` → `snowy`, `<= 1.0 °C` → `snowy-rainy`
   4. Else `RR >= 1.0` → `pouring`, otherwise `rainy` (also when `TL` or humidity is missing)
   - Thresholds are calibrated on SYNOP `ww` observations (`tools/precipitation_phase/`). Snow depth (`SCHNEE`) is lying snow, not snowfall, and is not used.
2. **Fog:** `RF >= 97%` AND `FF < 2 m/s` → `fog`
3. **Overcast / partly cloudy:** Based on `SO` (sunshine duration) while the sun is at least 5° high (`_SUNSHINE_MIN_ELEVATION_DEG`); below that `SO` is 0 under any sky. There, and at stations without `SO`, the cloud cover of the current forecast hour is used instead. The Nowcast `tcc` blend uses the same rule (`_sunshine_cloud_fraction`).
4. **Windy:** `FF >= 10 m/s`
5. **Clear:** `sunny` / `clear-night` when the cloud cover is known
6. **Unknown cloud cover:** `None` (`unknown`), never a clear sky (`#158`). With valid station data `sy` never replaces the missing cloud cover; its thunderstorm codes still type measured precipitation (step 1). Without valid station data see below.

### Running Step and Cloud Cover (`#155`, `#158`)

Without valid station data, `_condition_from_forecast` and the model values read only the step that is running now.

- **Running step:** `_step_span` is the single place that maps stamps to time, `_running_step` picks the entry. An NWP/Ensemble entry covers `[t, t + 1 h)`, a Nowcast entry the 15 minutes up to `t`; exactly at a boundary the starting step counts, as in `rain_outlook`. A missing step is never replaced by a neighbour: values and condition are `None`.
- **Exception:** `_nowcast_pt_now` takes the nearest step on purpose. It types rain that the station measured in the ten minutes before.
- **Cloud cover for the Nowcast** comes from NWP, else from Ensemble (`_CLOUD_COVER_MODELS`). `_cloud_cover_at` decides per hour, so Ensemble also steps in when NWP has failed, lacks the hour or has no value; within one forecast the source can change. For the current condition the hour that contains now counts, for an hourly entry the hour its step starts in (`dt - 15 min`, so the 11:00 entry reads hour 10). With a station, `_resolve_tcc_with_context` blends the sunshine proxy into the hourly entries, weighted by `dt`. The Nowcast entity listens to both coordinators; the NWP and Ensemble entities use only their own `tcc`.
- **Unknown cloud cover is not a clear sky.** `nwp_to_condition` returns `None` when it is dry and calm, `tcc` is missing and there is no usable symbol code (`sy`, NWP only). Precipitation is unaffected, and wind above 10 m/s still gives `windy`. An hourly entry then has `condition: None` (Home Assistant shows no icon) and never copies the current condition.
- **Hourly forecast:** Ended steps are dropped. The API returns NWP from the current hour on, but the Nowcast from the last quarter-hour stamp, whose step has already ended. At the full hour that step would look for an NWP hour that is no longer in the series.
- **Daily forecast without any `tcc`:** NWP days with cloud and fog codes only use the highest daytime `sy`.

### Forecast Conditions (NWP / Ensemble)

The GeoSphere symbol code `sy` is preferred when present (32 codes covering thunderstorms, fog, all rain/snow/mix variants). Falls back to a derived chain over `tcc` (cloud cover), `rain_acc`/`snow_acc` (per-interval precipitation), and `u10m`/`v10m` (wind vector). The daily condition has its own order, see [Daily Forecast](#daily-forecast-156).
