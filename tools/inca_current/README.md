# INCA v2 als aktueller Wert

Prüft alle Parameter der INCA-v2-Analyse gegen TAWES und gegen den Wert, den die Integration ohne
Station heute zeigt (erster NWP-Schritt). Grundlage für die Sensoren am Standort (#113), Methode und
Regeln wurden vor der Auswertung in #111 festgelegt.

Gehört nicht zur Integration (liegt nicht in `custom_components/`, wird nicht ausgeliefert).
Nur Python-Standardbibliothek, nur öffentliche Daten.

## Bericht (Stand 2026-12-27, vorläufig)

INCA und TAWES vom 1.10. bis 26.12.2026 an 25 Stationen (116 m bis 3437 m). NWP-Temperatur aus dem
Forecast-Log an 50 Tagen, die übrigen NWP-Parameter erst seit Dateiversion 6 (13.12. abends, 13 volle
Tage). Alle Zahlen: [ergebnisse.md](ergebnisse.md).

### Empfehlung für #113

| Sensor | Voreinstellung | INCA | NWP | 95-%-Intervall der Differenz |
|---|---|---|---|---|
| Temperatur | an | 0,66 °C | 1,62 °C | −1,08 bis −0,84 |
| Feuchte | an | 2,6 %-Pkt. | 7,6 %-Pkt. | −5,5 bis −4,4 |
| Taupunkt | an, weil Temperatur und Feuchte bestehen | – | – | – |
| Windgeschwindigkeit | an, knapp | 0,97 m/s | 1,06 m/s | −0,15 bis −0,02 |
| Windrichtung | an | 35° | 46° | −12,8 bis −9,6 |
| Druck | an | 0,59 hPa | 1,27 hPa | −0,83 bis −0,53 |
| Strahlung | aus (vorab festgelegt) | – | – | – |

MAE im Normalbetrieb (Wert 30–110 min alt), dieselben Fälle für beide Modelle.

**Alterslimit:** 180 min (`INCA_MAX_CACHE_AGE`) halten. Bei 150–180 min ist INCA auch tagsüber besser
als NWP (1,49 gegen 1,70 °C, Intervall −0,36 bis −0,03). Viel Reserve ist das nicht: Betrachtet man
tagsüber nur das Alter von genau 180 min, enthält das Intervall die Null (−0,29 bis +0,05), und ab etwa
200 min ist NWP im Mittel besser. Ein längeres Limit wäre nicht gedeckt.

### Bedeutung der Parameter

| Parameter | Einheit | Stempelung |
|---|---|---|
| `2t`, `2r`, `2d` | °C, %, °C | Momentanwert zum Stempel |
| `10u`, `10v` | m/s, nach Osten und Norden | rund 10–20 min vor dem Stempel |
| `msl` | Pa | Momentanwert, eher 10 min vor dem Stempel |
| `ssrd` | W/m² | Momentanwert zum Stempel |

- **Feuchte:** Die Metadaten nennen für `2r` die Einheit `1`, geliefert werden Prozent (0,5 bis 100).
- **Strahlung:** Das 10-min-Mittel am Stempel passt mit 4,5 W/m² Fehler, jedes Stundenmittel ist
  rund viermal so schlecht oder schlechter. Beim Stundenmittel kippt der Bias zwischen Vor- und Nachmittag das
  Vorzeichen (+24 / −22 W/m²), beim Wert am Stempel nicht nennenswert (+0,1 / −0,9).
- **Windausrichtung:** Kein konstanter Versatz (Median +0,4°). Ob die Komponenten nach Ost/Nord oder
  entlang der Gitterachsen zeigen, lässt sich nicht entscheiden: Die Stationen streuen um −27° bis
  +17°, die Gitterdrehung beträgt in Österreich höchstens rund 3°. Praktisch ist das ohne Bedeutung, die
  Metadaten (Ost/Nord) gelten weiter.

### Wertebereich und Schutzgrenzen in #113

- **Feuchte:** nie unter 0 oder über 100. Die Grenze von 105 greift bisher nie und schadet nicht.
- **Strahlung:** nie negativ. Die vorläufige Grenze von −5 W/m² kann bleiben.
- **Taupunkt über Temperatur:** 1 von 52.200 Stunden.
- **Windstille:** 529 Stunden mit genau 0 m/s, weitere 9177 (18 %) unter 0,5 m/s.
- **Mindestgeschwindigkeit für die Richtung:** Ohne die Fälle mit INCA-Wind unter 0,5 m/s sinkt der
  Fehler nur von 35° auf 32°. Das rechtfertigt keine Mindestgeschwindigkeit.
- **Lücken:** eine Stunde ohne `msl` und `ssrd`, sonst keine.

### Auffälligkeiten

- **Windgeschwindigkeit in der Höhe:** Ab 600 m ist INCA nicht nachweisbar besser (1,21 gegen
  1,13 m/s). Das liegt fast nur an Station 11180 (1547 m): Dort zeigt INCA schon zum Stempel im Mittel
  9,4 statt gemessener 5,7 m/s. Ohne diese Station wären es über alle Höhen 0,75 gegen 1,01 m/s
  (Intervall −0,36 bis −0,18). Die Empfehlung oben gilt mit der Station.
- **Windrichtung:** 35° Fehler sind auch bei INCA viel. Besser als NWP heißt hier nicht genau.
- **Druck:** An sieben Stationen ab 969 m ist `PRED` kein Meereshöhendruck (Median rund 850 hPa, am
  höchsten Berg 712 hPa). Sie sind ausgeschlossen, über Standorte oberhalb von etwa 800 m sagt der
  Vergleich also nichts. An fünf der übrigen 13 Stationen ist NWP gleich gut oder besser.
- **Strahlung:** 79 W/m² Fehler im Betrieb, fast die Hälfte des Tagesmittels. Ein bis zu zwei Stunden
  alter Momentanwert taugt dafür nicht, die Voreinstellung „aus“ passt.

### Grenzen

- **Jahreszeit:** nur Herbst und Frühwinter. Im Sommer sind Strahlung, Konvektion und Tagesgang
  stärker; der Fehler wächst dann schneller mit dem Alter. Das betrifft vor allem das Alterslimit.
- **Zeitraum:** Außer bei der Temperatur stammt der NWP-Vergleich aus zwei Dezemberwochen. Auch die
  50 Temperaturtage liegen überwiegend nach dem 28.11., davor lief der Logger lückenhaft.
- **Stationen:** TAWES fließt in INCA ein, die Fehler hier sind daher zu günstig. Wie gut INCA zwischen
  den Stationen ist, beantwortet nur der Vergleich mit einem unabhängigen Sensor (eigene Bedingung
  in #113).

## Ausführen

```bash
git fetch origin forecast-data
git worktree add ../forecast-data origin/forecast-data
python tools/inca_current/evaluate.py --data-dir ../forecast-data --cache-dir <ordner> \
    --start 2026-10-01 --end 2026-12-27 --out tools/inca_current/ergebnisse.md
```

- `--end` ist ausschließlich (UTC), das INCA-Archiv beginnt am 1.10.2026.
- Rohantworten liegen im Cache-Ordner, bitte außerhalb von git. Der erste Lauf braucht rund 20
  Anfragen und anderthalb Minuten, danach etwa 15 Sekunden.
- Die Stationen sind in `stations.json` festgehalten (Kopie der Liste aus `tools/forecast_log/`).
  Eine andere Stationsliste braucht einen eigenen Cache-Ordner.
- `ergebnisse.md` wird überschrieben, der Bericht oben nicht. Nach einem neuen Lauf die Zahlen hier
  nachziehen.

## Methode in Kürze

- **Alter:** INCA-Stunde gegen TAWES 0 bis 240 min später, in Schritten von 10 min. Normalbetrieb sind
  30–110 min: Eine Stunde erscheint rund 30–40 min nach ihrem Stempel, abgefragt wird alle 15 min.
- **NWP-Vergleichswert:** wie in der Integration. Ein Lauf wird 60 min gehalten, gezeigt wird der erste
  Schritt mit Stempel nach t − 60 min, ohne Interpolation.
- **Regel:** Ein Sensor ist an, wenn das ganze 95-%-Intervall der gepaarten MAE-Differenz auf der Seite
  von INCA liegt (Bootstrap über ganze Kalendertage). Für den Taupunkt gibt es keinen Vergleichswert,
  er folgt Temperatur und Feuchte. Strahlung bleibt aus.
- **Abdeckung:** Ein Stationstag zählt je Größe nur mit mindestens 80 % der INCA- und TAWES-Werte.
- **Windrichtung:** zirkulär, nur bei gemessenem Wind ab 1 m/s; Mittel als Vektormittel.
- **Druck:** nur Stationen, deren `PRED` im Median mindestens 950 hPa beträgt.
- **Tag und Nacht:** nach Sonnenhöhe über oder unter 0°.
