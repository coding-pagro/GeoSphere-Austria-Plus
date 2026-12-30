# Sensoren

[← Zurück zur Übersicht](../README.md)

- [Messwerte der Station](#messwerte-der-station)
- [Aktuelle Werte am Standort](#aktuelle-werte-am-standort)
- [Niederschlag](#niederschlag)
- [Luftqualität](#luftqualität)

Eigene Seiten haben die [Warnsensoren](warnungen.md) und der [Regen-Nowcast](regen-nowcast.md).

## Messwerte der Station

Mit einer gewählten TAWES-Station kommen alle 10 Minuten neue Messwerte:

| Sensor | GeoSphere-Parameter | Einheit | Voreinstellung |
|---|---|---|---|
| Temperatur | `TL` | °C | an |
| Taupunkt | `TP` | °C | an |
| Luftfeuchtigkeit | `RF` | % | an |
| Windrichtung | `DD` | ° | an |
| Windgeschwindigkeit | `FF` | m/s | an |
| Windböen | `FFX` | m/s | an |
| Luftdruck | `P` | hPa | an |
| Luftdruck (reduziert) | `PRED` | hPa | aus |
| Niederschlag | `RR` | mm in 10 min | an |
| [Niederschlag heute](#niederschlag) | Summe aus `RR` | mm | an |
| [Niederschlag gesamt](#niederschlag-gesamt) | Zähler aus `RR` | mm | an |
| Sonnenscheindauer | `SO` | s in 10 min | aus |
| Schneehöhe | `SCHNEE` | cm | aus |
| Globalstrahlung | `GLOW` | W/m² | aus |
| Bodentemperatur (10 cm) | `TB1` | °C | an (Diagnose) |

- **Ausgeschaltete Sensoren** aktivierst du beim Gerät unter **Einstellungen → Geräte & Dienste → GeoSphere Austria Plus**.
- **Nicht jede Station misst alles.** Was sie gar nicht liefert, ist *Nicht verfügbar*. Fehlt nur ein einzelner Messwert, steht dort *Unbekannt*.

## Aktuelle Werte am Standort

Diese Sensoren gelten für **deine Koordinaten** und funktionieren ohne Station. Quelle ist die **INCA-Analyse** von GeoSphere: ein 1-km-Raster, das jede Stunde aus Stationsmessungen, Modell und Gelände berechnet wird.

| Sensor | GeoSphere-Parameter | Einheit | Voreinstellung |
|---|---|---|---|
| Temperatur (Standort) | `2t` | °C | an |
| Luftfeuchtigkeit (Standort) | `2r` | % | an |
| Taupunkt (Standort) | `2d` | °C | an |
| Windgeschwindigkeit (Standort) | `10u`, `10v` | m/s | an |
| Windrichtung (Standort) | `10u`, `10v` | ° | an |
| Luftdruck Meereshöhe (Standort) | `msl` | hPa | an |
| Globalstrahlung (Standort) | `ssrd` | W/m² | aus |
| Analysezeit (Standort) | Zeitstempel der Analyse | – | an (Diagnose) |

Ohne Station legt die Integration sie von selbst an, mit Station schaltest du sie in den [Einstellungen](konfiguration.md) ein.

- **Berechnet, nicht gemessen:** Die Werte gelten für eine 1-km-Zelle, nicht für den eigenen Garten.
- **Meist 0,5 bis 2 Stunden alt:** Für schnelle Reaktionen, etwa eine Markise bei Wind, sind sie zu träge. Ist die Analyse älter als 3 Stunden, wechseln alle Werte auf *Nicht verfügbar*. Die *Analysezeit* bleibt stehen und zeigt, von wann die letzte Analyse stammt.
- **Verlauf:** Home Assistant verbucht einen Wert zum Zeitpunkt des Abrufs, nicht der Analyse. Verläufe sind deshalb um das Alter der Werte verschoben.
- **Wind:** Böen liefert INCA nicht. In der Höhe ist die Windgeschwindigkeit nur eingeschränkt brauchbar.
- **Luftdruck:** Er ist auf Meereshöhe umgerechnet. Oberhalb von etwa 800 m ist der Wert nicht geprüft.
- **Globalstrahlung:** Sie gilt nur für den Zeitpunkt der Analyse und ist bei wechselnder Bewölkung schnell überholt.
- **Außerhalb des INCA-Gebiets** (Österreich und Grenzraum) bleiben alle Sensoren *Nicht verfügbar*.

### Wie genau ist INCA?

Verglichen mit 25 Wetterstationen (Oktober bis Dezember 2026, vorläufig):

| Mittlerer Fehler | INCA (30 bis 110 min alt) | Vorhersagemodell |
|---|---|---|
| Temperatur | 0,66 °C | 1,62 °C |
| Luftfeuchtigkeit | 2,6 Prozentpunkte | 7,6 Prozentpunkte |

- **Zwischen den Stationen ist der Fehler vermutlich größer,** denn ihre Messungen fließen in INCA ein. An einem Ort ohne Station wich INCA im Mittel um 1,0 °C und 4,9 Prozentpunkte von einem privaten Sensor ab. Ein Teil davon kann am Sensor liegen.
- **Sommerdaten fehlen noch.** Bei der Feuchte stützt sich der Modellvergleich auf nur zwei Wochen.

Methode und alle Ergebnisse: [`tools/inca_current/`](../tools/inca_current/README.md).

Die Idee, aktuelle Werte ohne Station aus INCA zu beziehen, stammt aus [Austria Weather (GeoSphere)](https://github.com/slettmayer/ha-geosphere-next) von [slettmayer](https://github.com/slettmayer). Die Umsetzung in Plus ist eigenständig.

## Niederschlag

Zwei Sensoren zeigen die Summe seit Mitternacht:

| | Niederschlag heute | Niederschlag heute (Standort) |
|---|---|---|
| Quelle | Messung der Station | INCA-Analyse für deine Koordinaten, auch aus Radardaten |
| Neue Werte | alle 10 Minuten | stündlich, 30 bis 40 Minuten nach der vollen Stunde |
| Stärke | echte Messung | näher am eigenen Ort bei lokalen Schauern |
| Voreinstellung | an, wenn eine Station gewählt ist | an ohne Station, aus mit Station |
| *Nicht verfügbar*, wenn | länger als 60 Minuten kein gültiger Messwert kommt | der letzte Stundenwert mehr als 3 Stunden alt ist |
| Springt auf den neuen Tag | meist gegen 00:15, spätestens 00:30 | meist zwischen 00:30 und 01:00, spätestens 01:30 |

Die Werte beider Sensoren unterscheiden sich in der Regel. Im Vergleich an fünf Stationen über 30 Tage (10.11. bis 10.12.2026) lag die INCA-Summe innerhalb von 2 % der Messung. Das gilt nur für die Zelle, in der die Station steht.

Nach einem Neustart oder kurzen Ausfall ist die Summe wieder vollständig, weil sie bei jedem Abruf für den ganzen Tag neu berechnet wird.

### Warum der Tageswert nicht um Mitternacht zurückspringt

Der letzte Wert eines Tages erscheint erst nach Mitternacht. Beide Sensoren warten auf ihn und zeigen bis dahin die Summe des Vortags. Hat es kurz vor Mitternacht geregnet, melden sie zuerst die vollständige Vortagssumme und wechseln beim nächsten Abruf.

Das hat zwei Folgen:

- **Automationen um Mitternacht** lesen noch den Wert des Vortags. Das Attribut `last_reset` zeigt, für welchen Tag der Wert gilt.
- **Statistik:** Der Rest des alten Tages wird in der ersten oder zweiten Stunde des neuen Tages verbucht. Wochen- und Monatssummen stimmen, tagesgenaue Auswertungen weichen etwas ab.

Kommt der letzte Wert nicht bis zur Frist, fehlt er in der Tagessumme. Die Integration schreibt dann eine Warnung ins Log.

### Niederschlag gesamt

Zu jedem der beiden Sensoren gibt es einen Zähler, der nie zurückspringt: **Niederschlag gesamt** und **Niederschlag gesamt (Standort)**. Er beginnt nach der Einrichtung bei 0 mm.

**Monats- und Jahreswerte:** Lege einen Helfer *Verbrauchszähler* auf den Gesamtzähler an und schalte dabei **„Regelmäßige Rückstellung“ aus**. Sonst gehen nach einem Neustart Mengen verloren.

- **Verspätete Werte** werden nachgebucht, auch wenn der Tagessensor schon gewechselt hat.
- **Neue Station oder neue Koordinaten:** Der Stand bleibt erhalten und läuft mit der neuen Quelle weiter.
- **Nach einem Neustart** ist der Zähler *Nicht verfügbar*, bis der erste Abruf Werte liefert. Bei einem späteren Ausfall zeigt er weiter den letzten Stand.

Grenzen:

- Korrigiert GeoSphere einen Wert nach unten, bleibt der Zähler um diesen Betrag zu hoch.
- Nachgebuchte Mengen erscheinen in der Statistik zum Zeitpunkt der Buchung. Niederschlag kurz vor Jahreswechsel kann so im neuen Jahr landen.
- War Home Assistant länger aus, fehlt alles, was vor der Mitternacht des Vortags liegt.
- Entfernst du die Station oder schaltest den Standort-Sensor aus, bewahrt Home Assistant den Stand nur eine Woche auf.

## Luftqualität

Vier Sensoren zeigen die stündlichen Werte für **Stickstoffdioxid**, **Ozon**, **PM10** und **PM2,5** in µg/m³. Ihr Attribut `forecast` enthält die nächsten 24 Stunden. Die Werte stammen aus einem Modell von GeoSphere (`chem-v2-1h-3km`), nicht aus Messungen.

Der **Luftqualitätsindex** fasst sie zu einer Stufe von 1 bis 6 zusammen, nach dem [Europäischen Luftqualitätsindex](https://airindex.eea.europa.eu/AQI/index.html):

| Stufe | Bedeutung | NO₂ | O₃ | PM10 | PM2,5 |
|---|---|---|---|---|---|
| 1 | Gut | 0–10 | 0–60 | 0–15 | 0–5 |
| 2 | Akzeptabel | 11–25 | 61–100 | 16–45 | 6–15 |
| 3 | Mäßig | 26–60 | 101–120 | 46–120 | 16–50 |
| 4 | Schlecht | 61–100 | 121–160 | 121–195 | 51–90 |
| 5 | Sehr schlecht | 101–150 | 161–180 | 196–270 | 91–140 |
| 6 | Extrem schlecht | > 150 | > 180 | > 270 | > 140 |

- **Es zählt die schlechteste Stufe** der vier Schadstoffe. Die Attribute zeigen die Stufe jedes einzelnen.
- **Fehlt ein Schadstoff,** zählt er nicht mit. Der Index kann dann zu günstig sein.
- **Schwefeldioxid** gehört zum europäischen Index, fehlt aber im Modell von GeoSphere.
