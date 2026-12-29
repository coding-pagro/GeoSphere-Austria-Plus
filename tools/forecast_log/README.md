# Forecast-Log: Nowcast vs. NWP vs. Messung

Sammelt über Tage und Wochen Prognosen von GeoSphere (Nowcast, NWP, Ensemble) und die tatsächlichen
TAWES-Messungen, damit sich später belegen lässt, welches Modell wann näher an der Realität liegt.
Hintergrund: Die Prognosen sind über die API nicht rückwirkend abrufbar, Vergleiche müssen also
„vorwärts“ aufgezeichnet werden.

Gehört nicht zur Integration (liegt nicht in `custom_components/`, wird nicht ausgeliefert).
Nur Python-Standardbibliothek.

## Was gesammelt wird

Pro Lauf **eine** Datei `data/JJJJ/MM/TT/run_HHMM.json.gz` (ab Dateiversion 6 ca. 29 KiB, rund
60 MB pro Monat bei Läufen alle 20 Minuten; davor höchstens ca. 9 KiB) mit

| Inhalt | Quelle | Umfang |
|---|---|---|
| Nowcast | `nowcast-v1-15min-1km`: `t2m` (Temperatur), `rr` (Niederschlag), `pt` (Niederschlagstyp) | alle Schritte, ca. 3 h voraus |
| NWP | `nwp-v2-1h-1km`: `2t`, `tp`, `sf` (Schneefall), `sy` (Wettersymbol); ab Dateiversion 6 auch `2r`, `10u`, `10v`, `msl`, `ssrd` | aktuelle Stunde + 24 h |
| Ensemble | `ensemble-v2-1h-1km` (ab Dateiversion 6): Median `2t_p50`, `2r_p50`, `10u_p50`, `10v_p50`, `msl_p50`, `ssrd_p50` | aktuelle Stunde + 24 h |
| Messungen | `tawes-v1-10min`: `TL`, `RR`, `TP` (Taupunkt), `P` (Luftdruck) | letzte ca. 6 h |
| INCA-Analyse | `inca-v2-1h-1km`: `2t`, `2r`, `2d`, `10u`, `10v`, `msl`, `ssrd`, `tp`; Dateiversion 5: nur `tp` (Stundensumme des Niederschlags); Dateiversion 4: `inca-v1-1h-1km`, `RR` | letzte 27 h |
| INCA-Metadaten | `end_time` aus `/metadata` (ab Dateiversion 6) | neueste Stunde des Datensatzes |

`pt`, `sf`, `sy`, `TP` und `P` gibt es ab Dateiversion 2 (`"version": 2`, seit 2026-11-28). Sie
dienen dem Vergleich der **Niederschlagsart**: Welche Art sagen Nowcast (`pt`) und NWP (`sy`, Anteil
`sf` an `tp`) vorher, und was wurde beobachtet? Die beobachtete Art steht in den SYNOP-Meldungen
(`synop-v1-1h`, Code `ww`). Die bleiben im Archiv der API abrufbar und werden deshalb nicht
mitgeloggt. Von den 25 Stationen melden 15 auch SYNOP. `TP` und `P` erlauben, für dieselben
Zeitpunkte die Feuchttemperatur der Station zu rechnen, die die Integration für die aktuelle
Bedingung nutzt (siehe [`tools/precipitation_phase/`](../precipitation_phase/README.md)). Ältere
Dateien ohne diese Felder bleiben auswertbar.

Ab Dateiversion 3 (seit 2026-12-05) reicht NWP 24 statt 6 Stunden voraus, und jeder Lauf enthält
die Messungen der letzten 6 statt 2 Stunden. Der längere Vorlauf dient der Frage, wie schnell eine
Angleichung der Vorhersage an die Stationsmessung abklingen soll (Issue #92). Das längere
Messfenster schließt Lücken, wenn die Windows-Aufgabe nachts nicht läuft und nur der stündliche
Reserve-Zeitplan einspringt.

Ab Dateiversion 4 enthält jeder Lauf zusätzlich die INCA-Analyse `RR` der letzten 27 Stunden an den
Stationskoordinaten. Hintergrund ist Issue #97 (Tagessumme des Niederschlags an den konfigurierten
Koordinaten): Jeder Stundenwert wird über viele Läufe hinweg erneut abgerufen, daraus lässt sich
ablesen, ob GeoSphere veröffentlichte Werte nachträglich ändert. 27 Stunden, damit jeder Lauf den
ganzen lokalen Tag seit Mitternacht enthält. Änderungen nach mehr als 27 Stunden sieht das Log
nicht; die lassen sich bei der Auswertung mit einem einzelnen Nachabruf prüfen. `RR` ist die Summe
der Stunde, die am Zeitstempel endet (an fünf Stationen über 30 Tage gegen TAWES geprüft).

Ab Dateiversion 5 (seit 2026-12-10) kommt die Stundensumme aus INCA v2 (`inca-v2-1h-1km`, `tp`),
weil GeoSphere v1 Ende Dezember 2026 einstellt. `tp` hat dieselbe Stempelung und Einheit wie `RR`
(über zehn Tage an vier Stationen verglichen). Die Auswertung behandelt beide Datensätze getrennt,
damit die Umstellung nicht als nachträgliche Änderung zählt.

Ab Dateiversion 6 (Issue #112) enthält jeder Lauf alle Parameter von INCA v2 und den Eintrag
`inca_meta` mit `end_time` aus den Metadaten. Damit lässt sich messen, wann eine Stunde erscheint, ob
alle Parameter gemeinsam kommen und ob die Metadaten der Zeitreihe voraus sind oder hinterherhinken.
`end_time` ist der Zeitstempel der neuesten Stunde, nicht die Uhrzeit der Veröffentlichung; genauer
als der Abstand der Läufe wird die Verzögerung also nicht. `inca` und `inca_meta` haben ein eigenes
`fetched_at`, weil Wiederholungen bei den Abfragen davor den Abruf um Minuten verschieben können.
Die zusätzlichen NWP-Parameter braucht der Vergleich mit INCA in #111, das Ensemble den Vergleich
der ersten Prognoseschritte. Achtung bei der Strahlung: NWP-`ssrd` ist das Mittel der Stunde, die am
Zeitstempel endet, INCA-`ssrd` nach bisheriger Stichprobe der Momentanwert.

für 25 Stationen (`stations.json`): gleichmäßig über die Höhe von 116 m bis 3437 m verteilt, dazu
die Station des Users (11389, St. Pölten Landhaus). Neue Liste erzeugen:
`python forecast_log.py init-stations --n 40`. Pro Lauf sind es nur **6 API-Abfragen**.

## Auswerten

```bash
python tools/forecast_log/analyze.py --data-dir <ordner-mit-den-daten>
```

Die Auswertung vergleicht ausschließlich Prognosen mit Messungen, die **nach** dem Abruf entstanden
sind. Ausgegeben werden:

* **Temperatur** je Modell, Vorlauf und Höhenklasse: Fehler roh, „angeglichen“ (letzte Messung +
  Modelltrend) und Persistenz („bleibt wie jetzt“).
* **Erster Prognoseschritt als aktueller Wert**, Nowcast, NWP und Ensemble nebeneinander: So zeigt
  die Integration die aktuelle Temperatur, wenn keine Station eingerichtet ist. Eine Prognose gilt
  60 Minuten, angezeigt wird der erste Schritt, der weniger als 60 Minuten zurückliegt. Für den
  Nowcast ist das der Stand vor #155, seither gilt der laufende 15-Minuten-Schritt. Der faire
  Vergleich steht im Block „nur gemeinsame Fälle“, weil das Ensemble erst ab Dateiversion 6 dabei ist.
  `n` ist kein Maß für die Sicherheit: Dieselbe Messung zählt für jeden Lauf der letzten 60 Minuten.
* **Abklingen der Angleichung** (nur NWP): Fehler, wenn der Versatz zwischen Messung und Modell mit
  `exp(-Vorlauf/tau)` abklingt, für mehrere `tau` von „roh“ bis „konstant“, getrennt nach Tag und
  Nacht (Sonne am Gültigkeitszeitpunkt über oder unter dem Horizont). Vorläufe über 6 h gibt es erst
  mit Daten ab Dateiversion 3.
* **Niederschlag** als Stundensumme: mittlerer Fehler, Bias sowie Trefferquote (POD),
  Fehlalarmquote (FAR) und CSI für Ereignisse ab 0,1 mm/h.
* **INCA-Analyse** (ab Dateiversion 4, je Parameter):
  * **Abrufe ohne Ergebnis**: Läufe, in denen die Zeitreihe oder die Metadaten nicht abrufbar waren,
    mit Zeitraum.
  * **Verzögerung der Veröffentlichung**: Eine Stunde erschien zwischen dem letzten Lauf ohne und dem
    ersten Lauf mit Wert, deshalb stehen dort Unter- und Obergrenze. Dazu Stunden, die 60 Minuten
    nach ihrem Zeitstempel noch fehlten, die Zahl der Stunden, die wegen einer Lücke über 30 Minuten
    zwischen den Läufen nicht in die Verteilung eingehen, Stunden, deren Parameter nicht gemeinsam erschienen sind,
    und der Vergleich der Metadaten mit der Zeitreihe.
  * **Nachträgliche Änderungen**: wie viele Stundenwerte sich nach dem ersten Erscheinen noch geändert
    haben, um wie viel, in welche Richtung und wie alt der Wert dabei war. Unterschiede unter der
    halben Auflösung des Parameters zählen nicht. `Wert->null` zählt zurückgezogene Werte. Beim Niederschlag getrennt nach nassen und
    trockenen Stunden, dazu wie oft die Tagessumme seit lokaler Mitternacht von einem Lauf zum
    nächsten gesunken ist.

Annahmen: TAWES-Zeitstempel bezeichnen das Ende des 10-Minuten-Intervalls, Prognose-Niederschlag gilt
für das Intervall, das am Zeitstempel endet. Sollte der Nowcast-Bias beim Niederschlag auffällig
ein Vielfaches betragen, ist `rr` vermutlich eine Rate in mm/h statt einer Summe je 15 min.

## Lokal laufen lassen

```bash
python tools/forecast_log/forecast_log.py collect --data-dir data
```

Die Daten liegen dann nur auf diesem Rechner. Empfohlen ist der Weg über GitHub Actions mit einer
Windows-Aufgabe als Auslöser:

## GitHub Actions, ausgelöst von einer Windows-Aufgabe

`.github/workflows/forecast-log.yml` sammelt auf GitHubs Servern und speichert die Dateien auf dem
Branch `forecast-data` (wird beim ersten Lauf angelegt, `main` bleibt unberührt). In öffentlichen
Repositories ist das kostenlos.

**Der eingebaute Zeitplan allein reicht nicht.** Vom 25.10. bis 14.11.2026 hat GitHub nur 76 von
468 geplanten Stundenläufen gestartet (16 %), meist im Abstand von 4–7 Stunden und im Median
30 Minuten zu spät. Manuell ausgelöste Läufe (`workflow_dispatch`) starten dagegen sofort: Vom
12. bis 14.11. kamen 100 von 100 durch. Deshalb löst eine Windows-Aufgabe den Workflow alle
20 Minuten aus. Der Zeitplan bleibt als Reserve aktiv, die `concurrency`-Gruppe verhindert doppelte
Läufe.

1. Workflow-Datei liegt auf `main`; der Workflow muss unter *Actions → Forecast log* aktiviert sein
   (auch für manuell ausgelöste Läufe).
2. Windows-Aufgabe anlegen (PowerShell; `gh` muss im PATH liegen und angemeldet sein):

   ```powershell
   schtasks /Create /TN "GeoSphere Forecast-Log Dispatch" /SC MINUTE /MO 20 /TR "gh workflow run forecast-log.yml --repo coding-pagro/GeoSphere-Austria-Plus --ref main" /F
   ```

   Läufe gibt es nur, solange der Rechner an ist. Lücken sind für die Auswertung unkritisch: Jede
   Prognose wird nur mit Messungen verglichen, die nach ihrem Abruf entstanden sind, und das
   6-Stunden-Messfenster füllt Lücken bei Messungen nachträglich auf. Wer auch nachts Läufe will,
   aktiviert in der Aufgabenplanung unter *Bedingungen* die Option „Computer zum Ausführen der
   Aufgabe reaktivieren“ (wirkt nur aus dem Energiesparmodus, nicht bei ausgeschaltetem PC).
3. Daten abholen:

   ```bash
   git fetch origin forecast-data
   git worktree add ../forecast-data origin/forecast-data
   python tools/forecast_log/analyze.py --data-dir ../forecast-data
   ```

Zu beachten:

* **Rate-Limit und Ausfälle:** GeoSphere begrenzt Abfragen, und GitHub-Server teilen sich
  IP-Adressen mit vielen anderen Nutzern. Das Skript versucht jede Abfrage bis zu
  vier Mal mit Pausen, Ensemble und INCA-Metadaten nur zwei Mal. Alle Abfragen zusammen haben
  höchstens 10 Minuten. Hängt GeoSphere, gibt das Skript früher auf und speichert, was da ist. Bis 14.11.
  hatten 12 von 175 Läufen einen Teilausfall, alle beim NWP (Zeitüberschreitung oder HTTP 503),
  keiner wegen Rate-Limit. Der Lauf schlägt nur fehl (E-Mail von GitHub), wenn gar nichts
  gesammelt werden konnte.
* **Abschaltung:** GitHub deaktiviert Zeitpläne in öffentlichen Repositories nach 60 Tagen ohne
  Aktivität. Manuell ausgelöste Läufe betrifft das nicht, solange der Workflow aktiviert ist.
* **Beenden:** Windows-Aufgabe löschen (`schtasks /Delete /TN "GeoSphere Forecast-Log Dispatch" /F`)
  und den Workflow unter *Actions* deaktivieren. Der Branch `forecast-data` kann danach gelöscht
  werden.
