# Konfiguration

[← Zurück zur Übersicht](../README.md)

Ein Eintrag steht für einen Ort und legt genau **ein Gerät** an. Alle Einstellungen lassen sich später ändern: **Einstellungen → Geräte & Dienste → GeoSphere Austria Plus → Konfigurieren**. Für weitere Orte fügst du die Integration noch einmal hinzu.

## Einstellungen

| Einstellung | Bedeutung | Voreinstellung |
|---|---|---|
| Name | Name des Geräts. Er steht auch am Anfang der Entity-IDs | Name deines Zuhauses in Home Assistant |
| Breitengrad, Längengrad | Ort für Vorhersage, Warnungen, Luftqualität und Standortwerte | Heimstandort von Home Assistant |
| TAWES-Messstation | Wetterstation für Messwerte (optional). Die Liste ist nach Entfernung sortiert und zeigt die Höhe | keine |
| Vorhersagemodelle | 0 bis 3 Modelle, je Modell eine Wetterentität. [Welches Modell?](vorhersage.md#welches-modell) | NWP |
| Unwetterwarnungen | Drei [Warnsensoren](warnungen.md) | an |
| Luftqualitätsindex | Vier Schadstoffe und der [Luftqualitätsindex](sensoren.md#luftqualität) | an |
| Tagesniederschlag am Standort ¹ | [Niederschlag heute (Standort)](sensoren.md#niederschlag) aus der INCA-Analyse | an ohne Station, aus mit Station |
| Istwerte am Standort ¹ | [Aktuelle Werte am Standort](sensoren.md#aktuelle-werte-am-standort) aus der INCA-Analyse | an ohne Station, aus mit Station |
| Regen-Nowcast am Standort ¹ | [Regenbeginn, Regenende und Menge](regen-nowcast.md) (experimentell) | aus |
| Tagesvorhersage via Open-Meteo verlängern | Mehr Tage in der [Tagesvorhersage](vorhersage.md#tagesvorhersage) | aus |
| Open-Meteo-Vorhersagetage | Länge der Tagesvorhersage, 3 bis 14 Tage | 7 |
| Temperaturvorhersage an Messung angleichen | [Angleichung](vorhersage.md#angleichung-an-eine-messung-experimentell) (experimentell) | aus |
| Eigener Außentemperatursensor | Referenz für die Angleichung (optional) | keiner |

¹ Diese Schalter gibt es nur beim Konfigurieren und Neu konfigurieren, nicht bei der Ersteinrichtung.

- **Schalter für Standortwerte:** Die Voreinstellung richtet sich nach der Station, bis du die Optionen zum ersten Mal speicherst. Danach bleibt der gespeicherte Wert, auch wenn eine Station dazukommt oder wegfällt.
- **Außerhalb des INCA-Gebiets** (Österreich und Grenzraum) schaltet die Integration beide Standort-Schalter beim Einrichten oder Ändern aus.
- **Ohne Modell** wird keine Wetterentität angelegt, die Sensoren funktionieren trotzdem.

## Mit oder ohne Station?

**Mit Station** bekommst du echte Messwerte alle 10 Minuten. Sie gelten für den Ort der Station. Liegt sie weit weg oder auf anderer Höhe, können sie deutlich von deinem Ort abweichen.

**Ohne Station** kommen die aktuellen Werte aus der INCA-Analyse für deine Koordinaten. Sie passen besser zum Ort, sind aber berechnet und meist 0,5 bis 2 Stunden alt.

Beides zusammen geht auch: Station wählen und danach *Istwerte am Standort* einschalten.

## Wichtige Stationen

| Stations-ID | Name |
|---|---|
| 11035 | Wien / Hohe Warte |
| 11036 | Wien / Schwechat (Flughafen) |
| 11389 | St. Pölten |
| 11010 | Linz / Hörsching (Flughafen) |
| 11150 | Salzburg Flughafen |
| 11121 | Innsbruck Flughafen |
| 11240 | Graz Flughafen |
| 11101 | Bregenz |
| 11331 | Klagenfurt Flughafen |

Alle Stationen stehen in der Auswahlliste der Integration und in den [Metadaten von GeoSphere](https://dataset.api.hub.geosphere.at/v1/station/current/tawes-v1-10min/metadata).

## Entity-IDs

Home Assistant bildet die Entity-IDs beim Anlegen aus dem Namen des Geräts und dem Namen der Entität in der eingestellten Sprache. Mit dem Gerätenamen „Wien“ heißt die aktuelle Warnstufe:

| Sprache | Entity-ID |
|---|---|
| Deutsch | `sensor.wien_warnstufe_aktuell` |
| Englisch | `sensor.wien_current_warning_level` |

Alle Beispiele in dieser Dokumentation gehen von „Wien“ und Deutsch aus.
