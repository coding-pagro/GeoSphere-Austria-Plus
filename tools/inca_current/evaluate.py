#!/usr/bin/env python3
"""INCA v2 als aktueller Wert: alle Parameter gegen TAWES und gegen NWP (Issue #111).

    python tools/inca_current/evaluate.py --data-dir <forecast-data> --cache-dir <ordner> \\
        --start 2026-10-01 --end 2026-12-27 --out tools/inca_current/ergebnisse.md

INCA (``inca-v2-1h-1km``) und TAWES (``tawes-v1-10min``) kommen aus den oeffentlichen Archiven und
werden im Cache-Ordner abgelegt. Die NWP-Vergleichswerte kommen aus dem Forecast-Log (Branch
``forecast-data``), weil sich Prognosen nicht rueckwirkend abrufen lassen. ``--end`` ist
ausschliesslich. Methode und Entscheidungsregeln stehen in README.md. Nur Standardbibliothek.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import json
import math
import random
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

VERSION = 1
API = "https://dataset.api.hub.geosphere.at/v1"
INCA_KEYS = ("2t", "2r", "2d", "10u", "10v", "msl", "ssrd")
TAWES_KEYS = ("TL", "RF", "TP", "FF", "DD", "PRED", "GLOW")
CHUNK_DAYS = 10

# Groesse -> (Bezeichnung, Einheit, TAWES-Parameter)
QUANTITIES = {
    "2t": ("Temperatur", "°C", "TL"),
    "2r": ("Feuchte", "%-Pkt.", "RF"),
    "2d": ("Taupunkt", "°C", "TP"),
    "speed": ("Windgeschwindigkeit", "m/s", "FF"),
    "dir": ("Windrichtung", "°", "DD"),
    "msl": ("Druck (Meereshöhe)", "hPa", "PRED"),
    "ssrd": ("Strahlung", "W/m²", "GLOW"),
}
NWP_QUANTITIES = ("2t", "2r", "speed", "dir", "msl")

AGES = range(0, 241, 10)
OPERATING = range(30, 111, 10)    # Alter im Normalbetrieb (28-113 min)
BRIDGING = range(150, 181, 10)    # Pruefung der 180-min-Grenze
MIN_COVERAGE = 0.8
MIN_FF = 1.0                      # Windrichtung nur ab dieser gemessenen Geschwindigkeit
NEAR_CALM = 0.5
PRED_MIN_HPA = 950.0              # darunter ist PRED kein Druck auf Meereshoehe
HOLD_MIN = 60                     # FORECAST_UPDATE_INTERVAL
REFRESH_TOLERANCE_MIN = 5         # Laeufe kommen nicht sekundengenau alle 20 min
BOOTSTRAP = 2000
LOWLAND_M = 600


# --- Zeit und Umrechnung ----------------------------------------------------------------------

def minutes(stamp: str) -> int:
    t = datetime.fromisoformat(stamp)
    return int((t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()) // 60


def day_start(d: date) -> int:
    return minutes(d.isoformat())


def solar(lat: float, lon: float, t: int) -> tuple[float, float]:
    """Sonnenhoehe in Grad und Stundenwinkel (negativ = vormittags), NOAA-Naeherung."""
    dt = datetime.fromtimestamp(t * 60, timezone.utc)
    hour = dt.hour + dt.minute / 60
    g = 2 * math.pi / 365 * (dt.timetuple().tm_yday - 1 + (hour - 12) / 24)
    eq = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                   - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    dec = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
           + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    ha = (hour * 60 + eq + 4 * lon) / 4 - 180
    sin_el = (math.sin(math.radians(lat)) * math.sin(dec)
              + math.cos(math.radians(lat)) * math.cos(dec) * math.cos(math.radians(ha)))
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_el)))), ha


def wind_from(u: float, v: float) -> float | None:
    """Richtung, aus der der Wind weht (0-360 Grad), None bei Windstille."""
    return None if u == 0 and v == 0 else (math.degrees(math.atan2(u, v)) + 180) % 360


def circular_diff(a: float, b: float) -> float:
    return (a - b + 180) % 360 - 180


def convert(raw: dict[str, float | None]) -> dict[str, float]:
    """Modellwerte (INCA oder NWP) in die Groessen und Einheiten des Vergleichs; fehlende entfallen."""
    out = {k: v for k in ("2t", "2r", "2d", "ssrd") if (v := raw.get(k)) is not None}
    if (msl := raw.get("msl")) is not None:
        out["msl"] = msl / 100
    u, v = raw.get("10u"), raw.get("10v")
    if u is not None and v is not None:
        out["speed"] = math.hypot(u, v)
        if (direction := wind_from(u, v)) is not None:
            out["dir"] = direction
    return out


def error(q: str, model: dict[str, float], obs: dict[str, float]) -> float | None:
    """Modell minus Messung; Windrichtung nur bei gemessenem Wind ab MIN_FF."""
    param = QUANTITIES[q][2]
    if q not in model or param not in obs:
        return None
    if q == "dir":
        if obs.get("FF", 0.0) < MIN_FF:
            return None
        return circular_diff(model[q], obs[param])
    return model[q] - obs[param]


# --- Daten holen ------------------------------------------------------------------------------

def fetch(url: str, path: Path) -> Any:
    if not path.exists():
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=120) as resp:
                    body = resp.read()
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(15 * 2 ** attempt)
        json.loads(body)  # nur vollstaendige Antworten in den Cache
        path.write_bytes(body)
        time.sleep(1)     # API-Limit: 5/s, 240/h
    return json.loads(path.read_text(encoding="utf-8"))


def load_archive(stations: list[dict], start: date, end: date, cache: Path) -> tuple[dict, dict]:
    """INCA und TAWES je Station: {Station: {Minute: {Parameter: Wert}}}. Fehlwerte entfallen."""
    cache.mkdir(parents=True, exist_ok=True)
    inca: dict[str, dict[int, dict[str, float]]] = {s["id"]: {} for s in stations}
    tawes: dict[str, dict[int, dict[str, float]]] = {s["id"]: {} for s in stations}
    tag = f"{len(stations)}st"
    d = start
    while d < end:
        last = min(d + timedelta(days=CHUNK_DAYS), end) - timedelta(days=1)
        span = f"{d:%Y%m%d}-{last:%Y%m%d}_{tag}.json"
        common = {"output_format": "geojson", "start": f"{d}T00:00"}
        query = [*common.items(), ("end", f"{last}T23:00"), ("parameters", ",".join(INCA_KEYS))]
        query += [("lat_lon", f"{s['lat']},{s['lon']}") for s in stations]
        data = fetch(f"{API}/timeseries/historical/inca-v2-1h-1km?{urllib.parse.urlencode(query)}",
                     cache / f"inca_{span}")
        if len(data["features"]) != len(stations):
            raise ValueError("INCA: Zahl der Punkte passt nicht zur Stationsliste")
        for station, feature in zip(stations, data["features"]):
            store(inca[station["id"]], data["timestamps"], feature)
        query = [*common.items(), ("end", f"{last}T23:50"), ("parameters", ",".join(TAWES_KEYS)),
                 ("station_ids", ",".join(s["id"] for s in stations))]
        data = fetch(f"{API}/station/historical/tawes-v1-10min?{urllib.parse.urlencode(query)}",
                     cache / f"tawes_{span}")
        for feature in data["features"]:
            store(tawes[str(feature["properties"]["station"])], data["timestamps"], feature)
        d = last + timedelta(days=1)
    return inca, tawes


def store(target: dict[int, dict[str, float]], stamps: list[str], feature: dict) -> None:
    times = [minutes(s) for s in stamps]
    for param, series in feature["properties"]["parameters"].items():
        for t, value in zip(times, series["data"]):
            if value is not None:
                target.setdefault(t, {})[param] = value


def held_runs(run_times: list[int]) -> list[tuple[int, int]]:
    """Laeufe, die die Integration verwenden wuerde: abrufen, HOLD_MIN halten, dann neu abrufen.

    Liefert (Abrufzeit, Ende der Gueltigkeit).
    """
    chosen: list[int] = []
    for t in sorted(run_times):
        if not chosen or t - chosen[-1] >= HOLD_MIN - REFRESH_TOLERANCE_MIN:
            chosen.append(t)
    return [(t, min([t + HOLD_MIN, *chosen[i + 1:i + 2]])) for i, t in enumerate(chosen)]


def load_nwp(data_dir: Path, start: date, end: date) -> tuple[dict, int]:
    """Gehaltene NWP-Laeufe je Station: {Station: [(ab, bis, Zeitstempel, Werte)]}."""
    files: dict[int, Path] = {}
    for path in data_dir.glob("20??/??/??/run_????.json.gz"):
        y, m, d = path.parts[-4:-1]
        t = minutes(f"{y}-{m}-{d}T{path.name[4:6]}:{path.name[6:8]}")
        if day_start(start) <= t < day_start(end):
            files[t] = path
    out: dict[str, list] = defaultdict(list)
    used = 0
    for t, until in held_runs(list(files)):
        with gzip.open(files[t], "rt", encoding="utf-8") as fh:
            run = json.load(fh)
        nwp = run.get("nwp")
        if not nwp:
            continue
        used += 1
        fetched = minutes(run["fetched_at"])
        stamps = [minutes(s) for s in nwp["times"]]
        for sid, values in nwp["values"].items():
            out[sid].append((fetched, max(until, fetched), stamps, values))
    return dict(out), used


def nwp_at(runs: list, starts: list[int], t: int) -> dict[str, float] | None:
    """Was die Wetterkarte ohne Station zeigt: erster Schritt nach t - 60 min, ohne Interpolation."""
    i = bisect.bisect_right(starts, t) - 1
    if i < 0 or t >= runs[i][1]:
        return None
    _, _, stamps, values = runs[i]
    for j, stamp in enumerate(stamps):
        if stamp > t - 60:
            return convert({p: series[j] for p, series in values.items()})
    return None


# --- Auswertung je Station --------------------------------------------------------------------

def window_mean(tawes: dict, q: str, lo: int, hi: int) -> float | None:
    """Mittel der 10-min-Werte im halboffenen Fenster (lo, hi]; None, wenn einer fehlt."""
    param = QUANTITIES[q][2]
    values, us, vs = [], [], []
    for t in range(lo + 10, hi + 1, 10):
        obs = tawes.get(t, {})
        if param not in obs or (q == "dir" and "FF" not in obs):
            return None
        values.append(obs[param])
        if q == "dir":
            angle = math.radians(obs["DD"])
            us.append(-obs["FF"] * math.sin(angle))
            vs.append(-obs["FF"] * math.cos(angle))
    if q != "dir":
        return sum(values) / len(values)
    u, v = sum(us) / len(us), sum(vs) / len(vs)
    return wind_from(u, v) if math.hypot(u, v) >= MIN_FF else None


def stamping_windows() -> dict[str, tuple[int, int]]:
    """Name -> Fenster (von, bis] relativ zum INCA-Stempel in Minuten."""
    out = {f"Einzelwert {o:+d}": (o - 10, o) for o in range(-60, 61, 10)}
    for n in range(20, 61, 10):
        out[f"rückwärts {n}"] = (-n, 0)
        out[f"vorwärts {n}"] = (0, n)
        if n % 20 == 0:
            out[f"zentriert {n}"] = (-n // 2, n // 2)
    return out


def evaluate_station(args: tuple) -> dict[str, Any]:
    """Alle Summen einer Station. Schluessel sind so gewaehlt, dass sich Stationen addieren lassen."""
    station, inca_raw, tawes, runs, t0, t1 = args
    inca = {t: convert(raw) for t, raw in inca_raw.items()}
    starts = [r[0] for r in runs]
    sums: dict[tuple, list[float]] = {}
    errors: dict[tuple, list[float]] = defaultdict(list)

    def add(key: tuple, *values: float) -> None:
        acc = sums.setdefault(key, [0.0] * (len(values) + 1))
        acc[0] += 1
        for i, value in enumerate(values, 1):
            acc[i] += value

    # Druck: nur Stationen, deren PRED wirklich auf Meereshoehe bezogen ist. Das Kriterium sieht
    # nur die Messung, nicht den Fehler der Modelle.
    pred = sorted(o["PRED"] for o in tawes.values() if "PRED" in o)
    pred_median = pred[len(pred) // 2] if pred else None
    skip = {"msl"} if pred_median is not None and pred_median < PRED_MIN_HPA else set()

    # Abdeckung je Tag und Groesse
    n_inca: dict[tuple, int] = defaultdict(int)
    n_obs: dict[tuple, int] = defaultdict(int)
    for t, values in inca.items():
        for q in values:
            n_inca[(t - t0) // 1440, q] += 1
    for t, obs in tawes.items():
        for q, (_, _, param) in QUANTITIES.items():
            if param in obs:
                n_obs[(t - t0) // 1440, q] += 1
    days = range((t1 - t0) // 1440)
    ok = {(d, q) for d in days for q in QUANTITIES if q not in skip
          and n_inca[d, q] >= MIN_COVERAGE * 24 and n_obs[d, q] >= MIN_COVERAGE * 144}
    for q in QUANTITIES:
        good = sum((d, q) in ok for d in days)
        if good:
            sums["coverage", q, "used"] = [good]
            sums["stations", q] = [1]
            sums["coverage", q, "excluded"] = [len(days) - good]

    sun = {t: solar(station["lat"], station["lon"], t) for t in range(t0, t1, 10)}
    band = "low" if station["alt"] < LOWLAND_M else "high"

    # 1. Stempelung
    windows = stamping_windows()
    for t, values in inca.items():
        day = (t - t0) // 1440
        for q in values:
            if (day, q) not in ok or (q == "ssrd" and sun[t][0] <= 0):
                continue
            means = {name: window_mean(tawes, q, t + lo, t + hi) for name, (lo, hi) in windows.items()}
            if any(m is None for m in means.values()):
                continue  # gleiche Stunden fuer alle Fenster
            for name, mean in means.items():
                assert mean is not None
                diff = circular_diff(values[q], mean) if q == "dir" else values[q] - mean
                add(("stamp", q, name), abs(diff), diff)
                if q == "ssrd":
                    add(("ssrd_half", name, "vor" if sun[t][1] < 0 else "nach"), diff)

    # 2./3./4./6. Fehler ueber dem Alter, gepaart mit NWP
    for t, obs in tawes.items():
        day, minute = (t - t0) // 1440, t % 60
        if not t0 <= t < t1:
            continue
        light = "day" if sun[t][0] > 0 else "night"
        nwp = nwp_at(runs, starts, t) if runs else None
        nwp_err = {q: error(q, nwp, obs) for q in NWP_QUANTITIES} if nwp else {}
        for age in range(minute, 241, 60):
            model = inca.get(t - age)
            if not model:
                continue
            for q in QUANTITIES:
                if (day, q) not in ok or (q == "ssrd" and light == "night"):
                    continue
                err = error(q, model, obs)
                if err is None:
                    continue
                for part in ("all", light):
                    add(("curve", q, part, age), abs(err), err)
                if q == "ssrd":
                    add(("ssrd_obs", age), obs["GLOW"])
                if age in OPERATING:
                    errors[q, light].append(err)
                    if q == "msl":
                        alt = station["alt"]
                        add(("msl_band", "<500 m" if alt < 500 else "500-1000 m" if alt <= 1000 else ">1000 m"),
                            abs(err), err)
                    if q == "dir":
                        if model["speed"] >= NEAR_CALM:
                            errors["dir_moving", "all"].append(err)
                        else:
                            add(("dir_calm",), 1)
                if (base := nwp_err.get(q)) is None:
                    continue
                pair = (abs(err), abs(base), err, base)
                if q == "2t":
                    for part in ("all", light):
                        add(("pair_age", part, age, day), *pair)
                if age in OPERATING:
                    for part in ("all", light, band):
                        add(("pair", q, "op", part, day), *pair)
                    add(("pair_station", q, station["id"]), *pair)
                elif age in BRIDGING and q == "2t":
                    for part in ("all", light):
                        add(("pair", q, "bridge", part, day), *pair)

    # 1. Windausrichtung: Richtungsfehler zur Stempelzeit bei deutlichem Wind
    for t, values in inca.items():
        obs = tawes.get(t, {})
        if "dir" in values and values["speed"] >= 2 and obs.get("FF", 0) >= 3 and "DD" in obs:
            diff = math.radians(circular_diff(values["dir"], obs["DD"]))
            add(("orient", station["id"]), math.sin(diff), math.cos(diff))

    # 5. Wertebereich, auf den Rohwerten
    extremes: dict[str, tuple[float, float]] = {}
    for key in INCA_KEYS:
        series = [raw[key] for raw in inca_raw.values() if key in raw]
        if series:
            extremes[key] = (min(series), max(series))
            sums["present", key] = [len(series)]
    flags = {
        "2r < 0": lambda r: r.get("2r", 0) < 0,
        "2r > 100": lambda r: r.get("2r", 0) > 100,
        "2r > 105": lambda r: r.get("2r", 0) > 105,
        "2d > 2t": lambda r: "2d" in r and "2t" in r and r["2d"] > r["2t"],
        "ssrd < 0": lambda r: r.get("ssrd", 0) < 0,
        "Wind genau 0": lambda r: r.get("10u") == 0 and r.get("10v") == 0,
        "Wind > 0 und < 0,5 m/s": lambda r: "10u" in r and "10v" in r
        and 0 < math.hypot(r["10u"], r["10v"]) < NEAR_CALM,
    }
    for name, test in flags.items():
        sums["flag", name] = [sum(map(test, inca_raw.values()))]
    sums["hours_expected",] = [(t1 - t0) // 60]
    return {"sums": sums, "errors": dict(errors), "extremes": extremes,
            "pred_excluded": bool(skip), "pred_median": pred_median}


def merge(results: list[dict]) -> dict[str, Any]:
    sums: dict[tuple, list[float]] = {}
    errors: dict[tuple, list[float]] = defaultdict(list)
    extremes: dict[str, tuple[float, float]] = {}
    for r in results:
        for key, values in r["sums"].items():
            old = sums.get(key)
            sums[key] = values if old is None else [a + b for a, b in zip(old, values)]
        for key, values in r["errors"].items():
            errors[key].extend(values)
        for name, (lo, hi) in r["extremes"].items():
            a, b = extremes.get(name, (lo, hi))
            extremes[name] = (min(a, lo), max(b, hi))
    return {"sums": sums, "errors": errors, "extremes": extremes}


# --- Statistik --------------------------------------------------------------------------------

def paired(days: list[list[float]]) -> dict[str, float]:
    """Gepaarte MAE-Differenz INCA - NWP mit 95-%-Intervall (Bootstrap ueber ganze Tage)."""
    def diff(sample: list[list[float]]) -> float:
        return sum(d[1] - d[2] for d in sample) / sum(d[0] for d in sample)

    rng = random.Random(111)
    boot = sorted(diff(rng.choices(days, k=len(days))) for _ in range(BOOTSTRAP))
    n = sum(d[0] for d in days)
    return {"n": n, "days": len(days), "inca": sum(d[1] for d in days) / n,
            "nwp": sum(d[2] for d in days) / n, "diff": diff(days),
            "lo": boot[int(BOOTSTRAP * 0.025)], "hi": boot[int(BOOTSTRAP * 0.975) - 1]}


def verdict(p: dict[str, float]) -> bool:
    """Besser heisst: Das ganze 95-%-Intervall liegt auf der Seite von INCA."""
    return p["hi"] < 0


def quantile(values: list[float], share: float) -> float:
    return values[min(len(values) - 1, int(share * len(values)))]


def regression(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Steigung und ihr Standardfehler."""
    n, mx, my = len(xs), sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    rest = sum((y - my - slope * (x - mx)) ** 2 for x, y in zip(xs, ys))
    return slope, math.sqrt(rest / (n - 2) / sxx)


def grid_convergence(lon: float) -> float:
    """Meridiankonvergenz von EPSG:31287 (Lambert, 46/49 Grad N, Mittelmeridian 13 1/3 Grad O)."""
    a, b = math.radians(46), math.radians(49)
    n = math.log(math.cos(a) / math.cos(b)) / math.log(
        math.tan(math.pi / 4 + b / 2) / math.tan(math.pi / 4 + a / 2))
    return n * (lon - 40 / 3)


# --- Bericht ----------------------------------------------------------------------------------

def num(x: float, digits: int = 2, sign: bool = False) -> str:
    text = f"{x:{'+' if sign else ''}.{digits}f}".replace(".", ",")
    return text.replace("-", "−")


def table(head: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head),
            *("| " + " | ".join(r) + " |" for r in rows), ""]


def report(merged: dict, results: dict[str, dict], stations: list[dict], start: date, end: date,
           runs_used: int) -> str:
    sums, errors, extremes = merged["sums"], merged["errors"], merged["extremes"]
    label = {q: f"{name} ({unit})" for q, (name, unit, _) in QUANTITIES.items()}
    out = ["# INCA v2 als aktueller Wert: Ergebnisse", "",
           "Erzeugt von `evaluate.py`, nicht von Hand ändern. Einordnung: [README.md](README.md).", "",
           f"Zeitraum {start} bis {end - timedelta(days=1)} (UTC), {len(stations)} Stationen, "
           f"{runs_used} gehaltene NWP-Läufe, Skriptversion {VERSION}. Vorläufig bis zur Prüfung im Sommer.", ""]

    out += ["## Abdeckung", ""]
    rows = []
    for q in QUANTITIES:
        used = sums.get(("coverage", q, "used"), [0])[0]
        gone = sums.get(("coverage", q, "excluded"), [0])[0]
        rows.append([label[q], f"{sums.get(('stations', q), [0])[0]:.0f}", f"{used:.0f}", f"{gone:.0f}"])
    out += table(["Größe", "Stationen", "Stationstage", "davon ausgeschlossen (< 80 %)"], rows)
    by_id = {s["id"]: s for s in stations}
    bad = [f"{sid} ({by_id[sid]['alt']:.0f} m, Median {num(r['pred_median'], 0)} hPa)"
           for sid, r in results.items() if r["pred_excluded"]]
    out += [f"Beim Druck ausgeschlossen, weil `PRED` dort kein Meereshöhendruck ist: {', '.join(bad) or 'keine'}.", ""]

    out += ["## 1. Stempelung und Mittelung", "",
            "MAE gegen TAWES, gleiche Stunden für alle Fenster. Minuten relativ zum INCA-Stempel.", ""]
    rows = []
    for q in QUANTITIES:
        cand = {n: v for n in stamping_windows() if (v := sums.get(("stamp", q, n)))}
        if not cand:
            continue
        mae = {n: v[1] / v[0] for n, v in cand.items()}
        best = min(mae, key=lambda n: mae[n])
        rows.append([label[q], best, num(mae[best]), *(num(mae[n]) for n in (
            "Einzelwert +0", "rückwärts 60", "zentriert 60", "vorwärts 60")), f"{cand[best][0]:.0f}"])
    out += table(["Größe", "bestes Fenster", "MAE", "Einzelwert 0", "rückw. 60", "zentr. 60", "vorw. 60", "n"], rows)
    rows = []
    for name in ("Einzelwert +0", "Einzelwert +10", "rückwärts 60", "zentriert 60", "vorwärts 60"):
        pair = [sums.get(("ssrd_half", name, h)) for h in ("vor", "nach")]
        if all(pair):
            rows.append([name, *(num(p[1] / p[0], 1, True) for p in pair if p)])
    out += ["Strahlung, Bias (W/m²). Gegensätzliche Vorzeichen zeigen einen Zeitversatz:", ""]
    out += table(["Fenster", "vormittags", "nachmittags"], rows)
    xs, ys = [], []
    for s in stations:
        o = sums.get(("orient", s["id"]))
        if o and o[0] >= 50:
            xs.append(grid_convergence(s["lon"]))
            ys.append(math.degrees(math.atan2(o[1], o[2])))
    if len(xs) > 2:
        slope, se = regression(xs, ys)
        out += [f"Windausrichtung ({len(xs)} Stationen mit mindestens 50 Stunden, TAWES ≥ 3 m/s, INCA ≥ 2 m/s): "
                f"Median des mittleren Richtungsfehlers {num(sorted(ys)[len(ys) // 2], 1, True)}°, "
                f"Spanne {num(min(ys), 0, True)}° bis {num(max(ys), 0, True)}°. Steigung gegen die "
                f"Meridiankonvergenz ({num(min(xs), 1, True)}° bis {num(max(xs), 1, True)}°): "
                f"{num(slope, 1, True)} ± {num(se, 1)} (Standardfehler). Null hieße Ost/Nord, "
                "Betrag eins hieße Gitterachsen.", ""]

    out += ["## 2. Fehler nach Alter", "", "MAE je Alter in Minuten.", ""]
    show = (0, 30, 60, 90, 110, 120, 150, 180, 210, 240)
    rows = []
    for q in QUANTITIES:
        for part, name in (("all", ""), ("day", ", Tag"), ("night", ", Nacht")):
            c = [sums.get(("curve", q, part, a)) for a in show]
            if (q == "ssrd" and part != "day") or (part != "all" and q not in ("2t", "ssrd")):
                continue
            rows.append([label[q] + name, *(num(v[1] / v[0]) if v else "–" for v in c)])
    out += table(["Größe", *map(str, show)], rows)

    out += ["## 3. Betriebsfehler (Alter 30–110 min)", ""]
    rows = []
    for q in (*QUANTITIES, "dir_moving"):
        parts = {"day": errors.get((q, "day"), []), "night": errors.get((q, "night"), [])}
        parts["all"] = parts["day"] + parts["night"] if q != "dir_moving" else errors.get((q, "all"), [])
        for part, name in (("all", "alle"), ("day", "Tag"), ("night", "Nacht")):
            e = parts[part]
            if not e or (q == "ssrd" and part != "day"):
                continue
            a = sorted(map(abs, e))
            rows.append([label.get(q, "Windrichtung, INCA ≥ 0,5 m/s (°)"), name, num(sum(a) / len(a)),
                         num(sum(e) / len(e), 2, True), num(math.sqrt(sum(x * x for x in e) / len(e))),
                         num(quantile(a, 0.9)), num(quantile(a, 0.95)), str(len(e))])
    out += table(["Größe", "Zeit", "MAE", "Bias", "RMSE", "P90", "P95", "n"], rows)
    if errors.get(("ssrd", "day")):
        level = [sums["ssrd_obs", a] for a in OPERATING if ("ssrd_obs", a) in sums]
        mean = sum(v[1] for v in level) / sum(v[0] for v in level)
        e = errors["ssrd", "day"]
        out += [f"Strahlung relativ zum Tagesmittel ({num(mean, 0)} W/m²): "
                f"nMAE {num(100 * sum(map(abs, e)) / len(e) / mean, 0)} %.", ""]
    calm = sums.get(("dir_calm",), [0])[0]
    out += [f"Windrichtung: {calm:.0f} Fälle mit INCA-Wind unter 0,5 m/s bei gemessenem Wind ab 1 m/s.", ""]
    rows = [[b, num(v[1] / v[0]), num(v[2] / v[0], 2, True), f"{v[0]:.0f}"] if (v := sums.get(("msl_band", b)))
            else [b, "–", "–", "0"] for b in ("<500 m", "500-1000 m", ">1000 m")]
    out += ["Druck nach Stationshöhe:", ""] + table(["Höhe", "MAE (hPa)", "Bias", "n"], rows)

    def pairs(*prefix: Any) -> list[list[float]]:
        return [v for k, v in sums.items() if k[:-1] == prefix]

    out += ["## 4. Alterslimit von 180 min", "",
            "INCA-Temperatur gegen den ersten NWP-Schritt, Alter 150–180 min.", ""]
    rows, holds = [], []
    for part, name in (("all", "alle"), ("day", "Tag"), ("night", "Nacht")):
        if data := pairs("pair", "2t", "bridge", part):
            p = paired(data)
            if part != "night":
                holds.append(verdict(p))
            rows.append([name, num(p["inca"]), num(p["nwp"]), num(p["diff"], 2, True),
                         f"{num(p['lo'], 3, True)} bis {num(p['hi'], 3, True)}",
                         "ja" if verdict(p) else "nein", f"{p['days']:.0f}", f"{p['n']:.0f}"])
    out += table(["Zeit", "INCA", "NWP", "Differenz", "95-%-Intervall", "INCA besser", "Tage", "n"], rows)
    if holds:
        out += [f"**Limit von 180 min {'hält' if all(holds) else 'hält nicht'}.**", ""]
    rows = []
    for age in (110, 120, 150, 180, 210, 240):
        row = [str(age)]
        for part in ("all", "day"):
            if data := pairs("pair_age", part, age):
                p = paired(data)
                row += [num(p["diff"], 2, True), f"{num(p['lo'], 2, True)} bis {num(p['hi'], 2, True)}"]
        if len(row) == 5:
            rows.append(row)
    out += ["Differenz INCA − NWP je Alter (°C):", ""]
    out += table(["Alter (min)", "alle", "95-%-Intervall", "Tag", "95-%-Intervall"], rows)

    out += ["## 5. Wertebereich", ""]
    out += table(["Parameter", "Minimum", "Maximum", "fehlende Stunden"], [
        [f"`{k}`", num(lo), num(hi),
         f"{sums['hours_expected',][0] - sums['present', k][0]:.0f}"] for k, (lo, hi) in extremes.items()])
    total = sums["present", "2t"][0] if ("present", "2t") in sums else 0
    out += table(["Prüfung", f"Fälle von {total:.0f}"],
                 [[k[1], f"{v[0]:.0f}"] for k, v in sums.items() if k[0] == "flag"])

    out += ["## 6. Voreinstellung der Sensoren", "",
            "Gepaarte Differenz des MAE im Betriebsbereich (30–110 min), Bootstrap über ganze Tage.", ""]
    rows, passed = [], {}
    for q in NWP_QUANTITIES:
        for part, name in (("all", "alle"), ("day", "Tag"), ("night", "Nacht"),
                           ("low", f"< {LOWLAND_M} m"), ("high", f"≥ {LOWLAND_M} m")):
            if data := pairs("pair", q, "op", part):
                p = paired(data)
                if part == "all":
                    passed[q] = verdict(p)
                rows.append([label[q], name, num(p["inca"]), num(p["nwp"]), num(p["diff"], 2, True),
                             f"{num(p['lo'], 2, True)} bis {num(p['hi'], 2, True)}",
                             "ja" if verdict(p) else "nein", f"{p['days']:.0f}", f"{p['n']:.0f}"])
    out += table(["Größe", "Auswahl", "INCA", "NWP", "Differenz", "95-%-Intervall", "INCA besser", "Tage", "n"], rows)
    passed["2d"] = passed.get("2t", False) and passed.get("2r", False)
    rows = [[QUANTITIES[q][0], "an" if passed.get(q) else "aus"] for q in QUANTITIES if q != "ssrd"]
    out += table(["Sensor", "Voreinstellung nach der Regel"], [*rows, ["Strahlung", "aus (festgelegt)"]])
    worse = []
    for q in NWP_QUANTITIES:
        ids = [k[2] for k, v in sums.items() if k[:2] == ("pair_station", q) and v[1] >= v[2]]
        worse.append([label[q], ", ".join(
            f"{i} ({by_id[i]['alt']:.0f} m: {num(sums['pair_station', q, i][1] / sums['pair_station', q, i][0])}"
            f" gegen {num(sums['pair_station', q, i][2] / sums['pair_station', q, i][0])})"
            for i in sorted(ids, key=lambda i: by_id[i]["alt"])) or "keine"])
    out += table(["Größe", "Stationen, an denen NWP mindestens gleich gut ist (INCA gegen NWP)"], worse)
    return "\n".join(out).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True, help="Checkout des Branches forecast-data")
    parser.add_argument("--cache-dir", type=Path, required=True, help="Rohdaten der API, ausserhalb von git")
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 10, 1))
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="ausschliesslich (UTC)")
    parser.add_argument("--stations", type=Path, default=Path(__file__).with_name("stations.json"))
    parser.add_argument("--out", type=Path, help="Markdown-Datei; ohne Angabe auf die Konsole")
    args = parser.parse_args()
    if args.end > datetime.now(timezone.utc).date():
        parser.error("--end liegt in der Zukunft: Der letzte Tag waere unvollstaendig im Cache.")
    stations = json.loads(args.stations.read_text(encoding="utf-8"))
    inca, tawes = load_archive(stations, args.start, args.end, args.cache_dir)
    nwp, used = load_nwp(args.data_dir, args.start, args.end)
    t0, t1 = day_start(args.start), day_start(args.end)
    jobs = [(s, inca[s["id"]], tawes[s["id"]], nwp.get(s["id"], []), t0, t1) for s in stations]
    with ProcessPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(evaluate_station, jobs))
    text = report(merge(results), {s["id"]: r for s, r in zip(stations, results)},
                  stations, args.start, args.end, used)
    if args.out:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
