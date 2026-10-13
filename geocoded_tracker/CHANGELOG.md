# 1.0.1

- Update the overview from filtered Home Assistant events instead of scanning every 30 seconds.
- Keep a full reconciliation scan every five minutes, with immediate scans after settings changes and reconnects.
- Push status changes to visible pages; close the connection while hidden and use 30-second polling only as a fallback.
- Avoid rewriting the control sensor when its state and attributes are unchanged.

# 1.0.0

- Initial release

