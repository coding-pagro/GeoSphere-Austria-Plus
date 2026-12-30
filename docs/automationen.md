# Automationen

[← Zurück zur Übersicht](../README.md)

**So verwendest du die Beispiele:** **Einstellungen → Automationen & Szenen → Automation erstellen → Neue Automation erstellen**, dann im Menü (⋮) **In YAML bearbeiten** und das Beispiel einfügen.

**Diese Namen anpassen:**

- `wien` durch den Namen deines Geräts ersetzen ([wie Entity-IDs entstehen](konfiguration.md#entity-ids)).
- `notify.mobile_app_mein_handy` durch die Aktion deines Handys ersetzen.

## Warnung ab Orange aufs Handy

Eine Nachricht kommt, sobald die angekündigte Stufe auf Orange oder Rot steigt, eine weitere, sobald die aktuelle Stufe das tut.

```yaml
alias: Wetterwarnung ab Orange
triggers:
  - trigger: numeric_state
    entity_id: sensor.wien_warnstufe_angekundigt
    above: 1
    id: angekündigt
  - trigger: numeric_state
    entity_id: sensor.wien_warnstufe_aktuell
    above: 1
    id: gilt jetzt
actions:
  - variables:
      warnung: "{{ trigger.to_state.attributes.warnings | sort(attribute='level', reverse=true) | first }}"
  - action: notify.mobile_app_mein_handy
    data:
      title: "{{ warnung.type }} ({{ trigger.id }})"
      message: "{{ warnung.text | default('Details im Dashboard') }}"
mode: queued
```

- **Weitere Warnungen:** Der Auslöser reagiert nur, wenn ein Sensor die Schwelle überschreitet. Steht er schon auf Orange, gibt es für eine zusätzliche Warnung keine neue Nachricht.
- **Nach einem Neustart oder Ausfall** kann dieselbe Nachricht noch einmal kommen.

## Gewitter in den nächsten Stunden

Die Vorhersage steht nicht als Attribut an der Wetterentität. Die Automation ruft sie deshalb stündlich mit `weather.get_forecasts` ab und prüft die laufende und die nächsten zwei Stunden auf Gewitter.

```yaml
alias: Gewitter-Vorwarnung
triggers:
  - trigger: time_pattern
    minutes: 5
actions:
  - action: weather.get_forecasts
    target:
      entity_id: weather.wien_nwp
    data:
      type: hourly
    response_variable: vorhersage
  - condition: template
    value_template: >
      {{ vorhersage['weather.wien_nwp'].forecast[:3]
         | selectattr('condition', 'eq', 'lightning-rainy')
         | list | count > 0 }}
  - action: notify.mobile_app_mein_handy
    data:
      title: Gewitter möglich
      message: GeoSphere erwartet in den nächsten Stunden ein Gewitter.
mode: single
```

- **Nur mit NWP:** Ensemble und Nowcast erkennen keine Gewitter.
- **Wiederholung:** Solange Gewitter vorhergesagt sind, kommt die Nachricht jede Stunde.
- **Warum nicht `cape`?** GeoSphere vergibt Gewittersymbole oft schon bei CAPE-Werten weit unter 1000 J/kg. Das Symbol ist verlässlicher als eine feste Schwelle.

## Weitere Ideen

- **Schneefallgrenze:** `snow_altitude` aus der stündlichen Vorhersage mit der eigenen Höhe vergleichen und ans Schneeräumen erinnern. Der Abruf funktioniert wie beim Gewitter.
- **Photovoltaik:** `solar_irradiance` aus der stündlichen Vorhersage zeigt die erwartete Sonnenstrahlung.
- **Bewässerung:** *Niederschlag heute* oder *Niederschlag heute (Standort)* als Bedingung verwenden.

Alle Zusatzwerte der Vorhersage stehen unter [Vorhersage](vorhersage.md#zusatzwerte-der-vorhersage).
