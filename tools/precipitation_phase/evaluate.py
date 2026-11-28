#!/usr/bin/env python3
"""Niederschlagsart: Schwellen der Integration gegen SYNOP-Beobachtungen prüfen.

    python tools/precipitation_phase/evaluate.py download --out <ordner>
    python tools/precipitation_phase/evaluate.py evaluate --data-dir <ordner>

`download` lädt stündliche SYNOP-Daten (`synop-v1-1h`: ww, T, Td, Pg) aller
aktiven Stationen für die Winter (Nov–Apr) und speichert eine CSV pro Monat.
`evaluate` passt die Schwellen an allen Wintern außer dem letzten an und
prüft sie am letzten. Die Feuchttemperatur kommt aus demselben Modul wie in
der Integration. Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import argparse
import calendar
import csv
import glob
import importlib.util
import json
import math
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

API = "https://dataset.api.hub.geosphere.at/v1/station/historical/synop-v1-1h"
MONTHS = (11, 12, 1, 2, 3, 4)
CLASSES = ("rain", "sleet", "snow")

_spec = importlib.util.spec_from_file_location(
    "precipitation_phase",
    Path(__file__).resolve().parents[2]
    / "custom_components/geosphere_austria_plus/precipitation_phase.py",
)
assert _spec and _spec.loader
pp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pp)


# ---------------------------------------------------------------------------
# ww (Wetter zur Beobachtungszeit) → Phase
# ---------------------------------------------------------------------------

def phase_from_ww(ww: int) -> str | None:
    """Nur Codes, die in WMO 4677 (bemannt) und 4680 (automatisch) dasselbe heißen.

    Ausgeschlossen: 40–49 (4677 Nebel, 4680 Niederschlag), 80 (4680 Schauer
    unbekannter Art), 54–57, 64–65, 67, 74–76, 78–79, 83–84, 87 und höher.
    66 (gefrierender Regen) wird gezählt, aber nicht bewertet.
    """
    if 50 <= ww <= 53 or ww == 58 or 60 <= ww <= 63 or ww in (81, 82):
        return "rain"
    if ww in (68, 69):
        return "sleet"
    if 70 <= ww <= 73 or ww in (77, 85, 86):
        return "snow"
    if ww == 66:
        return "freezing"
    return None


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------

def download(out: Path, winters: list[int]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.json"
    if not meta_path.exists():
        with urllib.request.urlopen(f"{API}/metadata", timeout=60) as resp:
            meta_path.write_bytes(resp.read())
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    ids = ",".join(s["id"] for s in meta["stations"] if s["is_active"])
    for winter in winters:
        for month in MONTHS:
            year = winter if month >= 11 else winter + 1
            path = out / f"{year}-{month:02d}.csv"
            if path.exists() and path.stat().st_size:
                continue
            last = calendar.monthrange(year, month)[1]
            url = (
                f"{API}?parameters=ww,T,Td,Pg&station_ids={ids}"
                f"&start={year}-{month:02d}-01T00:00&end={year}-{month:02d}-{last}T23:00"
                "&output_format=csv"
            )
            with urllib.request.urlopen(url, timeout=300) as resp:
                path.write_bytes(resp.read())
            print(f"{path.name}: {path.stat().st_size // 1024} KiB")
            time.sleep(1)  # API-Limit: 5/s, 240/h


# ---------------------------------------------------------------------------
# evaluate
# ---------------------------------------------------------------------------

def load(data_dir: Path) -> list[dict]:
    meta = json.loads((data_dir / "meta.json").read_text(encoding="utf-8"))
    altitude = {
        s["id"]: float(s["altitude"]) if s.get("altitude") is not None else math.nan
        for s in meta["stations"]
    }
    es = pp._saturation_vapour_pressure
    rows = []
    for name in sorted(glob.glob(str(data_dir / "20??-??.csv"))):
        year, month = map(int, Path(name).stem.split("-"))
        winter = year if month >= 11 else year - 1
        with open(name, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if not (r["ww"] and r["T"] and r["Td"]):
                    continue
                phase = phase_from_ww(int(float(r["ww"])))
                if phase is None:
                    continue
                t, td = float(r["T"]), float(r["Td"])
                if td > t + 0.5:  # unplausibel
                    continue
                p = float(r["Pg"]) if r["Pg"] else None
                rows.append({
                    "winter": winter, "phase": phase, "t": t,
                    "rh": 100 * es(min(td, t)) / es(t),
                    "tw": pp.wet_bulb_temperature(t, dew_point=td, pressure=p),
                    "z": altitude.get(r["station"], math.nan),
                })
    return rows


def score(data: list[dict], predict) -> dict:
    cm: dict[str, Counter] = defaultdict(Counter)
    for r in data:
        cm[r["phase"]][predict(r)] += 1
    n = len(data)
    hits = sum(cm[c][c] for c in CLASSES)
    chance = sum(
        sum(cm[c].values()) * sum(cm[o][c] for o in CLASSES) for c in CLASSES
    ) / n / n
    predicted_sleet = sum(cm[c]["sleet"] for c in CLASSES)
    return {
        "acc": hits / n,
        "hss": (hits / n - chance) / (1 - chance),
        "gross": (cm["rain"]["snow"] + cm["snow"]["rain"]) / n,
        "recall": {c: cm[c][c] / max(1, sum(cm[c].values())) for c in CLASSES},
        "sleet_precision": cm["sleet"]["sleet"] / predicted_sleet if predicted_sleet else math.nan,
    }


def bands(var: str, snow_max: float, sleet_max: float):
    return lambda r: "snow" if r[var] <= snow_max else ("sleet" if r[var] <= sleet_max else "rain")


def steps(lo: float, hi: float, step: float = 0.1) -> list[float]:
    return [round(lo + i * step, 2) for i in range(int(round((hi - lo) / step)) + 1)]


def best_threshold(data: list[dict], var: str, lo: float, hi: float) -> float:
    """50-%-Schwelle Schnee/Regen (Schneeregen weggelassen): wenigste Fehler."""
    sub = [r for r in data if r["phase"] in ("rain", "snow")]
    return min(
        steps(lo, hi),
        key=lambda th: sum((r[var] <= th) != (r["phase"] == "snow") for r in sub),
    )


def evaluate(data_dir: Path) -> None:
    rows = load(data_dir)
    winters = sorted({r["winter"] for r in rows})
    if len(winters) < 2:
        raise SystemExit("Mindestens zwei Winter im Datenordner nötig (Training + Test).")
    test_winter = winters[-1]
    train = [r for r in rows if r["winter"] != test_winter and r["phase"] != "freezing"]
    test = [r for r in rows if r["winter"] == test_winter and r["phase"] != "freezing"]
    print(f"Fälle: {len(rows)}  {dict(Counter(r['phase'] for r in rows))}")
    print(f"Training {winters[:-1]}: {len(train)}   Test {test_winter}/{(test_winter + 1) % 100:02d}: {len(test)}\n")

    t50 = best_threshold(train, "t", -3, 5)
    tw50 = best_threshold(train, "tw", -3, 5)
    schemes = {
        "Lufttemperatur ≤ 1,0 °C": bands("t", 1.0, 1.0),
        f"Lufttemperatur ≤ {t50} °C (angepasst)": bands("t", t50, t50),
        f"Tw ≤ {tw50} °C (angepasst)": bands("tw", tw50, tw50),
        f"Tw: Schnee ≤ {pp.SNOW_MAX_WET_BULB_C}, Schneeregen ≤ {pp.SLEET_MAX_WET_BULB_C} °C (Integration)":
            bands("tw", pp.SNOW_MAX_WET_BULB_C, pp.SLEET_MAX_WET_BULB_C),
    }
    print(
        f"{'Schema (Test-Winter)':62} {'Treffer':>8} {'HSS':>6} {'vertauscht':>10}"
        f" {'SR-Recall':>10} {'SR-Präz.':>9}"
    )
    for name, predict in schemes.items():
        s = score(test, predict)
        prec = f"{s['sleet_precision']:9.1%}" if not math.isnan(s["sleet_precision"]) else f"{'–':>9}"
        print(
            f"{name:62} {s['acc']:8.1%} {s['hss']:6.3f} {s['gross']:10.1%}"
            f" {s['recall']['sleet']:10.1%} {prec}"
        )

    print("\n50-%-Schwelle Schnee/Regen nach Stationshöhe (alle Winter):")
    for lo, hi in ((0, 400), (400, 800), (800, 1300), (1300, 4000)):
        sub = [r for r in rows if lo <= r["z"] < hi]
        print(f"  {lo:4}–{hi:4} m  n={len(sub):6}  T {best_threshold(sub, 't', -3, 6):4.1f} °C"
              f"   Tw {best_threshold(sub, 'tw', -3, 6):4.1f} °C")

    print("\n50-%-Lufttemperaturschwelle nach relativer Feuchte (alle Winter):")
    for lo, hi in ((0, 70), (70, 80), (80, 90), (90, 95), (95, 101)):
        sub = [r for r in rows if lo <= r["rh"] < hi]
        print(f"  RH {lo:3}–{hi:3} %  n={len(sub):6}  T {best_threshold(sub, 't', -3, 8):4.1f} °C")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("download")
    d.add_argument("--out", type=Path, required=True)
    d.add_argument("--winters", type=int, nargs="+", default=[2023, 2024, 2025],
                   help="Startjahr je Winter (2025 = Nov 2025 bis Apr 2026)")
    e = sub.add_parser("evaluate")
    e.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "download":
        download(args.out, args.winters)
    else:
        evaluate(args.data_dir)


if __name__ == "__main__":
    main()
