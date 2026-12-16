# 1.0.2

- Respect hidden and disabled iCloud tracker entities in the overview and extra tracker selection.
- Suspend geocoding for hidden iCloud sources while preserving existing sensor IDs and offline retention.
- Restore visible sources automatically on registry events.

# 1.0.1

- Update the overview from filtered Home Assistant events without periodic state scans.
- Reconcile on startup, reconnects, tracker registry/selection changes and manual location updates.
- Push status changes to visible pages; close the connection while hidden. Reconnect after connection errors without fallback polling.
- Avoid rewriting the control sensor when its state and attributes are unchanged.

# 1.0.0

- Initial release

