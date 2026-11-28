# Niederschlagsart: Schwellen gegen SYNOP-Beobachtungen

Prüft, wie gut die Integration Regen, Schneeregen und Schnee trennt, wenn eine TAWES-Station
Niederschlag misst. Als Referenz dient die beobachtete Art aus stündlichen SYNOP-Meldungen
(`synop-v1-1h`, Code `ww`, „Wetter zur Beobachtungszeit“).

Gehört nicht zur Integration (liegt nicht in `custom_components/`, wird nicht ausgeliefert).
Nur Python-Standardbibliothek. Die Feuchttemperatur kommt aus demselben Modul wie in der
Integration (`precipitation_phase.py`).

## Ausführen

```bash
python tools/precipitation_phase/evaluate.py download --out <ordner>
python tools/precipitation_phase/evaluate.py evaluate --data-dir <ordner>
```

`download` lädt die Winter (November bis April) 2023/24 bis 2025/26 aller aktiven
SYNOP-Stationen, je Monat eine Anfrage (18 Anfragen, rund 90 MB). `--winters` wählt andere
Winter. `evaluate` passt Schwellen an allen Wintern außer dem letzten an und prüft sie am letzten.

## Referenz aus `ww`

Bemannte Stationen melden nach WMO-Tabelle 4677, automatische nach 4680. Einige Codes bedeuten in
beiden Tabellen etwas anderes. Code 80 ist bei automatischen Stationen zum Beispiel ein Schauer
unbekannter Art, 40–49 sind bei bemannten Nebel. Gewertet werden nur Codes mit gleicher Bedeutung:

| Art | Codes |
|---|---|
| Regen | 50–53, 58, 60–63, 81, 82 |
| Schneeregen | 68, 69 |
| Schnee | 70–73, 77, 85, 86 |
| gefrierender Regen (gezählt, nicht bewertet) | 66 |

## Ergebnis (Stand 2026-11-28)

146 Stationen von 117 m bis 3437 m, 17.072 Niederschlagsstunden. Angepasst an 2023/24 und
2024/25, geprüft an 2025/26 (4917 Fälle):

| Schema | Treffer | Regen↔Schnee vertauscht | Schneeregen erkannt |
|---|---|---|---|
| Lufttemperatur ≤ 1,0 °C | 89,2 % | 7,1 % | – |
| Feuchttemperatur ≤ 0,5 °C | 90,6 % | 5,8 % | – |
| **Feuchttemperatur: Schnee ≤ 0,5 °C, Schneeregen ≤ 1,0 °C (Integration)** | 89,1 % | **4,3 %** | 34 % |

Das Schneeregen-Band kostet gut einen Prozentpunkt Treffer. Dafür vertauscht es Regen und Schnee
deutlich seltener, denn Grenzfälle erscheinen als `snowy-rainy` statt als falsche Art. Schneeregen
bleibt selten (3,6 % der Fälle) und ist auch als Beobachtung unsicher. Nur etwa jede vierte
Schneeregen-Anzeige trifft zu.

Die 50-%-Grenze zwischen Schnee und Regen in Lufttemperatur schwankt:

- **mit der Feuchte**, von 4,1 °C bei unter 70 % bis 0,5 °C bei über 95 %. In trockener Luft
  kühlt Verdunstung den Niederschlag ab.
- **mit der Höhe**, von 0,5 °C unter 400 m bis 1,0 °C über 1300 m.

In Feuchttemperatur bleibt die Grenze in allen Höhenstufen bei 0,3–0,5 °C. Deshalb nutzt die
Integration die Feuchttemperatur und braucht keine Höhenkorrektur.

## Grenzen

- Die Referenz ist die Station selbst. Liegt der eigene Standort deutlich höher oder tiefer als
  die gewählte TAWES-Station, kann die Art dort abweichen.
- Die Integration wertet Niederschlag erst ab `RR ≥ 0,2 mm/10 min` (= 1,2 mm/h) aus. Leichter
  Schneefall liegt oft darunter; zusätzlich führen Schmelzverzögerung im beheizten Messgerät und
  Windverfrachtung dazu, dass schwacher Schneefall gelegentlich bei `RR = 0,0–0,1 mm` bleibt.
- In der SYNOP-Auswertung fehlt Code `67` (bei automatischen Stationen leichter Schneeregen, bei
  bemannten starker gefrierender Regen). Leichter Schneeregen automatischer Stationen ist daher
  unterrepräsentiert.
- Gefrierender Regen braucht eine warme Schicht in der Höhe und ist am Boden nicht zu erkennen.
  Die Integration übernimmt ihn aus dem Nowcast-Typ `pt` 3. Mit SYNOP lässt sich das nicht
  prüfen, weil es keine historischen Nowcast-Daten gibt.
