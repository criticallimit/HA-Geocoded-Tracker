// Exercise the actual Ingress script with a minimal DOM and no network access.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../geocoded_tracker/rootfs/app.py"), "utf8");
const script = source.split("<script>")[1].split("</script>")[0].replace("__TRANSLATIONS__",
  fs.readFileSync(path.join(__dirname, "../geocoded_tracker/rootfs/ingress_translations.json"), "utf8"));
const elements = new Map();
let requests = 0;
const timers = new Map();
let timerId = 0;
const context = vm.createContext({
  navigator: {language: "de-DE"},
  document: {
    hidden: false,
    addEventListener() {},
    documentElement: {lang: "", dataset: {}},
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
  clearInterval() {},
  AbortController,
  setTimeout(callback, delay) { const id = ++timerId; timers.set(id, {callback, delay}); return id; },
  clearTimeout(id) { timers.delete(id); },
  window: { addEventListener() {}, history: {}, top: {}, parent: {document: {querySelector() { return null; }}}, matchMedia() { return {matches: true}; } },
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

async function checkLocationUpdate() {
  assert.match(source, /\.location-update \{ margin-left:auto;/);
  assert.match(source, /id="locationUpdate" type="button"[^>]*>Location update<\/button>/);
  assert.match(source, /id="locationUpdateStatus" role="status"/);
  const button = elements.get("locationUpdate");
  const status = context.document.getElementById("locationUpdateStatus");
  const click = button.listeners.click;
  const savedMessage = context.document.getElementById("saveStatus").textContent;
  vm.runInContext("settingsDirty = true", context);
  let resolve;
  let calls = 0;
  context.fetch = (url, options) => {
    if (url === "api/status") return Promise.resolve({ok:true, json:async () => data});
    calls++;
    assert.equal(url, "api/location-update");
    assert.equal(options.method, "POST");
    assert.equal(options.headers, undefined, "Browser must not send Supervisor credentials");
    return new Promise(done => { resolve = done; });
  };
  const pending = click();
  assert.equal(button.disabled, true);
  assert.equal(status.textContent, "iCloud wird abgefragt …");
  await click();
  assert.equal(calls, 1, "Repeated clicks must not overlap");
  resolve({ok: true, json: async () => ({ok: true})});
  await pending;
  assert.equal(button.disabled, false);
  assert.equal(status.textContent, "");
  assert.equal(timers.size, 0, "Completion must cancel the fallback timer");
  assert.equal(vm.runInContext("settingsDirty", context), true);
  assert.equal(elements.get("saveStatus").textContent, savedMessage);
  for (const response of [
    {ok: false, json: async () => ({ok: false, error: "private detail"})},
    {ok: true, json: async () => ({ok: false})},
    {ok: false, json: async () => { throw new Error("invalid JSON"); }},
  ]) {
    context.fetch = async () => response;
    await click();
    assert.equal(button.disabled, false);
    assert.equal(status.textContent, "Standortaktualisierung fehlgeschlagen");
  }
  context.fetch = async () => { throw new Error("network failure"); };
  await click();
  assert.equal(button.disabled, false);
  assert.equal(status.textContent, "Standortaktualisierung fehlgeschlagen");
  context.fetch = (url, options) => new Promise((resolve, reject) => {
    options.signal.addEventListener("abort", () => reject(new Error("aborted")));
  });
  const stalled = click();
  const timer = Array.from(timers.values())[0];
  assert.equal(timer.delay, 30000);
  timer.callback();
  await stalled;
  assert.equal(status.textContent, "", "Fallback must clear the progress hint");
  assert.equal(button.disabled, false);
  assert.equal(timers.size, 0);
  console.log("Location update layout, pending, success, failure and settings isolation checks passed");
}
function checkPreferences() {
  const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, "../geocoded_tracker/rootfs/ingress_translations.json"), "utf8"));
  const expectedLanguages = ["de", "en", "fr", "es", "it", "nl", "pl", "da", "nb", "sv"];
  assert.deepEqual(Object.keys(catalog).sort(), expectedLanguages.sort());
  const keys = Object.keys(catalog.en).sort();
  for (const language of expectedLanguages) {
    assert.deepEqual(Object.keys(catalog[language]).sort(), keys, language + " must have all translations");
    assert.ok(Object.values(catalog[language]).every(value => typeof value === "string" && value.length));
  }
  const staticElements = keys.map(key => ({dataset: {i18n: key}, textContent: ""}));
  context.document.querySelectorAll = selector => selector === "[data-i18n]" ? staticElements : [];
  let hass = {locale: {language: "fr-FR"}, themes: {darkMode: false}};
  context.window.parent.document.querySelector = () => ({hass});
  for (const language of expectedLanguages) {
    hass.locale.language = language + "-XX";
    context.syncPreferences();
    assert.equal(context.document.documentElement.lang, language);
    assert.equal(context.document.documentElement.dataset.theme, "light", "HA theme must override dark OS preference");
    assert.equal(context.tr("Speichern"), catalog[language].Speichern);
    assert.equal(context.tr("Adresse"), catalog[language].Adresse);
    assert.equal(context.tr("Aktiv"), catalog[language].Aktiv);
    assert.equal(context.tr("Info und Hilfe"), catalog[language]["Info und Hilfe"]);
    assert.equal(staticElements.find(el => el.dataset.i18n === "Einstellungen").textContent, catalog[language].Einstellungen);
    assert.equal(vm.runInContext("settingsDirty", context), true, "Language changes must preserve unsaved settings");
  }
  hass.themes.darkMode = true;
  hass.locale.language = "no-NO";
  context.syncPreferences();
  assert.equal(context.document.documentElement.lang, "nb", "Generic Norwegian browser locale must use Bokmål");
  assert.equal(context.document.documentElement.dataset.theme, "dark");
  hass.locale.language = "ja";
  context.syncPreferences();
  assert.equal(context.document.documentElement.lang, "en");
  context.window.parent.document.querySelector = () => { throw new Error("cross-origin"); };
  context.navigator.language = "nl-BE";
  context.syncPreferences();
  assert.equal(context.document.documentElement.lang, "nl");
  assert.equal(context.document.documentElement.dataset.theme, "dark");
  assert.equal(context.tr("device_tracker.custom"), "device_tracker.custom");
  console.log("Ten-language completeness, HA preferences, live switching, dirty settings and browser fallback checks passed");
}
checkLocationUpdate().then(checkPreferences).catch(error => { console.error(error); process.exitCode = 1; });

