# HA Geocoded Tracker

**Wo ist dein iPhone? Eine Adresse sagt mehr als Koordinaten.**

HA Geocoded Tracker ergänzt deine iCloud-Geräte in Home Assistant um eine
lesbare Standortanzeige: Straße, Hausnummer, Postleitzahl und Ort. Befindet
sich ein Gerät in einer deiner Home-Assistant-Zonen, erscheint deren Name –
zum Beispiel „Zuhause“, „Arbeit“ oder „Schule“.

## Das bietet die App

- Erkennt deine iCloud-Geräte automatisch.
- Ergänzt jedes Gerät um einen Standortsensor für Dashboards und Automationen.
- Zeigt Standorte und Adressen in einer übersichtlichen Benutzeroberfläche.
- Erlaubt auf Wunsch die Auswahl weiterer Standort-Tracker.
- Behält bei vorübergehenden Abfrageproblemen die letzte bekannte Adresse.

## So startest du

Voraussetzung: Deine Geräte sind über die iCloud-Integration in Home Assistant
eingerichtet und liefern einen Standort.

1. Öffne **Einstellungen → Apps → App installieren → ⋮ → Repositories** und füge diese Adresse hinzu:

   `https://github.com/criticallimit/HA-Geocoded-Tracker`

2. Installiere **HA Geocoded Tracker** und starte die App.
3. Starte **Home Assistant einmal neu**, während die App weiterläuft.
4. Öffne die **Benutzeroberfläche** der App. Deine Geräte erscheinen automatisch,
   sobald ihre Standorte vorliegen.

Die neuen Sensoren findest du auch bei den jeweiligen Geräten unter
**Einstellungen → Geräte & Dienste**. Du kannst sie direkt in Dashboards
und Automationen verwenden.

## Gut zu wissen

Adressen können etwas verzögert erscheinen. Manche Orte haben keine vollständige
Adresse in den Kartendaten. Nach Updates informiert Home Assistant dich, wenn
ein Neustart nötig ist.

Zur Adresssuche werden nur die Koordinaten an den eingestellten Kartendienst
gesendet, standardmäßig OpenStreetMap Nominatim. Deine Home-Assistant-Zugangsdaten
oder Namen und weitere Daten werden dabei nicht weitergegeben.

[Hilfe bei Fragen oder Problemen](https://github.com/criticallimit/HA-Geocoded-Tracker/issues)
· [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
· [Nominatim-Nutzungsbedingungen](https://operations.osmfoundation.org/policies/nominatim/)
· [MIT-Lizenz](LICENSE)
