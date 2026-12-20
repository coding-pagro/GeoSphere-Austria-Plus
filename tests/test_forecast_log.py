"""Tests fuer tools/forecast_log: Dateiversion 6 schreiben und auswerten (#112).

Verspaetete, verteilt veroeffentlichte und korrigierte INCA-Stunden kommen in den gesammelten
Daten selten oder noch gar nicht vor; hier werden sie nachgestellt.
"""
from __future__ import annotations

import gzip
import importlib.util
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

TOOL_DIR = Path(__file__).resolve().parents[1] / "tools" / "forecast_log"
T0 = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
STATIONS = [
    {"id": "1", "name": "Tal", "lat": 48.2, "lon": 15.6, "alt": 200},
    {"id": "2", "name": "Berg", "lat": 47.1, "lon": 12.6, "alt": 2000},
]
V2 = "inca-v2-1h-1km"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"forecast_log_{name}", TOOL_DIR / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


analyze = _load("analyze")
logger = _load("forecast_log")


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M+00:00")


def _inca(fetched: datetime, hours: list[datetime], values: dict[str, dict[str, list[Any]]]) -> dict[str, Any]:
    return {"model": V2, "_fetched": fetched, "_times": hours, "values": values}


def _h(k: int) -> datetime:
    return T0 + timedelta(hours=k)


def _m(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------

def _fake_fetch(fail: str | None = None) -> Any:
    urls: list[str] = []

    def fetch(url: str, tries: int = 4, deadline: float = 0.0) -> dict[str, Any]:
        urls.append(url)
        if fail and fail in url:
            raise TimeoutError("boom")
        if url.endswith("/metadata"):
            return {"end_time": _iso(T0)}
        query = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))
        params = query["parameters"].split("%2C")
        props = {"parameters": {p: {"data": [1.0, 2.0]} for p in params}}
        return {
            "timestamps": [_iso(T0), _iso(_h(1))], "reference_time": _iso(T0),
            "features": [{"properties": {**props, "station": s["id"]}} for s in STATIONS],
        }

    fetch.urls = urls  # type: ignore[attr-defined]
    return fetch


def _collect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: str | None = None) -> tuple[dict[str, Any], list[str]]:
    fetch = _fake_fetch(fail)
    monkeypatch.setattr(logger, "fetch", fetch)
    monkeypatch.setattr(logger.time, "sleep", lambda _s: None)
    stations = tmp_path / "in.json"
    stations.write_text(json.dumps(STATIONS), "utf-8")
    assert logger.collect(tmp_path / "data", stations) == 0
    (path,) = (tmp_path / "data").rglob("run_*.json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh), fetch.urls


def test_collect_writes_version_6(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, urls = _collect(tmp_path, monkeypatch)
    assert run["version"] == 6
    assert run["errors"] == []
    assert len(urls) == 6
    assert set(run["inca"]["values"]["1"]) == {"2t", "2r", "2d", "10u", "10v", "msl", "ssrd", "tp"}
    assert {"2t", "tp", "sf", "sy", "2r", "10u", "10v", "msl", "ssrd"} == set(run["nwp"]["values"]["1"])
    assert "2t_p50" in run["ensemble"]["values"]["2"]
    assert run["inca_meta"]["end_time"] == _iso(T0)
    assert run["inca"]["fetched_at"] and run["inca_meta"]["fetched_at"]

    runs, _ = analyze.load(tmp_path / "data")
    assert runs[0]["inca_meta"]["_end"] == T0


def test_metadata_without_end_time_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logger, "fetch", lambda _url, _tries=4, _deadline=0.0: {"end_time": None})
    with pytest.raises(ValueError, match="end_time"):
        logger.fetch_inca_meta()


@pytest.mark.parametrize(("fail", "key"), [("/metadata", "inca_meta"), ("ensemble", "ensemble")])
def test_failed_extra_request_keeps_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: str, key: str
) -> None:
    run, _ = _collect(tmp_path, monkeypatch, fail)
    assert run[key] is None
    assert len(run["errors"]) == 1
    assert all(run[k] for k in ("nowcast", "nwp", "obs", "inca"))


class _Clock:
    """Ersetzt ``time`` im Logger: Schlafen und haengende Abfragen stellen nur die Uhr vor."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _hang(monkeypatch: pytest.MonkeyPatch, hangs: Any) -> tuple[_Clock, list[tuple[str, float]]]:
    clock, calls = _Clock(), []
    answer = _fake_fetch()

    def urlopen(req: Any, timeout: float) -> Any:
        calls.append((req.full_url, timeout))
        if hangs(req.full_url):
            clock.now += timeout
            raise TimeoutError("The read operation timed out")
        return io.BytesIO(json.dumps(answer(req.full_url)).encode())

    monkeypatch.setattr(logger, "time", clock)
    monkeypatch.setattr(logger.urllib.request, "urlopen", urlopen)
    return clock, calls


def _collect_with_clock(tmp_path: Path) -> tuple[int, list[Path]]:
    stations = tmp_path / "in.json"
    stations.write_text(json.dumps(STATIONS), "utf-8")
    code = logger.collect(tmp_path / "data", stations)
    return code, list((tmp_path / "data").rglob("run_*.json.gz"))


def test_hanging_api_stays_within_the_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock, calls = _hang(monkeypatch, lambda _url: True)
    code, files = _collect_with_clock(tmp_path)
    assert code == 1 and len(files) == 1
    assert clock.now - 1000 <= logger.BUDGET_S
    # Jede der 6 Abfragen bekommt mindestens einen Versuch mit vollem Zeitlimit.
    assert len({url for url, timeout in calls if timeout == logger.TIMEOUT_S}) == 6


def test_three_hanging_requests_keep_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # So gingen am 14., 16. und 20.12.2026 ganze Laeufe am Zeitlimit des Workflows verloren.
    clock, _ = _hang(monkeypatch, lambda url: any(x in url for x in ("nowcast", "nwp", "tawes")))
    code, (path,) = _collect_with_clock(tmp_path)
    run = json.loads(gzip.decompress(path.read_bytes()))
    assert code == 0 and len(run["errors"]) == 3
    assert run["ensemble"] and run["inca"] and run["inca_meta"]
    assert clock.now - 1000 <= logger.BUDGET_S


def test_single_hanging_request_keeps_all_tries(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, calls = _hang(monkeypatch, lambda _url: True)
    with pytest.raises(TimeoutError):
        logger.fetch("https://example.test/x?parameters=a", deadline=clock.now + 535)
    assert len(calls) == 4


def test_client_error_is_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def urlopen(req: Any, timeout: float) -> Any:
        calls.append(timeout)
        raise logger.urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, None)

    monkeypatch.setattr(logger.urllib.request, "urlopen", urlopen)
    with pytest.raises(logger.urllib.error.HTTPError):
        logger.fetch("https://example.test/x")
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Auswertung
# ---------------------------------------------------------------------------

def test_load_accepts_version_4_without_inca_fetch_time(tmp_path: Path) -> None:
    run = {
        "version": 4, "fetched_at": "2026-12-08T10:13:00+00:00", "nowcast": None, "nwp": None, "obs": None,
        "inca": {"model": "inca-v1-1h-1km", "times": [_iso(T0)], "values": {"1": {"RR": [0.0]}}},
    }
    with gzip.open(tmp_path / "run_1013.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(run, fh)
    runs, _ = analyze.load(tmp_path)
    assert runs[0]["inca"]["_fetched"] == runs[0]["_fetched"]


def test_publication_bounds_late_and_missing_hours() -> None:
    snapshots = [
        (_m(40), {_h(0)}),
        (_m(80), {_h(0)}),
        (_m(100), {_h(0), _h(1)}),             # Stunde 1: 20-40 min
        (_m(200), {_h(0), _h(1)}),
        (_m(220), {_h(0), _h(1), _h(3)}),      # Stunde 3: 20-40 min, Stunde 2 fehlt weiter
    ]
    appeared, pending = analyze.publication(snapshots)
    assert appeared == [(_h(1), 20.0, 40.0, 20.0), (_h(3), 20.0, 40.0, 20.0)]
    assert pending == [(_h(2), 100.0)]


def test_publication_lower_bound_is_zero_when_previous_run_was_before_the_hour() -> None:
    appeared, _ = analyze.publication([(_m(50), {_h(0)}), (_m(90), {_h(0), _h(1)})])
    assert appeared == [(_h(1), 0.0, 30.0, 40.0)]


def test_hours_published_in_parts_are_reported(capsys: pytest.CaptureFixture[str]) -> None:
    def run(minute: int, count: int, **series: list[Any]) -> dict[str, Any]:
        hours = [_h(k) for k in range(count)]
        # Station 2 liefert tp nie; das ist keine verteilte Veroeffentlichung.
        return _inca(_m(minute), hours, {"1": series, "2": {"2t": [1.0] * count}})

    incas = [
        run(40, 1, **{"2t": [1.0], "tp": [None]}),                         # Stunde 0: nicht beobachtet
        run(95, 2, **{"2t": [1.0, 1.0], "tp": [0.0, None]}),               # Stunde 1: tp noch null
        run(115, 2, **{"2t": [1.0, 1.0], "tp": [0.0, 0.0]}),
        run(155, 3, **{"2t": [1.0, 1.0, 1.0]}),                            # Stunde 2: tp fehlt ganz
        run(175, 3, **{"2t": [1.0, 1.0, 1.0], "tp": [0.0, 0.0, 0.0]}),
        run(215, 4, **{"2t": [1.0] * 4, "tp": [0.0] * 4}),                 # Stunde 3: gemeinsam
        run(235, 4, **{"2t": [1.0] * 4, "tp": [0.0, 0.0, 0.0, None]}),     # spaeterer Ausfall
    ]
    # Ueber eval_inca: Auch der Lauf ganz ohne tp muss mitzaehlen.
    analyze.eval_inca([{"version": 6, "_fetched": x["_fetched"], "inca": x} for x in incas], STATIONS)
    out = capsys.readouterr().out
    assert "2 von 3 Stunden" in out
    assert "07:00 UTC: zuerst ohne tp (1 Stationen), alle Werte erschienen nach 20 min" in out
    assert "08:00 UTC: zuerst ohne tp (1 Stationen), alle Werte erschienen nach 20 min" in out


def test_changes_per_parameter_survive_null(capsys: pytest.CaptureFixture[str]) -> None:
    incas = [
        _inca(_m(40 + 20 * i), [_h(0)], {"1": {"2t": [t], "tp": [p]}})
        for i, (t, p) in enumerate([(1.0, None), (None, 0.3), (1.5, 0.3), (1.52, 0.2)])
    ]
    analyze._eval_inca_changes(incas, STATIONS, {"2t": ("Grad C", 0.05), "tp": ("mm", 0.005)})
    rows = {tuple(line.split()[:2]): line.split()[2:] for line in capsys.readouterr().out.splitlines()
            if line.startswith(("2t", "tp"))}
    # Stundenwerte, geaendert, Aenderungen, erhoeht, gesenkt, mittl. |d|, max. |d|
    assert rows[("2t", "alle")][:7] == ["1", "1", "1", "1", "0", "0.500", "0.500"]
    assert rows[("tp", "nass")][:7] == ["1", "1", "1", "0", "1", "0.100", "0.100"]
    assert rows[("2t", "alle")][-2:] == ["1", "1"]  # null->Wert, Wert->null
    assert rows[("tp", "nass")][-2:] == ["1", "0"]


def test_hours_without_two_values_do_not_count_as_unchanged(capsys: pytest.CaptureFixture[str]) -> None:
    incas = [
        _inca(_m(40 + 20 * i), [_h(0)], {"1": {"tp": [None]}, "2": {"tp": [value]}})
        for i, value in enumerate([None, None, 0.3])
    ]
    analyze._eval_inca_changes(incas, STATIONS, {"tp": ("mm", 0.005)})
    rows = {line.split()[1]: line.split()[2:] for line in capsys.readouterr().out.splitlines()
            if line.startswith("tp")}
    assert rows["nass"][0] == rows["trocken"][0] == "0"
    assert rows["nass"][-2] == "1"  # das erste Erscheinen bleibt sichtbar


def test_metadata_jump_after_long_standstill_leaves_no_missing_hours() -> None:
    metas = [{"_end": _h(0), "_fetched": _h(0)}, {"_end": _h(0), "_fetched": _h(34)},
             {"_end": _h(35), "_fetched": _h(35)}]
    appeared, pending = analyze.publication(analyze.metadata_snapshots(metas))
    assert pending == []
    assert [t for t, *_ in appeared] == [_h(k) for k in range(1, 36)]


def test_metadata_going_back_publishes_no_hours() -> None:
    metas = [{"_end": _h(end), "_fetched": _m(minute)} for end, minute in ((6, 400), (5, 410), (6, 420), (7, 460))]
    appeared, pending = analyze.publication(analyze.metadata_snapshots(metas))
    assert appeared == [(_h(7), 0.0, 40.0, 40.0)]
    assert pending == []


def test_p90_is_the_smallest_value_covering_90_percent() -> None:
    assert analyze.p90(list(range(10, 101, 10))) == 90
    assert analyze.p90([5]) == 5


def test_inca_runs_are_ordered_by_response_time(capsys: pytest.CaptureFixture[str]) -> None:
    def run(start: int, response: int, value: float) -> dict[str, Any]:
        return {"version": 6, "_fetched": _m(start), "inca": _inca(_m(response), [_h(0)], {"1": {"tp": [value]}})}

    # Der zuerst gestartete Lauf bekam seine Antwort zuletzt.
    analyze.eval_inca([run(30, 40, 0.5), run(35, 36, 0.2)], STATIONS)
    (row,) = [x.split() for x in capsys.readouterr().out.splitlines() if x.startswith("tp") and "nass" in x]
    assert row[5:7] == ["1", "0"]  # erhoeht, nicht gesenkt


def test_load_skips_only_broken_parts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def write(name: str, data: bytes) -> None:
        (tmp_path / name).write_bytes(data)

    times = [_iso(T0), _iso(_h(1))]
    good = {"model": V2, "times": times, "values": {"1": {"2t": [1.0, 2.0], "tp": [0.1], "2r": [0.1, "unknown"]}}}
    run = {"version": 6, "fetched_at": _iso(_m(73)), "inca": good,
           "nwp": {"times": ["kaputt"], "values": {}}, "nowcast": {"times": [_iso(T0)] * 2, "values": {}},
           "inca_meta": {"model": V2, "end_time": "unknown", "fetched_at": _iso(_m(73))}}
    write("run_0713.json.gz", gzip.compress(json.dumps(run).encode()))
    write("run_0733.json.gz", gzip.compress(b'{"x": "' + b"a" * 5000 + b'"}')[:-12])
    write("run_0753.json.gz", gzip.compress(b'{"version": 6}'))
    late = {"version": 6, "fetched_at": _iso(_m(133)), "inca": {**good, "fetched_at": "kaputt"}}
    write("run_0813.json.gz", gzip.compress(json.dumps(late).encode()))
    (loaded, without_inca), _ = analyze.load(tmp_path)
    assert loaded["nwp"] is None and loaded["nowcast"] is None and loaded["inca_meta"] is None
    assert loaded["inca"]["values"]["1"] == {"2t": [1.0, 2.0]}
    assert without_inca["inca"] is None
    # je 2 Reihen in beiden Laeufen, nwp, nowcast, inca_meta, inca.fetched_at, 2 Dateien
    assert capsys.readouterr().err.count("WARNUNG") == 10


def test_change_from_version_5_to_6_is_not_a_late_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "stations.json").write_text(json.dumps(STATIONS), "utf-8")
    hours = [_iso(_h(0)), _iso(_h(1))]
    for minute, version, params in ((93, 5, ["tp"]), (113, 5, ["tp"]), (133, 6, ["tp", "2t"]), (153, 6, ["tp", "2t"])):
        inca = {"model": V2, "times": hours, "values": {"1": {p: [1.0, 1.0] for p in params}}}
        data = {"version": version, "fetched_at": _m(minute).isoformat(), "inca": inca}
        (tmp_path / f"run_{minute}.json.gz").write_bytes(gzip.compress(json.dumps(data).encode()))
    monkeypatch.setattr("sys.argv", ["analyze.py", "--data-dir", str(tmp_path)])
    assert analyze.main() == 0
    out = capsys.readouterr().out
    assert "Verspaetete oder fehlende Stunden" not in out
    assert "Nicht gemeinsam veroeffentlicht: 0 von 0 Stunden" in out


def test_metadata_lead_and_lag(capsys: pytest.CaptureFixture[str]) -> None:
    def run(end: int, *values: float | None) -> dict[str, Any]:
        return {"inca": _inca(_m(95), [_h(k) for k in range(len(values))], {"1": {"2t": list(values)}}),
                "inca_meta": {"model": V2, "_end": _h(end), "_fetched": _m(95)}}

    analyze._eval_inca_metadata(
        [run(1, 1.0, 2.0), run(3, 1.0, 2.0), run(0, 1.0, None), run(1, 1.0, None), run(1, None, None), run(1)],
        V2, {"2t": ("Grad C", 0.05)})
    stamps, values = [x.strip() for x in capsys.readouterr().out.splitlines()[1:]]
    assert stamps == ("neuester Zeitstempel: gleich 3, Metadaten voraus 1 (max. 2 h), "
                      "Metadaten hinterher 1 (max. 1 h), keine Stunde 1")
    assert values == ("neueste Stunde mit Werten: gleich 2, Metadaten voraus 2 (max. 2 h), "
                      "Metadaten hinterher 0 (max. 0 h), keine Stunde 2")


def test_eval_inca_reports_outages_late_missing_and_excluded_hours(capsys: pytest.CaptureFixture[str]) -> None:
    def run(minute: int, last: int | None, value: float = 1.0) -> dict[str, Any]:
        out: dict[str, Any] = {"version": 6, "_fetched": _m(minute), "inca": None, "inca_meta": None}
        if last is not None:
            hours = [_h(k) for k in range(last + 1) if k != 5]  # Stunde 5 erscheint nie
            # Antwort 5 min nach dem Start des Laufs: zaehlt fuer die Verzoegerung
            out["inca"] = _inca(_m(minute + 5), hours, {"1": {"tp": [value] * len(hours)}})
            out["inca_meta"] = {"model": V2, "_end": _h(last), "_fetched": _m(minute + 5)}
        return out

    runs = [
        run(40, 0), run(80, 0), run(100, 1),           # Stunde 1: 25-45 min
        run(180, 1), run(190, 1), run(210, 2),         # Stunde 2: 75-95 min, verspaetet
        run(230, None), run(250, None),                # Ausfall
        run(270, 4),                                   # Stunden 3 und 4: Abstand zu gross
        run(360, 4), run(380, 4), run(395, 6, 0.5), run(415, 6, 0.5),
    ]
    analyze.eval_inca(runs, STATIONS)
    out = capsys.readouterr().out
    assert "Zeitreihe: 2 von 13 Laeufen" in out
    assert "Metadaten: 2 von 13 Laeufen" in out
    assert "2026-12-14 09:50 bis 2026-12-14 10:10 UTC: 2 Laeufe" in out

    def row(name: str) -> list[str]:
        return next(x for x in out.splitlines() if x.startswith(name + " ")).replace("|", " ").split()[1:]

    # n, Untergrenze Median, Obergrenze Median/P90/Max, verspaetet, fehlend, Abstand zu gross
    assert row("tp") == ["3", "25", "45", "95", "95", "1", "1", "2"]
    # end_time nennt nur die neueste Stunde, Stunde 5 gilt dort mit Stunde 6 als erschienen.
    assert row("end_time")[5:] == ["2", "0", "2"]
    assert "08:00 UTC: 75-95 min (tp, end_time)" in out
    assert "11:00 UTC: fehlte nach 120 min noch (tp)" in out
    assert "in 1 von 10 aufeinanderfolgenden Laeufen gesunken, groesster Rueckgang 2.00 mm" in out


def test_first_step_uses_the_shown_step_and_pairs_models(capsys: pytest.CaptureFixture[str]) -> None:
    fetched = _m(13)
    obs = {"1": {"TL": {_m(10 * k): 0.0 for k in range(1, 9)}}}

    def fc(param: str, first: float, second: float) -> dict[str, Any]:
        return {"_times": [_h(0), _h(1), _h(2)], "values": {"1": {param: [first, second, 9.0]}}}

    runs = [
        {"_fetched": fetched, "nowcast": fc("t2m", 1.0, 1.0), "nwp": fc("2t", 2.0, -4.0),
         "ensemble": fc("2t_p50", 3.0, 3.0)},
        {"_fetched": fetched, "nowcast": None, "nwp": fc("2t", 2.0, -4.0)},
    ]
    analyze.eval_first_step(runs, obs, STATIONS)
    single, paired = capsys.readouterr().out.split("nur gemeinsame Faelle")

    def row(block: str, model: str) -> list[str]:
        line = next(x for x in block.splitlines() if x.startswith(model) and "alle" in x)
        return line.replace("|", " ").split()[2:5]

    # :20 bis :50 zeigt den ersten Schritt, ab 07:00 (Schritt > t - 60 min) den zweiten.
    assert row(single, "nwp") == ["12", "2.67", "+0.00"]
    assert row(paired, "nwp") == ["6", "2.67", "+0.00"]
    assert row(paired, "ensemble") == ["6", "3.00", "+3.00"]


def test_precipitation_skips_models_without_parameter(capsys: pytest.CaptureFixture[str]) -> None:
    runs = [{"_fetched": T0, "ensemble": {"_times": [_h(2)], "values": {"1": {"2t_p50": [1.0]}}}}]
    obs = {"1": {"RR": {_h(2) - timedelta(minutes=10 * k): 0.1 for k in range(6)}}}
    analyze.eval_precip(runs, obs, STATIONS)
    assert "noch keine passenden Daten" in capsys.readouterr().out
