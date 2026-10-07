# HA Geocoded Tracker

**Standorte deiner iCloud-Geräte als verständliche Adresse.**

Die App ergänzt deine Geräte um einen Standortsensor mit Straße, Hausnummer,
Postleitzahl und Ort. Innerhalb deiner Home-Assistant-Zonen zeigt er deren
Namen, zum Beispiel „Zuhause“, „Arbeit“ oder „Schule“.

- iCloud-Geräte werden automatisch erkannt.
- Standortsensoren lassen sich in Dashboards und Automationen verwenden.
- Die Benutzeroberfläche zeigt deine Geräte und ihre Adressen auf einen Blick.
- Weitere Standort-Tracker kannst du dort bei Bedarf auswählen.

**Beim ersten Start:** Starte die App und anschließend Home Assistant einmal
neu. Lass die App dabei weiterlaufen. Danach öffnest du die Benutzeroberfläche;
deine Geräte erscheinen, sobald ein Standort vorliegt.

Voraussetzung ist eine eingerichtete iCloud-Integration mit Standortdaten.
Für die Adresssuche werden Gerätekoordinaten an den eingestellten Kartendienst
gesendet, standardmäßig OpenStreetMap Nominatim.
Deine Home-Assistant-Zugangsdaten oder Namen und weitere Daten werden
dabei nicht weitergegeben.
[© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
· [Nominatim-Nutzungsbedingungen](https://operations.osmfoundation.org/policies/nominatim/)
