# HA Geocoded Tracker verwenden

Die App macht aus dem Standort deiner iCloud-Geräte eine lesbare Adresse.
Für jedes Gerät entsteht ein Standortsensor, den du in Dashboards und
Automationen verwenden kannst. In einer Home-Assistant-Zone zeigt er deren
Namen, außerhalb die Adresse.

## Einmal einrichten

1. Richte deine Geräte über die **iCloud-Integration** in Home Assistant ein.
   Stelle sicher, dass ein Standort angezeigt wird.
2. Starte **HA Geocoded Tracker**.
3. Starte **Home Assistant einmal neu**. Lass die App dabei weiterlaufen.
4. Öffne die **Benutzeroberfläche** der App.

Deine iCloud-Geräte werden automatisch übernommen. Die Standortsensoren
findest du auch bei den jeweiligen Geräten unter **Einstellungen → Geräte & Dienste**.
Bei der Erstinstallation erinnert dich die Benutzeroberfläche an den Neustart.
Der Hinweis verschwindet, sobald die Einrichtung abgeschlossen ist.

## Im Alltag

Die Übersicht zeigt deine Geräte, deren Adressen und die letzte erfolgreiche
Adressabfrage. Unter **Zusätzliche Tracker** kannst du weitere Standort-Tracker
auswählen und mit **Speichern** übernehmen. Für iCloud-Geräte ist keine Auswahl nötig.

Nach Updates informiert Home Assistant dich, falls ein Neustart erforderlich ist.
Deine vorhandenen Sensoren bleiben erhalten.

## Wenn eine Adresse fehlt

Prüfe zuerst, ob das Gerät in Home Assistant einen aktuellen Standort liefert.
Eine Adresse kann etwas verzögert erscheinen. Bei vorübergehenden Problemen
wiederholt die App die Abfrage automatisch und behält die letzte bekannte Adresse.
Einzelne Angaben fehlen auch dann, wenn sie in den Kartendaten nicht vorhanden sind.

## Deine Standortdaten

Die Gerätekoordinaten werden zur Adresssuche an den eingestellten Kartendienst
gesendet, standardmäßig OpenStreetMap Nominatim. Deine Home-Assistant-Zugangsdaten
werden dabei nicht weitergegeben.

[Fragen oder Probleme melden](https://github.com/criticallimit/HA-Geocoded-Tracker/issues)
· [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
· [Nominatim-Nutzungsbedingungen](https://operations.osmfoundation.org/policies/nominatim/)
· [MIT-Lizenz](https://github.com/criticallimit/HA-Geocoded-Tracker/blob/main/LICENSE)
