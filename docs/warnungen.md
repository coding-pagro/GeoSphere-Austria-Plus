# Wetterwarnungen

[← Zurück zur Übersicht](../README.md)

GeoSphere warnt bis zu vier Tage voraus. Drei Sensoren zeigen deshalb die höchste Warnstufe als Text: *Keine Warnung*, *Gelb*, *Orange* oder *Rot*.

| Sensor | Zählt | Geeignet für |
|---|---|---|
| Warnstufe aktuell | Warnungen, die **gerade gelten** | sofort reagieren, z. B. Markise einfahren |
| Warnstufe angekündigt | Warnungen, die **erst beginnen** | vorbereiten, z. B. Gartenmöbel sichern |
| Warnstufe | beide gemeinsam | Überblick |

**Warntypen:** Sturm, Regen, Schnee, Glatteis, Gewitter, Hitze, Kälte.

## In Automationen und Vorlagen

Hinter dem Text steht eine Zahl: 0 = keine, 1 = gelb, 2 = orange, 3 = rot.

- **Automation:** „Ab Orange“ ist ein numerischer Auslöser mit „über 1“. Ein fertiges Beispiel steht unter [Automationen](automationen.md#warnung-ab-orange-aufs-handy).
- **Vorlage:** Der Zustand muss erst in eine Zahl umgewandelt werden: `{{ states('sensor.wien_warnstufe_aktuell') | int(0) > 1 }}`. Ein nicht verfügbarer Sensor zählt dabei als 0, also wie „Keine Warnung“.
- **Sichere Entwarnung:** `{{ is_state('sensor.wien_warnstufe_aktuell', '0') }}` ist nur wahr, wenn GeoSphere keine Warnung meldet, nicht bei *Unbekannt* oder *Nicht verfügbar*. Fällt GeoSphere aus, kann dieser Stand bis zu 2 Stunden alt sein.

## Attribute

Jeder Sensor listet seine Warnungen im Attribut `warnings` auf:

| Feld | Inhalt |
|---|---|
| `type` | Warntyp, z. B. `Gewitter` |
| `level`, `level_name` | Stufe als Zahl und als Wort, z. B. `2` und `orange` |
| `begin`, `end` | Zeitraum (UTC) |
| `text` | Warntext |
| `effects` | Auswirkungen |
| `recommendations` | Empfehlungen |
| `reason` | Begründung der Meteorologen |

Was GeoSphere nicht liefert, fehlt. Die Liste zeigt nur den aktuellen Stand und wird nicht im Verlauf gespeichert.

## Gut zu wissen

- **Sprache:** Die Texte kommen auf Deutsch, wenn Home Assistant auf Deutsch eingestellt ist, sonst auf Englisch. Andere Sprachen liefert GeoSphere nicht. Die englischen Texte sind kürzer und können ohne Empfehlungen und Begründung kommen. `type` und `level_name` bleiben immer deutsch, damit Automationen in jeder Sprache gleich funktionieren.
- **Genauer Wechsel:** Die Sensoren schalten zum Beginn und zum Ende einer Warnung um, nicht erst beim nächsten Abruf. Das gilt auch, wenn GeoSphere kurz ausfällt.
- **Neue Warnungen** kommen mit dem nächsten Abruf, also nach höchstens 15 Minuten.
- **Fehlende Zeiten:** Eine Warnung ohne Beginn gilt als laufend, eine ohne Ende bleibt gültig, solange GeoSphere sie liefert.
- **Unbekannt:** Kann Plus eine Warnung nicht lesen und liegt keine lesbare vor, zeigen die Sensoren *Unbekannt* statt *Keine Warnung*.
