"use strict";
// One page, one WebSocket. The server's status is the truth: this file shows it and sends requests.

// Which way the azimuth reading goes for the right arrow. +1 raises it (measured on the mount);
// whether that is clockwise seen from above is not confirmed yet. If not, this is the only change.
const AZ_RIGHT = 1;

const $ = id => document.getElementById(id);
const meta = name => document.querySelector(`meta[name="${name}"]`).content;
const TOKEN = meta("astro-token");
const RUN = meta("astro-run");
const HELD_EVERY_MS = 250;
const SILENT_MS = 3000;            // the server repeats its status every second
const NO_LINK = "No connection to astro-rig.";

let status = null;                 // last status from the server
let socket = null;
let lastMessage = 0;
let takenOver = false;
let stopFailed = null;             // a STOP request nobody confirmed: the count of confirmed stops back then
let pinned = null;                 // photo the user chose to look at
let refusal = "";                  // why the last arrow press did nothing

const online = () => socket?.readyState === WebSocket.OPEN && performance.now() - lastMessage < SILENT_MS;
const send = message => { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message)); };

async function post(path, body, signal) {
  const reply = await fetch(path, {
    method: "POST", signal,
    headers: { "X-Astro-Token": TOKEN, "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  const text = await reply.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { error: text }; }
  if (!reply.ok) {
    const error = new Error(typeof data.error === "string" ? data.error : "That value is not accepted.");
    error.exists = data.exists;
    throw error;
  }
  return data;
}

// ---- socket -------------------------------------------------------------------------------------

function connect() {
  takenOver = false;
  socket = new WebSocket(`ws://${location.host}/ws`, ["astro-rig", `token.${TOKEN}`]);
  socket.onopen = () => { lastMessage = performance.now(); sendLive(); };
  socket.onmessage = event => {
    lastMessage = performance.now();
    const message = JSON.parse(event.data);
    if (message.type === "status") {
      if (status?.sequence.state === "running" && message.sequence.state !== "running")
        pinned = message.sequence.photos.at(-1)?.id ?? null;       // the last photo stays until "Show live"
      if (["running", "waiting"].includes(status?.alignment.state) && message.alignment.state === "done")
        pinned = message.alignment.points.findLast(p => p.photo != null)?.photo ?? null;
      status = message;
      endLostHold();
      render();
    }
    if (message.type === "refused") { release(); refusal = message.message; render(); }
  };
  socket.onclose = async event => {
    release();
    takenOver = event.code === 4001;
    render();
    if (takenOver) return;
    setTimeout(connect, 1000);
    try {                                              // a restarted server has a new token
      const now = await (await fetch("/api/status")).json();
      if (now.run !== RUN) location.reload();
    } catch { /* not running; the bar says so */ }
  };
}

const sendLive = () => send({ type: "live", on: !document.hidden });

// ---- STOP ---------------------------------------------------------------------------------------

async function stop() {
  release();
  const before = status?.stop.confirmed ?? 0;
  send({ type: "stop" });                              // two ways in; the first to arrive counts
  try {
    const { confirmed } = await post("/api/stop", null, AbortSignal.timeout(5000));
    stopFailed = confirmed === false ? before : null;
  } catch { stopFailed = before; }
  render();
}

$("stop").onclick = stop;
$("stop-again").onclick = stop;
addEventListener("keydown", event => {
  if (event.key === "Escape") { event.preventDefault(); stop(); }
}, true);

// ---- hold to move ---------------------------------------------------------------------------------

const pad = $("pad");
const arrows = [...pad.querySelectorAll("button")];
const MOVES = { ArrowUp: ["alt", 1], ArrowDown: ["alt", -1], ArrowLeft: ["az", -AZ_RIGHT], ArrowRight: ["az", AZ_RIGHT] };
let hold = null;                   // { by, arrow, timer, seen }
let presses = 0;                   // every press has its own number, and so have its heartbeats

function press(by, arrow) {
  if (hold || !online() || status.reasons.jog) return;
  refusal = "";
  const [axis, direction] = MOVES[arrow];
  const number = ++presses;
  send({ type: "hold", press: number, axis, direction, speed: document.querySelector("[name=speed]:checked").value });
  hold = { by, arrow, seen: false, timer: setInterval(() => send({ type: "held", press: number }), HELD_EVERY_MS) };
  markPad();
}

function release(by) {
  if (!hold || (by !== undefined && hold.by !== by)) return;
  clearInterval(hold.timer);
  hold = null;
  send({ type: "release" });
  markPad();
}

// The server ended the hold itself: this press is over, the arrow must be pressed again.
function endLostHold() {
  if (!hold) return;
  if (status.mount.held) hold.seen = true;
  else if (hold.seen) release();
}

function markPad() {
  for (const b of arrows) b.classList.toggle("on", hold?.arrow === b.dataset.arrow);
}

for (const b of arrows) {
  b.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    event.preventDefault();
    pad.focus({ preventScroll: true });
    b.setPointerCapture(event.pointerId);
    press(`pointer${event.pointerId}`, b.dataset.arrow);
  });
  for (const end of ["pointerup", "pointercancel", "lostpointercapture"])
    b.addEventListener(end, event => release(`pointer${event.pointerId}`));
  b.addEventListener("contextmenu", event => event.preventDefault());
}
pad.addEventListener("keydown", event => {
  if (!MOVES[event.key]) return;
  event.preventDefault();
  if (!event.repeat) press(event.key, event.key);
});
pad.addEventListener("keyup", event => release(event.key));
pad.addEventListener("focusout", event => { if (!pad.contains(event.relatedTarget)) release(); });
addEventListener("blur", () => release());
addEventListener("pagehide", () => release());
document.addEventListener("visibilitychange", () => { if (document.hidden) release(); sendLive(); });

// ---- live view ------------------------------------------------------------------------------------

let liveUrl = null;                // blob of the newest live frame
let liveFrame = 0;

async function liveLoop() {
  for (;;) {
    let wait = 100;
    if (online() && !document.hidden && status?.camera.state === "ready" && !status.camera.live.paused) {
      try {
        const reply = await fetch(`/api/live.jpg?after=${liveFrame}`);
        if (reply.status === 200) {
          const old = liveUrl;
          liveUrl = URL.createObjectURL(await reply.blob());
          liveFrame = +reply.headers.get("X-Frame");
          renderView();
          if (old) setTimeout(() => URL.revokeObjectURL(old), 1000);
          wait = 15;
        }
      } catch { wait = 1000; }
    }
    await new Promise(done => setTimeout(done, wait));
  }
}

// ---- showing the status -----------------------------------------------------------------------------

function show(id, text) { const el = $(id); if (el.textContent !== text) el.textContent = text; }
function toggle(id, visible) { $(id).hidden = !visible; }
function enable(id, why) { $(id).disabled = !!why; $(id).title = why || ""; }

const CHECK = {
  mount: "Check that the mount is switched on, the USB cable is in the hand control, and no other telescope program is open.",
  camera: "Check that the camera is on, the dial is on M, PC Remote is set to USB, and the cable is in.",
};
const WORDS = {
  shutter: v => /^[\d./]+$/.test(v) ? `${v} s` : v,
  iso: v => v === "auto" ? "Auto" : v,
  fnumber: v => v,
  wb: v => v.charAt(0).toUpperCase() + v.slice(1),
  focus: v => v.toUpperCase(),
  size: v => ({ L: "L (largest)", S: "S (smallest)" }[v] || v),
};
const STATES = { waiting: "to do", moving: "moving", settling: "settling", photo: "taking photo",
  solving: "solving", solved: "solved", failed: "not solved", skipped: "skipped" };
const SUN = {
  up: "The Sun is up. The arrows do not keep the camera away from it: cap the lens, or stay far from the Sun.",
  down: "The Sun is down.",
  unknown: "The arrows do not protect the camera from the Sun. Enter the site and confirm the time to see whether it is up.",
};
const DEVICE = { off: "not connected", connecting: "connecting", ready: "ready", lost: "not answering" };

function render() {
  const up = online();
  toggle("link-bar", !up);
  toggle("take-over", takenOver);
  if (!up) show("link-text", takenOver
    ? "The controls moved to another page or tab. STOP still works here."
    : status ? `${NO_LINK} If the mount still moves, switch it off. Check that the program is running.`
             : "Connecting to astro-rig.");
  if (stopFailed !== null && up && status && status.stop.confirmed > stopFailed) stopFailed = null;
  toggle("stop-bar", stopFailed !== null || !!status?.stop.unconfirmed);
  if (!status) return;
  const { mount, camera, reasons } = status;
  const why = action => up ? reasons[action] : NO_LINK;

  show("mount-line", `Mount: ${mount.state === "ready" && mount.moving ? "moving" : DEVICE[mount.state]}`);
  const battery = camera.battery_pct == null ? "battery unknown" : `${camera.battery_pct} %`;
  show("camera-line", camera.state === "ready"
    ? `Camera: ${[camera.mode, camera.settings.focus?.toUpperCase(), battery].filter(Boolean).join(", ")}`
    : `Camera: ${DEVICE[camera.state]}`);
  toggle("simulated", status.simulated);
  document.title = status.simulated ? "astro-rig (simulated)" : "astro-rig";

  renderDevice("mount", mount, up);
  renderDevice("camera", camera, up);
  toggle("mount-level", mount.state === "ready" && !mount.level_ok);
  $("level-ok").disabled = !up;
  $("mount-connect").classList.toggle("primary", camera.state === "ready" && mount.state !== "ready");

  const known = mount.state !== "off" && mount.az_deg != null;
  show("az", known ? `${mount.az_deg.toFixed(2)}°` : "-");
  show("alt", known ? `${mount.alt_deg.toFixed(2)}°` : "-");
  if (why("jog")) release();
  show("jog-why", why("jog") || (hold ? "" : refusal || status.stop.reason));
  for (const b of [...arrows, ...document.querySelectorAll("[name=speed]")]) b.disabled = !!why("jog");

  show("sun", SUN[status.sun]);
  $("sun").className = status.sun === "up" ? "warning" : "small";

  renderSettings(camera, why("settings"));
  renderAlign(status.alignment, why("align"), up);
  show("object-why", why("object"));
  renderPhotos(status.sequence, camera, why("shoot"), up);
  renderView();
}

function renderDevice(name, device, up) {
  toggle(`${name}-off`, device.state !== "ready");
  show(`${name}-check`, device.state === "connecting" ? "Connecting."
    : `${name === "mount" ? "Mount" : "Camera"} ${DEVICE[device.state]}. ${CHECK[name]}`);
  enable(`${name}-connect`, !up ? NO_LINK : device.state === "connecting" ? "Connecting." : "");
  const text = [device.error, name === "camera" && localError].filter(Boolean).join(" ");
  toggle(`${name}-error`, !!text);
  show(`${name}-error`, text);
}

function fill(select, values, label, current) {
  const all = current != null && !values.includes(current) ? [current, ...values] : values;
  const key = JSON.stringify(all);
  if (select.dataset.values !== key) {
    select.replaceChildren(...all.map(v => new Option(label(v), v)));
    select.dataset.values = key;
  }
}

let saving = null;                 // the select whose change has not been answered yet
let localError = "";               // the last camera change that was refused

function renderSettings(camera, why) {
  toggle("settings", camera.state !== "off");
  for (const s of document.querySelectorAll("[data-key]")) {
    const now = camera.settings[s.dataset.key] ?? "";  // "": the camera's value has no text form
    const values = camera.choices[s.dataset.key] || [];
    fill(s, values, v => v ? WORDS[s.dataset.key](v) : "Set on camera", now);
    if (saving !== s) s.value = now;
    s.disabled = !!why || !!saving || !values.length;
    s.title = values.length ? "" : "Set this on the camera.";
  }
  const setup = $("setup");
  const names = status.setups.names;
  fill(setup, ["", ...names], v => v || (names.length ? "Not a saved setup" : "None saved yet"));
  if (saving !== setup) setup.value = status.setups.current || "";
  setup.options[0].disabled = true;
  setup.disabled = !!why || !!saving || !names.length;
  show("settings-why", camera.state !== "ready" ? ""
    : [saving ? "Setting the camera." : why, ...status.setups.problems].filter(Boolean).join(" "));
  toggle("setup-save", camera.state === "ready" && $("setup-form").hidden);

  const lens = camera.lens;
  toggle("lens", camera.state !== "off" || !!lens);
  show("lens", !lens ? "Lens: known after the first photo."
    : `Lens: ${lens.lens || "name not in the photo"}${lens.focal_mm ? ` at ${lens.focal_mm} mm` : ""}${lens.fnumber ? `, f/${lens.fnumber}` : ""} (from the last photo)`);
}

function renderAlign(a, why, up) {
  const active = a.state === "running" || a.state === "waiting";
  const failed = a.state === "waiting" && a.points.find(p => p.state === "failed");
  const current = a.points.find(p => !["solved", "skipped", "waiting"].includes(p.state));
  show("align-text", [
    failed ? `Point ${failed.n} was not solved: ${failed.reason}`
      : a.state === "running" ? (current ? `Point ${current.n} of ${a.points.length}: ${STATES[current.state]}.` : a.points.length ? "Finishing." : "Choosing the points.")
      : a.state === "done" ? `Aligned with ${a.points.filter(p => p.state === "solved").length} of ${a.points.length} photos. `
        + `They agree to ${a.error_deg < 0.01 ? "better than 0.01" : a.error_deg.toFixed(2)}° (the full Moon is 0.5° wide).`
      : a.state === "failed" ? `Not aligned: ${a.message}`
      : a.state === "cancelled" ? `Not aligned: ${a.message === "Stopped." ? "alignment was stopped." : a.message}`
      : a.message || "Not aligned.",
    a.settings_error].filter(Boolean).join(" "));
  show("align-notes", a.notes.join(" "));
  toggle("align-start", !active);
  enable("align-start", why);
  $("align-start").classList.toggle("primary", !why);
  show("align-why", active ? alignError : why || alignError);
  toggle("align-retry", !!failed);
  toggle("align-skip", !!failed);
  toggle("align-stop", active);
  for (const id of ["align-retry", "align-skip", "align-stop"]) $(id).disabled = !up;
  shots($("points"), a.points.map(p => ({ id: p.photo, src: p.labelled ?? p.photo, text: `${p.n} ${STATES[p.state]}` })));
}

function renderPhotos(q, camera, why, up) {
  const active = q.state === "running";
  const select = $("photo-shutter");
  const values = camera.choices.shutter || [];
  const wanted = [select.value, camera.settings.shutter].find(v => values.includes(v)) ?? "";
  fill(select, values, WORDS.shutter);
  select.value = wanted;
  select.disabled = $("photo-count").disabled = !!why;
  toggle("photo-start", !active);
  enable("photo-start", why);
  $("photo-start").classList.toggle("primary", !why);
  show("photo-why", active ? photoError : why || photoError);
  toggle("photo-stop", active);
  $("photo-stop").disabled = !up;
  const progress = `${q.taken} of ${q.count} photos taken`;
  show("photo-text", [
    q.state === "idle" ? `Photos are saved in ${q.folder}.`
      : active ? `${progress}.`
      : q.state === "done" ? `${progress}, saved in ${q.folder}.`
      : q.state === "cancelled" ? `Stopped. ${progress}.` : `${q.message} ${progress}.`,
    q.settings_error].filter(Boolean).join(" "));
  shots($("photos"), q.photos.map(p => ({ id: p.id, src: p.id, text: p.name })));
}

function shots(list, items) {
  const chosen = shownPhoto();
  const key = JSON.stringify([items, chosen]);
  if (list.dataset.shown === key) return;
  list.dataset.shown = key;
  while (list.children.length > items.length) list.lastChild.remove();
  items.forEach((item, i) => {
    let li = list.children[i];
    if (!li || li.dataset.id !== String(item.src)) {
      const fresh = document.createElement("li");
      fresh.dataset.id = item.src;
      if (item.id == null) {
        const blank = document.createElement("div");
        blank.className = "blank";
        fresh.append(blank);
      } else {
        const button = document.createElement("button");
        const img = document.createElement("img");
        img.src = `/api/photos/${item.src}.jpg`;
        img.alt = "";
        button.append(img);
        button.onclick = () => { pinned = item.id; render(); };
        fresh.append(button);
      }
      fresh.append(document.createElement("p"));
      if (li) li.replaceWith(fresh); else list.append(fresh);
      li = fresh;
    }
    li.lastChild.textContent = item.text;
    const button = li.querySelector("button");
    if (button) {
      button.setAttribute("aria-label", `Show ${item.text}`);
      button.setAttribute("aria-current", item.id === chosen);
    }
  });
}

// The photo to show instead of live view: the chosen one, or the newest while a run is going.
function shownPhoto() {
  if (pinned != null) return pinned;
  const a = status.alignment, q = status.sequence;
  if (a.state === "running" || a.state === "waiting") return a.points.map(p => p.photo).filter(id => id != null).pop() ?? null;
  if (q.state === "running") return q.photos.at(-1)?.id ?? null;
  return null;
}

function photoName(id) {
  const point = status.alignment.points.find(p => p.photo === id);
  if (point) return `Alignment photo, point ${point.n}`;
  const photo = status.sequence.photos.find(p => p.id === id);
  return photo ? `Photo ${photo.name}` : "Earlier photo";
}

function renderView() {
  if (!status) return;
  const { camera, mount } = status;
  const id = shownPhoto();
  const live = id == null && camera.state === "ready" && !camera.live.error ? liveUrl : null;
  const labelled = status.alignment.points.find(p => p.photo === id)?.labelled;     // comes a little later
  const src = id != null ? `/api/photos/${labelled ?? id}.jpg` : live;
  const img = $("view");
  if (!src) img.removeAttribute("src");
  else if (img.getAttribute("src") !== src) img.src = src;
  img.alt = id != null ? photoName(id) : "Live view";
  toggle("view", !!src);
  toggle("view-empty", !src);
  toggle("back-live", pinned != null);
  show("view-caption", id != null ? photoName(id)
    : !live ? "" : !online() ? "Last live picture, not current" : camera.live.paused ? "Live view, paused during the photo" : "Live view");
  const off = camera.state === "off" || camera.state === "lost";
  show("view-empty-text", camera.state === "connecting" ? "Connecting the camera."
    : off ? `The camera is ${DEVICE[camera.state]}, so there is no picture.`
    : camera.live.error || "Waiting for the first live picture.");
  toggle("connect-all", off);
  enable("connect-all", online() ? "" : NO_LINK);
  show("connect-all", mount.state === "ready" ? "Connect camera" : "Connect devices");
}

// ---- actions ----------------------------------------------------------------------------------------

let alignError = "";
let photoError = "";

const connectDevice = device => post("/api/connect", { device }).catch(e => { localError = e.message; render(); });
$("mount-connect").onclick = () => connectDevice("mount");
$("level-ok").onclick = () => post("/api/mount/confirm-level").catch(e => { refusal = e.message; render(); });
$("camera-connect").onclick = () => connectDevice("camera");
$("connect-all").onclick = () => { for (const d of ["mount", "camera"]) if (status[d].state !== "ready") connectDevice(d); };
$("back-live").onclick = () => { pinned = null; render(); };
$("take-over").onclick = connect;

async function align(action) {
  pinned = null;
  alignError = "";
  try { await post(`/api/align/${action}`); } catch (e) { alignError = e.message; }
  render();
}
$("align-start").onclick = () => align("start");
$("align-retry").onclick = () => align("retry");
$("align-skip").onclick = () => align("skip");
$("align-stop").onclick = () => align("cancel");

$("photo-start").onclick = async () => {
  pinned = null;
  photoError = "";
  const count = $("photo-count").valueAsNumber;
  try {
    if (!Number.isInteger(count) || count < 1 || count > 999) throw new Error("The number of photos is 1 to 999.");
    await post("/api/photos/start", { shutter: $("photo-shutter").value || null, count });
  } catch (e) { photoError = e.message; }
  render();
};
$("photo-stop").onclick = async () => {
  try { await post("/api/photos/cancel"); } catch (e) { photoError = e.message; }
  render();
};

async function change(select, path, body) {
  saving = select;
  localError = "";
  render();
  try { status.camera.settings = (await post(path, body)).settings; }
  catch (e) { localError = e.message; }
  saving = null;
  render();
}
for (const s of document.querySelectorAll("[data-key]"))
  s.onchange = () => change(s, "/api/camera/settings", { changes: { [s.dataset.key]: s.value } });
$("setup").onchange = event => change(event.target, "/api/setups/apply", { name: event.target.value });

function setupForm(open) {
  toggle("setup-form", open);
  toggle("setup-save", !open);
  $("setup-ok").textContent = "Save";
  if (open) $("setup-name").focus();
}
$("setup-save").onclick = () => setupForm(true);
$("setup-cancel").onclick = () => { localError = ""; setupForm(false); render(); };
$("setup-name").oninput = () => { $("setup-ok").textContent = "Save"; };
$("setup-form").onsubmit = async event => {
  event.preventDefault();
  const replace = $("setup-ok").textContent === "Replace";
  localError = "";
  try {
    await post("/api/setups/save", { name: $("setup-name").value, replace });
    $("setup-name").value = "";
    setupForm(false);
  } catch (e) {
    localError = e.message;
    if (e.exists) $("setup-ok").textContent = "Replace";
  }
  render();
};

// ---- tab and night mode are remembered in this browser ------------------------------------------

const TABS = ["align", "object", "photos"];
function openTab(name) {
  for (const t of TABS) {
    $(`tab-${t}`).setAttribute("aria-selected", t === name);
    $(`tab-${t}`).tabIndex = t === name ? 0 : -1;
    toggle(`panel-${t}`, t === name);
  }
  localStorage.setItem("tab", name);
}
TABS.forEach((t, i) => {
  $(`tab-${t}`).onclick = () => openTab(t);
  $(`tab-${t}`).onkeydown = event => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    const next = TABS[(i + step + TABS.length) % TABS.length];
    openTab(next);
    $(`tab-${next}`).focus();
  };
});
openTab(TABS.includes(localStorage.getItem("tab")) ? localStorage.getItem("tab") : "align");

// Some browsers put a form back as it was; the speed must be slow after every load.
addEventListener("pageshow", () => { document.querySelector("[name=speed][value=slow]").checked = true; });

function night(on) {
  document.documentElement.toggleAttribute("data-night", on);
  $("night").textContent = on ? "Normal colours" : "Night mode";
  localStorage.setItem("night", on ? "1" : "");
}
$("night").onclick = () => night(!document.documentElement.hasAttribute("data-night"));
night(localStorage.getItem("night") === "1");

render();
connect();
liveLoop();
setInterval(() => { if (!online()) render(); }, 1000);
