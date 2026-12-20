#!/usr/bin/env python3
"""Loggt GeoSphere-Prognosen (Nowcast, NWP, Ensemble) und TAWES-Messungen fuer einen spaeteren Vergleich.

Gedacht fuer einen Lauf alle 20 Minuten (siehe README.md). Jeder Lauf schreibt EINE Datei
``<data-dir>/JJJJ/MM/TT/run_HHMM.json.gz`` mit

* der aktuellen Nowcast-Prognose (Temperatur ``t2m``, Niederschlag ``rr``, Niederschlagstyp
  ``pt``) fuer alle Stationen,
* der aktuellen NWP-Prognose (``2t``, Niederschlag ``tp``, Schneefall ``sf``, Wettersymbol ``sy``;
  ab Dateiversion 6 auch Feuchte ``2r``, Wind ``10u``/``10v``, Luftdruck ``msl``, Strahlung
  ``ssrd``) fuer die naechsten 24 Stunden (bis Dateiversion 2: 6 Stunden),
* der aktuellen Ensemble-Prognose (Median ``_p50`` derselben Groessen ohne Niederschlag, ab
  Dateiversion 6) fuer die naechsten 24 Stunden,
* den TAWES-Messungen (``TL``, ``RR``, Taupunkt ``TP``, Luftdruck ``P``) der letzten ~6 Stunden
  (bis Dateiversion 2: ~2 Stunden),
* der INCA-Analyse der letzten 27 Stunden an den Stationskoordinaten (Dateiversion 4: v1 ``RR``,
  Dateiversion 5: v2 ``tp``, ab Dateiversion 6: alle Parameter von v2). Jede Stunde wird so ueber
  viele Laeufe hinweg erneut abgerufen; daraus laesst sich ablesen, wann GeoSphere eine Stunde
  veroeffentlicht und ob sich Werte nachtraeglich aendern (Issues #97, #112),
* der neuesten Stunde laut INCA-Metadaten (``end_time``, ab Dateiversion 6).

``pt``, ``sf`` und ``sy`` (ab Dateiversion 2) dienen dem spaeteren Vergleich der Niederschlagsart
der Modelle mit beobachteten SYNOP-Meldungen; ``TP`` und ``P`` erlauben, fuer dieselben Zeitpunkte
die Feuchttemperatur der Station zu rechnen.

Ausgewertet wird spaeter mit ``analyze.py``: Prognosen eines Laufs gegen die Messungen,
die erst NACH dem Lauf entstanden sind (faire Rueckschau, kein Nachrechnen mit bekannten Werten).

Nur Standardbibliothek. Wenige Abfragen pro Lauf (6), weil die GeoSphere-API ein Rate-Limit hat.

  python forecast_log.py init-stations --out stations.json [--n 25]
  python forecast_log.py collect --data-dir data [--stations stations.json]
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "https://dataset.api.hub.geosphere.at/v1"
HERE = Path(__file__).resolve().parent

# Modell -> (Ressource, Parameter). Die ersten beiden sind Temperatur und Niederschlag.
# pt: Niederschlagstyp (1 Regen, 3 gefrierender Regen, 5 Schnee, 7 Schneeregen, 255 keiner).
# sf: Schneefall (Wasseraequivalent), sy: GeoSphere-Wettersymbol; beide gelten wie tp fuer die
# Stunde, die am Zeitstempel endet.
NOWCAST = ("nowcast-v1-15min-1km", ("t2m", "rr", "pt"))
# ssrd: Mittel ueber die Stunde, die am Zeitstempel endet (INCA dagegen: Momentanwert, #111).
NWP = ("nwp-v2-1h-1km", ("2t", "tp", "sf", "sy", "2r", "10u", "10v", "msl", "ssrd"))
ENSEMBLE = ("ensemble-v2-1h-1km", ("2t_p50", "2r_p50", "10u_p50", "10v_p50", "msl_p50", "ssrd_p50"))
NWP_STEPS = 25          # aktuelle Stunde + 24 Stunden (fuer das Abklingen der Angleichung, #92)
OBS_PARAMS = "TL,RR,TP,P"
# Ueberlappt mit dem Vorlauf, damit verpasste Laeufe keine Luecke hinterlassen. 6 h, weil die
# Windows-Aufgabe nachts ausfallen kann (PC aus) und dann nur der stuendliche Reserve-Zeitplan
# laeuft, den GitHub oft erst nach Stunden startet.
OBS_WINDOW_MIN = 370
# INCA-Analyse v2: tp ist die Summe der Stunde, die am Zeitstempel endet (gleiche Stempelung wie
# RR aus v1, das gegen TAWES geprueft wurde, #97; v1 wird Ende Dezember 2026 eingestellt).
# 27 h, damit jeder Lauf den ganzen lokalen Tag seit Mitternacht enthaelt: Eine Tagessumme sinkt
# auch dann, wenn die erste Stunde des Tages erst am spaeten Abend korrigiert wird.
INCA = ("inca-v2-1h-1km", ("2t", "2r", "2d", "10u", "10v", "msl", "ssrd", "tp"))
INCA_WINDOW_H = 27
OPTIONAL_TRIES = 2  # verzichtbare Abfragen nur einmal wiederholen
TIMEOUT_S = 60
MIN_TIMEOUT_S = 10
# Zeitbudget fuer alle Abfragen zusammen. Haengt GeoSphere, braeche sonst das Zeitlimit des Workflows
# (15 min) den Lauf ab, bevor die Datei geschrieben ist. Jede Abfrage laesst den folgenden je
# RESERVE_S uebrig, damit auch die letzte noch einen vollen Versuch bekommt.
BUDGET_S = 600
RESERVE_S = TIMEOUT_S + 5
ALWAYS_INCLUDE = "11389"  # ST.POELTEN LANDHAUS, Station des Users
USER_AGENT = "geosphere-forecast-log/1.0"


def fetch(url: str, tries: int = 4, deadline: float = math.inf) -> dict:
    """GET mit Wiederholung bei Rate-Limit (429) und Serverfehlern, hoechstens bis ``deadline``
    (``time.monotonic()``). Einen Versuch gibt es immer."""
    delay = 15
    for attempt in range(tries):
        timeout = max(MIN_TIMEOUT_S, min(TIMEOUT_S, deadline - time.monotonic()))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            if isinstance(err, urllib.error.HTTPError) and err.code not in (429, 500, 502, 503, 504):
                raise
            if attempt == tries - 1 or time.monotonic() + delay + MIN_TIMEOUT_S > deadline:
                raise
        time.sleep(delay)
        delay *= 2
    raise RuntimeError("unreachable")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fetch_forecast(model: str, params: tuple[str, ...], stations: list[dict], keep: int | None,
                   tries: int = 4, deadline: float = math.inf) -> dict:
    """Mehrpunkt-Abfrage: ein Request fuer alle Stationen. Reihenfolge der Antwort = Reihenfolge der Punkte."""
    query = [("parameters", ",".join(params)), ("output_format", "geojson")]
    query += [("lat_lon", f"{s['lat']},{s['lon']}") for s in stations]
    data = fetch(f"{BASE}/timeseries/forecast/{model}?{urllib.parse.urlencode(query)}", tries, deadline)
    features = data["features"]
    if len(features) != len(stations):
        raise ValueError(f"{model}: {len(features)} Features fuer {len(stations)} Stationen")
    times = data["timestamps"][:keep]
    values = {}
    for station, feature in zip(stations, features):
        got = feature["properties"]["parameters"]
        values[station["id"]] = {p: got[p]["data"][:keep] for p in params if p in got}
    return {"model": model, "ref": data.get("reference_time"), "times": times, "values": values}


def fetch_obs(stations: list[dict], end: datetime, deadline: float = math.inf) -> dict:
    """TAWES-Messungen (10 min) der letzten OBS_WINDOW_MIN Minuten, alle Stationen in einem Request."""
    start = end - timedelta(minutes=OBS_WINDOW_MIN)
    query = urllib.parse.urlencode({
        "parameters": OBS_PARAMS,
        "station_ids": ",".join(s["id"] for s in stations),
        "start": start.strftime("%Y-%m-%dT%H:%M"),
        "end": end.strftime("%Y-%m-%dT%H:%M"),
        "output_format": "geojson",
    })
    data = fetch(f"{BASE}/station/historical/tawes-v1-10min?{query}", deadline=deadline)
    values = {}
    for feature in data["features"]:
        sid = str(feature["properties"]["station"])
        values[sid] = {p: v["data"] for p, v in feature["properties"]["parameters"].items()}
    return {"times": data["timestamps"], "values": values}


def fetch_inca(stations: list[dict], end: datetime, deadline: float = math.inf) -> dict:
    """INCA-Analyse (1 h) der letzten INCA_WINDOW_H Stunden, alle Stationen in einem Request.

    Die Zeitstempel bleiben wie geliefert: Die Reihe endet an der letzten veroeffentlichten Stunde.
    So bleibt "noch nicht veroeffentlicht" (Stunde fehlt) von "als null veroeffentlicht" getrennt.
    ``fetched_at`` haelt fest, wann die Antwort da war: Nach Wiederholungen bei den Abfragen davor
    kann das Minuten nach dem Start des Laufs sein und wuerde die Verzoegerung verfaelschen.
    """
    model, params = INCA
    start = end - timedelta(hours=INCA_WINDOW_H)
    query = [
        ("parameters", ",".join(params)),
        ("start", start.strftime("%Y-%m-%dT%H:%M")),
        ("end", end.strftime("%Y-%m-%dT%H:%M")),
        ("output_format", "geojson"),
    ]
    query += [("lat_lon", f"{s['lat']},{s['lon']}") for s in stations]
    data = fetch(f"{BASE}/timeseries/historical/{model}?{urllib.parse.urlencode(query)}", deadline=deadline)
    features = data["features"]
    if len(features) != len(stations):
        raise ValueError(f"{model}: {len(features)} Features fuer {len(stations)} Stationen")
    values = {
        station["id"]: {p: feature["properties"]["parameters"][p]["data"] for p in params
                        if p in feature["properties"]["parameters"]}
        for station, feature in zip(stations, features)
    }
    return {"model": model, "fetched_at": utc_now(), "times": data["timestamps"], "values": values}


def fetch_inca_meta(deadline: float = math.inf) -> dict:
    """Neueste Stunde des INCA-Datensatzes laut Metadaten (Zeitstempel der Stunde, keine Uhrzeit)."""
    model = INCA[0]
    data = fetch(f"{BASE}/timeseries/historical/{model}/metadata", OPTIONAL_TRIES, deadline)
    if not data.get("end_time"):
        raise ValueError(f"{model}: Metadaten ohne end_time")
    return {"model": model, "fetched_at": utc_now(), "end_time": data["end_time"]}


def collect(data_dir: Path, stations_file: Path) -> int:
    stations = json.loads(stations_file.read_text("utf-8"))
    now = datetime.now(timezone.utc)
    started = time.monotonic()

    def deadline(following: int) -> float:
        """Ende der Zeit fuer eine Abfrage, nach der noch ``following`` weitere kommen."""
        return started + BUDGET_S - following * RESERVE_S

    run: dict = {
        # 2: pt, sf, sy, TP, P; 3: NWP bis +24 h, Messungen der letzten 6 h; 4: INCA-Analyse RR (v1);
        # 5: INCA-Analyse tp (v2); 6: alle INCA-Parameter, inca_meta, Ensemble, mehr NWP-Parameter
        "version": 6,
        "fetched_at": now.isoformat(timespec="seconds"),
        "nowcast": None, "nwp": None, "ensemble": None, "obs": None, "inca": None, "inca_meta": None,
        "errors": [],
    }
    for key, (model, params), keep, tries, following in (
        ("nowcast", NOWCAST, None, 4, 5), ("nwp", NWP, NWP_STEPS, 4, 4),
        ("ensemble", ENSEMBLE, NWP_STEPS, OPTIONAL_TRIES, 3),
    ):
        try:
            run[key] = fetch_forecast(model, params, stations, keep, tries, deadline(following))
        except Exception as err:  # noqa: BLE001 - ein Teilausfall soll den Lauf nicht abbrechen
            run["errors"].append(f"{key}: {err!r}")
            print(f"::warning::{key} fehlgeschlagen: {err!r}")
        time.sleep(1)
    end = now.replace(minute=now.minute - now.minute % 10, second=0, microsecond=0)
    try:
        run["obs"] = fetch_obs(stations, end, deadline(2))
    except Exception as err:  # noqa: BLE001
        run["errors"].append(f"obs: {err!r}")
        print(f"::warning::obs fehlgeschlagen: {err!r}")
    time.sleep(1)
    try:
        run["inca"] = fetch_inca(stations, now.replace(minute=0, second=0, microsecond=0), deadline(1))
    except Exception as err:  # noqa: BLE001
        run["errors"].append(f"inca: {err!r}")
        print(f"::warning::inca fehlgeschlagen: {err!r}")
    # Direkt nach der Zeitreihe, damit der Vergleich "Metadaten gegen Daten" denselben Moment trifft
    try:
        run["inca_meta"] = fetch_inca_meta(deadline(0))
    except Exception as err:  # noqa: BLE001
        run["errors"].append(f"inca_meta: {err!r}")
        print(f"::warning::inca_meta fehlgeschlagen: {err!r}")

    path = data_dir / f"{now:%Y}" / f"{now:%m}" / f"{now:%d}" / f"run_{now:%H%M}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(run, fh, separators=(",", ":"))
    # Stationsliste mitspeichern, damit der Datenbestand allein auswertbar ist
    copy = data_dir / "stations.json"
    if not copy.exists() or copy.read_text("utf-8") != stations_file.read_text("utf-8"):
        copy.write_text(stations_file.read_text("utf-8"), "utf-8")

    ok = [k for k in ("nowcast", "nwp", "ensemble", "obs", "inca", "inca_meta") if run[k]]
    print(f"{path}  ok={ok}  fehler={len(run['errors'])}  {path.stat().st_size / 1024:.1f} KiB")
    return 0 if ok else 1


def init_stations(out: Path, n: int) -> int:
    """n aktive Stationen gleichmaessig ueber die Hoehe verteilt (Flachland bis Gipfel) + Pflichtstation."""
    meta = fetch(f"{BASE}/station/current/tawes-v1-10min/metadata")
    active = [s for s in meta["stations"] if s.get("is_active") and s.get("lat") and s.get("lon")]
    active.sort(key=lambda s: (s.get("altitude") or 0, str(s["id"])))
    picked = {str(active[round(i * (len(active) - 1) / (n - 1))]["id"]) for i in range(n)}
    if ALWAYS_INCLUDE not in picked:
        by_id = {str(s["id"]): s for s in active}
        alt = by_id[ALWAYS_INCLUDE].get("altitude") or 0
        nearest = min(picked, key=lambda i: abs((by_id[i].get("altitude") or 0) - alt))
        picked.discard(nearest)
        picked.add(ALWAYS_INCLUDE)
    chosen = [
        {"id": str(s["id"]), "name": s["name"], "lat": s["lat"], "lon": s["lon"],
         "alt": s.get("altitude") or 0}
        for s in active if str(s["id"]) in picked
    ]
    chosen.sort(key=lambda s: s["alt"])
    out.write_text(json.dumps(chosen, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(f"{len(chosen)} Stationen -> {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_init = sub.add_parser("init-stations", help="Stationsliste erzeugen")
    p_init.add_argument("--out", type=Path, default=HERE / "stations.json")
    p_init.add_argument("--n", type=int, default=25)
    p_col = sub.add_parser("collect", help="Prognosen und Messungen eines Laufs speichern")
    p_col.add_argument("--data-dir", type=Path, required=True)
    p_col.add_argument("--stations", type=Path, default=HERE / "stations.json")
    args = parser.parse_args()
    if args.cmd == "init-stations":
        return init_stations(args.out, args.n)
    return collect(args.data_dir, args.stations)


if __name__ == "__main__":
    sys.exit(main())
