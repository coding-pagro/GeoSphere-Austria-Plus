# GeoSphere Austria Plus

[![Tests](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/test.yml/badge.svg)](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/test.yml)
[![Validate](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/validate.yml/badge.svg)](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/validate.yml)
[![codecov](https://codecov.io/gh/coding-pagro/GeoSphere-Austria-Plus/graph/badge.svg)](https://codecov.io/gh/coding-pagro/GeoSphere-Austria-Plus)
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom-orange.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=coding-pagro&repository=GeoSphere-Austria-Plus&category=integration)
[![Quality Scale](https://img.shields.io/badge/quality_scale-platinum-e5e4e2.svg)](https://developers.home-assistant.io/docs/core/integration-quality-scale/)

**Wetter für Österreich in einer Integration: Messwerte deiner Wetterstation, Vorhersage bis 14 Tage, amtliche Warnungen und Luftqualität.** Die Daten kommen von [GeoSphere Austria](https://www.geosphere.at/) (früher ZAMG), kostenlos und ohne API-Key.

- 🌡️ **Gemessen, nicht nur berechnet:** aktuelle Werte der gewählten Wetterstation alle 10 Minuten. Ohne Station in der Nähe kommen sie aus der stündlichen INCA-Analyse für deinen Standort.
- 📅 **Heute und die nächsten Tage:** 48 Stunden stündlich, dazu 2–3 Tage aus den GeoSphere-Modellen mit 1 km Auflösung, auf Wunsch mit Open-Meteo auf bis zu 14 Tage verlängert.
- ⚠️ **Vor Unwetter gewarnt:** amtliche Warnstufen mit Auswirkungen und Empfehlungen, direkt für Automationen nutzbar.
- 🌿 **Garten und Gesundheit:** Tagesniederschlag für die Bewässerung und Luftqualität nach dem Europäischen Luftqualitätsindex.

> **In English:** Austrian weather in one Home Assistant integration: measurements from a nearby weather station, hourly (48 h) and daily forecasts (optionally up to 14 days with Open-Meteo), official weather warnings and air quality. The data comes from the public [GeoSphere Austria DataHub](https://dataset.api.hub.geosphere.at/), no API key needed. Install it from the Home Assistant Marketplace (*Settings → Marketplace → Add from link*, with the URL of this repository; on Home Assistant 2026.10 or older via HACS as a custom repository), then add **GeoSphere Austria Plus** under *Settings → Devices & services*. The user interface is available in English and German; the full documentation below is in German.

## Ist Plus das Richtige für mich?

**Ja,** wenn du Messwerte, Vorhersage und Warnungen für einen Ort in Österreich an einer Stelle haben willst.

**Eine andere Integration passt besser,** wenn du

- nur Messwerte einer Station brauchst: [GeoSphere Austria](https://www.home-assistant.io/integrations/zamg/), in Home Assistant eingebaut, ohne Vorhersage;
- nur amtliche Warnungen brauchst: [GeoSphere Austria Warnings](https://www.home-assistant.io/integrations/geosphere_austria_warnings/), ebenfalls eingebaut;
- eine Regenwahrscheinlichkeit je Stunde oder fertige Gewitter-Sensoren brauchst: [Austria Weather (GeoSphere)](https://github.com/slettmayer/ha-geosphere-next). Plus hat beides noch nicht;
- einen Ort außerhalb Österreichs abfragen willst: zum Beispiel [Open-Meteo](https://www.home-assistant.io/integrations/open_meteo/).

---

## Features

| Feature | Status |
|---|---|
| **14 TAWES-Sensoren** (Temperatur, Feuchte, Druck, Wind, Niederschlag heute, Strahlung, Bodentemperatur, …) | ✅ |
| **Niederschlag heute am Standort** (INCA-Analyse an den Koordinaten, auch ohne TAWES-Station) | ✅ |
| **Istwerte am Standort** (Temperatur, Feuchte, Taupunkt, Wind, Luftdruck, Strahlung aus der INCA-Analyse, auch ohne TAWES-Station) | ✅ |
| **Niederschlag gesamt** (fortlaufender Zähler, je Tagessensor einer) | ✅ |
| **Wetterbedingungen (condition)** inkl. Gewitter-Erkennung über GeoSphere-Symbolcode | ✅ |
| **Stündliche Vorhersage (hourly forecast, 48 h)** mit Solarstrahlung, Schneefallgrenze, CAPE, Böen | ✅ |
| **Tägliche Vorhersage** (2–3 Tage GeoSphere, optional 3–14 Tage via Open-Meteo-Verlängerung) | ✅ |
| **Wetterwarnungen (Unwetterwarnungen)** | ✅ |
| **Luftqualitätsindex (NO₂, O₃, PM10, PM2.5 + AQI)** | ✅ |
| **UV-Index (Open-Meteo-Tagesverlängerung)** als Forecast-Attribut | ✅ |
| 0–3 Vorhersagemodelle pro Station wählbar | ✅ |
| **Robust gegen API-Ausfälle** (zeitlich begrenzter Last-known-good-Cache + Fibonacci-Backoff-Retry) | ✅ |
| Kein API-Key erforderlich | ✅ |
| **Regen-Nowcast** (Regenbeginn, Regenende, Menge der nächsten 60 Minuten, „Regen erwartet“) | 🧪 experimentell, standardmäßig aus |

### TAWES-Sensoren

Die Integration fragt die TAWES-Station alle **10 Minuten** ab – 13 aktuelle Messwerte stammen aus derselben Anfrage, die auch die aktuellen Wetterbedingungen liefert. Zusätzlich berechnet der Sensor **Niederschlag heute** (`precipitation_today`) die Tagessumme seit lokaler Mitternacht über einen eigenen leichtgewichtigen Abruf des historischen TAWES-Datensatzes (ebenfalls alle 10 Minuten), sodass auch Werte während eines Neustarts von Home Assistant oder eines kurzen API-Ausfalls nachträglich mitgezählt werden:

| Sensor | Parameter | Einheit |
|---|---|---|
| Temperature | TL | °C |
| Dew Point | TP | °C |
| Humidity | RF | % |
| Wind Direction | DD | ° |
| Wind Speed | FF | m/s |
| Wind Gust | FFX | m/s |
| Pressure | P | hPa |
| Pressure (Reduced) | PRED | hPa |
| Precipitation | RR | mm |
| **Precipitation Today** | **RR (historisch seit 00:00)** | **mm** |
| Sunshine Duration | SO | s / 10 min |
| Snow Height | SCHNEE | cm |
| Global Radiation | GLOW | W/m² |
| **Soil Temperature (10 cm)** | **TB1** | **°C** |

Alle Sensoren teilen sich dasselbe Gerät (Wetterstation) mit der Wetterentität und stehen sofort in Automationen, Dashboards und dem Energiemanagement zur Verfügung.

> **Hinweis zu „Niederschlag heute“:** Die Tagessumme wird **am Standort der konfigurierten TAWES-Station** gemessen, nicht an den konfigurierten Koordinaten. Bei großflächigem Landregen ist das meist eine gute Näherung; bei lokalen Schauern und Gewittern kann die Regenmenge durch Entfernung und Höhenunterschied zur Station deutlich abweichen. Der Sensor setzt nicht um Mitternacht zurück, sondern erst, wenn der letzte 10-Minuten-Wert des alten Tages (Zeitstempel `00:00`) veröffentlicht ist: Bis dahin zeigt er weiter die Summe des Vortags mit dem `last_reset` des Vortags, meist bis etwa `00:15`. Hat es in den letzten zehn Minuten des Tages geregnet, meldet er zuerst die vollständige Vortagssumme und wechselt mit dem nächsten Abruf (10 Minuten später). Spätestens um `00:30` setzt er auch ohne diesen Wert zurück. Die Summe des neuen Tages enthält dann bereits den Niederschlag seit Mitternacht. Einzelne kurze Messlücken (< 60 min) innerhalb des Tages werden übersprungen; bleiben gültige Messwerte länger als 60 Minuten aus, wechselt der Sensor auf *„nicht verfügbar“*, statt einen veralteten Stand einzufrieren.

### Niederschlag heute am Standort (INCA-Analyse)

Der Sensor **Niederschlag heute (Standort)** liefert die Niederschlagssumme seit lokaler Mitternacht **an den konfigurierten Koordinaten**, auch ohne TAWES-Station. Quelle ist die GeoSphere-**INCA-Analyse** (`inca-v2-1h-1km`, Stundensumme `tp`): ein 1-km-Raster, das Stationsmessungen, Wetterradar und Geländemodell kombiniert. Bis Version 3.3.0b3 kam sie aus `inca-v1-1h-1km`, das GeoSphere Ende Dezember 2026 einstellt.

- **Wann er angelegt wird:** Ohne TAWES-Station ist er standardmäßig an, mit Station standardmäßig aus. Umschalten lässt er sich in den Optionen und beim Rekonfigurieren (*„Tagesniederschlag am Standort aktivieren“*). Bei der Ersteinrichtung gibt es den Schalter nicht. Der stationsabhängige Standard gilt nur, bis die Optionen zum ersten Mal gespeichert werden; danach bleibt der gespeicherte Wert, auch wenn später eine Station hinzukommt oder entfällt.
- **Eigene Entität:** Er ersetzt den Stationssensor *Niederschlag heute* nicht. Mit Station und aktivem Schalter gibt es beide nebeneinander.
- **Analyse, keine Messung:** Die beiden Sensoren zeigen in der Regel unterschiedliche Werte. Im Vergleich an fünf Stationen über 30 Tage (10.11. bis 10.12.2026) lag die INCA-v2-Summe der Stationszelle bei allen fünf innerhalb von 2 % der Messung. Das gilt für die Zelle, in der die Station steht: Ihre Messung fließt in die Analyse ein. Wie gut INCA zwischen den Stationen trifft, ist damit nicht geprüft. Bei lokalen Schauern ist INCA näher am eigenen Standort als eine entfernte Station.
- **Stündliche Schritte:** INCA liefert Stundensummen. Ein Wert gilt für die Stunde, die am Zeitstempel endet, und erscheint meist 30 bis 40 Minuten danach. Regen kurz nach einer vollen Stunde erscheint deshalb erst nach knapp zwei Stunden im Sensor (Rest der Stunde, Veröffentlichung, Abruf alle 15 Minuten).
- **Nach Mitternacht:** Der Sensor setzt nicht um `00:00` zurück, sondern erst, wenn die Stunde von 23 bis 24 Uhr veröffentlicht ist (meist nach 30 bis 40 Minuten). Bis dahin zeigt er weiter die Summe des Vortags mit dem `last_reset` des Vortags. Hat es in dieser Stunde geregnet, meldet er zuerst die vollständige Vortagssumme und wechselt mit dem nächsten Abruf (15 Minuten später), sonst sofort. Spätestens um `01:30` setzt er auch ohne diese Stunde zurück. Danach zeigt er `0,0 mm`, bis die erste Stunde des neuen Tages veröffentlicht ist.
- **Ausfall:** Liegt der letzte veröffentlichte Stundenwert mehr als 3 Stunden zurück, wechselt der Sensor auf *„nicht verfügbar“*. Außerhalb des INCA-Gebiets (Österreich und Grenzraum) bleibt er dauerhaft *„nicht verfügbar“*.

### Istwerte am Standort (INCA-Analyse)

Acht Sensoren liefern aktuelle Werte **an den konfigurierten Koordinaten**, auch ohne TAWES-Station. Quelle ist dieselbe GeoSphere-**INCA-Analyse** (`inca-v2-1h-1km`) wie beim Tagesniederschlag, ein 1-km-Raster mit stündlichen Werten:

| Sensor | INCA-Parameter | Einheit | Voreinstellung |
|---|---|---|---|
| Temperatur (Standort) | `2t` | °C | an |
| Luftfeuchtigkeit (Standort) | `2r` | % | an |
| Taupunkt (Standort) | `2d` | °C | an |
| Windgeschwindigkeit (Standort) | `10u`, `10v` | m/s | an |
| Windrichtung (Standort) | `10u`, `10v` | ° | an |
| Luftdruck Meereshöhe (Standort) | `msl` | hPa | an |
| Globalstrahlung (Standort) | `ssrd` | W/m² | aus |
| Analysezeit (Standort) | Zeitstempel der Analyse | – | an (Diagnose) |

- **Wann sie angelegt werden:** Es gilt dieselbe Regel wie beim Tagesniederschlag, aber mit eigenem Schalter (*„Istwerte am Standort aktivieren“*, nur in den Optionen und beim Rekonfigurieren): ohne TAWES-Station an, mit Station aus. Mit Station und aktivem Schalter gibt es beide Gruppen nebeneinander.
- **Analyse, keine Messung:** INCA verrechnet Stationsmessungen mit Modell und Gelände. Die Werte gelten für die 1-km-Zelle, nicht für den eigenen Garten.
- **Alter:** Die Werte sind meist 0,5 bis 2 Stunden alt: INCA erscheint stündlich, rund eine halbe Stunde nach der vollen Stunde. Fehlt eine Stunde, können es bis zu 3 Stunden werden. Ist die Analyse älter, wechseln alle sieben Wertsensoren gemeinsam auf *„nicht verfügbar“*. Geprüft wird das bei jedem Abruf, also bis zu 15 Minuten später. Dasselbe passiert, wenn GeoSphere vorübergehend gar keine Analyse liefert. Die *Analysezeit* bleibt stehen und zeigt, von wann die letzte empfangene Analyse stammt. Nach einem Neustart ist sie erst mit der ersten Analyse verfügbar. Für schnelle Reaktionen, etwa eine Markise bei Wind, sind die Sensoren zu träge.
- **Statistik:** Home Assistant verbucht einen Wert zu dem Zeitpunkt, an dem er abgerufen wurde, nicht zur Analysezeit. Verläufe sind deshalb um das Alter der Werte verschoben.
- **Wetterkarte:** Ohne Station übernehmen auch die Wetterentitäten Temperatur, Feuchte, Taupunkt, Wind und Luftdruck aus dieser Analyse. Details: [Quelle der aktuellen Werte](#quelle-der-aktuellen-werte).
- **Wind:** Böen liefert INCA nicht. In der Höhe ist die Windgeschwindigkeit nur eingeschränkt brauchbar: An Stationen ab 600 m lag INCA im Mittel 1,21 m/s neben der Messung, das Vorhersagemodell 1,13 m/s. Das geht fast ganz auf eine Station auf 1547 m zurück (5,96 gegen 2,00 m/s).
- **Luftdruck:** Der Wert ist auf Meereshöhe umgerechnet, einen Druck auf Standorthöhe liefert INCA nicht. Oberhalb von etwa 800 m ist er nicht geprüft.
- **Globalstrahlung:** Sie ist ein Momentanwert zum Analysezeitpunkt und bei wechselnder Bewölkung schnell überholt, deshalb ist der Sensor standardmäßig deaktiviert.
- **Außerhalb des INCA-Gebiets** (Österreich und Grenzraum) bleiben alle acht Sensoren *„nicht verfügbar“*. Erkennt die Integration das beim Einrichten oder Ändern, schaltet sie beide INCA-Schalter aus.

Der Vergleich mit TAWES (Oktober bis Dezember 2026, 25 Stationen) ergab im üblichen Alter von 30 bis 110 Minuten einen mittleren Fehler von 0,66 °C und 2,6 Prozentpunkten Feuchte; der erste Schritt des Vorhersagemodells lag bei 1,62 °C und 7,6 Prozentpunkten. Die Zahlen sind vorläufig: Sommerdaten fehlen, und außer bei der Temperatur stützt sich der Modellvergleich auf nur zwei Wochen. Zudem fließen die Stationsmessungen in INCA ein, zwischen den Stationen ist der Fehler vermutlich größer. An einem untersuchten Ort ohne Station wich INCA im selben Zeitraum im Mittel um 1,0 °C und 4,9 Prozentpunkte Feuchte von einem privaten Sensor ab (im Schnitt 0,9 °C kälter und 3,6 Prozentpunkte feuchter als der Sensor). Ein Teil davon kann am Sensor liegen, er hängt in einem Carport. Bei der Temperatur war INCA dort näher am Sensor als das Vorhersagemodell: In den Stunden mit aufgezeichneten Modellwerten (43 Tage, Gitterpunkt der nächsten Station) betrug die Abweichung 0,85 °C, beim Modell 1,19 °C. Bei der Feuchte reichen die Daten für diese Aussage nicht, Wind und Luftdruck wurden dort nicht geprüft. Methode und alle Ergebnisse des Stationsvergleichs: [`tools/inca_current/`](tools/inca_current/README.md).

Die Idee, aktuelle Werte ohne Station aus INCA zu beziehen, stammt aus [GeoSphere Austria Next](https://github.com/slettmayer/ha-geosphere-next) von [slettmayer](https://github.com/slettmayer). Die Umsetzung in Plus ist eigenständig.

### Windrichtung in der Langzeitstatistik

Seit v3.5.0 mittelt Home Assistant die Sensoren **Windrichtung** und **Windrichtung (Standort)** als Winkel: 350° und 10° ergeben Nord. Vorher war es das einfache Mittel, also 180° und damit die Gegenrichtung. Diese Art der Statistik gibt es erst ab Home Assistant 2025.4.

**Wer von einer Version vor v3.5.0 kommt und schon eine Statistik dieser Sensoren hat, muss sie einmal löschen.** Bis dahin schreibt Home Assistant für sie keine neue Statistik. Die alten Mittelwerte lassen sich nicht umrechnen. Zu löschen ist nur, wofür Home Assistant diesen Hinweis zeigt:

1. **Einstellungen → System → Reparaturen** öffnen. Dort steht für jeden betroffenen Sensor *„Der Mittelwert-Typ von sensor.… hat sich geändert“*. Er kann bis zu einer Stunde nach dem Update erscheinen.
2. Den Hinweis anklicken und das Löschen bestätigen. Das entfernt die gesamte Langzeitstatistik dieses Sensors endgültig, die Statistik der übrigen Sensoren bleibt. Wer die alten Werte noch braucht, sichert sie vorher.

Danach beginnt die Statistik neu. Der aktuelle Wert und der Verlauf der letzten Tage sind nicht betroffen.

### Quelle der aktuellen Werte

Die TAWES-Station ist optional. Woher die aktuellen Werte der Wetterentität kommen, hängt davon ab, ob eine Station konfiguriert ist:

| Konfiguration | Temperatur, Feuchte, Taupunkt, Luftdruck, Wind | Böen, Niederschlag | `current_source` |
|---|---|---|---|
| Mit Station, Messwerte gültig | Station | Station | `tawes` |
| Mit Station, keine gültigen Messwerte | Modell | Modell | `model` |
| Ohne Station, INCA-Analyse aktuell | INCA-Analyse am Standort | Modell | `inca` |
| Ohne Station, INCA veraltet, ausgefallen oder abgeschaltet | Modell | Modell | `model` |

- **„Modell“** ist der laufende Zeitschritt des gewählten Modells: bei NWP und Ensemble die laufende Stunde, beim Nowcast die laufende Viertelstunde. Enthalten die Modelldaten diesen Schritt nicht, bleiben die Werte leer. Fehlt der Station oder INCA ein einzelner Wert, kommt nur dieser aus dem Modell, zum Beispiel die Windrichtung bei völliger Windstille in der INCA-Analyse. Den Taupunkt liefert kein Modell und den Luftdruck der Nowcast nicht, diese Felder bleiben dann leer.
- **Station vor INCA:** Mit Station nutzt die Wetterentität INCA nie, auch nicht, wenn die *Istwerte am Standort* eingeschaltet sind. Fällt TAWES aus, gelten die letzten Messwerte bis zum Höchstalter des Caches weiter, danach das Modell.
- **Abschalten:** Ohne Station und mit ausgeschalteten *Istwerten am Standort* (Optionen) zeigt die Wetterentität die Modellwerte.
- **Attribute:** `current_source` nennt die Quelle, die zuerst gefragt wird. Bei `inca` enthält `current_analysis_time` zusätzlich den Zeitstempel der Analyse (UTC). Alle Wetterentitäten eines Eintrags zeigen dann dieselben INCA-Werte.
- **Bedingung:** Sie kommt ohne Station immer aus dem Modell. Symbol und Feuchte können sich deshalb widersprechen, zum Beispiel 99 % Feuchte ohne Nebel.
- **Statistik:** Ohne Station und mit eingeschalteten *Istwerten am Standort* wechselt die Quelle nach dem Update, sobald eine aktuelle Analyse vorliegt. Verläufe und Automationen, die auf Werten der Wetterentität beruhen, können dabei einen Sprung zeigen.

### Regen-Nowcast (Beginn, Ende, Menge)

> 🧪 **Experimentell und standardmäßig aus.** Im Herbst und Winter war der Nowcast [kaum besser als die stündliche Vorhersage](#wie-zuverlässig-ist-der-regen-nowcast). Ob er bei Sommergewittern mehr bringt, ist noch nicht gemessen. Einschalten: **Einstellungen → Geräte & Dienste → Konfigurieren → Regen-Nowcast am Standort**.

Vier Entitäten schätzen, ob es **an den konfigurierten Koordinaten** in den nächsten drei Stunden regnet, zum Beispiel als Hinweis für Markise, Dachfenster oder Bewässerung. Quelle ist der GeoSphere-**Nowcast** (`nowcast-v1-15min-1km`, Parameter `rr`), unabhängig von TAWES-Station und gewählten Vorhersagemodellen:

| Entität | Typ | Bedeutung |
|---|---|---|
| Regenbeginn | Zeitstempel | Beginn des nächsten Niederschlags. *„Unbekannt“*, wenn es schon regnet oder nichts in Sicht ist |
| Regenende | Zeitstempel | Ende des laufenden oder nächsten Niederschlags. *„Unbekannt“*, wenn keiner kommt oder er länger dauert, als der Nowcast reicht |
| Niederschlag nächste 60 Minuten | mm | Summe der nächsten vier 15-Minuten-Schritte |
| Regen erwartet | Binärsensor | *Ein*, wenn mindestens einer dieser vier Schritte 0,02 mm oder mehr bringt |

- **Jeder Niederschlag zählt**, auch Schnee. Als nass gilt ein 15-Minuten-Schritt ab 0,02 mm, weil der Nowcast Regen oft nur mit kleinen Mengen ankündigt. Noch kleinere Spuren zählen nur bei der Menge mit. Eine Regenphase endet mit dem ersten Schritt unter 0,1 mm. Bei Nieselregen kann das Regenende deshalb mehrmals nach hinten rücken.
- **Auflösung 15 Minuten:** Beginn und Ende liegen immer auf einer Viertelstunde. Der laufende Schritt zählt ganz mit, auch seine schon vergangenen Minuten. „Nächste 60 Minuten“ reicht deshalb tatsächlich 45 bis 60 Minuten voraus.
- **Verzögerung:** Ein neuer Lauf erscheint alle 15 Minuten, in Stichproben 15 bis 30 Minuten nach seinem Beginn. Die Integration ruft alle 15 Minuten ab und rechnet die Entitäten zusätzlich zu jeder Viertelstunde neu. Einen Schauer, der sich gerade erst bildet, kennt der Nowcast nicht.
- **Ausfall:** Ist der letzte Lauf 90 Minuten oder älter, wechseln alle vier auf *„nicht verfügbar“*. Fehlt in der Antwort ein einzelner Wert, gilt er nicht als trocken: Was sich ohne ihn nicht bestimmen lässt, ist *„unbekannt“*.
- **Zeitstempel (Annahme):** Die Integration liest einen Wert als Menge der 15 Minuten **vor** seinem Zeitstempel. GeoSphere dokumentiert das nicht. Für den ersten Wert eines Laufs bestätigt es ein Vergleich mit 238 TAWES-Stationen (28.12.2026), für die Prognoseschritte ist es angenommen.
- **Kosten:** Eingeschaltet verursacht der Nowcast 4 zusätzliche Anfragen pro Stunde.
- **Außerhalb des Nowcast-Gebiets** bleiben die Entitäten *„nicht verfügbar“*, und die Integration fragt nicht weiter ab.

#### Wie zuverlässig ist der Regen-Nowcast?

Verglichen mit den Messungen von 25 Wetterstationen (25.10. bis 27.12.2026):

| War es vorher 30 Minuten trocken, … | Anteil |
|---|---|
| hat *Regen erwartet* den Regen der nächsten 60 Minuten gemeldet | 58 % |
| … bei mindestens 0,5 mm in dieser Stunde | 80 % |
| folgte auf die Meldung kein messbarer Regen | 58 % |
| war der Sensor in Stunden ohne Regen fälschlich *ein* | 4 % |
| stimmte ein angekündigter *Regenbeginn* auf 30 Minuten genau | 24 % |

**Zum Vergleich die stündliche NWP-Vorhersage** (ab 0,1 mm, nur Läufe zur vollen Stunde): Sie erkannte 52 % des Regens der nächsten Stunde bei 58 % Meldungen ohne Regen, der Nowcast in denselben Fällen 55 % bei 57 %.

**Regenende:** Regnete es gerade, kündigte der Nowcast 61 % der Regenenden der nächsten zwei Stunden an. 41 % der angekündigten Enden stimmten auf 30 Minuten genau.

- **Nur ein grober Hinweis:** Was nicht nass werden darf, braucht zusätzlich einen Regensensor am Haus.
- **Den Regenbeginn als grobe Schätzung lesen.** Nach der Hälfte der Ankündigungen regnete es innerhalb von drei Stunden gar nicht messbar.
- **Wer weniger Fehlalarme will,** nimmt als Auslöser *Niederschlag nächste 60 Minuten* mit einer eigenen Schwelle und verpasst dafür mehr Regen.
- **Sommergewitter sind nicht geprüft,** die Messdaten stammen aus Herbst und Winter.

### Niederschlag gesamt (fortlaufender Zähler)

Zu jedem der beiden Tagessensoren gibt es einen Zähler, der nicht zurücksetzt: **Niederschlag gesamt** (TAWES-Station) bzw. **Niederschlag gesamt (Standort)** (INCA-Analyse), mit `state_class: total_increasing`. Er braucht keine zusätzlichen Abrufe.

- **Ab wann er zählt:** ab den ersten Werten nach der Einrichtung, beginnend bei `0,0 mm`. Niederschlag davor zählt nicht. Nach einem Wechsel von Station, Koordinaten oder Zeitzone bleibt der Stand erhalten und läuft ab den ersten Werten der neuen Quelle weiter.
- **Verspätete Werte:** Er bucht aus den Summen des Vortags und des laufenden Tages. Ein Wert, der erst nach dem Tageswechsel erscheint, wird nachgebucht, auch wenn der Tagessensor schon gewechselt hat.
- **Nach Neustart oder Neuladen** ist er *„nicht verfügbar“*, bis der erste Abruf Werte liefert. Bei einem späteren Ausfall der Quelle zeigt er weiter den letzten Stand.
- **Jahres- und Monatswerte:** Helfer *Verbrauchszähler* (`utility_meter`) auf den Gesamtzähler setzen und dabei **„Regelmäßige Rückstellung“ ausschalten**. Sonst gehen nach einem Neustart Mengen verloren.

Grenzen:

- Korrigiert die Quelle einen Wert nach unten, bleibt der Zähler um diesen Betrag zu hoch.
- Nachgebuchte Mengen erscheinen in der Statistik zum Zeitpunkt der Buchung. Niederschlag kurz vor Jahreswechsel kann so im neuen Jahr landen.
- War Home Assistant länger aus, fehlt alles, was vor der Mitternacht des Vortags liegt.
- Wird der Tagessensor samt Zähler abgeschaltet (Station entfernt, Standort-Schalter aus), bewahrt Home Assistant den Stand nur eine Woche auf.

### Wetterwarnungen

GeoSphere warnt bis zu vier Tage voraus. Drei Sensoren zeigen deshalb die höchste Warnstufe als Text: *Keine Warnung*, *Gelb*, *Orange* oder *Rot*.

| Sensor | Zählt | Geeignet für |
|---|---|---|
| Warnstufe aktuell | Warnungen, die **gerade gelten** | sofort reagieren, z. B. Markise einfahren |
| Warnstufe angekündigt | Warnungen, die **erst beginnen** | vorbereiten, z. B. Gartenmöbel sichern |
| Warnstufe | beide gemeinsam | Überblick, bestehende Automationen |

- **In Automationen** gilt die Zahl dahinter: 0 = keine, 1 = gelb, 2 = orange, 3 = rot. „Ab Orange“ ist ein numerischer Auslöser mit „über 1“.
- **In Vorlagen** muss der Zustand erst in eine Zahl umgewandelt werden: `{{ states('sensor.geosphere_current_warning_level') | int(0) > 1 }}`. Ein nicht verfügbarer Sensor zählt dabei als 0, also wie „Keine Warnung“. Eine bestätigte Entwarnung prüft `{{ is_state('sensor.geosphere_current_warning_level', '0') }}`.
- **Attribute:** Jeder Sensor listet seine Warnungen mit Typ, Stufe, Zeitraum, Text, Auswirkungen (`effects`), Empfehlungen (`recommendations`) und der Begründung der Meteorologen (`reason`) auf. Texte, die GeoSphere nicht liefert, fehlen. Die Liste zeigt nur den aktuellen Stand und wird nicht im Verlauf gespeichert.
- **Sprache:** Die Texte kommen auf Deutsch, wenn Home Assistant auf Deutsch eingestellt ist, sonst auf Englisch. Die englischen sind kürzer und können ohne Empfehlungen und Begründung kommen. `type` und `level_name` bleiben immer deutsch, damit Automationen in jeder Sprache gleich funktionieren.
- **Genauer Wechsel:** Die Sensoren schalten zum Beginn und zum Ende einer Warnung um, nicht erst beim nächsten Abruf. Das gilt auch, wenn die Warnungs-API kurz ausfällt.
- **Fehlende Zeiten:** Eine Warnung ohne Beginn gilt als laufend, eine ohne Ende bleibt gültig, solange GeoSphere sie liefert.
- **Unbekannt:** Meldet GeoSphere eine Warnung, die Plus nicht lesen kann, zeigen die Sensoren *Unbekannt* statt *Keine Warnung*, solange keine lesbare Warnung vorliegt.

Unterstützte Warntypen: Sturm, Regen, Schnee, Glatteis, Gewitter, Hitze, Kälte.

### Luftqualitätssensoren

Vier stündliche Schadstoffsensoren (NO₂, O₃, PM10, PM2.5 in µg/m³) sowie ein aggregierter **EU-Luftqualitätsindex (AQI, Stufe 1–6)** aus dem GeoSphere Chemie-Modell (`chem-v2-1h-3km`). Jeder Schadstoffsensor enthält zusätzlich eine 24-Stunden-Vorhersage als Attribut. Sie zeigt nur den aktuellen Stand und wird nicht im Verlauf gespeichert.

| Stufe | Bedeutung (EEA) | NO₂ | O₃ | PM10 | PM2.5 |
|---|---|---|---|---|---|
| 1 | Gut (*good*) | 0–10 | 0–60 | 0–15 | 0–5 |
| 2 | Akzeptabel (*fair*) | 11–25 | 61–100 | 16–45 | 6–15 |
| 3 | Mäßig (*moderate*) | 26–60 | 101–120 | 46–120 | 16–50 |
| 4 | Schlecht (*poor*) | 61–100 | 121–160 | 121–195 | 51–90 |
| 5 | Sehr schlecht (*very poor*) | 101–150 | 161–180 | 196–270 | 91–140 |
| 6 | Extrem schlecht (*extremely poor*) | > 150 | > 180 | > 270 | > 140 |

Werte in µg/m³, auf ganze Zahlen gerundet. Der Index ist die schlechteste Stufe der vier Schadstoffe. Liefert GeoSphere für einen Schadstoff keinen Wert, zählt er nicht mit und seine Stufe fehlt in den Attributen; der Index kann dann zu günstig sein. Die Stufen entsprechen dem überarbeiteten [Europäischen Luftqualitätsindex](https://airindex.eea.europa.eu/AQI/index.html) der EEA; SO₂ fehlt, weil das GeoSphere-Modell es nicht liefert. Bis Version 3.4.0 galten die alten Grenzwerte: Bei gleicher Luft kann die Stufe jetzt höher oder niedriger ausfallen. Automationen mit fester AQI-Schwelle bitte prüfen.

### Unterstützte Vorhersagemodelle

| Modell-ID | Auflösung | Zeitraum | Beschreibung |
|---|---|---|---|
| `nwp-v2-1h-1km` | 1 h / 1 km | ~60 h | **Numerische Wettervorhersage (Standard).** Kontrolllauf von C-LAEF AlpeAdria, neue Läufe alle 3 h – gute Gesamtgenauigkeit für Temperatur, Wind, Niederschlag und Luftdruck. |
| `ensemble-v2-1h-1km` | 1 h / 1 km | ~60 h | **Ensemble-Vorhersage.** C-LAEF-Ensemble, verwendet wird der Median (p50) aller Läufe. Robuster als ein einzelner NWP-Lauf, glättet aber Extremereignisse ab. |
| `nowcast-v1-15min-1km` | 15 min / 1 km | 2–3 h | **Nowcast.** Keine Modellrechnung, sondern Radarextrapolation – aktuell gemessene Niederschlagszellen werden fortgeschrieben. Am besten geeignet für die nächste Stunde; neu aufziehenden Regen erkennt er nur teilweise ([gemessene Trefferquote](#wie-zuverlässig-ist-der-regen-nowcast)). Liefert nur stündliche Vorhersage (kein Daily-Forecast) und keine Bewölkung; [die kommt aus NWP oder Ensemble](#nowcast-braucht-nwp-oder-ensemble-für-die-bewölkung), wenn eines davon mitgewählt ist. |

**Empfehlung:** Für den Alltagseinsatz empfiehlt sich **NWP** (Standard). **Ensemble** liefert verlässlichere Tendenzen mit weniger Ausreißern. **Nowcast** ist sinnvoll, wenn es primär darum geht, ob es in den nächsten 1–2 Stunden regnet.

Es können auch **0 Modelle** gewählt werden – in diesem Fall wird keine Wetterentität angelegt.

> **Umstellung auf v2 (November 2026):** GeoSphere hat die Modelle `nwp-v1-1h-2500m` und `ensemble-v1-1h-2500m` am 04.11.2026 eingestellt. Bestehende Einträge werden beim Update automatisch auf die v2-Nachfolger umgestellt. Die Entity-IDs der Wetterentitäten bleiben dabei erhalten.

---

<!-- ha-marketplace:exclude-start -->
## Installation

Voraussetzung ist **Home Assistant 2025.4.0** oder neuer.

### Home Assistant ab 2026.11 (Marketplace)

[![GeoSphere Austria Plus im Marketplace der eigenen Home-Assistant-Instanz öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=coding-pagro&repository=GeoSphere-Austria-Plus&category=integration)

1. Auf den Button klicken und das Hinzufügen des Repositorys bestätigen. Ohne Button: **Einstellungen → Marketplace → Über Link hinzufügen** (*Add from link*) und `coding-pagro/GeoSphere-Austria-Plus` eingeben.
2. **GeoSphere Austria Plus** installieren. Verlangt Home Assistant danach einen Neustart, steht das unter **Einstellungen → System → Reparaturen**.
3. Falls sich die Einrichtung nicht von selbst öffnet: **Einstellungen → Geräte & Dienste → Integration hinzufügen → GeoSphere Austria Plus**.

Plus steht noch nicht im Katalog des Marketplace. Zum Hinzufügen muss das Marketplace deshalb mit einem GitHub-Konto verbunden sein; fehlt die Verbindung, fragt Home Assistant danach. Wer Plus schon über HACS installiert hat, muss nichts tun: Home Assistant übernimmt die Installation beim Update auf 2026.11.

### Home Assistant bis 2026.10 (HACS)

1. HACS → Menü (⋮) → **Benutzerdefinierte Repositories** (*Custom repositories*) → URL dieses Repositorys eingeben, Kategorie *Integration*
2. **GeoSphere Austria Plus** suchen und herunterladen
3. Home Assistant neu starten
4. **Einstellungen → Geräte & Dienste → Integration hinzufügen → GeoSphere Austria Plus**

---
<!-- ha-marketplace:exclude-end -->

## Konfiguration

| Parameter | Beschreibung | Beispiel |
|---|---|---|
| Name | Anzeigename des Geräts | `Wien` |
| Breitengrad | Geografische Breite des Standorts | `48.249` |
| Längengrad | Geografische Länge des Standorts | `16.356` |
| TAWES-Station | Nächste Wetterstation (optional) | `11035` (Wien/Hohe Warte) |
| Vorhersagemodelle | 0–3 Modelle (NWP, Ensemble, Nowcast) | NWP (Standard) |
| Wetterwarnungen | Drei Warnungs-Sensoren aktivieren | ✅ (Standard) |
| Luftqualität | Luftqualitäts-Sensoren aktivieren | ✅ (Standard) |
| Tagesniederschlag am Standort | Sensor *Niederschlag heute (Standort)* aus der INCA-Analyse (nur Optionen und Rekonfigurieren) | ✅ ohne Station, ❌ mit Station |
| Istwerte am Standort | Sensoren für Temperatur, Feuchte, Wind, Luftdruck usw. aus der INCA-Analyse, ohne Station auch für die Wetterentität (nur Optionen und Rekonfigurieren) | ✅ ohne Station, ❌ mit Station |
| Regen-Nowcast am Standort | Regenbeginn, Regenende, Menge der nächsten 60 Minuten und „Regen erwartet“ (experimentell, nur Optionen und Rekonfigurieren) | ❌ (opt-in) |
| Open-Meteo-Verlängerung | Tagesvorhersage über GeoSphere hinaus verlängern | ❌ (opt-in) |
| Tage Open-Meteo | Anzahl Tage im Daily-Forecast (3–14) | 7 |
| Angleichung an Messung | Temperaturvorhersage an eine aktuelle Messung angleichen (experimentell, siehe unten) | ❌ (opt-in) |
| Eigener Außensensor | Temperatursensor aus Home Assistant als Referenz für die Angleichung (optional) | `sensor.aussen_temperatur` |

Pro Standort wird **ein Gerät** angelegt. Jedes gewählte Vorhersagemodell erscheint als eigene Wetterentität darunter; die TAWES-Sensoren (sofern Station gewählt), die Warnungs-Sensoren und die Luftqualitäts-Sensoren werden einmalig pro Gerät angelegt.

Alle Parameter können nach der Ersteinrichtung über **Einstellungen → Geräte & Dienste → Konfigurieren** geändert werden.

### Wichtige österreichische Stationen

| Station-ID | Name |
|---|---|
| 11035 | Wien / Hohe Warte |
| 11036 | Wien / Schwechat (Flughafen) |
| 11389 | St.Pölten |
| 11010 | Linz / Hörsching (Flughafen) |
| 11150 | Salzburg Flughafen |
| 11121 | Innsbruck Flughafen |
| 11240 | Graz Flughafen |
| 11101 | Bregenz |
| 11331 | Klagenfurt Flughafen |

Alle Stations-IDs: https://dataset.api.hub.geosphere.at/v1/station/current/tawes-v1-10min/metadata

---

## Wetterbedingungen (Conditions)

Die Condition wird aus den TAWES-Echtzeitdaten abgeleitet (Priorität höchste zuerst):

| Priorität | Bedingung | Quelle |
|---|---|---|
| 1 | `lightning-rainy` (Gewitter) | RR ≥ 0,2 mm/10min + GeoSphere-Symbol der laufenden NWP-Stunde 26–32 |
| 2 | `snowy-rainy` (gefrierender Regen) | RR ≥ 0,2 mm/10min + Nowcast-Niederschlagstyp `pt` 3 |
| 3 | `snowy` (Schnee) | RR ≥ 0,2 mm/10min + Feuchttemperatur ≤ 0,5 °C |
| 4 | `snowy-rainy` (Schneeregen) | RR ≥ 0,2 mm/10min + Feuchttemperatur ≤ 1,0 °C |
| 5 | `pouring` (Starkregen) | RR ≥ 1 mm/10min |
| 6 | `rainy` (Regen) | RR ≥ 0,2 mm/10min |
| 7 | `fog` (Nebel) | RF ≥ 97 % + FF < 2 m/s |
| 8 | `cloudy` / `windy-variant` | SO < 12,5 % der möglichen Sonnenscheindauer |
| 9 | `partlycloudy` | SO < 50 % |
| 10 | `windy` | FF ≥ 10 m/s |
| 11 | `sunny` / `clear-night` | Bewölkung bekannt und geringer als bei Priorität 9 |
| 12 | `unknown` | Bewölkung nicht bekannt |

**Niederschlagsart.** Ob es nass ist, misst die Station (RR). Die Art bestimmt die Feuchttemperatur, gerechnet aus Lufttemperatur (TL), Taupunkt (TP, ersatzweise Feuchte RF) und Luftdruck (P) der Station. Fallender Niederschlag kühlt durch Verdunstung auf die Feuchttemperatur ab, nicht auf die Lufttemperatur. In trockener Luft fällt daher Schnee auch bei einigen Plusgraden. Die Schwellen stammen aus drei Wintern SYNOP-Beobachtungen an 146 österreichischen Stationen. Dort vertauscht die Feuchttemperatur Regen und Schnee in 4,3 % der Fälle, eine reine Grenze von 1 °C Lufttemperatur in 7,1 %. Herleitung und Skript: [`tools/precipitation_phase/`](tools/precipitation_phase/README.md). Fehlen Temperatur oder Feuchte, gilt Niederschlag als Regen. Die Schneehöhe fließt nicht ein, denn sie misst liegenden Schnee, nicht Schneefall.

Gewitter und gefrierender Regen sind am Boden nicht messbar. Gewitter kommt deshalb aus dem GeoSphere-Symbol der laufenden NWP-Stunde. Gefrierender Regen kommt aus dem Nowcast-Typ und erscheint als `snowy-rainy`, weil Home Assistant dafür keine eigene Bedingung hat. Beides wirkt nur, wenn das jeweilige Modell konfiguriert ist.

Ohne TAWES-Station gilt die Feuchttemperatur nicht. Dann liefert das Vorhersagemodell die Art des Niederschlags aus seiner eigenen Rechnung über das ganze Höhenprofil: NWP über das Symbol, Ensemble über die Mengen von Regen und Schneefall, Nowcast über den Typ `pt`. Gefrierender Regen erscheint auch dort, in der aktuellen Bedingung und in der stündlichen Nowcast-Vorhersage, als `snowy-rainy`.

Die Sonnenscheindauer (SO) sagt nur etwas über die Bewölkung aus, solange die Sonne mindestens 5° über dem Horizont steht; darunter ist sie auch bei klarem Himmel null. Nachts, in der Dämmerung oder an Stationen ohne SO-Messung kommt die Bewölkung für Priorität 8, 9 und 11 deshalb aus der laufenden Vorhersagestunde. Fehlt sie auch dort, ist die Bedingung `unknown`. Abschattung durch Berge erkennt die Integration nicht: Liegt die Station im Tal im Schatten, kann sie trotz klarem Himmel `cloudy` melden.

Ist keine TAWES-Station konfiguriert, wird die Condition aus dem laufenden Zeitschritt des Vorhersagemodells abgeleitet. Die übrigen aktuellen Werte kommen, soweit vorhanden, aus der INCA-Analyse, siehe [Quelle der aktuellen Werte](#quelle-der-aktuellen-werte).

#### Nowcast braucht NWP oder Ensemble für die Bewölkung

Der Nowcast liefert keine Bewölkung. Die Nowcast-Entität nimmt sie aus **NWP** oder **Ensemble**, wenn eines davon mitgewählt ist. Sind beide gewählt, hat NWP Vorrang; Ensemble springt ein, wenn NWP für eine Stunde keine Bewölkung hat, zum Beispiel bei einem Ausfall. Ohne bekannte Bewölkung gilt:

- **Aktuelle Bedingung ohne Station:** Bei trockenem Wetter ist sie `unknown`, bei Wind über 10 m/s `windy`. Regen und Schnee zeigt sie weiter an.
- **Aktuelle Bedingung mit Station:** Tagsüber zeigt die gemessene Sonnenscheindauer die Bewölkung. Nachts, bei Sonne unter 5° und an Stationen ohne diese Messung auch tagsüber ist die Bedingung bei trockenem Wetter `unknown`. Niederschlag, Nebel und Wind ab 10 m/s zeigt sie weiter an.
- **Stündliche Vorhersage:** Sie beginnt mit der laufenden Viertelstunde. Trockene Einträge haben keine Bedingung, die Wetterkarte zeigt dort kein Symbol. Bei Wind über 10 m/s steht auch hier `windy`. Mit Station hilft tagsüber die gemessene Sonnenscheindauer aus.

Früher stand in diesen Fällen `sunny` oder `clear-night`, auch bei bedecktem Himmel. Das betrifft **Automationen**, die auf diese Zustände warten:

- **Nowcast-Entität ohne Station:** Für beide Zustände braucht sie zusätzlich NWP oder Ensemble.
- **Nowcast-Entität mit Station:** `sunny` erkennt sie allein, solange die Station eine verwertbare Sonnenscheindauer misst. Für `clear-night` und für `sunny` ohne diese Messung oder bei Sonne unter 5° braucht sie zusätzlich NWP oder Ensemble.
- **NWP- und Ensemble-Entität:** Sie kennen die Bewölkung aus dem eigenen Modell. Fehlt sie dort für die laufende Stunde, können auch sie mit Station `unknown` sein.

Für die **Vorhersage** werden vorrangig der GeoSphere-Symbolcode (`sy`, alle 32 Codes inkl. Gewitter), sowie Wolkenbedeckung (`tcc`), Niederschlag (`rain_acc`, `snow_acc`) und Wind aus dem NWP-Modell verwendet. Bei stündlichen Vorhersagen wird `sy` direkt verwendet, für das Tagessymbol gelten eigene Regeln (siehe [Tagesvorhersage](#tagesvorhersage)). Hohe Windgeschwindigkeiten (≥ 10 m/s) ergeben `windy` bzw. `windy-variant` bei klaren oder bewölkten Bedingungen.

---

## Vorhersage

Die GeoSphere-Modelle **NWP** und **Ensemble** liefern stündliche Daten für rund 60 Stunden; die Integration exponiert daraus die nächsten **48 Stunden** als `hourly`-Forecast und 2–3 Tage als `daily`-Forecast. Optional kann in den Einstellungen **Open-Meteo** aktiviert werden — das verlängert den Daily-Forecast auf **3 bis 14 Tage** (konfigurierbar, Default 7). Die ersten Tage stammen dabei weiterhin von GeoSphere; Open-Meteo füllt ausschließlich den Bereich, den GeoSphere nicht mehr abdeckt.

### Tagesvorhersage

Ein Tag ist der ganze Kalendertag in österreichischer Ortszeit, von Mitternacht bis Mitternacht. Alle Werte eines Eintrags beschreiben denselben Tag.

- **Heute:** Höchst- und Tiefstwert, Niederschlag und Symbol gelten für den ganzen Tag, auch für die Stunden, die schon vorbei sind. Abends steht dort also weiter der Höchstwert vom Nachmittag. Das sind **Modellwerte, keine Messwerte**. Ob es heute noch regnet, zeigt die stündliche Vorhersage.
- **Gespeicherte Stunden:** GeoSphere liefert die Stunden erst ab dem Beginn des neuesten Modelllaufs. Die früheren merkt sich die Integration, auch über einen Neustart. **Am Tag der Installation** und nach einem Wechsel von Standort oder Modell fehlen sie: Höchst- und Tiefstwert sowie Niederschlag können an diesem Tag unvollständig sein.
- **Letzter Tag:** Ein künftiger Tag erscheint nur, wenn alle Stunden bis Mitternacht vorliegen. Ohne Open-Meteo sind das heute und morgen, übermorgen kommt mit dem Modelllauf von 12 Uhr UTC am Nachmittag dazu.
- **Tagessymbol:** Es gilt der erste zutreffende Punkt.
  1. Gewitter zu irgendeiner Stunde des Tages, auch nachts (nur NWP und Open-Meteo).
  2. Ab **1 mm** Niederschlag am Tag Regen, Schnee oder beides (`snowy-rainy`). Bei mehr als 10 mm Regen ohne nennenswerten Schnee `pouring`.
  3. Ein Niederschlagssymbol des Modells am Tag, auch bei weniger als 1 mm (nur NWP und Open-Meteo).
  4. Die mittlere Bewölkung am Tag, bei starkem Wind `windy` oder `windy-variant`.

  „Am Tag“ heißt hier 6 bis 21 Uhr Sonnenzeit. Auf der Uhr sind das in Wien im Winter die Stunden von 6 bis 21 Uhr und im Sommer die von 7 bis 22 Uhr.
- **Open-Meteo-Tage nach einer Zeitumstellung:** Open-Meteo rechnet alle Tage mit dem Zeitversatz von heute. Tage nach einer bevorstehenden Zeitumstellung sind dort um eine Stunde verschoben. Die GeoSphere-Tage sind nicht betroffen.

### Attribute

Zusätzlich zu den HA-Standardfeldern (Temperatur, Niederschlag, Wind, Böen, Luftfeuchtigkeit, Luftdruck, Bewölkung) liefert die Integration je Forecast-Slot folgende Zusatzattribute, die in Dashboards (z. B. via `state_attr()`) verwendet werden können:

| Attribut | Einheit | Quelle | Stündlich | Täglich |
|---|---|---|---|---|
| `solar_irradiance` | W/m² | NWP `ssrd`, Ensemble `ssrd_p50` | ✅ je Stunde | — |
| `snow_altitude` | m | NWP `snowlmt`, Ensemble `snowlmt_p50` | ✅ je Stunde | ✅ Tagesminimum |
| `cape` | m²/s² | NWP `cape`, Ensemble `cape_p50` | ✅ je Stunde | ✅ Tagesmaximum |
| `uv_index` | dimensionslos (WMO 0–11+) | Open-Meteo `uv_index_max` | — | ✅ Tagesmaximum (nur bei aktivierter Open-Meteo-Verlängerung) |

- **`snow_altitude`** ist die Schneefallgrenze in Metern – hochrelevant im Bergland. Im Tagesforecast wird das Tagesminimum geliefert (= tiefstes Niveau, auf das Schneefall reicht).
- **`cape`** quantifiziert das Gewitterpotenzial. Werte >1000 J/kg deuten auf Gewitter hin, >2500 auf schwere Gewitter. Im Tagesforecast wird das Tagesmaximum geliefert.
- **`uv_index`** ist das WMO-UV-Tagesmaximum. Wird nur befüllt, wenn die Open-Meteo-Verlängerung aktiviert ist, und nur für die Tage, die Open-Meteo abdeckt (d. h. nach Ablauf der GeoSphere-Daten). Zusätzlich werden für diese Tage die HA-Standardfelder `apparent_temperature`, `dew_point`, `cloud_coverage`, `pressure`, `precipitation_probability` aus Open-Meteo befüllt. `cloud_coverage` ist dabei wie bei den GeoSphere-Tagen das Mittel über die Tagstunden (6 bis 21 Uhr Sonnenzeit), damit die Werte an der Grenze zwischen beiden Quellen vergleichbar bleiben.

### Angleichung an eine Messung (experimentell)

Wettermodelle liegen bei bestimmten Lagen mehrere Grad neben der Messung. Typisch sind Inversionen und Hochnebel im Winter: Am 05.12.2026 rechnete NWP für St. Pölten −6,5 °C, gemessen wurden −2,4 °C. Mit der Option **Angleichung an Messung** verschiebt die Integration die stündliche Temperaturvorhersage um den aktuellen Unterschied zwischen Messung und Modell:

- **Referenz:** Ist ein **eigener Außensensor** gewählt und liefert er einen gültigen Wert, wird er verwendet. Gültig heißt: eine Zahl zwischen −50 und 50 °C (°F wird umgerechnet), höchstens 2 Stunden alt. Die Grenze ist großzügig, weil viele Sensoren nur bei einer Änderung melden und die Temperatur bei Nebel lange gleich bleibt. Sonst dient die **TAWES-Station** als Referenz, sofern eine gewählt ist. Fehlt dort einmal ein Messwert, gilt der letzte Versatz noch 30 Minuten weiter. Ohne gültige Referenz bleibt die Vorhersage unverändert.
- **Versatz:** Beim eigenen Sensor ist es Messung − Modell am Standort. Bei TAWES wird der Versatz am **Stationspunkt** bestimmt (`TL` gegen das Modell dort) und auf die Vorhersage am Standort addiert. So bleibt der Unterschied erhalten, den das Modell zwischen Station und Standort rechnet, etwa durch Höhe oder Stadtlage. Der Versatz ist auf ±10 °C begrenzt.
- **Abklingen:** Der Versatz wirkt mit dem Gewicht exp(−Vorlauf / 12 h): nach 12 h noch zu rund 37 %, nach 24 h zu rund 14 %. Weiter hinten folgt die Vorhersage wieder dem Modell. Für die Stunden, die heute schon vorbei sind, klingt er genauso nach hinten ab.
- **Wirkung:** Betroffen ist nur die Temperatur (`temperature`) der stündlichen Vorhersage aller Modelle und damit auch Min/Max der Tagesvorhersage. Höchst- und Tiefstwert von heute können sich dadurch auch im Nachhinein noch etwas ändern, abends etwa der Höchstwert vom Mittag. Taupunkt, Luftfeuchte und die aktuelle Temperatur der Entität bleiben unverändert, die Open-Meteo-Tage ebenso. Ändert sich der eigene Sensor, wird die Vorhersage höchstens alle 10 Minuten neu an Karten gesendet.

Grundlage ist das Forecast-Log in `tools/forecast_log` mit 658 NWP-Läufen an 25 Stationen (25.10. bis 05.12.2026). Im Flachland liegt das rohe NWP im Mittel 1,1 °C zu kalt. Der typische Fehler (RMSE) sinkt mit der Angleichung deutlich:

| Vorlauf | Modell direkt | angeglichen |
|---|---|---|
| 0–30 min | 2,6 °C | 0,3 °C |
| 1–2 h | 2,5 °C | 0,9 °C |
| 3–6 h | 2,6 °C | 1,9 °C |

Bis 6 h Vorlauf schnitten Zeitkonstanten zwischen 12 und 24 h am besten ab. Die Zeitkonstante kann sich mit mehr Daten noch ändern, die Funktion ist deshalb als experimentell markiert.

> **Hinweis zum eigenen Sensor:** Der Sensor muss im Schatten hängen, am besten mit Strahlungsschutz und mit Abstand zur Hauswand. Bekommt er Sonne ab oder hängt er an einer warmen Wand, verfälscht er die Vorhersage für Stunden.

Die Diagnose der Integration zeigt je Wetterentität die verwendete Referenz, den Versatz, den Messzeitpunkt und den Modellwert.

---

## Robustheit gegen API-Ausfälle

Die GeoSphere-API ist gelegentlich nicht erreichbar. Damit Sensoren bei kurzen Ausfällen nicht auf *„nicht verfügbar"* fallen, hat jeder Coordinator einen **Last-known-good-Cache**: Bei einem API-Fehler werden die zuletzt erfolgreichen Daten weiter geliefert (eingefroren bis zum nächsten erfolgreichen Refresh).

Der Cache gilt nur begrenzt. Ist der letzte erfolgreiche Abruf älter als die Grenze der Datenquelle, meldet der Coordinator den Fehler und die Entitäten werden *„nicht verfügbar"*, statt alte Werte als aktuell anzuzeigen:

| Datenquelle | Höchstalter des Caches |
|---|---|
| TAWES (aktuelle Messwerte) | **60 min** |
| TAWES (Niederschlag heute) | **60 min** (die Vortagssumme längstens bis `00:30`) |
| INCA (Niederschlag heute am Standort) | **3 h** (die Vortagssumme längstens bis `01:30`) |
| INCA (Istwerte am Standort) | **3 h** ab dem Zeitstempel der Analyse, nicht ab dem Abruf |
| Nowcast (Regen am Standort) | **90 min** ab dem Beginn des Modelllaufs, nicht ab dem Abruf |
| Wetterwarnungen | **2 h** |
| Vorhersage (Nowcast) | **2 h** |
| Luftqualität | **6 h** |
| Vorhersage (NWP/Ensemble) | **6 h** |
| Open-Meteo (Tagesverlängerung) | **24 h** |

Fällt TAWES länger als die Grenze aus, zeigt die Wetterentität die Werte und die Bedingung des laufenden Vorhersageschritts. Die INCA-Analyse springt nicht ein, auch wenn die *Istwerte am Standort* eingeschaltet sind. Fällt Open-Meteo länger aus, endet die Tagesvorhersage mit den GeoSphere-Tagen. Auch innerhalb der Grenze zählt der Warnsensor nur Warnungen, deren Ende noch nicht erreicht ist, und die Luftqualitäts-Sensoren liefern keinen Wert mehr, sobald die Reihe keinen aktuellen Zeitschritt enthält.

Zusätzlich planen die Coordinatoren bei einem Fehler beschleunigte Wiederholversuche mit Fibonacci-Abständen: **1 → 2 → 3 → 5 → 8 → 13 → 21 → 30 min** (Maximum). Sie laufen auch nach Ablauf der Grenze weiter; der erste erfolgreiche Abruf macht die Entitäten wieder verfügbar. Sobald die API wieder antwortet, fällt der Backoff zurück auf das reguläre Polling-Intervall (10 min für TAWES, 15 min für die Nowcast-Vorhersage, 60 min für NWP und Ensemble).

Die Diagnose zeigt je Coordinator das Alter der Daten (`data_age_seconds`), die Grenze (`max_cache_age_seconds`) und ob gerade wegen eines API-Fehlers der Cache ausgeliefert wird (`serving_cached_data`). Bei den Istwerten am Standort kommen Zeitstempel und Alter der letzten Analyse dazu (`analysis_time`, `analysis_age_seconds`), beim Regen-Nowcast Beginn und Alter des Modelllaufs (`reference_time`, `reference_age_seconds`).

Die zeitliche Begrenzung der Rückfallwerte ist inspiriert von [GeoSphere Austria Next](https://github.com/slettmayer/ha-geosphere-next/blob/main/docs/tech/ARCHITECTURE.md) von [slettmayer](https://github.com/slettmayer), das Vorhersage, Ensemble und INCA-Niederschlag jeweils nur für eine begrenzte Zeit weiterverwendet. Die Umsetzung in Plus ist eigenständig.

Schlägt schon der erste Abruf nach dem Start fehl, gibt es noch keine Daten zum Überbrücken. Die betroffenen Sensoren (TAWES, Warnungen, Luftqualität) sind dann *„nicht verfügbar"* und liefern Werte, sobald einer der beschleunigten Wiederholversuche gelingt, der erste nach 1 Minute. Scheitert der erste Abruf der Vorhersage, wiederholt Home Assistant die Einrichtung von selbst.

---

## Data Updates

Die Integration ist ein reines **Cloud-Polling**-Modul — sie hält keine offene Verbindung, sondern fragt die GeoSphere-Endpunkte in festen Intervallen ab:

| Datenquelle | Intervall | Wann sinnvoll |
|---|---|---|
| TAWES (aktuelle Messwerte) | **10 Minuten** | Stationsdaten ändern sich nicht häufiger |
| TAWES (Niederschlag heute) | **10 Minuten** | Summiert 10-Minuten-Werte (`RR`) seit lokaler Mitternacht; derselbe Abruf liefert die Summe des Vortags für den Tageswechsel. Ein zusätzlicher Abruf um `00:30`, falls dann noch die Vortagssumme steht |
| INCA (Niederschlag heute am Standort, optional) | **15 Minuten** | Summiert Stundenwerte (`tp`) seit lokaler Mitternacht; häufiger als stündlich, damit ein neuer Wert bald ankommt. Derselbe Abruf liefert die Summe des Vortags; ein zusätzlicher Abruf um `01:30`, falls dann noch die Vortagssumme steht |
| INCA (Istwerte am Standort, optional) | **15 Minuten** | Stündliche Werte; häufiger als stündlich, damit eine neue Analyse bald ankommt |
| Nowcast (Regen am Standort, optional) | **15 Minuten** | Alle 15 Minuten erscheint ein neuer Lauf; die Entitäten rechnen zusätzlich zu jeder Viertelstunde neu, ohne Abruf |
| Nowcast (Vorhersage) | **15 Minuten** | Alle 15 Minuten erscheint ein neuer Lauf |
| NWP/Ensemble (Vorhersage) | **60 Minuten** | Alle 3 h erscheint ein neuer Lauf |
| Wetterwarnungen | **15 Minuten** | Reaktiver Push für neue Warnungen ist nicht verfügbar |
| Luftqualität (chem-v2-1h-3km) | **60 Minuten** | Modell publiziert stündlich |
| Open-Meteo (optional) | **60 Minuten** | Tagesverlängerung |

Die Wetterentitäten berechnen Zustand und Vorhersage zusätzlich zu Beginn jedes Zeitschritts neu, ohne Abruf: NWP und Ensemble zur vollen Stunde, der Nowcast zu jeder Viertelstunde.

Bei API-Fehlern liefern alle Koordinatoren die letzten erfolgreichen Daten bis zu einem Höchstalter weiter und versuchen einen beschleunigten Refresh mit Fibonacci-Backoff (siehe [Robustheit](#robustheit-gegen-api-ausfälle)).

---

## Anwendungsfälle

Die Integration wird typischerweise eingesetzt für:

1. **Lokale Wetteranzeige am Smart-Display** (Lovelace `weather-forecast`-Karte mit stündlicher Vorhersage).
2. **Unwetter-Alerts via Notification**: Automation, die eine Push-Nachricht versendet, sobald eine orange oder rote Warnung gilt (`sensor.geosphere_current_warning_level` über 1) oder angekündigt ist (`sensor.geosphere_upcoming_warning_level` über 1).
3. **PV-Steuerung mit Globalstrahlung** (`sensor.geosphere_global_radiation`) und der Gewitter-Vorhersage (Condition `lightning-rainy` bzw. `cape` je Stunde, abrufbar über `weather.get_forecasts`) — z. B. Wechselrichter-Standby vor Gewittern.
4. **Schneefall-Trigger im Bergland**: `forecast.snow_altitude < ele_haus` aktiviert Schneeräum-Reminder.
5. **Luftqualitäts-Display** im Dashboard mit AQI-Sensor + Pollen-Sensoren aus anderen Integrationen.

### Beispiel-Automation: Gewitter-Voralarm

Die Vorhersagewerte (auch `cape`) stehen nicht als Attribut an der Wetterentität, sondern in den Forecast-Einträgen. Die Automation ruft daher stündlich die Vorhersage ab und prüft, ob GeoSphere in den nächsten drei Stunden ein Gewitter-Symbol (`lightning-rainy`) ausgibt. Das ist verlässlicher als eine feste CAPE-Schwelle: GeoSphere vergibt Gewitter-Symbole oft schon bei CAPE-Werten weit unter 1000 J/kg.

```yaml
automation:
  - alias: Gewitter-Vorwarnung
    trigger:
      - platform: time_pattern
        minutes: 5
    action:
      - service: weather.get_forecasts
        target:
          entity_id: weather.geosphere_nwp
        data:
          type: hourly
        response_variable: vorhersage
      - condition: template
        value_template: >
          {{ vorhersage['weather.geosphere_nwp'].forecast[:3]
             | selectattr('condition', 'eq', 'lightning-rainy')
             | list | count > 0 }}
      - service: notify.mobile_app
        data:
          title: "Gewitter möglich"
          message: "GeoSphere erwartet in den nächsten 3 Stunden ein Gewitter."
```

### Beispiel-Automation: Orange oder rote Warnung

Eine Nachricht kommt, sobald die angekündigte Stufe auf Orange oder Rot steigt, eine weitere, sobald die aktuelle Stufe das tut.

Der Auslöser reagiert nur, wenn ein Sensor die Schwelle überschreitet. Steht er schon auf Orange, gibt es für eine zusätzliche orange oder rote Warnung keine neue Nachricht.

```yaml
automation:
  - alias: Warnung-Push
    trigger:
      - platform: numeric_state
        entity_id: sensor.geosphere_upcoming_warning_level
        above: 1
        id: angekündigt
      - platform: numeric_state
        entity_id: sensor.geosphere_current_warning_level
        above: 1
        id: gilt jetzt
    action:
      - variables:
          warnung: "{{ trigger.to_state.attributes.warnings | sort(attribute='level', reverse=true) | first }}"
      - service: notify.alle_geraete
        data:
          title: "{{ warnung.type }} ({{ trigger.id }})"
          message: "{{ warnung.text }}"
```

---

## Bekannte Einschränkungen

- **Geltungsbereich:** Die Integration ist für Standorte in Österreich gedacht.
- **Nowcast hat kein Daily-Forecast:** Das Nowcast-Modell liefert nur 2–3 h Voraus — die Entität exponiert daher nur die stündliche Vorhersage, kein `forecast.daily`.
- **Ensemble liefert kein Wettersymbol:** Ohne `sy` wird die Condition im Ensemble aus Bewölkung, Niederschlag und Wind abgeleitet; Gewitter (`lightning-rainy`) werden daher nur vom NWP-Modell erkannt.
- **Niederschlag heute (Stationssensor) – Messort und Langzeitstatistik:** Der Sensor misst am Standort der gewählten TAWES-Station (nicht an den konfigurierten Koordinaten). Die letzten 10-Minuten-Werte eines Tages erscheinen erst nach Mitternacht. Der Sensor setzt deshalb später zurück (meist gegen `00:15`, spätestens `00:30`) und zählt sie noch zum alten Tag. Das hat zwei Folgen: Kurz nach `00:00` zeigt der Sensor noch die Summe des Vortags, nicht `0`; Automationen, die um Mitternacht den Tageswert lesen oder auf den Reset warten, müssen das berücksichtigen. Und die Langzeitstatistik verbucht den Nachtrag zu dem Zeitpunkt, an dem er eintrifft: Es geht nichts mehr verloren, Wochen- und Monatssummen stimmen. In stunden- und tagesgenauen Auswertungen der Statistik landet der Rest des alten Tages aber in der Stunde von 0 bis 1 Uhr des neuen Tages. Der vollständige Tageswert steht im Sensor selbst, unmittelbar vor dem Reset. Erscheint der letzte Wert bis `00:30` nicht (API-Ausfall), fehlt er in der Tages-Endsumme. Die Integration schreibt dann einmal eine Warnung ins Log (*„Rücksetzfrist … abgelaufen“*) mit der unvollständigen Summe; nach einem Neustart von Home Assistant kurz nach Mitternacht kann sie ausbleiben.
- **Niederschlag heute (Standort) – letzte Stunde des Tages kommt verspätet:** Die INCA-Stunde, die um Mitternacht endet, erscheint erst nach dem Tageswechsel. Der Sensor wartet auf sie und setzt erst danach zurück, spätestens um `01:30`. Bis dahin (in Stichproben bis etwa `00:45`, nach Regen in der letzten Stunde bis etwa `01:00`) zeigt er die Summe des Vortags. Die Langzeitstatistik verbucht den Niederschlag von 23 bis 24 Uhr in der Stunde, in der er eintrifft, also nach Mitternacht: Wochen- und Monatssummen stimmen, stunden- und tagesgenaue Auswertungen der Statistik rechnen ihn dem neuen Tag zu. Fehlt die Stunde um `01:30` noch, ist sie in der Tagessumme des alten Tages nicht enthalten und zählt auch nicht zum neuen Tag; auch das meldet eine Warnung im Log. Ob GeoSphere veröffentlichte Stundenwerte nachträglich korrigiert, ist noch nicht belegt (der Forecast-Log zeichnet das für INCA v2 seit 2026-12-10 auf). Der Sensor rechnet die Summe bei jedem Abruf neu; eine Korrektur nach unten ließe sie im Tagesverlauf sinken.
- **Istwerte (Standort) – Analyse mit Verzögerung:** Die Werte sind meist 0,5 bis 2 Stunden alt, bei einer fehlenden Stunde bis zu 3 Stunden, und werden in der Statistik zum Abrufzeitpunkt verbucht. Böen fehlen, die Windgeschwindigkeit ist in der Höhe nur eingeschränkt brauchbar. Details: [Istwerte am Standort](#istwerte-am-standort-inca-analyse).
- **API-Rate-Limits:** Die GeoSphere-API erlaubt 5 Anfragen pro Sekunde und 240 pro Stunde und nennt beide Grenzen in jedem Antwort-Header. Ein Standort mit Station (inkl. Tagessumme), NWP und Luftqualität verursacht rund 14 Anfragen pro Stunde. Ensemble kostet eine weitere, das Nowcast-Modell, der Sensor *Niederschlag heute (Standort)*, die *Istwerte am Standort* und der *Regen-Nowcast* kosten je vier weitere. Mit *Angleichung an Messung* und TAWES-Station verdoppeln sich die Anfragen jedes Vorhersagemodells (zusätzlich die Vorhersage am Stationspunkt; Nowcast dann acht), außer die Station liegt praktisch am Standort. Plus verteilt die Anfragen aller Standorte zusammen auf höchstens 4 pro Sekunde. Lehnt GeoSphere trotzdem ab (HTTP 429), wartet Plus so lange, wie die Antwort verlangt. Bei mehr als 10 Sekunden zeigen die Entitäten inzwischen die letzten Daten.
- **Warntexte nur auf Deutsch und Englisch:** Andere Sprachen liefert GeoSphere nicht. Details: [Wetterwarnungen](#wetterwarnungen).

---

## Troubleshooting

| Symptom | Ursache | Lösung |
|---|---|---|
| Die Einrichtung meldet *„GeoSphere antwortet gerade nicht“* | Der GeoSphere DataHub ist nicht erreichbar | In einigen Minuten erneut auf *Absenden* klicken, die Eingaben bleiben erhalten. Kommt die Meldung dauerhaft, die Internetverbindung von Home Assistant prüfen |
| Sensoren bleiben auf "Nicht verfügbar" | API hat noch keinen erfolgreichen Refresh geschafft, oder der Ausfall dauert länger als das Höchstalter des Caches | Im Log nach `geosphere_austria_plus` filtern; der nächste Versuch folgt automatisch (Wiederholversuche nach 1 bis 30 min, sonst im regulären Abrufintervall von 10 bis 60 min) |
| Wetter-Entität fehlt | 0 Modelle in Konfiguration ausgewählt | In Optionen mindestens ein Forecast-Modell wählen |
| Nowcast-Entität zeigt bei trockenem Wetter *„Unbekannt“* | Die Bewölkung ist nicht bekannt, der Nowcast liefert sie nicht | In Optionen zusätzlich NWP oder Ensemble wählen ([Details](#nowcast-braucht-nwp-oder-ensemble-für-die-bewölkung)) |
| TAWES-Sensoren fehlen | Keine TAWES-Station konfiguriert | In Optionen Station auswählen |
| Wetter-Entität ist nach dem Start "Nicht verfügbar", die übrigen Sensoren haben Werte | Ihr Vorhersagemodell ist gerade nicht erreichbar oder antwortet langsam | Kein Eingriff nötig: Eine verspätete Antwort wird übernommen, nach einem Fehler folgt der nächste Versuch automatisch (nach 1 bis 30 min). Das Log nennt das Modell |
| "Pressure (Reduced)" / "Global Radiation" / "Snow Height" / "Sunshine Duration" fehlen | Standardmäßig deaktiviert seit v2.10 | Im Entity-Register aktivieren (Einstellungen → Geräte & Dienste → Entität → Aktivieren) |
| "Globalstrahlung (Standort)" fehlt | Standardmäßig deaktiviert | Im Entity-Register aktivieren (wie oben) |
| Istwerte am Standort sind "Nicht verfügbar", die Analysezeit zeigt noch einen Wert | Die letzte INCA-Analyse ist älter als 3 Stunden, GeoSphere liefert gerade keine Analyse (auch wenn die letzte noch jung ist) oder die API ist länger nicht erreichbar | Kein Eingriff nötig, die Werte kommen mit der nächsten Analyse zurück. Die Ursache steht im Log |
| Alle Istwerte am Standort samt Analysezeit sind "Nicht verfügbar" | Seit dem Start kam noch keine Analyse an, oder der Standort liegt außerhalb des INCA-Gebiets | Log prüfen. Außerhalb des Gebiets den Schalter in den Optionen ausschalten |
| Log-Warnung "Rücksetzfrist von … min nach Mitternacht abgelaufen" | Der letzte Niederschlagswert des Vortags (TAWES: `00:00`, INCA: Stunde 23 bis 24 Uhr) war bis zur Frist nicht veröffentlicht | Kein Eingriff nötig. Die Tagessumme des Vortags bleibt um dieses Intervall zu klein; der Sensor läuft normal weiter |
| Repair-Hinweis "Der Mittelwert-Typ von … hat sich geändert" bei der Windrichtung, keine neue Statistik | Seit v3.5.0 wird die Windrichtung als Winkel gemittelt | Alte Statistik über den Hinweis löschen ([Details](#windrichtung-in-der-langzeitstatistik)) |
| Repair-Hinweis "Veraltete Einzel-Modell-Konfiguration" | Eintrag stammt aus älterer Plugin-Version | In den Optionen einmal speichern → migriert automatisch |

Für tiefergehende Analyse: **Einstellungen → Geräte & Dienste → GeoSphere Austria Plus → Diagnose herunterladen** liefert ein JSON mit Coordinator-Status, Datenalter und Retry-Counter (ohne präzise Koordinaten und ohne Stations-ID). Ob die Endpunkte erreichbar sind, steht unter **Einstellungen → System → Reparaturen → ⋮ → Systeminformationen**.

---

## Entfernen

1. **Einstellungen → Geräte & Dienste → GeoSphere Austria Plus → Löschen**
2. **Einstellungen → Marketplace → GeoSphere Austria Plus → ⋮ → Deinstallieren** (bis Home Assistant 2026.10 in HACS). Nach dem Löschen des letzten Eintrags bietet Home Assistant das auch selbst an.
3. Home Assistant neu starten, falls es dazu auffordert (in HACS immer)

Beim Löschen des Config-Entry werden alle zugehörigen Entities, das Gerät und gecachte Daten automatisch entfernt.

---

## Entwicklung

Setup einer lokalen Entwicklungsumgebung, Tests und Typprüfung: siehe [CONTRIBUTING.md](CONTRIBUTING.md).

Kurzfassung — benötigt **Python ≥ 3.14.2**:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements_test.txt
pip install --no-deps -r requirements_typing.txt
```

---

## Lizenz

Die GeoSphere Austria API-Daten stehen unter [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) — © [GeoSphere Austria](https://www.geosphere.at/).

Die optionale Tagesverlängerung nutzt Daten von [Open-Meteo](https://open-meteo.com), ebenfalls unter [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) lizenziert. Attribution-String der Integration: *„Daily forecast extension by Open-Meteo (CC-BY 4.0)"*.

Der Code dieser Integration steht unter der MIT-Lizenz.
