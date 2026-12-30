<p align="center">
  <img src="https://raw.githubusercontent.com/coding-pagro/GeoSphere-Austria-Plus/main/logo.png" alt="Logo von GeoSphere Austria Plus: Berge mit Sonne und Regenwolke" width="140">
</p>

# GeoSphere Austria Plus

[![Tests](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/test.yml/badge.svg)](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/test.yml)
[![Validate](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/validate.yml/badge.svg)](https://github.com/coding-pagro/GeoSphere-Austria-Plus/actions/workflows/validate.yml)
[![codecov](https://codecov.io/gh/coding-pagro/GeoSphere-Austria-Plus/graph/badge.svg)](https://codecov.io/gh/coding-pagro/GeoSphere-Austria-Plus)
[![Quality Scale: Platinum, Selbsteinschätzung](https://img.shields.io/badge/quality_scale-platinum_%28self--assessed%29-e5e4e2.svg)](custom_components/geosphere_austria_plus/quality_scale.yaml)

**Wetter für Österreich in einer Home-Assistant-Integration: Messwerte deiner Wetterstation, Vorhersage bis 14 Tage, amtliche Warnungen und Luftqualität.** Die Daten kommen von [GeoSphere Austria](https://www.geosphere.at/) (früher ZAMG), kostenlos und ohne API-Key.

> **In English:** Austrian weather in one Home Assistant integration: measurements from a nearby weather station, hourly (48 h) and daily forecasts (optionally up to 14 days with Open-Meteo), official weather warnings and air quality. The data comes from the public [GeoSphere Austria DataHub](https://data.hub.geosphere.at/), no API key needed. Install it from the Home Assistant Marketplace (*Settings → Marketplace → Add from link*, with the URL of this repository; on Home Assistant 2026.10 or older via HACS as a custom repository), then add **GeoSphere Austria Plus** under *Settings → Devices & services*. The user interface is available in English and German; the documentation is in German.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/coding-pagro/GeoSphere-Austria-Plus/main/docs/images/dashboard-dunkel.png">
  <img src="https://raw.githubusercontent.com/coding-pagro/GeoSphere-Austria-Plus/main/docs/images/dashboard-hell.png" alt="Dashboard mit Tages- und Stundenvorhersage für Wien, Warnstufen, Messwerten der Station Hohe Warte und Luftqualität">
</picture>

*Beispiel mit den Standardkarten von Home Assistant*

## Was du bekommst

- 🌡️ **[Aktuelle Werte](docs/sensoren.md):** Messwerte deiner Wetterstation alle 10 Minuten. Ohne Station kommen sie stündlich berechnet für deinen Standort.
- 📅 **[Vorhersage](docs/vorhersage.md):** 48 Stunden stündlich und 2 bis 3 Tage mit 1 km Auflösung, auf Wunsch mit Open-Meteo bis zu 14 Tage. Dazu Schneefallgrenze, Gewitterpotenzial und Sonnenstrahlung.
- ⚠️ **[Wetterwarnungen](docs/warnungen.md):** amtliche Warnstufen mit Auswirkungen und Empfehlungen, getrennt nach „gilt jetzt“ und „angekündigt“.
- 🌧️ **[Niederschlag](docs/sensoren.md#niederschlag):** Tagessumme und fortlaufender Zähler, zum Beispiel für die Bewässerung.
- 🌿 **[Luftqualität](docs/sensoren.md#luftqualität):** Stickstoffdioxid, Ozon, Feinstaub und der Europäische Luftqualitätsindex.
- 🧪 **[Regen-Nowcast](docs/regen-nowcast.md)** (experimentell, standardmäßig aus): Regenbeginn und Regenende der nächsten Stunden.

## Ist Plus das Richtige für mich?

**Ja,** wenn du Messwerte, Vorhersage und Warnungen für einen Ort in Österreich an einer Stelle haben willst.

**Eine andere Integration passt besser,** wenn du

- nur Messwerte einer Station brauchst: [GeoSphere Austria](https://www.home-assistant.io/integrations/zamg/), in Home Assistant eingebaut, ohne Vorhersage;
- nur amtliche Warnungen brauchst: [GeoSphere Austria Warnings](https://www.home-assistant.io/integrations/geosphere_austria_warnings/), ebenfalls eingebaut;
- eine Regenwahrscheinlichkeit je Stunde oder fertige Gewitter-Sensoren brauchst: [Austria Weather (GeoSphere)](https://github.com/slettmayer/ha-geosphere-next). Plus hat beides noch nicht;
- einen Ort außerhalb Österreichs abfragen willst: zum Beispiel [Open-Meteo](https://www.home-assistant.io/integrations/open_meteo/).

<!-- ha-marketplace:exclude-start -->
## Installation

Voraussetzung ist **Home Assistant 2025.4.0** oder neuer.

### Home Assistant ab 2026.11 (Marketplace)

[![GeoSphere Austria Plus im Marketplace der eigenen Home-Assistant-Instanz öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=coding-pagro&repository=GeoSphere-Austria-Plus&category=integration)

1. Auf den Button klicken und das Hinzufügen des Repositorys bestätigen. Ohne Button: **Einstellungen → Marketplace → Über Link hinzufügen** und `coding-pagro/GeoSphere-Austria-Plus` eingeben.
2. **GeoSphere Austria Plus** installieren. Ist danach ein Neustart nötig, steht das unter **Einstellungen → System → Reparaturen**.

Plus steht noch nicht im Katalog. Das Marketplace fragt deshalb nach einer Verbindung mit einem GitHub-Konto. Wer Plus schon über HACS installiert hat, muss nichts tun: Home Assistant übernimmt die Installation beim Update auf 2026.11.

### Home Assistant bis 2026.10 (HACS)

1. **HACS → ⋮ → Benutzerdefinierte Repositories** öffnen und die URL dieses Repositorys mit der Kategorie *Integration* eintragen.
2. **GeoSphere Austria Plus** suchen, herunterladen und Home Assistant neu starten.

<!-- ha-marketplace:exclude-end -->

## Einrichtung

1. **Einstellungen → Geräte & Dienste → Integration hinzufügen → GeoSphere Austria Plus** öffnen.
2. **Name und Ort** prüfen. Voreingestellt ist dein Heimstandort.
3. **Wetterstation** wählen, wenn eine in der Nähe liegt. Die Liste ist nach Entfernung sortiert. Ohne Station gelten berechnete Werte für deinen Standort.
4. **Vorhersagemodell:** Für die meisten passt die Voreinstellung NWP.

Warnungen und Luftqualität sind von Anfang an eingeschaltet. Alles lässt sich später unter **Konfigurieren** ändern: [alle Einstellungen](docs/konfiguration.md).

## Beispiel: Warnung ab Orange aufs Handy

```yaml
alias: Wetterwarnung ab Orange
triggers:
  - trigger: numeric_state
    entity_id: sensor.wien_warnstufe_aktuell
    above: 1
actions:
  - action: notify.mobile_app_mein_handy
    data:
      title: Wetterwarnung
      message: "Aktuelle Warnstufe: {{ trigger.to_state.state }} von 3"
```

`wien` und `mein_handy` durch deine Namen ersetzen. Eine Fassung mit Warntext und angekündigten Warnungen sowie eine Gewitter-Vorwarnung stehen unter [Automationen](docs/automationen.md).

## Gut zu wissen

- **Gedacht ist Plus für Orte in Österreich.**
- **Stationswerte gelten für die Station,** nicht für deinen Garten. Entfernung und Höhe machen einen Unterschied.
- **Berechnete Standortwerte** sind meist 0,5 bis 2 Stunden alt und für schnelle Reaktionen, etwa eine Markise bei Wind, zu träge.
- **Gewitter** erkennt von den drei GeoSphere-Modellen nur NWP.
- **Niederschlag heute** springt erst kurz nach Mitternacht auf den neuen Tag ([warum](docs/sensoren.md#warum-der-tageswert-nicht-um-mitternacht-zurückspringt)).

## Dokumentation und Hilfe

| Thema | Inhalt |
|---|---|
| [Konfiguration](docs/konfiguration.md) | Alle Einstellungen, Stationen, Entity-IDs |
| [Sensoren](docs/sensoren.md) | Station, Standort, Niederschlag, Luftqualität |
| [Vorhersage](docs/vorhersage.md) | Modelle, Tageswerte, Wetterbedingungen, Angleichung an eine Messung |
| [Wetterwarnungen](docs/warnungen.md) | Warnstufen, Attribute, Sprache |
| [Regen-Nowcast](docs/regen-nowcast.md) | Entitäten und gemessene Trefferquoten |
| [Automationen](docs/automationen.md) | Fertige Beispiele |
| [Fehlerbehebung](docs/fehlerbehebung.md) | Häufige Probleme, Abrufintervalle, Ausfälle, Update auf 3.5 |

Fehler gefunden oder eine Idee? Bitte ein [Issue](https://github.com/coding-pagro/GeoSphere-Austria-Plus/issues) erstellen. Was sich in jeder Version ändert, steht in den [Release Notes](https://github.com/coding-pagro/GeoSphere-Austria-Plus/releases). Wer mitentwickeln möchte, beginnt bei [CONTRIBUTING.md](CONTRIBUTING.md).

## Entfernen

1. **Einstellungen → Geräte & Dienste → GeoSphere Austria Plus → ⋮ → Löschen**. Das entfernt auch das Gerät, seine Entitäten und gespeicherte Daten.
2. **Einstellungen → Marketplace → GeoSphere Austria Plus → ⋮ → Deinstallieren** (bis Home Assistant 2026.10 in HACS).
3. Home Assistant neu starten, falls es dazu auffordert (in HACS immer).

## Lizenz

- **Code:** [MIT](LICENSE)
- **Wetterdaten:** © [GeoSphere Austria](https://www.geosphere.at/), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- **Tagesverlängerung:** [Open-Meteo](https://open-meteo.com), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

Plus ist kein offizielles Angebot von GeoSphere Austria.
