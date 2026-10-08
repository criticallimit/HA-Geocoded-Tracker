// Exercise the actual Ingress script with a minimal DOM and no network access.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../geocoded_tracker/rootfs/app.py"), "utf8");
const script = source.split("<script>")[1].split("</script>")[0];
const elements = new Map();
let requests = 0;
const context = vm.createContext({
  document: {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, {
        innerHTML: "", textContent: "", listeners: {},
        addEventListener(event, listener) { this.listeners[event] = listener; }
      });
      return elements.get(id);
    },
    querySelectorAll() { return []; }
  },
  fetch() { requests++; return new Promise(() => {}); },
  setInterval() {},
  window: { history: {}, top: {} },
});
vm.runInContext(script, context);
assert.equal(context.localTime("2026-10-07T11:10:24.118634+00:00", "Europe/Berlin"), "07.10.2026, 13:10:24");
assert.equal(context.localTime("2026-01-07T11:10:24Z", "Europe/Berlin"), "07.01.2026, 12:10:24");
assert.equal(context.localTime("2026-10-07T23:10:24Z", "Europe/Berlin"), "08.10.2026, 01:10:24");
assert.equal(context.localTime("2026-10-07T11:10:24Z", "Pacific/Honolulu"), "07.10.2026, 01:10:24");
assert.equal(context.localTime("bad date", "Europe/Berlin"), "—");
assert.equal(context.localTime("2026-10-07T11:10:24Z", null), "—");
assert.equal(context.localTime("2026-10-07T11:10:24Z", "Invalid/Zone"), "—");
const data = {options: {extra_trackers: []}, available_extra_trackers: []};
assert.doesNotMatch(source, /id="companionStatus"/);
assert.match(source, /class="header-logo"/, "Ingress header must render the app logo");
assert.match(source, /src="app_icon\.png"/, "Ingress header must use the bundled app logo asset");
context.render({
  ...data,
  restart_required: true,
  companion_version: "0.1.30",
  loaded_companion_version: null,
});
assert.equal(
  elements.get("setupNotice").hidden,
  false,
  "First installation must show the Core restart reminder"
);
context.render({
  ...data,
  restart_required: true,
  companion_version: "0.1.30",
  loaded_companion_version: "0.1.27",
});
assert.equal(
  elements.get("setupNotice").hidden,
  false,
  "Companion updates must show the Core restart reminder until the new version is loaded"
);
context.render({
  ...data,
  restart_required: false,
  companion_version: "0.1.30",
  loaded_companion_version: "0.1.30",
});
assert.equal(
  elements.get("setupNotice").hidden,
  true,
  "Completed setup removes the reminder"
);
context.render(data);
assert.match(elements.get("extraTrackers").innerHTML, /Keine weiteren/);
const candidate = {entity_id: "device_tracker.extra", name: "Extra", available: true};
context.render({...data, available_extra_trackers: [candidate]});
assert.match(elements.get("extraTrackers").innerHTML, /device_tracker.extra/);
const before = elements.get("extraTrackers").innerHTML;
elements.get("extraTrackers").listeners.change();
context.render(data);
assert.equal(elements.get("extraTrackers").innerHTML, before, "A status refresh must retain unsaved choices");
vm.runInContext("settingsDirty = false", context);
context.render({options: {extra_trackers: [candidate.entity_id]}, available_extra_trackers: [{...candidate, available: false}]});
assert.match(elements.get("extraTrackers").innerHTML, /checked/);
assert.doesNotMatch(elements.get("extraTrackers").innerHTML, /disabled/, "A saved unavailable tracker must be removable");
context.render({...data, trackers: {mo: {source_name: "A&B", postal_code: "A&B", locality: "Town"}}});
assert.match(elements.get("grid").innerHTML, /A&amp;B Town/);
assert.doesNotMatch(elements.get("grid").innerHTML, /&amp;amp;/);
context.refresh();
context.render({...data, time_zone: "Europe/Berlin", trackers: {mo: {
  source_name: "Mo", location_stale: true,
  sensor_status: "Gerät offline; letzter bekannter Standort",
  offline_since: "2026-10-07T18:00:00Z", retention_expires_at: "2026-10-08T06:00:00Z",
}}});
assert.match(elements.get("grid").innerHTML, /Gerät offline/);
assert.match(elements.get("grid").innerHTML, /Aufbewahrt bis/);
assert.match(elements.get("grid").innerHTML, /08.10.2026, 08:00:00/);
assert.equal(requests, 1, "Slow status requests must not overlap");
console.log("Ingress candidate refresh, unsaved choices, deselection, escaping and overlapping request checks passed");
