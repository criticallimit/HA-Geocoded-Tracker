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
      if (!elements.has(id)) elements.set(id, {innerHTML: "", textContent: "", addEventListener() {}});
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
live.streams[0].onopen();
live.streams[0].onmessage({data: JSON.stringify({options: {extra_trackers: []}, trackers: {}, last_scan: "2026-10-13T10:00:00Z", time_zone: "Europe/Berlin"})});
assert.match(live.elements.get("status").textContent, /13\.10\.2026, 12:00:00/);
live.visibility(true);
assert.equal(live.streams[0].closed, true);
live.streams[0].onerror();
assert.equal(live.requests.length, 0, "Late events from a closed stream must not start polling");
live.visibility(false);
assert.equal(live.streams.length, 2, "Showing page must open a fresh stream/snapshot");
live.streams[1].onerror();
assert.equal(live.requests.length, 1);
assert.ok([...live.intervals.values()].some(t => t.delay === 30000), "Fallback interval is 30 s");
live.streams[1].onerror();
assert.equal(live.requests.length, 1, "Repeated errors must not duplicate fallback loops");
live.streams[1].onopen();
assert.ok(![...live.intervals.values()].some(t => t.delay === 30000), "Recovery cancels fallback");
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

const fallback = harness(false, false);
assert.equal(fallback.requests.length, 1);
fallback.visibility(true);
assert.equal(fallback.requests[0].options.signal.aborted, true);
assert.ok(![...fallback.intervals.values()].some(t => t.delay === 30000));
fallback.context.refresh();
assert.equal(fallback.requests.length, 1, "Hidden page must never fetch status");
fallback.visibility(false);
assert.equal(fallback.requests.length, 2, "Visible page immediately refreshes in fallback mode");
console.log("Status push, visibility, disconnect, reconnection and 30 s fallback checks passed");
