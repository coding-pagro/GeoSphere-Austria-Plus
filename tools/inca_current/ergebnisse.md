# INCA v2 als aktueller Wert: Ergebnisse

Erzeugt von `evaluate.py`, nicht von Hand ändern. Einordnung: [README.md](README.md).

Zeitraum 2026-10-01 bis 2026-12-26 (UTC), 25 Stationen, 765 gehaltene NWP-Läufe, Skriptversion 1. Vorläufig bis zur Prüfung im Sommer.

## Abdeckung

| Größe | Stationen | Stationstage | davon ausgeschlossen (< 80 %) |
|---|---|---|---|
| Temperatur (°C) | 25 | 2172 | 3 |
| Feuchte (%-Pkt.) | 25 | 2172 | 3 |
| Taupunkt (°C) | 24 | 2083 | 5 |
| Windgeschwindigkeit (m/s) | 25 | 2112 | 63 |
| Windrichtung (°) | 25 | 2107 | 68 |
| Druck (Meereshöhe) (hPa) | 13 | 1131 | 0 |
| Strahlung (W/m²) | 21 | 1821 | 6 |

Beim Druck ausgeschlossen, weil `PRED` dort kein Meereshöhendruck ist: 11367 (969 m, Median 851 hPa), 11173 (1034 m, Median 852 hPa), 11348 (1151 m, Median 852 hPa), 11311 (1304 m, Median 852 hPa), 11180 (1547 m, Median 851 hPa), 11127 (1941 m, Median 852 hPa), 11318 (3437 m, Median 712 hPa).

## 1. Stempelung und Mittelung

MAE gegen TAWES, gleiche Stunden für alle Fenster. Minuten relativ zum INCA-Stempel.

| Größe | bestes Fenster | MAE | Einzelwert 0 | rückw. 60 | zentr. 60 | vorw. 60 | n |
|---|---|---|---|---|---|---|---|
| Temperatur (°C) | Einzelwert -10 | 0,23 | 0,25 | 0,33 | 0,29 | 0,52 | 51584 |
| Feuchte (%-Pkt.) | Einzelwert +0 | 0,97 | 0,97 | 1,88 | 1,37 | 2,31 | 51588 |
| Taupunkt (°C) | Einzelwert +0 | 0,26 | 0,26 | 0,34 | 0,30 | 0,43 | 49449 |
| Windgeschwindigkeit (m/s) | rückwärts 20 | 0,59 | 0,64 | 0,64 | 0,62 | 0,73 | 50143 |
| Windrichtung (°) | Einzelwert -10 | 9,95 | 11,06 | 11,06 | 10,76 | 13,55 | 15895 |
| Druck (Meereshöhe) (hPa) | Einzelwert -10 | 0,07 | 0,11 | 0,17 | 0,14 | 0,34 | 26825 |
| Strahlung (W/m²) | Einzelwert +0 | 4,52 | 4,52 | 34,86 | 18,05 | 45,96 | 17248 |

Strahlung, Bias (W/m²). Gegensätzliche Vorzeichen zeigen einen Zeitversatz:

| Fenster | vormittags | nachmittags |
|---|---|---|
| Einzelwert +0 | +0,1 | −0,9 |
| Einzelwert +10 | −9,4 | +8,4 |
| rückwärts 60 | +24,2 | −21,9 |
| zentriert 60 | −4,7 | +4,4 |
| vorwärts 60 | −33,4 | +32,6 |

Windausrichtung (17 Stationen mit mindestens 50 Stunden, TAWES ≥ 3 m/s, INCA ≥ 2 m/s): Median des mittleren Richtungsfehlers +0,4°, Spanne −27° bis +17°. Steigung gegen die Meridiankonvergenz (−2,3° bis +2,6°): +0,9 ± 1,6 (Standardfehler). Null hieße Ost/Nord, Betrag eins hieße Gitterachsen.

## 2. Fehler nach Alter

MAE je Alter in Minuten.

| Größe | 0 | 30 | 60 | 90 | 110 | 120 | 150 | 180 | 210 | 240 |
|---|---|---|---|---|---|---|---|---|---|---|
| Temperatur (°C) | 0,25 | 0,50 | 0,74 | 0,97 | 1,11 | 1,19 | 1,40 | 1,61 | 1,80 | 1,98 |
| Temperatur (°C), Tag | 0,28 | 0,64 | 0,97 | 1,27 | 1,45 | 1,55 | 1,81 | 2,04 | 2,27 | 2,46 |
| Temperatur (°C), Nacht | 0,24 | 0,42 | 0,59 | 0,77 | 0,89 | 0,95 | 1,14 | 1,32 | 1,49 | 1,66 |
| Feuchte (%-Pkt.) | 0,97 | 2,35 | 3,32 | 4,24 | 4,81 | 5,10 | 5,91 | 6,69 | 7,41 | 8,08 |
| Taupunkt (°C) | 0,26 | 0,44 | 0,59 | 0,72 | 0,81 | 0,85 | 0,97 | 1,08 | 1,19 | 1,29 |
| Windgeschwindigkeit (m/s) | 0,64 | 0,79 | 0,86 | 0,90 | 0,94 | 0,95 | 0,99 | 1,03 | 1,06 | 1,09 |
| Windrichtung (°) | 17,02 | 29,25 | 33,52 | 37,23 | 39,01 | 40,12 | 42,86 | 44,94 | 47,56 | 49,11 |
| Druck (Meereshöhe) (hPa) | 0,11 | 0,32 | 0,51 | 0,70 | 0,83 | 0,89 | 1,07 | 1,25 | 1,41 | 1,57 |
| Strahlung (W/m²), Tag | 4,52 | 46,54 | 71,61 | 94,50 | 107,89 | 113,65 | 129,61 | 143,30 | 152,21 | 160,47 |

## 3. Betriebsfehler (Alter 30–110 min)

| Größe | Zeit | MAE | Bias | RMSE | P90 | P95 | n |
|---|---|---|---|---|---|---|---|
| Temperatur (°C) | alle | 0,81 | −0,02 | 1,25 | 1,90 | 2,70 | 468452 |
| Temperatur (°C) | Tag | 1,06 | −0,57 | 1,54 | 2,50 | 3,30 | 184898 |
| Temperatur (°C) | Nacht | 0,65 | +0,34 | 1,01 | 1,50 | 2,10 | 283554 |
| Feuchte (%-Pkt.) | alle | 3,61 | +0,21 | 5,69 | 8,84 | 12,19 | 468456 |
| Feuchte (%-Pkt.) | Tag | 4,50 | +1,69 | 6,74 | 10,86 | 14,44 | 184904 |
| Feuchte (%-Pkt.) | Nacht | 3,03 | −0,76 | 4,88 | 7,21 | 10,19 | 283552 |
| Taupunkt (°C) | alle | 0,63 | +0,07 | 1,05 | 1,40 | 1,90 | 449162 |
| Taupunkt (°C) | Tag | 0,72 | −0,19 | 1,13 | 1,60 | 2,20 | 177283 |
| Taupunkt (°C) | Nacht | 0,57 | +0,23 | 0,99 | 1,30 | 1,70 | 271879 |
| Windgeschwindigkeit (m/s) | alle | 0,87 | +0,19 | 1,54 | 1,87 | 2,79 | 455465 |
| Windgeschwindigkeit (m/s) | Tag | 0,89 | +0,13 | 1,56 | 1,90 | 2,78 | 180298 |
| Windgeschwindigkeit (m/s) | Nacht | 0,85 | +0,23 | 1,53 | 1,84 | 2,80 | 275167 |
| Windrichtung (°) | alle | 34,60 | +1,36 | 53,90 | 98,91 | 139,53 | 261781 |
| Windrichtung (°) | Tag | 35,68 | −0,01 | 54,71 | 99,57 | 139,96 | 114040 |
| Windrichtung (°) | Nacht | 33,78 | +2,42 | 53,26 | 98,05 | 139,09 | 147741 |
| Druck (Meereshöhe) (hPa) | alle | 0,58 | −0,02 | 0,79 | 1,30 | 1,60 | 243785 |
| Druck (Meereshöhe) (hPa) | Tag | 0,65 | +0,23 | 0,87 | 1,40 | 1,80 | 96079 |
| Druck (Meereshöhe) (hPa) | Nacht | 0,53 | −0,18 | 0,74 | 1,20 | 1,50 | 147706 |
| Strahlung (W/m²) | Tag | 78,74 | −5,22 | 113,63 | 194,00 | 251,00 | 154796 |
| Windrichtung, INCA ≥ 0,5 m/s (°) | alle | 31,74 | +1,59 | 50,22 | 86,57 | 130,87 | 244646 |

Strahlung relativ zum Tagesmittel (165 W/m²): nMAE 48 %.

Windrichtung: 17135 Fälle mit INCA-Wind unter 0,5 m/s bei gemessenem Wind ab 1 m/s.

Druck nach Stationshöhe:

| Höhe | MAE (hPa) | Bias | n |
|---|---|---|---|
| <500 m | 0,53 | −0,01 | 131237 |
| 500-1000 m | 0,62 | −0,03 | 112548 |
| >1000 m | – | – | 0 |

## 4. Alterslimit von 180 min

INCA-Temperatur gegen den ersten NWP-Schritt, Alter 150–180 min.

| Zeit | INCA | NWP | Differenz | 95-%-Intervall | INCA besser | Tage | n |
|---|---|---|---|---|---|---|---|
| alle | 1,14 | 1,62 | −0,49 | −0,604 bis −0,350 | ja | 50 | 75952 |
| Tag | 1,49 | 1,70 | −0,20 | −0,356 bis −0,030 | ja | 49 | 27065 |
| Nacht | 0,94 | 1,58 | −0,64 | −0,765 bis −0,499 | ja | 50 | 48887 |

**Limit von 180 min hält.**

Differenz INCA − NWP je Alter (°C):

| Alter (min) | alle | 95-%-Intervall | Tag | 95-%-Intervall |
|---|---|---|---|---|
| 110 | −0,75 | −0,87 bis −0,63 | −0,56 | −0,70 bis −0,42 |
| 120 | −0,71 | −0,83 bis −0,58 | −0,49 | −0,64 bis −0,33 |
| 150 | −0,55 | −0,67 bis −0,42 | −0,26 | −0,41 bis −0,09 |
| 180 | −0,42 | −0,54 bis −0,28 | −0,13 | −0,29 bis +0,05 |
| 210 | −0,29 | −0,41 bis −0,14 | +0,08 | −0,09 bis +0,29 |
| 240 | −0,17 | −0,30 bis −0,02 | +0,16 | −0,01 bis +0,37 |

## 5. Wertebereich

| Parameter | Minimum | Maximum | fehlende Stunden |
|---|---|---|---|
| `2t` | −19,50 | 26,60 | 0 |
| `2r` | 0,50 | 100,00 | 0 |
| `2d` | −61,50 | 15,90 | 0 |
| `10u` | −12,00 | 19,50 | 0 |
| `10v` | −21,30 | 21,90 | 0 |
| `msl` | 98990,00 | 104530,00 | 25 |
| `ssrd` | 0,00 | 752,00 | 25 |

| Prüfung | Fälle von 52200 |
|---|---|
| 2r < 0 | 0 |
| 2r > 100 | 0 |
| 2r > 105 | 0 |
| 2d > 2t | 1 |
| ssrd < 0 | 0 |
| Wind genau 0 | 529 |
| Wind > 0 und < 0,5 m/s | 9177 |

## 6. Voreinstellung der Sensoren

Gepaarte Differenz des MAE im Betriebsbereich (30–110 min), Bootstrap über ganze Tage.

| Größe | Auswahl | INCA | NWP | Differenz | 95-%-Intervall | INCA besser | Tage | n |
|---|---|---|---|---|---|---|---|---|
| Temperatur (°C) | alle | 0,66 | 1,62 | −0,97 | −1,08 bis −0,84 | ja | 50 | 170906 |
| Temperatur (°C) | Tag | 0,85 | 1,70 | −0,84 | −0,96 bis −0,70 | ja | 49 | 60690 |
| Temperatur (°C) | Nacht | 0,55 | 1,58 | −1,04 | −1,16 bis −0,90 | ja | 50 | 110216 |
| Temperatur (°C) | < 600 m | 0,61 | 1,60 | −0,98 | −1,14 bis −0,82 | ja | 50 | 82332 |
| Temperatur (°C) | ≥ 600 m | 0,69 | 1,65 | −0,95 | −1,06 bis −0,83 | ja | 50 | 88574 |
| Feuchte (%-Pkt.) | alle | 2,62 | 7,57 | −4,94 | −5,48 bis −4,44 | ja | 14 | 68892 |
| Feuchte (%-Pkt.) | Tag | 3,00 | 8,08 | −5,07 | −5,85 bis −4,39 | ja | 13 | 23544 |
| Feuchte (%-Pkt.) | Nacht | 2,43 | 7,30 | −4,87 | −5,34 bis −4,38 | ja | 14 | 45348 |
| Feuchte (%-Pkt.) | < 600 m | 2,36 | 6,04 | −3,68 | −4,11 bis −3,24 | ja | 14 | 33068 |
| Feuchte (%-Pkt.) | ≥ 600 m | 2,87 | 8,97 | −6,10 | −7,00 bis −5,31 | ja | 14 | 35824 |
| Windgeschwindigkeit (m/s) | alle | 0,97 | 1,06 | −0,09 | −0,15 bis −0,02 | ja | 14 | 65714 |
| Windgeschwindigkeit (m/s) | Tag | 0,99 | 1,09 | −0,09 | −0,18 bis −0,01 | ja | 13 | 22460 |
| Windgeschwindigkeit (m/s) | Nacht | 0,96 | 1,04 | −0,08 | −0,14 bis −0,02 | ja | 14 | 43254 |
| Windgeschwindigkeit (m/s) | < 600 m | 0,68 | 0,97 | −0,29 | −0,39 bis −0,20 | ja | 14 | 30313 |
| Windgeschwindigkeit (m/s) | ≥ 600 m | 1,21 | 1,13 | +0,09 | −0,02 bis +0,20 | nein | 14 | 35401 |
| Windrichtung (°) | alle | 34,69 | 45,73 | −11,04 | −12,83 bis −9,56 | ja | 14 | 36843 |
| Windrichtung (°) | Tag | 34,84 | 46,25 | −11,41 | −14,43 bis −8,62 | ja | 13 | 13254 |
| Windrichtung (°) | Nacht | 34,60 | 45,44 | −10,84 | −12,38 bis −9,35 | ja | 14 | 23589 |
| Windrichtung (°) | < 600 m | 35,30 | 50,27 | −14,97 | −17,11 bis −12,82 | ja | 14 | 17884 |
| Windrichtung (°) | ≥ 600 m | 34,11 | 41,45 | −7,34 | −9,45 bis −5,60 | ja | 14 | 18959 |
| Druck (Meereshöhe) (hPa) | alle | 0,59 | 1,27 | −0,68 | −0,83 bis −0,53 | ja | 14 | 35817 |
| Druck (Meereshöhe) (hPa) | Tag | 0,62 | 1,21 | −0,58 | −0,72 bis −0,43 | ja | 13 | 12219 |
| Druck (Meereshöhe) (hPa) | Nacht | 0,57 | 1,30 | −0,74 | −0,91 bis −0,57 | ja | 14 | 23598 |
| Druck (Meereshöhe) (hPa) | < 600 m | 0,58 | 1,14 | −0,57 | −0,71 bis −0,42 | ja | 14 | 24802 |
| Druck (Meereshöhe) (hPa) | ≥ 600 m | 0,61 | 1,56 | −0,95 | −1,17 bis −0,71 | ja | 14 | 11015 |

| Sensor | Voreinstellung nach der Regel |
|---|---|
| Temperatur | an |
| Feuchte | an |
| Taupunkt | an |
| Windgeschwindigkeit | an |
| Windrichtung | an |
| Druck (Meereshöhe) | an |
| Strahlung | aus (festgelegt) |

| Größe | Stationen, an denen NWP mindestens gleich gut ist (INCA gegen NWP) |
|---|---|
| Temperatur (°C) | keine |
| Feuchte (%-Pkt.) | keine |
| Windgeschwindigkeit (m/s) | 11240 (340 m: 0,66 gegen 0,64), 11008 (613 m: 1,20 gegen 0,93), 11173 (1034 m: 0,94 gegen 0,93), 11180 (1547 m: 5,96 gegen 2,00), 11127 (1941 m: 1,46 gegen 1,42) |
| Windrichtung (°) | 11069 (697 m: 75,48 gegen 64,83), 11104 (807 m: 55,90 gegen 51,81) |
| Druck (Meereshöhe) (hPa) | 11030 (175 m: 0,55 gegen 0,40), 11070 (202 m: 0,54 gegen 0,44), 11389 (274 m: 0,55 gegen 0,48), 11055 (307 m: 0,56 gegen 0,46), 11008 (613 m: 0,60 gegen 0,60) |
