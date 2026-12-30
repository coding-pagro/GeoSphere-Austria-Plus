# Vorhersage und Wetterentität

[← Zurück zur Übersicht](../README.md)

- [Welches Modell?](#welches-modell)
- [Stündliche Vorhersage](#stündliche-vorhersage)
- [Tagesvorhersage](#tagesvorhersage)
- [Zusatzwerte der Vorhersage](#zusatzwerte-der-vorhersage)
- [Woher die aktuellen Werte kommen](#woher-die-aktuellen-werte-kommen)
- [Wie die Wetterbedingung entsteht](#wie-die-wetterbedingung-entsteht)
- [Nowcast und Bewölkung](#nowcast-und-bewölkung)
- [Angleichung an eine Messung (experimentell)](#angleichung-an-eine-messung-experimentell)

## Welches Modell?

Jedes gewählte Modell erscheint als eigene Wetterentität. **Für die meisten passt NWP.**

| Modell | Reicht | Stärken | Grenzen |
|---|---|---|---|
| **NWP** (`nwp-v2-1h-1km`) | rund 60 Stunden | Gute Gesamtgenauigkeit, erkennt als einziges Gewitter | Ein einzelner Modelllauf kann danebenliegen |
| **Ensemble** (`ensemble-v2-1h-1km`) | rund 60 Stunden | Mittlerer Wert (Median) vieler Läufe, weniger Ausreißer | Glättet Extreme ab, kein Gewittersymbol |
| **Nowcast** (`nowcast-v1-15min-1km`) | 2 bis 3 Stunden | 15-Minuten-Schritte, schreibt gemessenen Niederschlag fort | Keine Tagesvorhersage, [keine Bewölkung](#nowcast-und-bewölkung), neu aufziehenden Regen erkennt er [nur teilweise](regen-nowcast.md#wie-zuverlässig-ist-er) |

Alle drei rechnen mit 1 km Auflösung.

## Stündliche Vorhersage

NWP und Ensemble zeigen die nächsten **48 Stunden**, der Nowcast 2 bis 3 Stunden in Viertelstunden. Die Vorhersage beginnt immer mit dem laufenden Zeitschritt.

## Tagesvorhersage

NWP und Ensemble liefern **2 bis 3 Tage**. Mit **Open-Meteo** wird die Tagesvorhersage auf 3 bis 14 Tage verlängert. Open-Meteo füllt nur die Tage, die GeoSphere nicht mehr abdeckt.

Ein Tag geht von Mitternacht bis Mitternacht österreichischer Zeit.

- **Heute:** Höchst- und Tiefstwert, Niederschlag und Symbol gelten für den ganzen Tag, auch für die Stunden, die schon vorbei sind. Abends steht dort also weiter der Höchstwert vom Nachmittag. Es sind **Modellwerte, keine Messwerte**. Ob es heute noch regnet, zeigt die stündliche Vorhersage.
- **Am Tag der Installation** und nach einem Wechsel von Standort oder Modell fehlen die ersten Stunden von heute. Höchst- und Tiefstwert sowie Niederschlag können dann unvollständig sein.
- **Letzter Tag:** Ein künftiger Tag erscheint nur, wenn alle Stunden bis Mitternacht vorliegen. Ohne Open-Meteo sind das heute und morgen, übermorgen kommt am Nachmittag dazu.
- **Zeitumstellung:** Open-Meteo-Tage nach einer bevorstehenden Zeitumstellung sind um eine Stunde verschoben.

**Das Tagessymbol** folgt dem ersten zutreffenden Punkt:

1. **Gewitter** zu irgendeiner Stunde des Tages, auch nachts (nur NWP und Open-Meteo)
2. **Regen, Schnee oder beides** ab 1 mm Niederschlag am Tag, bei mehr als 10 mm Regen ohne nennenswerten Schnee Starkregen (`pouring`)
3. **Niederschlagssymbol des Modells** zwischen 6 und 21 Uhr, auch bei weniger als 1 mm (nur NWP und Open-Meteo)
4. **Mittlere Bewölkung** zwischen 6 und 21 Uhr, bei starkem Wind `windy` oder `windy-variant`

„6 bis 21 Uhr“ meint die Sonnenzeit. In Wien sind das im Sommer die Stunden von 7 bis 22 Uhr.

## Zusatzwerte der Vorhersage

Neben den üblichen Werten enthält die Vorhersage:

| Wert | Bedeutung | Stündlich | Täglich |
|---|---|---|---|
| `solar_irradiance` | Globalstrahlung in W/m² | ✅ | – |
| `snow_altitude` | Schneefallgrenze in m | ✅ | tiefster Wert |
| `cape` | Gewitterpotenzial in J/kg. Über 1000 sind Gewitter möglich, über 2500 schwere | ✅ | höchster Wert |
| `uv_index` | UV-Index | – | höchster Wert, nur an Open-Meteo-Tagen |

- **NWP und Ensemble** liefern die ersten drei Werte, der Nowcast nicht.
- **Open-Meteo-Tage** enthalten `cape` und `uv_index`, dazu gefühlte Temperatur, Taupunkt und Regenwahrscheinlichkeit.
- **So liest du sie aus:** Vorhersagewerte sind keine Attribute der Wetterentität, `state_attr()` findet sie nicht. In Automationen und Vorlagen-Sensoren liefert sie die Aktion `weather.get_forecasts`. Ein Beispiel steht unter [Automationen](automationen.md#gewitter-in-den-nächsten-stunden).

## Woher die aktuellen Werte kommen

| Situation | Temperatur, Feuchte, Taupunkt, Luftdruck, Wind | Böen, Niederschlag | Attribut `current_source` |
|---|---|---|---|
| Mit Station | Station | Station | `tawes` |
| Mit Station, keine gültigen Messwerte | Modell | Modell | `model` |
| Ohne Station | INCA-Analyse am Standort | Modell | `inca` |
| Ohne Station, INCA veraltet oder abgeschaltet | Modell | Modell | `model` |

- **„Modell“** ist der laufende Zeitschritt der Vorhersage. Den Taupunkt liefert kein Modell, den Luftdruck der Nowcast nicht. Diese Felder bleiben dann leer.
- **Fehlt ein einzelner Wert** von Station oder INCA, kommt nur dieser aus dem Modell.
- **Mit Station wird INCA nie verwendet,** auch nicht bei einem Ausfall der Station.
- **Lieber Modellwerte?** Ohne Station *Istwerte am Standort* in den Einstellungen ausschalten.
- **Zeit der Analyse:** Bei `inca` steht sie im Attribut `current_analysis_time` (UTC).

## Wie die Wetterbedingung entsteht

**Mit Station** gilt der erste zutreffende Punkt:

| Bedingung | Voraussetzung |
|---|---|
| `lightning-rainy` (Gewitter) | Niederschlag, und NWP meldet für die laufende Stunde Gewitter |
| `snowy-rainy` (gefrierender Regen) | Niederschlag, und der Nowcast meldet gefrierenden Regen |
| `snowy` (Schnee) | Niederschlag, Feuchttemperatur bis 0,5 °C |
| `snowy-rainy` (Schneeregen) | Niederschlag, Feuchttemperatur bis 1,0 °C |
| `pouring` (Starkregen) | mindestens 1 mm in 10 Minuten |
| `rainy` (Regen) | mindestens 0,2 mm in 10 Minuten |
| `fog` (Nebel) | Feuchte ab 97 % und Wind unter 2 m/s |
| `cloudy`, bei Wind ab 10 m/s `windy-variant` | höchstens 12,5 % der möglichen Sonnenscheindauer |
| `partlycloudy` | höchstens 50 % der möglichen Sonnenscheindauer |
| `windy` | Wind ab 10 m/s |
| `sunny` oder `clear-night` | Bewölkung bekannt und gering |
| `unknown` | Bewölkung nicht bekannt |

„Niederschlag“ heißt mindestens 0,2 mm in 10 Minuten.

- **Regen oder Schnee?** Darüber entscheidet die Feuchttemperatur, berechnet aus Temperatur, Taupunkt und Luftdruck. In trockener Luft schneit es auch bei einigen Plusgraden. Die Grenzen stammen aus drei Wintern an 146 österreichischen Stationen: Sie vertauschen Regen und Schnee in 4,3 % der Fälle, eine feste Grenze von 1 °C Lufttemperatur in 7,1 %. [Herleitung](../tools/precipitation_phase/README.md)
- **Gewitter und gefrierender Regen** lassen sich am Boden nicht messen. Sie erscheinen nur, wenn NWP bzw. Nowcast gewählt ist.
- **Nachts und bei Sonne unter 5°** sagt die Sonnenscheindauer nichts aus. Dann kommt die Bewölkung aus der Vorhersage, ebenso an Stationen ohne diese Messung.
- **Schatten durch Berge** erkennt die Integration nicht. Liegt die Station im Schatten, kann sie trotz klarem Himmel `cloudy` melden.

**Ohne Station** und in der **stündlichen Vorhersage** kommt die Bedingung aus dem Modell: bei NWP aus dem Wettersymbol von GeoSphere, bei Ensemble und Nowcast aus Niederschlag und Bewölkung. Bei Wind über 10 m/s steht statt eines trockenen Symbols `windy` oder `windy-variant`. Weil die übrigen aktuellen Werte aus INCA stammen, können sich Symbol und Feuchte widersprechen, zum Beispiel 99 % Feuchte ohne Nebel.

## Nowcast und Bewölkung

Der Nowcast kennt keine Bewölkung. Seine Wetterentität übernimmt sie aus NWP oder, falls dort nichts vorliegt, aus Ensemble. **Wähle deshalb zum Nowcast immer eines der beiden dazu.**

Ohne bekannte Bewölkung zeigt die Nowcast-Entität bei trockenem Wetter:

- **Aktuell ohne Station:** `unknown`, bei Wind über 10 m/s `windy`.
- **Aktuell mit Station:** Tagsüber hilft die gemessene Sonnenscheindauer. Nachts, bei tiefer Sonne und an Stationen ohne diese Messung ist die Bedingung `unknown`.
- **In der Vorhersage:** kein Symbol, bei Wind über 10 m/s `windy`. Mit Station hilft auch hier tagsüber die Sonnenscheindauer.

Niederschlag erkennt sie in jedem Fall. Für Automationen, die auf `sunny` oder `clear-night` warten, ist die NWP-Entität die bessere Wahl.

## Angleichung an eine Messung (experimentell)

Wettermodelle liegen manchmal mehrere Grad daneben, typisch bei Inversion und Hochnebel im Winter. Am 05.12.2026 rechnete NWP für St. Pölten −6,5 °C, gemessen wurden −2,4 °C. Mit der Option **Temperaturvorhersage an Messung angleichen** verschiebt die Integration die Temperaturvorhersage um den aktuellen Unterschied.

**Wie viel bringt das?** Typischer Fehler (RMSE) im Flachland, 658 NWP-Läufe an 25 Stationen, 25.10. bis 05.12.2026:

| Vorlauf | Modell direkt | angeglichen |
|---|---|---|
| 0–30 min | 2,6 °C | 0,3 °C |
| 1–2 h | 2,5 °C | 0,9 °C |
| 3–6 h | 2,6 °C | 1,9 °C |

**Womit verglichen wird:** mit dem **eigenen Außensensor**, falls gewählt und gültig, sonst mit der **Station**. Ohne beides bleibt die Vorhersage unverändert.

> **Eigener Sensor:** Er muss im Schatten hängen, am besten mit Strahlungsschutz und Abstand zur Hauswand. Bekommt er Sonne ab, verfälscht er die Vorhersage für Stunden.

- **Wirkung lässt nach:** Nach 12 Stunden wirkt noch gut ein Drittel der Verschiebung, nach 24 Stunden rund ein Siebtel. Mehr als 10 °C werden nie verschoben.
- **Betroffen** ist nur die Temperatur der stündlichen Vorhersage und damit Höchst- und Tiefstwert der GeoSphere-Tage. Die Werte von heute können sich dadurch noch im Nachhinein etwas ändern. Taupunkt, Feuchte, aktuelle Temperatur und Open-Meteo-Tage bleiben gleich.
- **Gültiger Sensorwert:** eine Zahl zwischen −50 und 50 °C, höchstens 2 Stunden alt.
- **Station:** Verglichen wird am Ort der Station. So bleibt der Unterschied erhalten, den das Modell zwischen Station und Standort rechnet. Fehlt einmal ein Messwert, gilt der letzte Unterschied noch 30 Minuten.
- **Kontrolle:** Die [Diagnose](fehlerbehebung.md#log-und-diagnose) zeigt Quelle, Verschiebung, Messwert und Modellwert.

Technische Einzelheiten: [`docs/architecture/forecast_alignment.md`](architecture/forecast_alignment.md) (Englisch).
