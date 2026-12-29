# Experimental Forecast Alignment (`#92`)

Detailed reference for `forecast_alignment.py`, alignment hooks in `weather.py`, `coordinator.py`, `__init__.py`, and `diagnostics.py`.

## Overview

- Off by default (`CONF_FORECAST_ALIGNMENT`).
- Pure (HA-free) math helpers live in `forecast_alignment.py`: `temperature_series`, `interpolate`, `compute_alignment` (offset clamped to `ALIGNMENT_MAX_OFFSET`), `decay_weight`, `apply_alignment`.
- When enabled, `GeoSphereWeatherEntity._aligned_forecast()` feeds `_build_hourly_forecasts` and `_build_daily_forecasts` (the current condition and `_running_forecast_entry` stay raw).

## Reference Selection (`current_alignment()`)

1. **Own HA sensor (`CONF_REFERENCE_SENSOR`)** if valid:
   - Numeric, −50..50 °C (°F/K converted), `last_reported` ≤ `ALIGNMENT_SENSOR_MAX_AGE` (120 min, since many sensors only report on change).
   - The state counts as the value of now, so the offset is taken against the model at the configured location at the current time.
2. **Else TAWES `TL`** at `_time` (set by `_parse_station_geojson` from the response's last timestamp), read only through `_valid_data`:
   - Offset is computed against `GeoSphereForecastCoordinator.station_forecast`, the same model fetched at the station point in parallel with the home request (`station_point` getter passed from `__init__.py`).
   - Reuses the home series when the station is within `ALIGNMENT_SAME_POINT_DEG`, but only from the hour that was running at the fetch (`hours_from`, also used for the own sensor). The earlier hours of today (`#156`) would change the interpolation of a measurement from before the full hour.
   - On any failure, the previous series stays up to `_max_cache_age` before expiring and `_station_forecast_stale` is set; a TAWES-update listener from `__init__.py` then calls `async_retry_station_forecast` instead of waiting for the next regular poll.
   - If one TAWES cycle yields no offset, the last one is held for `ALIGNMENT_TAWES_HOLD` minutes from its measurement time.
3. **Else no alignment.**

## Weighting, Updates & Diagnostics

- The offset is added to `t2m` with exponential decay weight `exp(-lead / ALIGNMENT_TAU_HOURS)`.
- Ended hours only matter for today's daily high and low (`#156`). There the weight fades backwards from the end of the hour with the same time constant. That is an assumption: the forecast log supports the constant for lead times only. Full weight would move the midday high by the whole evening offset, zero weight would make the temperature jump at every full hour. The daily high can therefore still change slightly in the evening.
- A measurement up to `ALIGNMENT_EDGE_TOLERANCE` before the first forecast step uses the edge value.
- With alignment enabled, TAWES updates go through `_handle_secondary_update`; reference sensor changes push forecasts at most every `ALIGNMENT_PUSH_INTERVAL` minutes (trailing push via `async_call_later`).
- `async_setup_entry` in `weather.py` stores the entities under `entry.runtime_data.weather_entities` so `diagnostics.py` can expose `alignment_diagnostics()`.
