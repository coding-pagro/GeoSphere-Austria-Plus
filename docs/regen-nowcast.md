# Regen-Nowcast

[← Zurück zur Übersicht](../README.md)

> 🧪 **Experimentell und standardmäßig aus.** Im Herbst und Winter war der Nowcast [kaum besser als die stündliche Vorhersage](#wie-zuverlässig-ist-er). Ob er bei Sommergewittern mehr bringt, ist noch nicht gemessen.

Vier Entitäten schätzen, ob es **an deinen Koordinaten** in den nächsten drei Stunden regnet. Sie brauchen weder eine Station noch ein bestimmtes Vorhersagemodell.

**Einschalten:** **Einstellungen → Geräte & Dienste → GeoSphere Austria Plus → Konfigurieren → Regen-Nowcast am Standort aktivieren**.

| Entität | Typ | Bedeutung |
|---|---|---|
| Regenbeginn | Zeitpunkt | Beginn des nächsten Niederschlags. *Unbekannt*, wenn es schon regnet oder nichts in Sicht ist |
| Regenende | Zeitpunkt | Ende des laufenden oder nächsten Niederschlags. *Unbekannt*, wenn keiner kommt oder er länger dauert, als der Nowcast reicht |
| Niederschlag nächste 60 Minuten | mm | Summe der nächsten vier 15-Minuten-Schritte |
| Regen erwartet | Binärsensor | *Ein*, wenn mindestens einer dieser vier Schritte 0,02 mm oder mehr bringt |

## Wie zuverlässig ist er?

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

Das heißt für die Praxis:

- **Nur ein grober Hinweis:** Was nicht nass werden darf, braucht zusätzlich einen Regensensor am Haus.
- **Den Regenbeginn als grobe Schätzung lesen.** Nach der Hälfte der Ankündigungen regnete es innerhalb von drei Stunden gar nicht messbar.
- **Wer weniger Fehlalarme will,** nimmt als Auslöser *Niederschlag nächste 60 Minuten* mit einer eigenen Schwelle und verpasst dafür mehr Regen.

## Wie die Werte entstehen

- **Quelle:** der Nowcast von GeoSphere (`nowcast-v1-15min-1km`). Er schreibt gemessene Niederschlagszellen fort. Einen Schauer, der sich gerade erst bildet, kennt er nicht.
- **Jeder Niederschlag zählt**, auch Schnee. Als nass gilt ein 15-Minuten-Schritt ab 0,02 mm, weil der Nowcast Regen oft nur mit kleinen Mengen ankündigt. Eine Regenphase endet mit dem ersten Schritt unter 0,1 mm. Bei Nieselregen kann das Regenende deshalb mehrmals nach hinten rücken.
- **Auflösung 15 Minuten:** Beginn und Ende liegen immer auf einer Viertelstunde. Der laufende Schritt zählt ganz mit. „Nächste 60 Minuten“ reicht deshalb tatsächlich 45 bis 60 Minuten voraus.
- **Verzögerung:** Alle 15 Minuten erscheint ein neuer Lauf, in Stichproben 15 bis 30 Minuten nach seinem Beginn.
- **Ausfall:** Ist der letzte Lauf 90 Minuten oder älter, wechseln alle vier Entitäten auf *Nicht verfügbar*. Fehlt ein einzelner Wert, gilt er nicht als trocken: Was sich ohne ihn nicht bestimmen lässt, ist *Unbekannt*.
- **Annahme zum Zeitstempel:** Die Integration liest einen Wert als Menge der 15 Minuten **vor** seinem Zeitstempel. GeoSphere dokumentiert das nicht. Für den ersten Wert eines Laufs bestätigt es ein Vergleich mit 238 Stationen (28.12.2026), für die übrigen Schritte ist es angenommen.
- **Außerhalb des Nowcast-Gebiets** bleiben die Entitäten *Nicht verfügbar*, und die Integration fragt nicht weiter ab.
