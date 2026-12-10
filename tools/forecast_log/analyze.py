#!/usr/bin/env python3
"""Wertet die von forecast_log.py gesammelten Laeufe aus (Nowcast vs. NWP vs. Messung).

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

INCA-Analyse (ab Dateiversion 4): Jeder Lauf enthaelt die Stundensummen der letzten 27 Stunden
  (Dateiversion 4: inca-v1 RR, ab Dateiversion 5: inca-v2 tp; ausgewertet je Datensatz getrennt).
  Verglichen wird derselbe Stundenwert ueber alle Laeufe hinweg: Wie oft, um wie viel und wie lange
  nach dem Zeitstempel aendert GeoSphere einen veroeffentlichten Wert, und sinkt dadurch die
  Tagessumme seit lokaler Mitternacht (Issue #97)? Aenderungen nach mehr als 27 Stunden sieht das
  Log nicht.

Nur Prognosen, die VOR den verglichenen Messungen erzeugt wurden (Vorlauf > 0).
Annahme: TAWES-Zeitstempel kennzeichnen das Ende des 10-Minuten-Intervalls, Prognose-Niederschlag
gilt fuer das Intervall, das am Zeitstempel endet.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Modell -> (Temperatur-Parameter, Niederschlags-Parameter)
MODELS = {"nowcast": ("t2m", "rr"), "nwp": ("2t", "tp")}
LEAD_BUCKETS = [(0, 30), (30, 60), (60, 120), (120, 180), (180, 360), (360, 720), (720, 1440)]  # Minuten
DECAY_TAUS_H = [0, 1, 2, 3, 6, 12, 24, math.inf]  # Stunden; 0 = roh, unendlich = konstanter Versatz
DECAY_BUCKETS = [(0, 60), (60, 180), (180, 360), (360, 720), (720, 1440)]  # Minuten
PRECIP_THRESHOLD = 0.1  # mm/h
LOW, HIGH = "Flachland (<600 m)", "Berg (>=600 m)"
USER_STATION = "11389"
INCA_TOLERANCE = 0.005  # mm; kleinere Unterschiede zaehlen nicht als Aenderung
# Stundensumme je INCA-Datensatz; v1 (bis Dateiversion 4) wird Ende Dezember 2026 eingestellt
INCA_V1 = "inca-v1-1h-1km"
INCA_PARAMS = {INCA_V1: "RR", "inca-v2-1h-1km": "tp"}
INCA_AGE_BUCKETS = [(0, 1), (1, 3), (3, 6), (6, 12), (12, 28)]  # Stunden seit dem Zeitstempel

try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo("Europe/Vienna")
except Exception:  # noqa: BLE001 - Windows ohne tzdata: MEZ ohne Sommerzeit
    LOCAL_TZ = timezone(timedelta(hours=1))


def parse_t(text: str) -> datetime:
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def load(data_dir: Path):
    runs = []
    obs: dict = defaultdict(lambda: defaultdict(dict))  # sid -> Parameter -> {Zeit: Wert}
    for path in sorted(data_dir.rglob("run_*.json.gz")):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                run = json.load(fh)
        except (OSError, ValueError) as err:
            print(f"WARNUNG: {path} nicht lesbar: {err}", file=sys.stderr)
            continue
        run["_fetched"] = parse_t(run["fetched_at"])
        for key in MODELS:
            if run.get(key):
                run[key]["_times"] = [parse_t(t) for t in run[key]["times"]]
        if run.get("inca"):
            run["inca"]["_times"] = [parse_t(t) for t in run["inca"]["times"]]
        if run.get("obs"):
            times = [parse_t(t) for t in run["obs"]["times"]]
            for sid, params in run["obs"]["values"].items():
                for param, values in params.items():
                    for t, v in zip(times, values):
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


def eval_precip(runs, obs, stations):
    rows = defaultdict(list)  # (Modell, Bucket) -> [(Prognose, Messung)]
    hour = timedelta(hours=1)
    for run in runs:
        fetched = run["_fetched"]
        for key, (_, pparam) in MODELS.items():
            fc = run.get(key)
            if not fc:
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


def eval_inca(runs, stations):
    """Aendert GeoSphere veroeffentlichte INCA-Stundenwerte nachtraeglich? Je Datensatz getrennt,
    weil v1 (bis Dateiversion 4) und v2 (ab Dateiversion 5) verschiedene Werte liefern."""
    inca_runs = sorted((r for r in runs if r.get("inca")), key=lambda r: r["_fetched"])
    if len(inca_runs) < 2:
        print("\n=== INCA-Analyse: nachtraegliche Aenderungen veroeffentlichter Stundenwerte ===")
        print("(noch keine passenden Daten; INCA wird ab Dateiversion 4 mitgeloggt)")
        return
    models = sorted({r["inca"].get("model", INCA_V1) for r in inca_runs})
    for model in models:
        subset = [r for r in inca_runs if r["inca"].get("model", INCA_V1) == model]
        param = INCA_PARAMS.get(model, "RR")
        print(f"\n=== INCA-Analyse {model} ({param}): nachtraegliche Aenderungen "
              f"veroeffentlichter Stundenwerte ===")
        if len(subset) < 2:
            print("(weniger als zwei Laeufe)")
            continue
        _eval_inca_model(subset, stations, param)


def _eval_inca_model(inca_runs, stations, param):
    ids = [st["id"] for st in stations]

    # Latenz: erster Lauf, der die Stunde enthaelt. Obergrenze, weil nur alle ~20 min gesammelt wird;
    # gezaehlt werden nur Stunden, die im Lauf davor noch fehlten.
    latency = []
    seen = set(inca_runs[0]["inca"]["_times"])
    for prev, run in zip(inca_runs, inca_runs[1:]):
        gap = (run["_fetched"] - prev["_fetched"]).total_seconds() / 60
        for t in run["inca"]["_times"]:
            if t not in seen and gap <= 30:
                latency.append((run["_fetched"] - t).total_seconds() / 60)
        seen.update(run["inca"]["_times"])
    if latency:
        latency.sort()
        print(f"Latenz bis zum ersten Erscheinen (Obergrenze, Laeufe im Abstand <= 30 min): "
              f"n={len(latency)}, Median {latency[len(latency) // 2]:.0f} min, "
              f"Maximum {latency[-1]:.0f} min")

    # (Station, Stunde) -> [(Abrufzeit, Wert)] in Abrufreihenfolge
    history = defaultdict(list)
    for run in inca_runs:
        for sid in ids:
            values = run["inca"]["values"].get(sid, {}).get(param)
            if values:
                for t, v in zip(run["inca"]["_times"], values):
                    history[(sid, t)].append((run["_fetched"], v))

    stats = {kind: {"hours": 0, "changed": 0, "filled": 0, "deltas": [], "ages": []}
             for kind in ("nass", "trocken")}
    for (_, t), series in history.items():
        if len(series) < 2:
            continue
        known = [v for _, v in series if v is not None]
        kind = "nass" if known and max(known) >= PRECIP_THRESHOLD else "trocken"
        st = stats[kind]
        st["hours"] += 1
        changed = False
        for (_, a), (fetched, b) in zip(series, series[1:]):
            if a is None and b is not None:
                st["filled"] += 1
            elif a is not None and b is not None and abs(b - a) > INCA_TOLERANCE:
                changed = True
                st["deltas"].append(b - a)
                st["ages"].append((fetched - t).total_seconds() / 3600)
        st["changed"] += changed

    print(f"Stundenwerte mit mindestens zwei Abrufen (nass = irgendwann >= {PRECIP_THRESHOLD} mm):")
    print("Art      Stundenwerte  geaendert  Aenderungen  erhoeht  gesenkt  "
          "mittl. |d| mm  max. |d| mm  null->Wert")
    for kind, st in stats.items():
        d = st["deltas"]
        mean = sum(abs(x) for x in d) / len(d) if d else 0.0
        print(f"{kind:8s} {st['hours']:12d}  {st['changed']:9d}  {len(d):11d}  "
              f"{sum(1 for x in d if x > 0):7d}  {sum(1 for x in d if x < 0):7d}  "
              f"{mean:13.3f}  {max((abs(x) for x in d), default=0.0):11.3f}  {st['filled']:10d}")
    ages = stats["nass"]["ages"] + stats["trocken"]["ages"]
    if ages:
        print("Alter des Stundenwerts, als die Aenderung zum ersten Mal sichtbar war:")
        for lo, hi in INCA_AGE_BUCKETS:
            print(f"  {lo:2d}-{hi:<2d} h: {sum(1 for a in ages if lo <= a < hi)}")

    # Tagessumme seit lokaler Mitternacht, wie sie ein Sensor zeigen wuerde: Sinkt sie von einem
    # Lauf zum naechsten, hat eine Korrektur mehr weggenommen, als die neue Stunde gebracht hat.
    pairs = drops = 0
    worst = 0.0
    last: dict = {}  # sid -> (lokaler Tag, Summe)
    for run in inca_runs:
        day = run["_fetched"].astimezone(LOCAL_TZ).date()
        for sid in ids:
            values = run["inca"]["values"].get(sid, {}).get(param)
            if not values:
                continue
            total = sum(v for t, v in zip(run["inca"]["_times"], values)
                        if v is not None and local_day(t) == day)
            before = last.get(sid)
            if before and before[0] == day:
                pairs += 1
                if total < before[1] - INCA_TOLERANCE:
                    drops += 1
                    worst = max(worst, before[1] - total)
            last[sid] = (day, total)
    print(f"Tagessumme seit lokaler Mitternacht: in {drops} von {pairs} aufeinanderfolgenden "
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
    eval_decay(runs, obs, stations)
    eval_precip(runs, obs, stations)
    eval_inca(runs, stations)
    return 0


if __name__ == "__main__":
    sys.exit(main())
