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

## Wenn ein Gerät offline ist

Der Sensor behält bei vorübergehend fehlender oder nicht verfügbarer Quelle den
letzten bekannten Standort und die letzte Zone für **bis zu zwölf Stunden**.
Die Übersicht kennzeichnet den gespeicherten Standort und zeigt Beginn und Ende
der Aufbewahrungsfrist. Das gilt auch für iCloud-Geräte mit dem Status `offline`,
die weiterhin alte Koordinaten liefern.

Nach zwölf Stunden wird der Sensor **nicht verfügbar**. Seine Entität bleibt
erhalten, damit Dashboards und Automationen weiterhin auf dieselbe ID verweisen.
Sobald die Quelle wieder brauchbare Daten liefert, wird derselbe Sensor aktiv.
Ein Home-Assistant-Neustart verlängert eine bereits gespeicherte Frist nicht.
Beim ersten Update können alte Daten ohne verlässlichen Quellenzeitpunkt nicht
für weitere zwölf Stunden freigegeben werden; der Sensor wartet dann auf die Quelle.

Die Attribute `source_status`, `location_stale`, `offline_since`,
`retention_expires_at`, `retention_expired` und `last_valid_source_at` machen den
Zustand auch für Automationen zugänglich. Für Entscheidungen über einen aktuellen
Aufenthaltsort immer zusätzlich `location_stale == false` prüfen.
`last_geocoded` bleibt der Zeitpunkt der letzten erfolgreichen Adressauflösung.
Die letzte brauchbare Quellenmeldung ist keine Garantie für einen neuen GPS-Fix.

Eine Umbenennung der Quelle behält die Sensor-ID bei. Bei bestätigter Entfernung
der Quelle aus der Home-Assistant-Entity-Registry oder bewusster Abwahl eines
Zusatztrackers wird der erzeugte Sensor entfernt. Deaktivieren einer Quelle
bewahrt dessen Sensor, setzt ihn aber auf nicht verfügbar.
Eine Änderung der Apple-Familienfreigabe allein kann diese Integration nicht
zuverlässig erkennen, solange Home Assistant die Quelle weiterführt.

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
