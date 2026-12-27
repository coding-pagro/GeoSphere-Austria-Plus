"""Tests fuer tools/inca_current (#111) mit nachgestellten Daten, deren Ergebnis bekannt ist."""
from __future__ import annotations

import gzip
import importlib.util
import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import pytest

PATH = Path(__file__).resolve().parents[1] / "tools" / "inca_current" / "evaluate.py"
_spec = importlib.util.spec_from_file_location("inca_current_evaluate", PATH)
assert _spec and _spec.loader
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

STATION = {"id": "1", "name": "Tal", "lat": 48.2, "lon": 15.6, "alt": 200}
T0 = ev.day_start(date(2026, 12, 14))
DAYS = 3
T1 = T0 + DAYS * 1440


def _obs(t: int, **extra: float) -> dict[str, float]:
    return {"TL": (t - T0) / 60, "RF": 80.0, "TP": 1.0, "FF": 2.0, "DD": 350.0, "PRED": 1010.0,
            "GLOW": 100.0, **extra}


def _station(inca_offset: float = 0.0, nwp_offset: float = 5.0, **extra: float) -> dict[str, Any]:
    """Temperatur steigt um 1 Grad pro Stunde: Der INCA-Fehler ist genau das Alter in Stunden."""
    tawes = {t: _obs(t, **extra) for t in range(T0, T1, 10)}
    inca = {t: {"2t": (t - T0) / 60 + inca_offset, "2r": 80.0, "2d": 1.0, "10u": 0.0, "10v": -2.0,
                "msl": 101000.0, "ssrd": 100.0} for t in range(T0, T1, 60)}
    stamps = list(range(T0 - 60, T1 + 60, 60))
    values = {"2t": [(t - T0) / 60 + nwp_offset for t in stamps], "2r": [70.0] * len(stamps),
              "10u": [2.0] * len(stamps), "10v": [0.0] * len(stamps), "msl": [101300.0] * len(stamps)}
    runs = [(t, t + 60, stamps, values) for t in range(T0, T1, 60)]
    return ev.evaluate_station((STATION, inca, tawes, runs, T0, T1))


@pytest.mark.parametrize(("u", "v", "expected"), [(0, -1, 0), (-1, 0, 90), (0, 1, 180), (1, 0, 270)])
def test_wind_blows_from(u: float, v: float, expected: float) -> None:
    assert ev.wind_from(u, v) == pytest.approx(expected)


def test_wind_calm_and_circular_difference() -> None:
    assert ev.wind_from(0, 0) is None
    assert ev.circular_diff(355, 5) == -10
    assert ev.circular_diff(5, 355) == 10


def test_convert_units_and_missing_component() -> None:
    assert ev.convert({"msl": 101325.0, "10u": 3.0, "10v": None}) == {"msl": 1013.25}
    assert ev.convert({"10u": 3.0, "10v": 4.0})["speed"] == 5


def test_direction_needs_measured_wind() -> None:
    assert ev.error("dir", {"dir": 10.0}, {"DD": 350.0, "FF": 0.9}) is None
    assert ev.error("dir", {"dir": 10.0}, {"DD": 350.0, "FF": 1.0}) == 20


def test_solar_noon_and_sign_of_hour_angle() -> None:
    noon = ev.minutes("2026-12-21T10:56+00:00")  # 15,6 Grad O, Zeitgleichung rund +2 min
    elevation, hour_angle = ev.solar(48.2, 15.6, noon)
    assert elevation == pytest.approx(90 - 48.2 - 23.44, abs=0.2)
    assert abs(hour_angle) < 1
    assert ev.solar(48.2, 15.6, noon - 120)[1] < 0
    assert ev.solar(48.2, 15.6, noon + 720)[0] < 0


def test_window_mean_is_half_open_and_needs_every_value() -> None:
    tawes = {t: {"TL": float(t)} for t in range(-60, 61, 10)}
    assert ev.window_mean(tawes, "2t", -60, 0) == -25  # -50 .. 0, ohne -60
    del tawes[-20]
    assert ev.window_mean(tawes, "2t", -60, 0) is None


def test_window_mean_of_direction_is_a_vector_mean() -> None:
    tawes = {10: {"DD": 350.0, "FF": 2.0}, 20: {"DD": 10.0, "FF": 2.0}}
    mean = ev.window_mean(tawes, "dir", 0, 20)
    assert abs(ev.circular_diff(mean, 0)) < 1e-6


def test_held_runs_follow_the_hourly_refresh() -> None:
    # alle 20 min ein Lauf, mit Schwankung; danach eine Luecke
    assert ev.held_runs([0, 20, 40, 59, 80, 300]) == [(0, 59), (59, 119), (300, 360)]


def test_nwp_at_uses_first_step_after_t_minus_60() -> None:
    runs = [(100, 160, [60, 120, 180], {"2t": [1.0, 2.0, 3.0]})]
    assert ev.nwp_at(runs, [100], 119) == {"2t": 1.0}
    assert ev.nwp_at(runs, [100], 120) == {"2t": 2.0}  # genau 60 min alt zaehlt nicht mehr
    assert ev.nwp_at(runs, [100], 99) is None
    assert ev.nwp_at(runs, [100], 160) is None


def test_error_grows_with_age_and_pairs_with_nwp() -> None:
    sums = _station()["sums"]
    for age in (0, 60, 180, 240):
        n, mae, bias = sums["curve", "2t", "all", age]
        assert mae / n == pytest.approx(age / 60)
        assert bias / n == pytest.approx(-age / 60)
    days = [v for k, v in sums.items() if k[:-1] == ("pair", "2t", "op", "all")]
    p = ev.paired(days)
    assert p["days"] == DAYS
    assert p["inca"] == pytest.approx(70 / 60, abs=0.02)
    assert p["nwp"] == pytest.approx(4.5, abs=0.1)  # +5 Grad, Schritt im Mittel 25 min alt
    assert ev.verdict(p)


def test_stamping_finds_the_shifted_value() -> None:
    sums = _station(inca_offset=0.5)["sums"]  # INCA zeigt den Wert von 30 min nach dem Stempel
    mae = {k[2]: v[1] / v[0] for k, v in sums.items() if k[:2] == ("stamp", "2t")}
    assert min(mae, key=lambda n: mae[n]) == "Einzelwert +30"


def test_verdict_needs_the_whole_interval() -> None:
    assert ev.verdict(ev.paired([[10, 1, 5]] * 5))
    assert not ev.verdict(ev.paired([[10, 1, 5], [10, 9, 5], [10, 5, 5]]))


def test_pressure_not_at_sea_level_is_excluded() -> None:
    result = _station(PRED=850.0)
    assert result["pred_excluded"]
    assert ("curve", "msl", "all", 0) not in result["sums"]
    assert ("curve", "2t", "all", 0) in result["sums"]


def test_low_coverage_days_are_excluded_per_quantity() -> None:
    tawes = {t: _obs(t) for t in range(T0, T1, 10)}
    for t in range(T0, T0 + 300, 10):
        del tawes[t]["RF"]
    inca = {t: {"2t": 1.0, "2r": 80.0} for t in range(T0, T1, 60)}
    sums = ev.evaluate_station((STATION, inca, tawes, [], T0, T1))["sums"]
    assert sums["coverage", "2r", "excluded"] == [1]
    assert sums["coverage", "2t", "excluded"] == [0]


def test_grid_convergence_changes_sign_at_the_central_meridian() -> None:
    assert ev.grid_convergence(40 / 3) == 0
    assert ev.grid_convergence(16.84) == pytest.approx(3.5067 * math.sin(math.radians(47.5)), abs=0.01)
    assert ev.grid_convergence(10) < 0


def test_load_nwp_skips_runs_without_nwp(tmp_path: Path) -> None:
    folder = tmp_path / "2026" / "12" / "14"
    folder.mkdir(parents=True)
    nwp = {"times": ["2026-12-14T06:00+00:00"], "values": {"1": {"2t": [1.5]}}}
    for name, content in (("0613", nwp), ("0633", nwp), ("0713", None)):
        run = {"fetched_at": f"2026-12-14T{name[:2]}:{name[2:]}:20+00:00", "nwp": content}
        with gzip.open(folder / f"run_{name}.json.gz", "wt") as fh:
            json.dump(run, fh)
    runs, used = ev.load_nwp(tmp_path, date(2026, 12, 14), date(2026, 12, 15))
    assert used == 1
    start = ev.minutes("2026-12-14T06:13+00:00")
    assert [r[:2] for r in runs["1"]] == [(start, start + 60)]
    assert ev.load_nwp(tmp_path, date(2026, 12, 15), date(2026, 12, 16)) == ({}, 0)


def test_report_applies_the_rules() -> None:
    result = _station()
    text = ev.report(ev.merge([result]), {"1": result}, [STATION], date(2026, 12, 14),
                     date(2026, 12, 17), 72)
    assert "**Limit von 180 min hält.**" in text
    for line in ("| Temperatur | an |", "| Taupunkt | an |", "| Windrichtung | an |",
                 "| Strahlung | aus (festgelegt) |"):
        assert line in text
    worse = _station(nwp_offset=0.4)
    text = ev.report(ev.merge([worse]), {"1": worse}, [STATION], date(2026, 12, 14),
                     date(2026, 12, 17), 72)
    assert "| Temperatur | aus |" in text
    assert "| Taupunkt | aus |" in text  # braucht Temperatur und Feuchte
    assert "**Limit von 180 min hält nicht.**" in text
