"""Tageswerte nach Ortszeit, ohne Entität und ohne Home Assistant (#156)."""
from __future__ import annotations

import ast
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from custom_components.geosphere_austria_plus import daily_forecast
from custom_components.geosphere_austria_plus.daily_forecast import summarize_days
from custom_components.geosphere_austria_plus.daily_window import day_start

LON = 16.37
JUNE_15 = date(2026, 6, 15)
NOW = datetime(2026, 6, 15, 10, 20, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def _utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def _hours(start, end, **values):
    """Trockene, klare Stunden ab start bis vor end."""
    base = {
        "t2m": 20.0, "rh2m": 60.0, "rain_acc": 0.0, "snow_acc": 0.0,
        "u10m": 3.0, "v10m": 4.0, "tcc": 0.0, "pressure": 1010.0,
    }
    count = int((end - start) / HOUR)
    return [
        {"datetime": (start + i * HOUR).isoformat(), **base, **values} for i in range(count)
    ]


def _day(day=JUNE_15, **values):
    return _hours(day_start(day), day_start(day + timedelta(days=1)), **values)


def _at(entries, moment, **values):
    """Einzelne Stunde ändern."""
    matches = [e for e in entries if datetime.fromisoformat(e["datetime"]) == moment]
    assert len(matches) == 1
    matches[0].update(values)
    return entries


def _days(entries, now=NOW, symbols=True):
    return summarize_days(entries, now, LON, symbols=symbols)


def _condition(entries, symbols=True):
    [summary] = _days(entries, symbols=symbols)
    return summary.condition


class TestWholeDay:
    def test_evening_keeps_the_maximum_of_midday(self):
        entries = _at(_day(), _utc("2026-06-15T12:00"), t2m=25.0)
        entries = _at(entries, _utc("2026-06-15T02:00"), t2m=11.0)
        [today] = _days(entries, now=_utc("2026-06-15T19:30"))
        assert (today.day, today.temperature_max, today.temperature_min) == (JUNE_15, 25.0, 11.0)

    def test_past_precipitation_and_wind_count(self):
        entries = _at(
            _day(), _utc("2026-06-15T01:00"),
            rain_acc=4.0, u10m=6.0, v10m=8.0, wind_gust_speed=17.0, cape=900.0, snowlmt=2100.0,
        )
        [today] = _days(entries, now=_utc("2026-06-15T19:30"))
        assert today.condition == "rainy"
        assert today.precipitation == 4.0
        assert (today.wind_speed, today.wind_gust_speed) == (10.0, 17.0)
        assert (today.cape, today.snow_altitude) == (900.0, 2100.0)

    def test_today_appears_with_the_hours_there_are(self):
        """Tag der Installation: Die Reihe beginnt erst um 15 Uhr."""
        entries = _hours(_utc("2026-06-15T13:00"), _utc("2026-06-15T22:00"), t2m=18.0)
        [today] = _days(entries, now=_utc("2026-06-15T13:30"))
        assert (today.day, today.temperature_max) == (JUNE_15, 18.0)

    def test_start_after_the_daily_window_uses_the_remaining_clouds(self):
        """Installation um 22:30 Uhr: keine Stunde mehr zwischen 6 und 21 Uhr."""
        entries = _hours(_utc("2026-06-15T20:00"), _utc("2026-06-15T22:00"), tcc=1.0)
        [today] = _days(entries, now=_utc("2026-06-15T20:30"))
        assert (today.condition, today.cloud_cover) == ("cloudy", 1.0)

    def test_clear_night_does_not_brighten_an_overcast_day(self):
        entries = _day(tcc=1.0)
        for hour in range(4):
            _at(entries, day_start(JUNE_15) + hour * HOUR, tcc=0.0)
        assert _days(entries)[0].cloud_cover == 1.0

    def test_values_the_model_does_not_deliver_stay_empty(self):
        entries = [{"datetime": e["datetime"]} for e in _day()]
        [today] = _days(entries)
        assert today.precipitation == 0.0
        assert {
            today.condition, today.temperature_max, today.temperature_min, today.humidity,
            today.wind_speed, today.wind_gust_speed, today.pressure, today.cloud_cover,
            today.snow_altitude, today.cape,
        } == {None}


class TestLocalDays:
    @pytest.mark.parametrize(("now", "today"), [
        ("2026-07-14T22:30", date(2026, 7, 15)),  # 0:30 Uhr Sommerzeit
        ("2026-07-14T21:59", date(2026, 7, 14)),
        ("2027-01-14T23:30", date(2027, 1, 15)),  # 0:30 Uhr Winterzeit
        ("2027-01-14T22:59", date(2027, 1, 14)),
    ])
    def test_forecast_starts_with_the_local_day(self, now, today):
        first = day_start(today - timedelta(days=1))
        entries = _hours(first, day_start(today + timedelta(days=2)))
        days = [summary.day for summary in _days(entries, now=_utc(now))]
        assert days == [today, today + timedelta(days=1)]

    @pytest.mark.parametrize(("now", "stamp"), [
        ("2026-07-15T10:00", "2026-07-14T22:00"),
        ("2027-01-15T10:00", "2027-01-14T23:00"),
    ])
    def test_first_night_hour_belongs_to_the_new_day(self, now, stamp):
        entries = [
            {"datetime": _utc(stamp).isoformat(), "t2m": 1.0},
            {"datetime": (_utc(stamp) - HOUR).isoformat(), "t2m": -9.0},
        ]
        [today] = _days(entries, now=_utc(now))
        assert (today.temperature_min, today.temperature_max) == (1.0, 1.0)

    @pytest.mark.parametrize(("day", "hours"), [
        (date(2027, 3, 28), 23),
        (date(2026, 10, 25), 25),
    ])
    def test_clock_change(self, day, hours):
        first, last = day - timedelta(days=1), day + timedelta(days=1)
        entries = _day(first) + _day(day, rain_acc=1.0) + _day(last)
        days = _days(entries, now=day_start(first))
        assert [(d.day, d.precipitation) for d in days] == [(first, 0.0), (day, hours), (last, 0.0)]
        # Ohne die letzte Stunde ist auch dieser Tag nicht vollständig
        assert [d.day for d in _days(entries[: 24 + hours - 1], now=day_start(first))] == [first]

    def test_other_time_zones_and_broken_stamps(self):
        entries = _day()
        noon = _utc("2026-06-15T10:00")
        shifted = noon.astimezone(timezone(timedelta(hours=12))).isoformat()
        _at(entries, noon, datetime=shifted, tcc=1.0, sy=10)
        broken = [
            {"t2m": 99.0}, {"datetime": None, "t2m": 99.0}, {"datetime": "kaputt", "t2m": 99.0},
            {"datetime": "2026-06-15T10:00", "t2m": 99.0},
        ]
        [today] = _days([*broken, *entries])
        assert today.temperature_max == 20.0
        # 22 Uhr in Auckland ist hier Mittag und liegt im Tagesfenster
        assert today.condition == "pouring"

    def test_order_of_the_entries_does_not_matter(self):
        entries = _day() + _day(date(2026, 6, 16))
        assert _days(entries[::-1]) == _days(entries)
        assert [d.day for d in _days(entries[::-1])] == [JUNE_15, date(2026, 6, 16)]


class TestCompleteDays:
    @pytest.mark.parametrize(("last_hour", "complete"), [
        ("2026-06-16T15:00", False),  # 17 Uhr, bisher ausreichend mit Open-Meteo
        ("2026-06-16T20:00", False),  # 22 Uhr
        ("2026-06-16T21:00", True),   # 23 Uhr
    ])
    def test_future_day_must_reach_midnight(self, last_hour, complete):
        entries = _hours(day_start(JUNE_15), _utc(last_hour) + HOUR)
        assert len(_days(entries)) == 1 + complete

    @pytest.mark.parametrize("missing", ["2026-06-15T22:00", "2026-06-16T10:00"])
    def test_future_day_needs_every_hour(self, missing):
        entries = _day() + _day(date(2026, 6, 16))
        assert len(_days(entries)) == 2
        gap = [e for e in entries if e["datetime"] != _utc(missing).isoformat()]
        assert len(gap) == len(entries) - 1
        assert [summary.day for summary in _days(gap)] == [JUNE_15]
        # Weder eine doppelte Stunde noch eine außerhalb des Rasters ersetzt die fehlende
        between = {**gap[-1], "datetime": (_utc(missing) + HOUR / 2).isoformat()}
        assert len(_days([*gap, gap[-1]])) == len(_days([*gap, between])) == 1

    @pytest.mark.parametrize("stamp", ["2026-06-15T10:00:00+00:00", "2026-06-15T12:00:00+02:00"])
    def test_duplicate_hour_counts_once(self, stamp):
        entries = _at(_day(), _utc("2026-06-15T10:00"), rain_acc=0.6)
        [today] = _days([*entries, {"datetime": stamp, "tcc": 0.0, "rain_acc": 0.6}])
        assert (today.precipitation, today.condition) == (0.6, "sunny")

    def test_repeated_local_hour_counts_twice(self):
        """2 Uhr am Tag der Umstellung im Oktober gibt es zweimal, in UTC sind es zwei Stunden."""
        day = date(2026, 10, 25)
        entries = _day(day)
        for stamp in ("2026-10-25T00:00", "2026-10-25T01:00"):
            _at(entries, _utc(stamp), rain_acc=0.6)
        [summary] = _days(entries, now=_utc("2026-10-24T22:30"))
        assert (summary.precipitation, summary.condition) == (1.2, "rainy")

    def test_today_may_have_gaps(self):
        assert len(_days(_day()[:5] + _day()[9:12])) == 1

    @pytest.mark.parametrize(("now", "run", "last"), [
        # Lauf mit 60 Stunden: Übermorgen ist erst ab dem Lauf von 12 Uhr UTC ganz
        ("2026-06-15T13:00", "2026-06-15T09:00", date(2026, 6, 16)),
        ("2026-06-15T16:00", "2026-06-15T12:00", date(2026, 6, 17)),
        ("2027-01-15T13:00", "2027-01-15T09:00", date(2027, 1, 16)),
        ("2027-01-15T16:00", "2027-01-15T12:00", date(2027, 1, 17)),
    ])
    def test_model_runs(self, now, run, last):
        entries = _hours(_utc(run), _utc(run) + 60 * HOUR)
        assert _days(entries, now=_utc(now))[-1].day == last


class TestDayCondition:
    @pytest.mark.parametrize("symbols", [True, False])
    @pytest.mark.parametrize(("rain", "snow", "condition"), [
        (0.0, 1.9, "snowy"),
        (1.0, 0.0, "rainy"),
        (0.996, 0.0, "sunny"),
        (0.0, 0.996, "sunny"),
        (0.6, 0.6, "snowy-rainy"),   # erst zusammen über der Grenze
        (0.9, 0.2, "rainy"),
        (0.2, 0.9, "snowy"),
        (1.4, 0.7, "snowy-rainy"),   # genau ein Drittel
        (1.5, 0.7, "rainy"),
        (1.0, 9.0, "snowy-rainy"),
        (0.9, 9.0, "snowy"),
        (10.0, 0.0, "rainy"),
        (10.004, 0.0, "pouring"),
        (0.0, 12.0, "snowy"),
    ])
    def test_daily_total(self, symbols, rain, snow, condition):
        entries = _at(_day(), _utc("2026-06-15T01:00"), rain_acc=rain, snow_acc=snow)
        assert _condition(entries, symbols) == condition

    def test_ten_tenths_are_one_millimetre(self):
        entries = _day()
        for hour in range(10):
            entries[hour]["rain_acc"] = 0.1
        assert _condition(entries, symbols=False) == "rainy"

    def test_negative_steps_do_not_reduce_the_total(self):
        entries = _day()
        entries[3]["rain_acc"], entries[4]["rain_acc"] = 1.0, -0.5
        [today] = _days(entries)
        assert (today.precipitation, today.condition) == (1.0, "rainy")

    @pytest.mark.parametrize("stamp", ["2026-06-15T21:00", "2026-06-15T01:00"])
    def test_thunderstorm_counts_at_night(self, stamp):
        """23 Uhr und 3 Uhr Ortszeit, beide außerhalb des Tagesfensters."""
        entries = _at(_day(rain_acc=1.0), _utc(stamp), sy=27)
        assert _condition(entries) == "lightning-rainy"

    def test_neighbouring_thunderstorm_does_not_count(self):
        entries = _day() + _at(_day(date(2026, 6, 16)), _utc("2026-06-15T22:00"), sy=27)
        assert [d.condition for d in _days(entries)] == ["sunny", "lightning-rainy"]

    def test_invalid_symbol_is_ignored(self):
        entries = _at(_day(), _utc("2026-06-15T10:00"), sy="kaputt")
        assert _condition(entries) == "sunny"

    def test_ensemble_has_no_symbols(self):
        assert _condition(_day(sy=27), symbols=False) == "sunny"

    @pytest.mark.parametrize(("stamp", "condition"), [
        ("2026-06-15T10:00", "rainy"),  # Der Code des Modells zählt auch unter 1 mm
        ("2026-06-15T01:00", "sunny"),  # aber nur am Tag
    ])
    def test_light_precipitation_code(self, stamp, condition):
        assert _condition(_at(_day(), _utc(stamp), sy=8, rain_acc=0.5)) == condition

    def test_cloud_codes_do_not_replace_the_mean_cloud_cover(self):
        assert _condition(_at(_day(), _utc("2026-06-15T10:00"), sy=5)) == "sunny"

    def test_strong_wind(self):
        assert _condition(_day(u10m=12.0, v10m=0.0)) == "windy"


@pytest.mark.parametrize("module", ["daily_forecast", "daily_window", "conditions"])
def test_module_does_not_depend_on_home_assistant(module):
    """Auch nicht über andere Module der Integration, soweit sie importiert werden."""
    folder = Path(daily_forecast.__file__).parent
    seen, open_modules = set(), [module]
    while open_modules:
        name = open_modules.pop()
        if name in seen:
            continue
        seen.add(name)
        for node in ast.walk(ast.parse((folder / f"{name}.py").read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("homeassistant") for a in node.names), name
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("homeassistant"), name
                if node.level:
                    open_modules.append(node.module)
