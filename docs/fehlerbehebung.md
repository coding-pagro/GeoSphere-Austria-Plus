# Fehlerbehebung und Datenabruf

[← Zurück zur Übersicht](../README.md)

- [Häufige Probleme](#häufige-probleme)
- [Log und Diagnose](#log-und-diagnose)
- [Abrufintervalle und Verhalten bei Ausfällen](#abrufintervalle-und-verhalten-bei-ausfällen)
- [Anfragelimit von GeoSphere](#anfragelimit-von-geosphere)
- [Hinweise zum Update auf 3.5](#hinweise-zum-update-auf-35)

## Häufige Probleme

**Einrichtung und fehlende Entitäten**

| Symptom | Ursache | Lösung |
|---|---|---|
| Die Einrichtung meldet *„GeoSphere antwortet gerade nicht“* | GeoSphere ist nicht erreichbar | In einigen Minuten noch einmal absenden, die Eingaben bleiben erhalten. Kommt die Meldung dauerhaft, die Internetverbindung von Home Assistant prüfen |
| Wetterentität fehlt | Kein Vorhersagemodell gewählt | In den Einstellungen mindestens ein Modell wählen |
| Stationssensoren fehlen | Keine Station gewählt | In den Einstellungen eine Station wählen |
| Luftdruck (reduziert), Globalstrahlung, Schneehöhe oder Sonnenscheindauer fehlen | Standardmäßig ausgeschaltet | Beim Gerät die deaktivierten Entitäten anzeigen und aktivieren |
| Beispiel-Automation findet die Entität nicht | Die Entity-ID enthält den Namen deines Geräts | [Namen anpassen](konfiguration.md#entity-ids) |

**„Nicht verfügbar“ und „Unbekannt“**

| Symptom | Ursache | Lösung |
|---|---|---|
| Sensoren sind *Nicht verfügbar* | Noch kein erfolgreicher Abruf, oder der Ausfall dauert [länger als überbrückt wird](#abrufintervalle-und-verhalten-bei-ausfällen) | Abwarten, die Integration versucht es von selbst weiter. Die Ursache steht im Log |
| Nur die Wetterentität ist *Nicht verfügbar* | Ihr Vorhersagemodell ist gerade nicht erreichbar oder antwortet langsam | Abwarten. Das Log nennt das Modell |
| Nowcast-Entität zeigt bei trockenem Wetter *Unbekannt* | Der Nowcast kennt keine Bewölkung | Zusätzlich NWP oder Ensemble wählen ([Details](vorhersage.md#nowcast-und-bewölkung)) |
| Standortwerte sind *Nicht verfügbar*, die Analysezeit zeigt noch einen Wert | GeoSphere liefert gerade keine aktuelle Analyse | Abwarten, die Werte kommen mit der nächsten Analyse zurück |
| Alle Standortwerte samt Analysezeit sind *Nicht verfügbar* | Seit dem Start kam noch keine Analyse an, oder der Ort liegt außerhalb des INCA-Gebiets | Log prüfen. Außerhalb des Gebiets den Schalter ausschalten |

**Hinweise und Warnungen**

| Symptom | Ursache | Lösung |
|---|---|---|
| Log: *„Rücksetzfrist … abgelaufen“* | Der letzte Niederschlagswert des Vortags kam nicht rechtzeitig | Kein Eingriff nötig. Die Tagessumme des Vortags bleibt etwas zu klein ([Details](sensoren.md#warum-der-tageswert-nicht-um-mitternacht-zurückspringt)) |
| Reparatur: *„Der Mittelwert-Typ von … hat sich geändert“* bei der Windrichtung | Seit 3.5 wird die Windrichtung als Winkel gemittelt | [Alte Statistik löschen](#windrichtung-alte-statistik-löschen) |
| Reparatur: *„Veraltete Einzel-Modell-Konfiguration“* | Der Eintrag stammt aus einer alten Version | Einstellungen einmal öffnen und speichern |

Hilft das nicht, erstelle bitte ein [Issue](https://github.com/coding-pagro/GeoSphere-Austria-Plus/issues) und hänge die Diagnose an.

## Log und Diagnose

- **Log:** **Einstellungen → System → Protokolle**, dort nach `geosphere_austria_plus` suchen.
- **Diagnose:** **Einstellungen → Geräte & Dienste → GeoSphere Austria Plus → ⋮ → Diagnose herunterladen**. Die Datei zeigt je Datenquelle den Zustand, das Alter der Daten und ob gerade alte Daten überbrücken. Genaue Koordinaten und die Stations-ID enthält sie nicht.
- **Erreichbarkeit der Server:** **Einstellungen → System → Reparaturen → ⋮ → Systeminformationen**.

## Abrufintervalle und Verhalten bei Ausfällen

Fällt GeoSphere kurz aus, bleiben die letzten Werte stehen. Dauert der Ausfall länger als die Grenze in der Tabelle, werden die Entitäten *Nicht verfügbar*, statt alte Werte als aktuell anzuzeigen.

| Datenquelle | Abruf alle | Überbrückt höchstens |
|---|---|---|
| Station: Messwerte | 10 min | 60 min |
| Station: Niederschlag heute | 10 min | 60 min |
| INCA: Istwerte am Standort | 15 min | 3 h ab der Zeit der Analyse |
| INCA: Niederschlag heute (Standort) | 15 min | 3 h |
| Regen-Nowcast | 15 min | 90 min ab Beginn des Modelllaufs |
| Vorhersage: Nowcast | 15 min | 2 h |
| Vorhersage: NWP, Ensemble | 60 min | 6 h |
| Wetterwarnungen | 15 min | 2 h |
| Luftqualität | 60 min | 6 h |
| Open-Meteo | 60 min | 24 h |

- **Neue Versuche:** Nach einem Fehler versucht es die Integration nach 1, 2, 3, 5, 8, 13, 21 und dann alle 30 Minuten erneut. Mit dem ersten Erfolg gilt wieder das normale Intervall.
- **Station fällt länger aus:** Die Wetterentität zeigt die Werte des Vorhersagemodells.
- **Open-Meteo fällt länger aus:** Die Tagesvorhersage endet mit den GeoSphere-Tagen.
- **Ausfall beim Start:** Die Entitäten der betroffenen Quelle sind *Nicht verfügbar* und kommen von selbst zurück. Nur wenn Vorhersagemodelle gewählt sind und gar keine Quelle antwortet, wiederholt Home Assistant die ganze Einrichtung.

Die Idee, alte Werte nur begrenzt weiterzuverwenden, stammt aus [Austria Weather (GeoSphere)](https://github.com/slettmayer/ha-geosphere-next/blob/main/docs/tech/ARCHITECTURE.md) von [slettmayer](https://github.com/slettmayer). Die Umsetzung in Plus ist eigenständig.

## Anfragelimit von GeoSphere

GeoSphere erlaubt 5 Anfragen pro Sekunde und 240 pro Stunde. Ein Ort mit den Voreinstellungen und Station braucht rund 14 pro Stunde. Dazu kommen:

| Zusatz | Anfragen pro Stunde |
|---|---|
| Ensemble | 1 |
| Vorhersagemodell Nowcast | 4 |
| Niederschlag heute (Standort) | 4 |
| Istwerte am Standort | 4 |
| Regen-Nowcast | 4 |
| Angleichung an die Station | verdoppelt die Anfragen der Vorhersagemodelle, außer die Station liegt praktisch am Standort |

Plus verteilt die Anfragen aller Orte auf höchstens 4 pro Sekunde. Lehnt GeoSphere trotzdem ab, wartet Plus so lange wie verlangt und zeigt inzwischen die letzten Daten. Die Stundengrenze überwacht Plus nicht, sie wird erst mit vielen Orten zum Thema.

## Hinweise zum Update auf 3.5

Alle Änderungen stehen in den [Release Notes](https://github.com/coding-pagro/GeoSphere-Austria-Plus/releases). Diese Punkte können bestehende Automationen und Statistiken betreffen:

- **Luftqualitätsindex:** Es gelten die neuen europäischen Grenzwerte. Bei gleicher Luft kann die Stufe höher oder niedriger sein als bisher.
- **Nowcast-Entität:** Bei unbekannter Bewölkung zeigt sie `unknown` statt `sunny` oder `clear-night` ([Details](vorhersage.md#nowcast-und-bewölkung)).
- **Ohne Station:** Die aktuellen Werte der Wetterentität kommen aus der INCA-Analyse. Verläufe können dabei einen Sprung zeigen.
- **Tagesvorhersage:** Heute gilt für den ganzen Tag, nicht mehr nur für die restlichen Stunden.

### Windrichtung: alte Statistik löschen

Home Assistant mittelt die Windrichtung jetzt als Winkel: 350° und 10° ergeben Nord. Vorher kam fälschlich Süd heraus. **Hast du schon eine Statistik dieser Sensoren, musst du sie einmal löschen.** Bis dahin schreibt Home Assistant für sie keine neue.

1. **Einstellungen → System → Reparaturen** öffnen. Dort steht für jeden betroffenen Sensor *„Der Mittelwert-Typ von … hat sich geändert“*. Der Hinweis kann bis zu einer Stunde nach dem Update erscheinen.
2. Den Hinweis anklicken und das Löschen bestätigen.

Das entfernt die Langzeitstatistik dieses Sensors endgültig, alle anderen bleiben. Wer die alten Werte noch braucht, sichert sie vorher. Der aktuelle Wert und der Verlauf der letzten Tage sind nicht betroffen.
