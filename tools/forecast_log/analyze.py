#!/usr/bin/env python3
"""Wertet die von forecast_log.py gesammelten Laeufe aus (Nowcast, NWP, Ensemble vs. Messung).

  python analyze.py --data-dir data [--stations data/stations.json]

Temperatur: Fehler = Prognose - Messung (Grad C), je Modell, Vorlauf und Hoehenklasse
  roh        Modellwert unveraendert
  angegl.    letzte Stationsmessung + Modelltrend (Modell(t) - Modell(Zeit der Messung))
  Persist.   letzte Stationsmessung unveraendert ("bleibt wie jetzt")
Abklingen: NWP-Fehler, wenn der Versatz der Angleichung (Messung - Modell zum Messzeitpunkt) mit
  exp(-Vorlauf / tau) abklingt, je tau und Vorlauf, getrennt nach Tag und Nacht (Sonne am
  Gueltigkeitszeitpunkt ueber oder unter dem Horizont). tau 0 = roh, tau unendlich = angegl.
Niederschlag: Stundensummen (mm/h). Prognose (Nowcast: 4 x 15 min, NWP: tp) gegen TAWES RR (6 x 10 min),
  Ereignis = mindestens PRECIP_THRESHOLD mm/h. POD = Trefferquote, FAR = Fehlalarmquote,
  CSI = Treffer / (Treffer + verpasst + Fehlalarm).

Erster Schritt als aktueller Wert: Ohne Station zeigt die Integration den ersten Prognoseschritt als
  aktuellen Wert. Nachgestellt wie dort: Die Prognose eines Laufs gilt HOLD_MIN Minuten, angezeigt
  wird zum Zeitpunkt t der erste Schritt nach t - 60 min (ohne Interpolation), verglichen mit TL(t).
  Fuer den Nowcast ist das der Stand vor #155: Seither gilt der laufende 15-min-Schritt, 15 min lang.

INCA-Analyse (ab Dateiversion 4): Jeder Lauf enthaelt die Stundenwerte der letzten 27 Stunden
  (Dateiversion 4: inca-v1 RR, 5: inca-v2 tp, ab 6: alle Parameter von inca-v2; ausgewertet je
  Datensatz und Parameter getrennt).
  Veroeffentlichung: Eine Stunde erschien zwischen dem letzten Lauf ohne und dem ersten Lauf mit
  Wert. Angegeben sind deshalb Unter- und Obergrenze der Verzoegerung. Verspaetet = die Stunde
  fehlte noch in einem Lauf mindestens INCA_LATE_MIN Minuten nach ihrem Zeitstempel.
  Aenderungen: Verglichen wird derselbe Stundenwert ueber alle Laeufe hinweg: Wie oft, um wie viel
  und wie lange nach dem Zeitstempel aendert GeoSphere einen veroeffentlichten Wert, und sinkt
  dadurch die Tagessumme des Niederschlags seit lokaler Mitternacht (Issue #97)? Aenderungen nach
  mehr als 27 Stunden sieht das Log nicht.

Nur Prognosen, die VOR den verglichenen Messungen erzeugt wurden (Vorlauf > 0).
Annahme: TAWES-Zeitstempel kennzeichnen das Ende des 10-Minuten-Intervalls, Prognose-Niederschlag
gilt fuer das Intervall, das am Zeitstempel endet.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import statistics
import sys
import zlib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Modell -> (Temperatur-Parameter, Niederschlags-Parameter oder None, wenn nicht mitgeloggt)
MODELS: dict[str, tuple[str, str | None]] = {
    "nowcast": ("t2m", "rr"), "nwp": ("2t", "tp"), "ensemble": ("2t_p50", None),
}
HOLD_MIN = 60  # Minuten, die die Integration eine Prognose behaelt (FORECAST_UPDATE_INTERVAL)
LEAD_BUCKETS = [(0, 30), (30, 60), (60, 120), (120, 180), (180, 360), (360, 720), (720, 1440)]  # Minuten
DECAY_TAUS_H = [0, 1, 2, 3, 6, 12, 24, math.inf]  # Stunden; 0 = roh, unendlich = konstanter Versatz
DECAY_BUCKETS = [(0, 60), (60, 180), (180, 360), (360, 720), (720, 1440)]  # Minuten
PRECIP_THRESHOLD = 0.1  # mm/h
LOW, HIGH = "Flachland (<600 m)", "Berg (>=600 m)"
USER_STATION = "11389"
INCA_V1 = "inca-v1-1h-1km"  # bis Dateiversion 4, wird Ende Dezember 2026 eingestellt
# Datensatz -> Parameter -> (Einheit, Toleranz). Kleinere Unterschiede zaehlen nicht als Aenderung;
# die Toleranz ist hoechstens die halbe Aufloesung, mit der die API den Parameter liefert.
INCA_PARAMS = {
    INCA_V1: {"RR": ("mm", 0.005)},
    "inca-v2-1h-1km": {
        "tp": ("mm", 0.005), "2t": ("Grad C", 0.05), "2r": ("%", 0.005), "2d": ("Grad C", 0.05),
        "10u": ("m/s", 0.05), "10v": ("m/s", 0.05), "msl": ("Pa", 5.0), "ssrd": ("W/m2", 0.5),
    },
}
INCA_PRECIP = ("RR", "tp")
INCA_WINDOW = timedelta(hours=27)  # Fenster je Lauf, siehe forecast_log.py
INCA_LATE_MIN = 60   # Minuten nach dem Zeitstempel; ueblich sind 28-38 min (#70)
INCA_MAX_GAP_MIN = 30  # groesserer Abstand zum Lauf davor: Verzoegerung zu ungenau
MAX_LISTED = 20
INCA_AGE_BUCKETS = [(0, 1), (1, 3), (3, 6), (6, 12), (12, 28)]  # Stunden seit dem Zeitstempel

try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo("Europe/Vienna")
except Exception:  # noqa: BLE001 - Windows ohne tzdata: MEZ ohne Sommerzeit
    LOCAL_TZ = timezone(timedelta(hours=1))


def parse_t(text: str) -> datetime:
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _usable(run, key, path, convert):
    """Teilblock eines Laufs umwandeln. Ist er unbrauchbar, entfaellt nur er, nicht die Auswertung."""
    if not run.get(key):
        return False
    try:
        convert(run[key])
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        print(f"WARNUNG: {path}: {key} unbrauchbar: {err!r}", file=sys.stderr)
        run[key] = None
        return False
    return True


def _parse_series(block):
    """Zeitstempel umwandeln; Reihen verwerfen, die nicht zu ihnen passen oder keine Zahlen enthalten."""
    times = block["_times"] = [parse_t(t) for t in block["times"]]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("Zeitstempel nicht aufsteigend")

    def valid(values):
        return isinstance(values, list) and len(values) == len(times) and all(
            v is None or (isinstance(v, (int, float)) and math.isfinite(v)) for v in values)

    for sid, params in block["values"].items():
        for param in [p for p, values in params.items() if not valid(values)]:
            print(f"WARNUNG: Station {sid}, {param}: falsche Laenge oder keine Zahlen", file=sys.stderr)
            del params[param]


def load(data_dir: Path):
    runs = []
    obs: dict = defaultdict(lambda: defaultdict(dict))  # sid -> Parameter -> {Zeit: Wert}
    for path in sorted(data_dir.rglob("run_*.json.gz")):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                run = json.load(fh)
            started = run["_fetched"] = parse_t(run["fetched_at"])
        except (OSError, EOFError, KeyError, TypeError, ValueError, zlib.error) as err:
            print(f"WARNUNG: {path} nicht lesbar: {err!r}", file=sys.stderr)
            continue

        def parse_inca(inca, started=started):
            _parse_series(inca)
            # Ab Dateiversion 6 eigener Zeitpunkt der Antwort, davor der Start des Laufs
            inca["_fetched"] = parse_t(inca["fetched_at"]) if "fetched_at" in inca else started

        def parse_meta(meta):
            meta["_end"] = parse_t(meta["end_time"])
            meta["_fetched"] = parse_t(meta["fetched_at"])
            meta["model"]  # fehlt er, ist der Block nicht zuzuordnen (KeyError)

        for key in MODELS:
            _usable(run, key, path, _parse_series)
        _usable(run, "inca", path, parse_inca)
        _usable(run, "inca_meta", path, parse_meta)
        if _usable(run, "obs", path, _parse_series):
            for sid, params in run["obs"]["values"].items():
                for param, values in params.items():
                    for t, v in zip(run["obs"]["_times"], values):
                        if v is not None:
                            obs[sid][param][t] = v
        runs.append(run)
    return runs, obs


def interp(times, values, t, extrapolate=timedelta(minutes=20)):
    """Linear zwischen Stuetzstellen; vor dem ersten Schritt nur bis 'extrapolate' Abstand
    (der Trend der ersten beiden Schritte wird rueckwaerts fortgesetzt, sonst waere der Nowcast
    mit seinem ersten Schritt erst 15 min nach dem Lauf im Nachteil)."""
    if not times:
        return None
    if t < times[0]:
        if times[0] - t > extrapolate or values[0] is None:
            return None
        if len(times) > 1 and values[1] is not None:
            slope = (values[1] - values[0]) / (times[1] - times[0]).total_seconds()
            return values[0] - slope * (times[0] - t).total_seconds()
        return values[0]
    for i in range(1, len(times)):
        if t <= times[i]:
            a, b = values[i - 1], values[i]
            if a is None or b is None:
                return None
            span = (times[i] - times[i - 1]).total_seconds()
            return a + (b - a) * (t - times[i - 1]).total_seconds() / span
    return None


def obs_at(series, t):
    """Messung zum Zeitpunkt t (exakt oder linear zwischen den 10-Minuten-Werten)."""
    if t in series:
        return series[t]
    low = t - timedelta(minutes=t.minute % 10, seconds=t.second, microseconds=t.microsecond)
    a, b = series.get(low), series.get(low + timedelta(minutes=10))
    if a is None or b is None:
        return None
    return a + (b - a) * (t - low).total_seconds() / 600


def last_obs(series, fetched, max_age_min=30):
    """Letzte Messung bis zum Abrufzeitpunkt: (Zeit, Wert) oder None."""
    t = fetched.replace(second=0, microsecond=0)
    t -= timedelta(minutes=t.minute % 10)
    for k in range(max_age_min // 10 + 1):
        tk = t - timedelta(minutes=10 * k)
        if tk in series:
            return tk, series[tk]
    return None


def bucket_of(lead_min):
    for lo, hi in LEAD_BUCKETS:
        if lo < lead_min <= hi:
            return lo, hi
    return None


def classes(station):
    out = ["alle", LOW if station["alt"] < 600 else HIGH]
    if station["id"] == USER_STATION:
        out.append(f"Station {USER_STATION} (St. Poelten)")
    return out


def rmse(errors):
    return math.sqrt(sum(e * e for e in errors) / len(errors))


def bias(errors):
    return sum(errors) / len(errors)


def sun_up(t, lat, lon):
    """Sonnenhoehe > 0 (einfache Naeherung, Genauigkeit ~1 Grad, reicht fuer Tag/Nacht)."""
    doy = t.timetuple().tm_yday
    decl = math.radians(23.44) * math.sin(2 * math.pi * (284 + doy) / 365)
    hour = t.hour + t.minute / 60 + lon / 15  # mittlere Ortszeit
    ha = math.radians(15 * (hour - 12))
    la = math.radians(lat)
    return math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha) > 0


def decay_weight(lead_min, tau_h):
    if tau_h == 0:
        return 0.0
    if math.isinf(tau_h):
        return 1.0
    return math.exp(-lead_min / (60 * tau_h))


def eval_decay(runs, obs, stations):
    """NWP: RMSE der Angleichung mit abklingendem Versatz, je Tag/Nacht, Vorlauf und tau."""
    groups = defaultdict(list)  # (Tageszeit, Bucket) -> [(Vorlauf, Fehler roh, Versatz)]
    for run in runs:
        fc = run.get("nwp")
        if not fc:
            continue
        fetched = run["_fetched"]
        for st in stations:
            values = fc["values"].get(st["id"], {}).get("2t")
            series = obs.get(st["id"], {}).get("TL")
            if not values or not series:
                continue
            last = last_obs(series, fetched)
            base = interp(fc["_times"], values, last[0]) if last else None
            if last is None or base is None:
                continue
            offset = last[1] - base
            for t, v in zip(fc["_times"], values):
                if v is None or t <= fetched:
                    continue
                truth = obs_at(series, t)
                lead = (t - fetched).total_seconds() / 60
                bucket = next(((lo, hi) for lo, hi in DECAY_BUCKETS if lo < lead <= hi), None)
                if truth is None or bucket is None:
                    continue
                daytime = "Tag" if sun_up(t, st["lat"], st["lon"]) else "Nacht"
                for part in ("alle", daytime):
                    groups[(part, bucket)].append((lead, v - truth, offset))
    print("\n=== NWP-Temperatur: Angleichung mit Abklingen exp(-Vorlauf/tau), RMSE in Grad C ===")
    if not groups:
        print("(noch keine passenden Daten)")
        return
    labels = ["roh" if tau == 0 else "konst." if math.isinf(tau) else f"{tau:g} h" for tau in DECAY_TAUS_H]
    for part in ("alle", "Tag", "Nacht"):
        keys = sorted(k for k in groups if k[0] == part)
        if not keys:
            continue
        print(f"\n-- {part} --")
        print("Vorlauf (min)       n | " + " ".join(f"{label:>6s}" for label in labels))
        for _, (lo, hi) in keys:
            rows = groups[(part, (lo, hi))]
            cells = [
                rmse([err + offset * decay_weight(lead, tau) for lead, err, offset in rows])
                for tau in DECAY_TAUS_H
            ]
            print(f"{lo:4d}-{hi:<4d}     {len(rows):6d} | " + " ".join(f"{c:6.2f}" for c in cells))


def eval_temperature(runs, obs, stations):
    groups = defaultdict(lambda: {"raw": [], "anch": [], "pers": []})
    for run in runs:
        fetched = run["_fetched"]
        for key, (tparam, _) in MODELS.items():
            fc = run.get(key)
            if not fc:
                continue
            for st in stations:
                values = fc["values"].get(st["id"], {}).get(tparam)
                series = obs.get(st["id"], {}).get("TL")
                if not values or not series:
                    continue
                last = last_obs(series, fetched)
                base = interp(fc["_times"], values, last[0]) if last else None
                if last is None or base is None:
                    continue
                for t, v in zip(fc["_times"], values):
                    if v is None or t <= fetched:
                        continue
                    truth = obs_at(series, t)
                    bucket = bucket_of((t - fetched).total_seconds() / 60)
                    if truth is None or bucket is None:
                        continue
                    for cls in classes(st):
                        g = groups[(cls, key, bucket)]
                        g["raw"].append(v - truth)
                        g["anch"].append(last[1] + (v - base) - truth)
                        g["pers"].append(last[1] - truth)
    print("\n=== Temperatur (Prognose - Messung, Grad C) ===")
    for cls in ["alle", LOW, HIGH, f"Station {USER_STATION} (St. Poelten)"]:
        keys = sorted(k for k in groups if k[0] == cls)
        if not keys:
            continue
        print(f"\n-- {cls} --")
        print("Modell   Vorlauf (min)      n |  roh: RMSE  Bias | angegl.: RMSE  Bias | Persist.: RMSE")
        for _, key, (lo, hi) in keys:
            g = groups[(cls, key, (lo, hi))]
            print(
                f"{key:8s} {lo:4d}-{hi:<4d}      {len(g['raw']):5d} |"
                f"  {rmse(g['raw']):9.2f} {bias(g['raw']):+5.2f} |"
                f"  {rmse(g['anch']):10.2f} {bias(g['anch']):+5.2f} |"
                f"  {rmse(g['pers']):12.2f}"
            )


def eval_first_step(runs, obs, stations):
    """Erster Prognoseschritt als aktueller Wert, je Modell gegen TL (so zeigt ihn die Integration
    ohne Station). "gemeinsam": nur Faelle, in denen alle Modelle einen Wert haben."""
    present = [key for key in MODELS if any(run.get(key) for run in runs)]
    groups = defaultdict(list)  # (gemeinsam, Klasse, Modell) -> Fehler
    hour = timedelta(hours=1)
    for run in runs:
        fetched = run["_fetched"]
        first = fetched.replace(second=0, microsecond=0) - timedelta(minutes=fetched.minute % 10)
        stamps = [first + timedelta(minutes=10 * k) for k in range(1, HOLD_MIN // 10 + 2)]
        stamps = [t for t in stamps if t <= fetched + timedelta(minutes=HOLD_MIN)]
        # Je Modell und Zeitpunkt der Index des angezeigten Schritts
        shown = {
            key: [next((i for i, step in enumerate(run[key]["_times"]) if step > t - hour), None)
                  for t in stamps]
            for key in present if run.get(key)
        }
        for st in stations:
            series = obs.get(st["id"], {}).get("TL")
            if not series:
                continue
            for n, t in enumerate(stamps):
                if t not in series:
                    continue
                errors = {}
                for key, steps in shown.items():
                    values = run[key]["values"].get(st["id"], {}).get(MODELS[key][0])
                    if values and steps[n] is not None and values[steps[n]] is not None:
                        errors[key] = values[steps[n]] - series[t]
                for cls in classes(st):
                    for key, err in errors.items():
                        groups[(False, cls, key)].append(err)
                        if len(errors) == len(present):
                            groups[(True, cls, key)].append(err)
    print("\n=== Erster Prognoseschritt als aktueller Wert (Modell - TL, Grad C) ===")
    if not groups:
        print("(noch keine passenden Daten)")
        return
    for paired in (False, True):
        print(f"\n-- {'nur gemeinsame Faelle: ' + ', '.join(present) if paired else 'alle Faelle je Modell'} --")
        if not any(k[0] == paired for k in groups):
            print("(noch keine)")
            continue
        print("Modell   Klasse                              n |   MAE  Bias  RMSE")
        for cls in ["alle", LOW, HIGH, f"Station {USER_STATION} (St. Poelten)"]:
            for key in present:
                errors = groups.get((paired, cls, key))
                if errors:
                    mae = sum(abs(e) for e in errors) / len(errors)
                    print(f"{key:8s} {cls:28s} {len(errors):8d} |"
                          f" {mae:5.2f} {bias(errors):+5.2f} {rmse(errors):5.2f}")


def eval_precip(runs, obs, stations):
    rows = defaultdict(list)  # (Modell, Bucket) -> [(Prognose, Messung)]
    hour = timedelta(hours=1)
    for run in runs:
        fetched = run["_fetched"]
        for key, (_, pparam) in MODELS.items():
            fc = run.get(key)
            if not fc or pparam is None:
                continue
            for st in stations:
                values = fc["values"].get(st["id"], {}).get(pparam)
                series = obs.get(st["id"], {}).get("RR")
                if not values or not series:
                    continue
                by_time = dict(zip(fc["_times"], values))
                for end in sorted(t for t in by_time if t.minute == 0):
                    if end - hour < fetched:      # Fenster muss komplett in der Zukunft liegen
                        continue
                    if key == "nwp":
                        steps = [end]
                    else:
                        steps = [end - timedelta(minutes=15 * k) for k in range(4)]
                    parts = [by_time.get(t) for t in steps]
                    stamps = [series.get(end - timedelta(minutes=10 * k)) for k in range(6)]
                    bucket = bucket_of((end - fetched).total_seconds() / 60)
                    if None in parts or None in stamps or bucket is None:
                        continue
                    rows[(key, bucket)].append((sum(parts), sum(stamps)))
    print(f"\n=== Niederschlag, Stundensummen (alle Stationen; Ereignis >= {PRECIP_THRESHOLD} mm/h) ===")
    if not rows:
        print("(noch keine passenden Daten)")
        return
    print("Modell   Vorlauf (min)      n | MAE mm/h  Bias | Ereignisse Mess. | POD   FAR   CSI")
    for (key, (lo, hi)), pairs in sorted(rows.items()):
        mae = sum(abs(f - o) for f, o in pairs) / len(pairs)
        hits = sum(1 for f, o in pairs if f >= PRECIP_THRESHOLD and o >= PRECIP_THRESHOLD)
        miss = sum(1 for f, o in pairs if f < PRECIP_THRESHOLD and o >= PRECIP_THRESHOLD)
        false = sum(1 for f, o in pairs if f >= PRECIP_THRESHOLD and o < PRECIP_THRESHOLD)

        def ratio(num, den):
            return f"{num / den:4.2f}" if den else "  - "

        print(
            f"{key:8s} {lo:4d}-{hi:<4d}      {len(pairs):5d} |"
            f" {mae:8.3f} {bias([f - o for f, o in pairs]):+6.3f} |"
            f" {hits + miss:16d} |"
            f" {ratio(hits, hits + miss)}  {ratio(false, hits + false)}  {ratio(hits, hits + miss + false)}"
        )


def local_day(t):
    """Lokaler Tag, zu dem die Stunde gehoert, die bei t endet (Mitternacht zaehlt zum Vortag)."""
    return (t - timedelta(seconds=1)).astimezone(LOCAL_TZ).date()


def publication(snapshots):
    """Wann erschien eine Stunde? snapshots = [(Abrufzeit, veroeffentlichte Stunden)], nach Zeit sortiert.

    Liefert (erschienen, offen): erschienen = [(Stunde, Untergrenze, Obergrenze, Abstand der beiden
    Laeufe)] in Minuten, offen = [(Stunde, Alter in Minuten beim letzten Lauf, der sie haette
    enthalten koennen)]. Stunden des ersten Laufs fehlen, weil ihr Erscheinen niemand gesehen hat.
    """
    if not snapshots:
        return [], []
    appeared = []
    start, known = snapshots[0]
    seen = set(known)
    prev = start
    for fetched, hours in snapshots[1:]:
        for t in sorted(hours - seen):
            appeared.append((t, max(0.0, (prev - t).total_seconds() / 60),
                             (fetched - t).total_seconds() / 60, (fetched - prev).total_seconds() / 60))
        seen |= hours
        prev = fetched
    pending = []
    t = start.replace(minute=0, second=0, microsecond=0)
    while t <= prev:
        if t not in seen:
            covering = [f for f, _ in snapshots if t <= f <= t + INCA_WINDOW]
            if covering:
                pending.append((t, (covering[-1] - t).total_seconds() / 60))
        t += timedelta(hours=1)
    return appeared, pending


def published_hours(inca, param):
    """Stunden, fuer die mindestens eine Station einen Wert hat."""
    out = set()
    for values in inca["values"].values():
        out.update(t for t, v in zip(inca["_times"], values.get(param) or []) if v is not None)
    return out


def metadata_snapshots(metas):
    """end_time nennt nur die neueste Stunde; alle Stunden davor gelten als veroeffentlicht, auch
    die, die end_time nach einem langen Stillstand uebersprungen hat. Springt end_time zurueck,
    bleibt es beim bisher neuesten Stand: Damit ist keine weitere Stunde erschienen."""
    snapshots = []
    newest = None
    for meta in metas:
        previous = newest or meta["_end"]
        newest = max(previous, meta["_end"])
        t = min(newest - INCA_WINDOW, previous)
        hours = set()
        while t <= newest:
            hours.add(t)
            t += timedelta(hours=1)
        snapshots.append((meta["_fetched"], hours))
    return snapshots


def p90(ordered):
    """Kleinster Wert, den mindestens 90 % der Werte nicht ueberschreiten."""
    return ordered[math.ceil(0.9 * len(ordered)) - 1]


def eval_inca(runs, stations):
    """Wann erscheinen INCA-Stunden, und aendert GeoSphere sie nachtraeglich? Je Datensatz getrennt,
    weil v1 (bis Dateiversion 4) und v2 (ab Dateiversion 5) verschiedene Werte liefern."""
    _eval_inca_outages(runs)
    inca_runs = sorted((r for r in runs if r.get("inca")), key=lambda r: r["_fetched"])
    if len(inca_runs) < 2:
        print("\n=== INCA-Analyse ===")
        print("(noch keine passenden Daten; INCA wird ab Dateiversion 4 mitgeloggt)")
        return
    for model in sorted({r["inca"].get("model", INCA_V1) for r in inca_runs}):
        # Nach dem Zeitpunkt der Antwort, nicht nach dem Start des Laufs: Laeufe koennen sich ueberholen
        model_runs = sorted((r for r in inca_runs if r["inca"].get("model", INCA_V1) == model),
                            key=lambda r: r["inca"]["_fetched"])
        incas = [r["inca"] for r in model_runs]
        logged = {p for inca in incas for values in inca["values"].values() for p in values}
        params = {p: spec for p, spec in INCA_PARAMS.get(model, {}).items() if p in logged}
        print(f"\n=== INCA-Analyse {model} ({', '.join(params)}) ===")
        if len(incas) < 2 or not params:
            print("(weniger als zwei Laeufe)")
            continue
        metas = sorted((r["inca_meta"] for r in runs
                        if r.get("inca_meta") and r["inca_meta"]["model"] == model),
                       key=lambda m: m["_fetched"])
        _eval_inca_publication(incas, metas, params)
        # Nach Dateiversion, nicht nach den gelieferten Parametern: Fehlen in einem Lauf alle bis auf
        # einen, ist genau das die Luecke.
        _eval_inca_together([r["inca"] for r in model_runs if r.get("version", 1) >= 6], params)
        _eval_inca_metadata(runs, model, params)
        _eval_inca_changes(incas, stations, params)
        for param in params:
            if param in INCA_PRECIP:
                _eval_inca_daily_total(incas, stations, param, params[param][1])


def _eval_inca_outages(runs):
    """Laeufe, in denen der Abruf selbst scheiterte. Die Stunden dieser Zeit fehlen in der
    Verteilung der Verzoegerung, weil niemand gesehen hat, wann sie erschienen."""
    print("\n=== INCA-Abrufe ohne Ergebnis ===")
    for key, label, version in (("inca", "Zeitreihe", 4), ("inca_meta", "Metadaten", 6)):
        logged = sorted((r for r in runs if r.get("version", 1) >= version), key=lambda r: r["_fetched"])
        periods: list = []  # [erster, letzter fehlgeschlagener Lauf, Anzahl]
        previous_failed = False
        for run in logged:
            failed = not run.get(key)
            if failed and previous_failed:
                periods[-1][1] = run["_fetched"]
                periods[-1][2] += 1
            elif failed:
                periods.append([run["_fetched"], run["_fetched"], 1])
            previous_failed = failed
        print(f"{label}: {sum(n for _, _, n in periods)} von {len(logged)} Laeufen (ab Dateiversion {version})")
        _print_limited([f"{a:%Y-%m-%d %H:%M} bis {b:%Y-%m-%d %H:%M} UTC: {n} Laeufe" for a, b, n in periods])


def _eval_inca_publication(incas, metas, params):
    rows = {}
    for param in params:
        # Nur Laeufe, die den Parameter mitloggen: Sonst zaehlte der Wechsel der Dateiversion als
        # verspaetete Veroeffentlichung.
        rows[param] = [(inca["_fetched"], published_hours(inca, param)) for inca in incas
                       if any(param in values for values in inca["values"].values())]
    if metas:
        rows["end_time"] = metadata_snapshots(metas)
    print(f"\nVerzoegerung der Veroeffentlichung in Minuten (Laeufe im Abstand <= {INCA_MAX_GAP_MIN} min; "
          f"end_time = Metadaten):")
    print("Parameter     n | Untergrenze: Median | Obergrenze: Median   P90   Max | verspaetet  fehlend  Abstand zu gross")
    late: dict = defaultdict(list)  # (Stunde, Text) -> Parameter
    for param, snapshots in rows.items():
        appeared, pending = publication(snapshots)
        close = [(lo, hi) for _, lo, hi, gap in appeared if gap <= INCA_MAX_GAP_MIN]
        lows, highs = sorted(lo for lo, _ in close), sorted(hi for _, hi in close)
        is_late = [(t, f"{lo:.0f}-{hi:.0f} min") for t, lo, hi, _ in appeared if lo >= INCA_LATE_MIN]
        is_open = [(t, f"fehlte nach {age:.0f} min noch") for t, age in pending if age >= INCA_LATE_MIN]
        for entry in is_late + is_open:
            late[entry].append(param)
        cells = (f"{statistics.median(lows):19.0f} | {statistics.median(highs):18.0f} "
                 f"{p90(highs):5.0f} {highs[-1]:5.0f}") if close else f"{'-':>19s} | {'-':>30s}"
        print(f"{param:9s} {len(close):5d} | {cells} | {len(is_late):10d} {len(is_open):8d} "
              f"{len(appeared) - len(close):17d}")
    if late:
        print(f"Verspaetete oder fehlende Stunden (>= {INCA_LATE_MIN} min nach dem Zeitstempel noch nicht da):")
        _print_limited([f"{t:%Y-%m-%d %H:%M} UTC: {text} ({', '.join(names)})"
                        for (t, text), names in sorted(late.items())])


def _print_limited(lines):
    for line in lines[:MAX_LISTED]:
        print(f"  {line}")
    if len(lines) > MAX_LISTED:
        print(f"  ... und {len(lines) - MAX_LISTED} weitere")


def _eval_inca_together(incas, params):
    """Stunden, die beim ersten Erscheinen nur fuer einen Teil der Parameter oder Stationen Werte
    hatten. Spaetere Ausfaelle zaehlen nicht; die zeigt "Wert->null" bei den Aenderungen."""
    first: dict = defaultdict(dict)  # Stunde -> (Station, Parameter) -> Index des ersten Laufs mit Wert
    for i, inca in enumerate(incas):
        for sid, values in inca["values"].items():
            for p in params:
                for t, v in zip(inca["_times"], values.get(p) or []):
                    if v is not None:
                        first[t].setdefault((sid, p), i)
    if not first:
        return
    # Reihen ganz ohne Werte sind kein Zeichen fuer eine verteilte Veroeffentlichung.
    alive = set().union(*first.values())
    lines = []
    observed = 0
    for t, seen in sorted(first.items()):
        start = min(seen.values())
        if start == 0:  # schon im ersten Lauf da: Das Erscheinen hat niemand gesehen.
            continue
        observed += 1
        expected = {(sid, p) for sid, p in alive if sid in incas[start]["values"]}
        late = {key for key in expected if seen.get(key) != start}
        if not late:
            continue
        if all(key in seen for key in late):
            delay = incas[max(seen[key] for key in late)]["_fetched"] - incas[start]["_fetched"]
            end = f"alle Werte erschienen nach {delay.total_seconds() / 60:.0f} min"
        else:
            end = "nie alle Werte erschienen"
        lines.append(f"{t:%Y-%m-%d %H:%M} UTC: zuerst ohne {', '.join(sorted({p for _, p in late}))} "
                     f"({len({sid for sid, _ in late})} Stationen), {end}")
    print(f"Nicht gemeinsam veroeffentlicht: {len(lines)} von {observed} Stunden hatten beim ersten "
          f"Erscheinen nur fuer einen Teil der Parameter oder Stationen Werte")
    _print_limited(lines)


def _eval_inca_metadata(runs, model, params):
    """Nennen die Metadaten eine Stunde frueher oder spaeter, als die Zeitreihe sie liefert? Einmal
    gegen den neuesten Zeitstempel, einmal gegen die neueste Stunde, die auch Werte hat."""
    pairs = [(run["inca"], run["inca_meta"]["_end"]) for run in runs
             if run.get("inca") and run.get("inca_meta")
             and run["inca"].get("model") == model == run["inca_meta"]["model"]]
    if not pairs:
        return
    print(f"Metadaten (end_time) gegen Zeitreihe, {len(pairs)} Laeufe:")
    for label, newest in (
        ("neuester Zeitstempel", lambda inca: max(inca["_times"], default=None)),
        ("neueste Stunde mit Werten",
         lambda inca: max(set().union(*(published_hours(inca, p) for p in params)), default=None)),
    ):
        found = [(newest(inca), end) for inca, end in pairs]
        diffs = [(end - t).total_seconds() / 3600 for t, end in found if t is not None]
        ahead, behind = [d for d in diffs if d > 0], [-d for d in diffs if d < 0]
        print(f"  {label}: gleich {len(diffs) - len(ahead) - len(behind)}, "
              f"Metadaten voraus {len(ahead)} (max. {max(ahead, default=0):.0f} h), "
              f"Metadaten hinterher {len(behind)} (max. {max(behind, default=0):.0f} h), "
              f"keine Stunde {len(pairs) - len(diffs)}")


def _eval_inca_changes(incas, stations, params):
    print(f"\nNachtraegliche Aenderungen, Stundenwerte mit mindestens zwei gelieferten Werten "
          f"(nass = irgendwann >= {PRECIP_THRESHOLD} mm):")
    print("Parameter Art      Stundenwerte  geaendert  Aenderungen  erhoeht  gesenkt  "
          " mittl. |d|    max. |d|  Einheit  null->Wert  Wert->null")
    ages: dict = {}
    for param, (unit, tolerance) in params.items():
        # (Station, Stunde) -> [(Abrufzeit, Wert)] in Abrufreihenfolge
        history = defaultdict(list)
        for inca in incas:
            for st in stations:
                values = inca["values"].get(st["id"], {}).get(param)
                for t, v in zip(inca["_times"], values or []):
                    history[(st["id"], t)].append((inca["_fetched"], v))
        kinds = ("nass", "trocken") if param in INCA_PRECIP else ("alle",)
        stats = {kind: {"hours": 0, "changed": 0, "filled": 0, "withdrawn": 0, "deltas": []} for kind in kinds}
        ages[param] = []
        for (_, t), series in history.items():
            known = [v for _, v in series if v is not None]
            kind = "alle"
            if param in INCA_PRECIP:
                kind = "nass" if known and max(known) >= PRECIP_THRESHOLD else "trocken"
            row = stats[kind]
            row["hours"] += len(known) > 1  # sonst gab es nichts zu vergleichen
            changed = False
            last = series[0][1]  # letzter bekannter Wert; bleibt ueber null hinweg stehen
            for (_, a), (fetched, b) in zip(series, series[1:]):
                if b is None:
                    row["withdrawn"] += a is not None
                    continue
                if a is None:
                    row["filled"] += 1
                if last is not None and abs(b - last) > tolerance:
                    changed = True
                    row["deltas"].append(b - last)
                    ages[param].append((fetched - t).total_seconds() / 3600)
                    last = b
                elif last is None:
                    last = b
            row["changed"] += changed
        for kind, row in stats.items():
            d = row["deltas"]
            mean = sum(abs(x) for x in d) / len(d) if d else 0.0
            print(f"{param:9s} {kind:8s} {row['hours']:12d}  {row['changed']:9d}  {len(d):11d}  "
                  f"{sum(1 for x in d if x > 0):7d}  {sum(1 for x in d if x < 0):7d}  "
                  f"{mean:11.3f}  {max((abs(x) for x in d), default=0.0):10.3f}  {unit:7s}  "
                  f"{row['filled']:10d}  {row['withdrawn']:10d}")
    if any(ages.values()):
        print("Alter des Stundenwerts, als die Aenderung zum ersten Mal sichtbar war (Anzahl):")
        print("Parameter " + " ".join(f"{f'{lo}-{hi} h':>8s}" for lo, hi in INCA_AGE_BUCKETS))
        for param, found in ages.items():
            if found:
                print(f"{param:9s} " + " ".join(
                    f"{sum(1 for a in found if lo <= a < hi):8d}" for lo, hi in INCA_AGE_BUCKETS))


def _eval_inca_daily_total(incas, stations, param, tolerance):
    """Tagessumme seit lokaler Mitternacht, wie sie ein Sensor zeigen wuerde: Sinkt sie von einem
    Lauf zum naechsten, hat eine Korrektur oder ein zurueckgezogener Wert (Wert->null) mehr
    weggenommen, als die neue Stunde gebracht hat."""
    pairs = drops = 0
    worst = 0.0
    last: dict = {}  # sid -> (lokaler Tag, Summe)
    for inca in incas:
        day = inca["_fetched"].astimezone(LOCAL_TZ).date()
        for st in stations:
            sid = st["id"]
            values = inca["values"].get(sid, {}).get(param)
            if not values:
                continue
            total = sum(v for t, v in zip(inca["_times"], values)
                        if v is not None and local_day(t) == day)
            before = last.get(sid)
            if before and before[0] == day:
                pairs += 1
                if total < before[1] - tolerance:
                    drops += 1
                    worst = max(worst, before[1] - total)
            last[sid] = (day, total)
    print(f"Tagessumme {param} seit lokaler Mitternacht: in {drops} von {pairs} aufeinanderfolgenden "
          f"Laeufen gesunken, groesster Rueckgang {worst:.2f} mm")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--stations", type=Path, help="Standard: <data-dir>/stations.json")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    stations = json.loads((args.stations or args.data_dir / "stations.json").read_text("utf-8"))
    runs, obs = load(args.data_dir)
    if not runs:
        print("Keine Laeufe gefunden.")
        return 1
    complete = sum(1 for r in runs if r.get("nowcast") and r.get("nwp") and r.get("obs"))
    print(f"{len(runs)} Laeufe ({complete} vollstaendig), "
          f"{runs[0]['_fetched']:%Y-%m-%d %H:%M} bis {runs[-1]['_fetched']:%Y-%m-%d %H:%M} UTC, "
          f"{len(stations)} Stationen")
    eval_temperature(runs, obs, stations)
    eval_first_step(runs, obs, stations)
    eval_decay(runs, obs, stations)
    eval_precip(runs, obs, stations)
    eval_inca(runs, stations)
    return 0


if __name__ == "__main__":
    sys.exit(main())
