// Run the actual Ingress code with visible/hidden pages and stream failures.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.join(__dirname, "../geocoded_tracker/rootfs");
const source = fs.readFileSync(path.join(root, "app.py"), "utf8");
const script = source.split("<script>")[1].split("</script>")[0].replace("__TRANSLATIONS__",
  fs.readFileSync(path.join(root, "ingress_translations.json"), "utf8"));

function harness(hidden = false, supportsStream = true) {
  const elements = new Map();
  const streams = [];
  const intervals = new Map();
  const requests = [];
  let timerId = 0;
  const document = {
    hidden, listeners: {}, documentElement: {lang: "", dataset: {}},
    addEventListener(name, fn) { this.listeners[name] = fn; },
    querySelectorAll() { return []; },
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, {innerHTML: "", textContent: "", listeners: {}, addEventListener(name, fn) { this.listeners[name] = fn; }});
      return elements.get(id);
    },
  };
  const window = {
    listeners: {}, history: {}, top: {},
    addEventListener(name, fn) { this.listeners[name] = fn; },
    parent: {document: {querySelector() { return null; }}},
    matchMedia() { return {matches: true}; },
  };
  const context = vm.createContext({
    navigator: {language: "de-DE"}, document, window, AbortController,
    fetch(url, options) {
      requests.push({url, options});
      return new Promise(() => {});
    },
    setInterval(fn, delay) { const id = ++timerId; intervals.set(id, {fn, delay}); return id; },
    clearInterval(id) { intervals.delete(id); }, setTimeout() {}, clearTimeout() {},
    ...(supportsStream ? {EventSource: class {
      constructor(url) { this.url = url; this.closed = false; streams.push(this); }
      close() { this.closed = true; }
    }} : {}),
  });
  vm.runInContext(script, context);
  function visibility(hidden) { document.hidden = hidden; document.listeners.visibilitychange(); }
  return {context, document, window, requests, streams, intervals, elements, visibility};
}

const live = harness();
assert.equal(live.streams.length, 1);
assert.equal(live.streams[0].url, "api/events");
assert.equal(live.requests.length, 0, "Healthy stream must not poll");
live.streams[0].onmessage({data: JSON.stringify({options: {extra_trackers: []}, trackers: {}, last_scan: "2026-10-13T10:00:00Z", time_zone: "Europe/Berlin"})});
assert.match(live.elements.get("status").textContent, /13\.10\.2026, 12:00:00/);
live.visibility(true);
assert.equal(live.streams[0].closed, true);
live.streams[0].onerror();
assert.equal(live.requests.length, 0, "Late events from a closed stream must not start polling");
live.visibility(false);
assert.equal(live.streams.length, 2, "Showing page must open a fresh stream/snapshot");
live.streams[1].onerror();
assert.equal(live.requests.length, 0, "Connection errors must not start status polling");
assert.match(live.elements.get("error").innerHTML, /Status konnte nicht geladen/);
live.streams[1].onerror();
assert.equal(live.requests.length, 0, "Repeated errors must not fetch snapshots");
live.streams[1].onmessage({data: JSON.stringify({options: {extra_trackers: []}, trackers: {}})});
assert.equal(live.elements.get("error").innerHTML, "", "Recovery receives a new snapshot and clears the error");
for (const interval of live.intervals.values()) {
  assert.equal(interval.delay, 1000, "Only the local preference check may have an interval");
  for (let i = 0; i < 10; i++) interval.fn();
}
assert.equal(live.requests.length, 0, "An idle page must not issue any status requests");
live.context.refresh(); // Explicit manual read, never an automatic timer.
live.visibility(true);
assert.equal(live.requests[0].options.signal.aborted, true, "Hide aborts pending status fetch");
live.window.listeners.pagehide();
live.visibility(false);
live.window.listeners.pageshow();
assert.equal(live.streams.length, 3, "Page restoration must not duplicate streams");

const hidden = harness(true);
assert.equal(hidden.streams.length, 0, "Background page must not connect");
assert.equal(hidden.requests.length, 0);
hidden.visibility(false);
assert.equal(hidden.streams.length, 1);

const snapshotOnly = harness(false, false);
assert.equal(snapshotOnly.requests.length, 1, "Without EventSource, load just one initial snapshot");
for (const interval of snapshotOnly.intervals.values()) {
  assert.equal(interval.delay, 1000);
  interval.fn();
}
assert.equal(snapshotOnly.requests.length, 1, "No periodic fallback requests");
snapshotOnly.visibility(true);
assert.equal(snapshotOnly.requests[0].options.signal.aborted, true);
snapshotOnly.context.refresh();
assert.equal(snapshotOnly.requests.length, 1, "Hidden page must never fetch status");
snapshotOnly.visibility(false);
assert.equal(snapshotOnly.requests.length, 2, "Showing page loads one fresh snapshot");

async function checkManualUpdate() {
  const manual = harness();
  manual.context.fetch = async (url, options) => {
    manual.requests.push({url, options});
    return {ok: true, json: async () => url === "api/location-update" ? {ok: true} : {options: {extra_trackers: []}, trackers: {}}};
  };
  await manual.elements.get("locationUpdate").listeners.click();
  assert.deepEqual(manual.requests.map(r => r.url), ["api/location-update", "api/status"], "Update button refreshes iCloud and reads one status snapshot");
  console.log("Status push, idle pages, visibility, reconnection and manual-only snapshots passed");
}
checkManualUpdate().catch(error => { console.error(error); process.exitCode = 1; });
