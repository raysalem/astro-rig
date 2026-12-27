"use strict";
// One page, one WebSocket. The server's status is the truth: this file shows it and sends requests.

// Which way the azimuth reading goes for the right arrow. +1 raises it, which turns the mount
// clockwise seen from above (confirmed on the real mount, 2026-12-21).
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
let pinned = null;                 // photo the user chose to look at, or STACK
let awaiting = null;               // the last photo of a sequence, shown until its stack is ready
const STACK = "stack";             // its picture changes, so it goes by this name
let defaultError = "";
let guideError = "";               // why the last button of the guide was refused
let refusal = "";                  // why the last arrow press did nothing

// False until the first status: before it nothing is known, so nothing may be done except STOP.
const online = () => status !== null && socket?.readyState === WebSocket.OPEN && performance.now() - lastMessage < SILENT_MS;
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

// A run ended since the last status. It may have started since then too, or while there was no connection: new photos
// tell that as well.
const newest = run => (run.photos ?? run.points).findLast(p => (run.photos ? p.id : p.photo) != null);
const photoOf = run => { const p = newest(run); return p ? p.id ?? p.photo : null; };
const active = run => ["running", "waiting"].includes(run.state);
const hasEnded = (was, now) => !!was && !active(now) && (active(was) || (photoOf(now) != null && photoOf(now) !== photoOf(was)));
// Which run ended last; several may have. Ids of photos only rise. None while another one goes on: that one is shown.
function lastEnded(was, now) {
  if (!was || [now.queue, now.sequence, now.alignment, now.centring].some(active)) return null;
  const age = key => photoOf(now[key]) ?? -1;
  return ["sequence", "alignment", "centring"].filter(key => hasEnded(was[key], now[key]))
    .reduce((a, b) => a === null || age(b) > age(a) ? b : a, null);
}
// Also a queue that ran and ended unseen; not one that was only edited.
const queueRan = (was, now) => was.state !== now.state || was.message !== now.message
  || now.targets.some(t => { const old = was.targets.find(o => o.id === t.id); return !!old && (t.spent_s > old.spent_s || (old.state === "waiting" && t.state !== "waiting")); });

function connect() {
  takenOver = false;
  socket = new WebSocket(`ws://${location.host}/ws`, ["astro-rig", `token.${TOKEN}`]);
  socket.onopen = () => { lastMessage = performance.now(); sendLive(); };
  socket.onmessage = event => {
    lastMessage = performance.now();
    const message = JSON.parse(event.data);
    if (message.type === "status") {
      const ended = lastEnded(status, message);              // the view follows a running queue by itself
      if (ended === "sequence") pinned = awaiting = photoOf(message.sequence);       // stays until "Show live"
      if (message.stack.state === "done" && message.stack.photo != null && awaiting != null && pinned === awaiting) pinned = STACK;
      if (message.stack.state === "done" || pinned !== awaiting) awaiting = null;
      if (ended === "alignment" && message.alignment.state === "done") pinned = photoOf(message.alignment);
      if (ended === "centring") pinned = photoOf(message.centring);
      if (status?.alignment.state !== message.alignment.state) setTimeout(listObjects);   // what is in reach may change
      if (!status) setTimeout(listObjects);
      noteChanges(status, message);
      status = message;
      if (gone(pinned)) pinned = null;
      endLostHold();
      render();
      readSequence();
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
    stopped = confirmed === true;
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
const MOVES = {                    // [right, up]
  ArrowUp: [0, 1], ArrowDown: [0, -1], ArrowLeft: [-1, 0], ArrowRight: [1, 0],
  UpLeft: [-1, 1], UpRight: [1, 1], DownLeft: [-1, -1], DownRight: [1, -1],
};
let hold = null;                   // { by, arrow, az, alt, timer, seen }
const keys = new Set();            // arrow keys held down that count for the current move
let presses = 0;                   // every press has its own number, and so have its heartbeats

function press(by, arrow) {
  if (hold) return;
  if (!online() || status.reasons.jog) { keys.clear(); return; }
  refusal = "";
  const az = MOVES[arrow][0] * AZ_RIGHT, alt = MOVES[arrow][1];
  const number = ++presses;
  send({ type: "hold", press: number, az, alt, speed: document.querySelector("[name=speed]:checked").value });
  hold = { by, arrow, az, alt, seen: false, timer: setInterval(() => send({ type: "held", press: number }), HELD_EVERY_MS) };
  markPad();
}

// Every end except a change of keys also forgets the keys: they must be pressed again.
function release(by) {
  if (by === undefined) keys.clear();
  if (!hold || (by !== undefined && hold.by !== by)) return;
  clearInterval(hold.timer);
  hold = null;
  send({ type: "release" });
  markPad();
}

// The server ended the hold itself: this press is over, the arrow must be pressed again.
function endLostHold() {
  if (!hold) return;
  const held = status.mount.held;  // may still be the move before this one
  if (held?.az === hold.az && held.alt === hold.alt) hold.seen = true;
  else if (!held && hold.seen) release();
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

// The keys held down decide the direction. Any change ends the move; the server starts the next one
// only when that stop is confirmed, and drops it if the keys are let go before.
function keysChanged() {
  release("keys");
  const sum = i => [...keys].reduce((n, key) => n + MOVES[key][i], 0);
  const opposite = keys.has("ArrowUp") && keys.has("ArrowDown") || keys.has("ArrowLeft") && keys.has("ArrowRight");
  const arrow = Object.keys(MOVES).find(name => MOVES[name][0] === sum(0) && MOVES[name][1] === sum(1));
  if (arrow && !opposite) press("keys", arrow);
}
// By event.code, the physical key: a keypad arrow is let go under another event.key when Num Lock or Shift
// changed meanwhile, and its move would go on. Keypad arrows do not move the mount.
pad.addEventListener("keydown", event => {
  if (!event.code.startsWith("Arrow") || !MOVES[event.code]) return;
  event.preventDefault();
  if (event.repeat || keys.has(event.code) || (hold && hold.by !== "keys")) return;
  keys.add(event.code);
  keysChanged();
});
addEventListener("keyup", event => { if (keys.delete(event.code)) keysChanged(); });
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
  format: v => ({ raw: "RAW only (no photos from here)", "raw+jpeg": "RAW + JPEG (needed to stack from RAW)", jpeg: "JPEG" }[v] || v),
  quality: v => v.charAt(0).toUpperCase() + v.slice(1),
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

  show("mount-line", up ? `Mount: ${doing(status)}` : "Mount: unknown, no connection");
  renderGuide(up);
  const battery = camera.battery_pct == null ? "unknown" : `${camera.battery_pct} %`;
  const now = camera.settings;
  show("camera-line", camera.state === "ready"
    ? `Camera: ${[camera.mode, now.focus?.toUpperCase(), now.shutter && WORDS.shutter(now.shutter), now.iso && `ISO ${WORDS.iso(now.iso)}`, `battery ${battery}`].filter(Boolean).join(", ")}`
    : `Camera: ${DEVICE[camera.state]}`);
  toggle("simulated", status.simulated);
  document.title = status.simulated ? "astro-rig (simulated)" : "astro-rig";

  renderDevice("mount", mount, up);
  renderDevice("camera", camera, up);
  $("side-devices").classList.toggle("bad", [mount, camera].some(d => d.state === "lost"));
  renderStatus(status, up);
  show("level-ask", status.defaults?.stands === "wedge" ? "Tube at a right angle to the fork arm when the mount was switched on?" : "Tube level when the mount was switched on?");
  show("level-ok", status.defaults?.stands === "wedge" ? "Yes, at a right angle" : "Yes, it was level");
  toggle("mount-level", mount.state === "ready" && !mount.level_ok);
  $("level-ok").disabled = !up;
  renderCalibration(status.calibration, mount, why("calibrate"), up);

  const known = mount.state !== "off" && mount.az_deg != null;
  show("az", known ? `${mount.az_deg.toFixed(2)}°` : "-");
  show("alt", known ? `${mount.alt_deg.toFixed(2)}°` : "-");
  if (why("jog")) release();
  show("jog-why", why("jog") || (hold ? "" : refusal || status.stop.reason));
  for (const b of [...arrows, ...document.querySelectorAll("[name=speed]")]) b.disabled = !!why("jog");

  show("sun", SUN[status.sun]);
  toggle("sun-up", status.sun === "up");
  $("sun").className = status.sun === "up" ? "warning" : "small";

  renderSettings(camera, why("settings"));
  renderAlign(status.alignment, why("align"), up);
  renderPlace(status.place, up);
  renderObject(status.centring, why("object"), up);
  renderQueue(status.queue, camera, why("queue"), up);
  renderPhotos(status.sequence, camera, why("shoot"), up);
  renderView();
}

// Always on the screen, in the part that nobody can hide.
function renderStatus(s, up) {
  const { alignment: a, following: f, sequence: p, stack } = s, solved = a.points.filter(x => x.state === "solved").length;
  toggle("follow-line", up);
  toggle("photo-line", up);
  if (!up) { show("align-line", "Alignment: unknown, no connection"); return; }
  show("align-line", "Alignment: " + (a.state === "running" ? `running, ${solved} of ${a.points.length} photos solved`
    : a.state === "waiting" ? "waits for your answer"
    : a.state === "done" ? `aligned with ${solved} of ${a.points.length} photos, they agree to ${(a.error_deg ?? 0).toFixed(2)}°`
    : a.state === "failed" ? "not aligned, the last try failed" : "not aligned"));
  show("follow-line", "Tracking: " + (f.state === "running" ? `on, ${f.name || "the sky"}` : f.state === "failed" ? "stopped by a fault" : "off"));
  show("photo-line", "Photos: " + (p.state === "running" ? `${p.taken} of ${p.count} taken` : p.taken ? `${p.taken} taken` : "none yet")
    + (["running", "finishing"].includes(stack.state) ? `, stacking (${stack.used} used)` : stack.state === "done" ? `, stack of ${stack.used} ready` : ""));
}

// ---- the guide: what happens now, how long still, and the one next step ------------------------------
// It says nothing the panels do not know, and its buttons press theirs: one place decides what may be done.

const STEPS = 6;
let errorAt = 0;                   // the step guideError belongs to
let stepBefore = null, waited = false;
let guided = null;                 // what the guide shows
let changedAt = 0;                 // when its button got another meaning
let endedLast = "queue";           // which of the two ended last
let stopped = false;               // STOP was pressed here and confirmed, and nothing has started since
const seenMissed = new Set();      // targets not done that the person has seen

const isActive = s => s.calibration.state === "running" || ["running", "waiting"].includes(s.alignment.state)
  || [s.centring, s.following, s.sequence, s.queue].some(r => r.state === "running") || !!s.mount.held;

function noteChanges(was, now) {
  if (!was) return;
  if (now.queue.state !== "running" && queueRan(was.queue, now.queue)) endedLast = "queue";
  else if (now.queue.state !== "running" && hasEnded(was.centring, now.centring)) endedLast = "centring";
  if (isActive(now) && !isActive(was)) stopped = false;
}

const unsure = s => s.stop.unconfirmed || stopFailed !== null;
const standsStill = s => !s.mount.moving && !isActive(s) && !s.stop.running && !unsure(s);

// The word after "Mount:". A fast move and following the sky must never look the same.
function doing(s) {
  if (s.mount.state !== "ready") return DEVICE[s.mount.state];
  if (unsure(s)) return "stop not confirmed";
  if (s.stop.running) return "stopping";
  if (s.calibration.state === "running") return "calibrating";
  if (s.alignment.state === "running") return "aligning";
  if (s.centring.state === "running") return `going to ${s.centring.name}`;
  if (s.following.state === "running") return `following ${s.following.name || "the sky"}`;
  if (s.mount.held) return "moving by arrow";
  return s.mount.moving ? "moving" : "ready, standing still";
}

const about = left => left == null ? "" : left <= 5 ? "nearly done" : left >= 90 ? `about ${Math.round(left / 60)} min left`
  : `about ${Math.ceil(left / 10) * 10} s left`;

// What "Go there" does at this moment, for somebody who sees a mount that stands still.
const GOING = { moving: "The mount is moving there.", settling: "It has arrived and waits until it is still.",
  photo: "It takes a photo to check the aim.", solving: "It looks for known stars in that photo; this can take 30 s. The mount stands still meanwhile.",
  solved: "It works out how far off it is.", failed: "That photo did not help." };

function guide(s) {
  const { mount, camera, calibration: c, alignment: a, centring: o, following: f, sequence: p, queue: q, place } = s;
  const still = stopped && mount.state === "ready" && standsStill(s) ? "Stopped. The mount stands still. " : "";
  const follows = f.state === "running";
  const button = (text, id) => ({ text, id });
  const say = (step, text, more = {}) => ({ step, text: still + text, time: "", bar: null, go: null, other: null, ...more });

  const wedge = s.defaults?.stands === "wedge", both = !["ready", "connecting"].includes(camera.state);
  const connectMount = both ? button("Connect mount and camera", "connect-both") : button("Connect mount", "mount-connect");
  if (mount.state === "connecting") return say(1, "Connecting the mount.");
  if (mount.state === "lost") return say(1, `The mount does not answer. If it still moves, switch it off. ${CHECK.mount}`, { go: button("Connect mount", "mount-connect") });
  if (mount.state !== "ready") return say(1, `${wedge ? "Set the tube at a right angle to the fork arm" : "Level the tube"}, switch the mount on, and put the camera on. Then connect.`, { go: connectMount });
  if (mount.calibrate && c.state === "running") return say(4, `Measuring the mount: ${c.step}. It moves by itself. Stay near its switch.`,
    { time: [c.n ? `Check ${c.n} of ${c.of}` : "", about(c.left_s)].filter(Boolean).join(", "), bar: Math.max(0, c.n - 1) / c.of });
  if (!mount.calibrate && !mount.level_ok) return say(3, wedge ? "Was the tube at a right angle to the fork arm when you switched the mount on? If not: set it, switch it off and on, and connect again."
    : "Was the tube level when you switched the mount on? If not: level it, switch it off and on, and connect again.",
    { go: button("Yes, it was level", "level-ok") });

  // Work that runs comes before everything that could still be asked.
  if (a.state === "waiting") {
    const bad = a.points.find(x => x.state === "failed");
    return say(5, `Point ${bad?.n} of ${a.points.length} was not solved: ${bad?.reason} Clouds or trees there: skip it. Otherwise try again.`,
      { go: button("Try again", "align-retry"), other: button("Skip point", "align-skip") });
  }
  if (a.state === "running") {
    const done = a.points.filter(x => ["solved", "skipped", "failed"].includes(x.state)).length;
    const at = pointNow(a), n = a.points.length;
    return say(5, !at ? (n ? "Working out the alignment. The mount stands still." : "Aligning. The mount moves by itself.") : at.state === "solving" ? `All ${n} photos are taken. Finding the stars in photo ${at.n} of ${n}. The mount stands still.`
      : `Aligning, photo ${at.n} of ${n}: ${STATES[at.state]}. The mount moves by itself.`,
      { time: about(a.left_s), bar: a.points.length ? done / a.points.length : 0 });
  }
  if (q.state === "running") return guideQueue(s, say);
  if (o.state === "running") {
    const at = o.points.at(-1);
    return say(6, `Going to ${o.name}. ${GOING[at?.state] ?? "Starting."} Then it follows ${o.name} by itself. Nothing to press now.`,
      { time: at ? `Try ${at.n} of at most 3` : "" });
  }
  if (p.state === "running") return say(6, `Taking photos${f.state === "running" ? ` of ${f.name || "the sky"} while the mount follows` : ""}.`,
    { time: `${p.taken} of ${p.count} taken`, bar: p.count ? p.taken / p.count : null });

  if (camera.state === "connecting") return say(1, "Connecting the camera.");
  if (camera.state !== "ready") return say(1, (follows ? `The mount still follows ${f.name || "the sky"}. ` : "") + (camera.state === "lost" ? "The camera does not answer. " : "")
    + (mount.calibrate && c.state === "done" && !mount.camera_on ? "Put the camera on without turning the mount, and plug in its cable. " : "") + CHECK.camera,
    { go: button("Connect camera", "camera-connect"), other: follows ? button("Stop following", "follow") : null });
  const only = wedge && (!mount.level_ok || s.defaults.south == null);                // the alignment does not follow by itself
  const now = `${new Date(place.now).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })} (${zone(new Date(place.now))})`;
  if (mount.calibrate && (!mount.level_ok || c.state !== "done")) {
    if (!place.site) return say(2, "Where are you? The sky depends on it.", { go: button("Enter site", "site-change") });
    const was = c.state === "failed" ? `The mount did not pass. ${c.message} Check that nothing blocks or pulls on it. ` : c.message && c.message !== "Stopped." ? `${c.message} ` : "";
    return say(3, `${was}Is all of this so? ${wedge ? "The tube was at a right angle to the fork arm" : "The tube was level"} when the mount was switched on. `
      + `The camera sits tight and points ${s.defaults?.camera_points === "up" ? "straight up" : "forward, like the tube"}. Cables are loose and nothing is in the way. It is ${now}. `
      + `If not, correct it first. The mount then moves by itself${only ? " to measure its errors" : ", measures its errors and aligns to the stars"}. Stay near its switch.`,
      { time: only ? "takes about 1 min" : "takes about 3 min", go: button(c.state === "failed" ? "Yes, try again" : "Yes, set it up", "setup-start") });
  }
  if (mount.calibrate && !mount.camera_on) return say(4, "Is the camera on the mount, tight, with its cables free to turn?", { go: button("The camera is attached", "camera-on") });

  if (a.state !== "done") {
    if (!place.site) return say(5, "Where are you? The sky depends on it.", { go: button("Enter site", "site-change") });
    if (!place.time_ok) return say(5, `It is ${new Date(place.now).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })} (${zone(new Date(place.now))}). Is that right? If not, correct the computer's clock first.`, { go: button("The time is right", "time-ok") });
    if (wedge && s.defaults.camera_points === "up")
      return say(5, "On the wedge the camera has to point forward, like the tube. Turn it, then open Setup and change where the camera points.");
    if (wedge && s.defaults.south == null)
      return say(5, `On the wedge: turn the mount with the arrows until the camera faces due ${equator(place)}, the tube still at a right angle to the fork arm. A few degrees off is fine.`,
        { go: button(`It faces due ${equator(place)}`, "south-set") });
    return say(5, (a.state === "failed" ? `Not aligned. ${a.message} ` : a.state !== "cancelled" && a.message ? `${a.message} ` : "")
      + "Align to the stars. The mount moves by itself and takes photos in several directions. "
      + (s.defaults?.stands === "wedge" ? "Your setting: the mount stands on the wedge. "  : "") + (s.defaults?.camera_points === "up" ? "Your setting: the camera points straight up when the tube is level. Is that so?"
        : "Your setting: the camera points forward like the tube. If it points straight up, change that first."),
      { time: "takes about 2 min", go: button("Start alignment", "align-start") });
  }

  if (follows) return say(6, `The mount follows ${f.name || "the sky"}. Take photos in the Camera tab. Before the queue or another object, press Stop following in the Mount tab.`);
  const waiting = q.targets.filter(t => t.state === "waiting"), left = waiting.reduce((sum, t) => sum + t.minutes * 60 - t.spent_s, 0);
  const news = endedLast === "centring" ? (o.state === "failed" ? `Did not reach ${o.name}: ${o.message} ` : "")
    : q.state === "failed" ? `The queue stopped: ${q.message} ` : q.state === "done" ? `The queue has ended: ${q.message}. ${standsStill(s) && !still ? "The mount stands still. " : ""}` : "";
  const trouble = news ? "" : f.state === "failed" ? `Following stopped: ${f.message} `
    : f.state === "cancelled" ? `${f.name || "The sky"} is no longer followed: STOP, Esc or Stop following was pressed. ` : "";
  if (waiting.length) {
    const on = waiting[0].spent_s > 0;
    return say(6, news + trouble + `${on ? "Go on with" : "Ready:"} ${waiting.length} ${waiting.length === 1 ? "target" : "targets"}, first ${waiting[0].name}. ${on ? "Continue" : "Start"} it in the Queue tab.`,
      { time: `${minutes(Math.max(left / 60, 0.1))} of photos` });
  }
  return say(6, news + trouble + (q.state === "done" ? "Add more targets, or switch the mount off." : "Aligned. Choose what to photograph in the List."));
}

function guideQueue(s, say) {
  const { queue: q, centring: o, following: f } = s, all = q.targets;
  const at = all.findIndex(t => ["moving", "photos"].includes(t.state)), now = all[at];
  if (q.waits_for_page) return say(6, "The queue waits for a page before the mount moves.");
  if (!now) return say(6, "The queue goes on with the next target.");
  const waiting = all.filter(t => t.state === "waiting"), here = now.minutes * 60 - now.spent_s;
  const then = waiting.length ? ` Next: ${waiting[0].name}.` : " It is the last one.";
  const total = here + waiting.reduce((sum, t) => sum + t.minutes * 60 - t.spent_s, 0);
  const end = `all done after ${new Date(Date.now() + total * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  const more = { bar: now.spent_s / (now.minutes * 60) };
  if (now.state === "photos") return say(6, `Taking photos of ${now.name}${f.state === "running" ? " while the mount follows it" : ""}.${then}`,
    { ...more, time: `${clock(Math.max(0, Math.round(here)))} left here, ${end}` });
  const photo = o.state === "running" && o.points.at(-1);
  return say(6, `Going to ${now.name}. The mount moves by itself.${then}`,
    { ...more, time: `${photo ? `Photo ${photo.n} of at most 3: ${STATES[photo.state]}, ` : ""}then ${minutes(Math.max(here / 60, 0.1))} of photos` });
}

function renderGuide(up) {
  toggle("guide", up);
  if (!up) {
    guided = null;
    for (const id of ONCE) $(id).classList.remove("twin");
    return;
  }
  const g = guide(status), key = x => JSON.stringify([x?.go?.id, x?.other?.id, x?.other?.of]);
  if (key(g) !== key(guided)) { changedAt = performance.now(); setTimeout(render, 1050); }
  guided = g;
  const settled = performance.now() - changedAt >= 1000;           // a double click must not press the next step too
  [...$("guide-steps").children].forEach((li, i) => {
    li.className = i + 1 < g.step ? "done" : i + 1 === g.step ? "now" : "";
    if (i + 1 === g.step) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
  });
  const no = g.go && PRESS[g.go.id]();
  if (g.step !== errorAt) { errorAt = g.step; guideError = ""; }
  show("guide-text", [`Step ${g.step} of ${STEPS}.`, g.text, no || guideError].filter(Boolean).join(" "));
  // Never twice on the screen: beside the status only while the Setup tab is out of sight.
  const away = $("body-devices").hidden || $("panel-setup").hidden, waits = g.step < STEPS && g.go;
  show("now-line", !away ? "" : waits ? `Step ${g.step} of ${STEPS} waits for you in Setup.` : [g.text, g.time].filter(Boolean).join(" "));
  $("tab-setup").classList.toggle("ask", away && !!waits);
  if (stepBefore === null ? g.step === 1 : g.step < STEPS && stepBefore === STEPS || status.alignment.state === "waiting" && !waited) offerTab("setup");
  stepBefore = g.step;
  waited = status.alignment.state === "waiting";
  show("guide-time", g.time);
  for (const id of ONCE) $(id).classList.toggle("twin", id === g.go?.id);
  for (const [id, b] of [["guide-go", g.go], ["guide-other", g.other]]) {
    toggle(id, !!b);
    if (!b) { $(id).disabled = true; continue; }
    show(id, b.text);
    enable(id, PRESS[b.id]() || (settled ? "" : "One moment."));
  }
  toggle("guide-bar", g.bar != null);
  $("guide-bar").value = g.bar ?? 0;
  for (const t of status.queue.targets) if (t.state !== "failed") seenMissed.delete(t.id);        // tried again
  const missed = status.queue.targets.filter(t => t.state === "failed" && !seenMissed.has(t.id));
  toggle("guide-missed", missed.length > 0);
  show("guide-missed-text", missed.length ? `Not done: ${missed.map(t => `${t.name} (${t.reason.replace(/\.$/, "")})`).join(", ")}. "Again" in the queue tries once more.` : "");
}

// While the guide offers one of these, its own button further down is not shown: the same button twice looks like two.
const ONCE = ["mount-connect", "connect-both", "setup-start", "level-ok", "calibrate", "camera-connect", "camera-on", "site-change", "time-ok", "south-set", "align-start"];

// Why each button of the guide cannot be pressed now, or "".
const can = action => () => status.reasons[action];
const PRESS = {
  "mount-connect": () => "", "connect-both": () => "", "setup-start": can("setup"), "south-set": () => status.stop.unconfirmed ? "The last stop was not confirmed. Press STOP again." : status.mount.held || status.mount.moving ? "The mount is moving." : "", "level-ok": () => "", "calibrate": can("calibrate"), "camera-connect": () => "", "camera-on": () => "",
  "align-start": can("align"), "align-retry": () => "", "align-skip": () => "", "site-change": () => "", "time-ok": () => "",
  "follow": () => "",
};
for (const [id, which] of [["guide-go", "go"], ["guide-other", "other"]]) $(id).onclick = () => {
  const b = online() && guided?.[which];
  if (!b || $(id).disabled || PRESS[b.id]() || performance.now() - changedAt < 1000) return;
  $(b.id).click();
};
$("guide-missed-ok").onclick = () => {
  if (!online()) return;
  for (const t of status.queue.targets) if (t.state === "failed") seenMissed.add(t.id);
  render();
};

const small = deg => deg < 0.05 ? `${(deg * 3600).toFixed(0)}\u2033` : `${deg.toFixed(2)}°`;
const within = (error, limit) => `${small(error)} (limit ${small(limit)})`;

function renderCalibration(c, mount, no, up) {
  const active = c.state === "running", done = c.state === "done";
  toggle("calibration", mount.calibrate && mount.state === "ready" && mount.level_ok);
  show("calibration-text", active ? `Calibrating: ${c.step}. Stay near the mount's switch.`
    : c.state === "failed" ? `Not calibrated. ${c.message}`
    : done && mount.camera_on ? "Calibrated."
    : done ? "Calibrated: every error is inside its limit. Now attach the camera without turning the mount, connect it and check its cables."
    : `${c.message && c.message !== "Stopped." ? `${c.message} ` : ""}${status.camera.state === "ready" ? "Keep the space around the mount and the camera free, and the cables loose." : "Take the camera off the mount and keep the space around it free."} `
      + "It moves by itself for about a minute, at most 5° each way, and measures its errors."
      + (up && no ? ` ${no}` : ""));
  toggle("calibration-more", c.checks.length > 0);
  if ($("calibration-more").dataset.state !== c.state) $("calibration-more").open = !done;      // the person may open it again
  $("calibration-more").dataset.state = c.state;
  show("calibration-sum", `${c.checks.filter(k => k.ok).length} of ${c.checks.length} checks inside their limit`);
  const list = $("calibration-checks"), key = JSON.stringify(c.checks);
  if (list.dataset.shown !== key) {
    list.dataset.shown = key;
    list.replaceChildren(...c.checks.map(k => {
      const row = document.createElement("li");
      row.textContent = `${k.name}: ${within(k.error_deg, k.limit_deg)}${k.ok ? "" : ", outside the limit"}`;
      if (!k.ok) row.className = "problem";
      return row;
    }));
  }
  toggle("calibrate", !active && !(mount.camera_on && status.camera.state === "ready"));
  enable("calibrate", no);
  show("calibrate", status.camera.state === "ready" ? (done ? "Calibrate again" : "Calibrate") : done ? "Camera is off: calibrate again" : "The camera is off: calibrate");
  toggle("calibrate-stop", active);
  toggle("camera-on", done && !mount.camera_on);
  $("camera-on").disabled = !up;
  const measured = mount.state === "ready" && mount.off_deg != null && !active
    && (mount.off_kind !== "track" || status.following.state === "running");
  const out = measured && !(mount.off_deg <= mount.off_limit_deg);
  show("mount-error-now", !measured ? "" : `${mount.off_kind === "track" ? "Following" : "Last GoTo"} error: `
    + `${within(mount.off_deg, mount.off_limit_deg)}${out ? ", outside the limit" : ""}`);
  $("mount-error-now").className = out ? "problem" : "small";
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

// Typical and nearly worst error in degrees anywhere in the sky, before "Go there" corrects it with a photo: worked out
// with errors of 0.05 degrees in each photo, all around and with the photos on one side.
const EXPECTED = { 3: [[0.10, 0.16], [0.12, 0.21]], 4: [[0.07, 0.11], [0.10, 0.17]], 5: [[0.08, 0.13], [0.11, 0.18]], 7: [[0.07, 0.12], [0.09, 0.17]], 9: [[0.07, 0.11], [0.08, 0.14]] };
// Where the sky stands highest: the side the camera has to face on a wedge.
const equator = place => place.site?.lat_deg < 0 ? "north" : "south";
const compass = az => ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"][Math.round(az / 45) % 8];
let alignedBefore = null, towardError = "";

function renderAdvice(a, kept, place, mount, up) {
  const side = kept.toward != null, [typical, worst] = EXPECTED[kept.photos][side ? 1 : 0], best = 4;
  for (const o of $("default-photos").options) o.textContent = `${o.value} photos: about ${EXPECTED[o.value][side ? 1 : 0][0].toFixed(2)}° off${Number(o.value) === best ? " (recommended)" : ""}`;
  show("align-advice", `Expected error with ${kept.photos} photos: about ${typical.toFixed(2)}°, seldom over ${worst.toFixed(2)}°. "Go there" then corrects it with a photo. `
    + (kept.photos === 3 ? "All 3 photos must succeed. " : `${kept.photos - 3} of them may fail behind a house or tree. `)
    + (kept.photos === best ? "" : `Recommended ${side ? "for one open side" : "all around"}: ${best} photos.`));
  const way = kept.camera_points === "up" ? "the front of the tube faces the open sky; the camera then leans to that side" : "the camera faces the open sky";
  show("toward-text", side ? `The first photo is straight up, the others stay around Az ${kept.toward.toFixed(0)}°, at most ${kept.photos === 3 ? 45 : 60}° to each side.`
    : `The photos go all around. House or trees in the way? Turn the mount with the arrows until ${way}. Then press "Photos this way".`);
  const no = !up ? NO_LINK : mount.state !== "ready" || !mount.level_ok ? "Connect the mount and confirm the level first." : "";
  enable("toward-set", no);
  $("toward-az").disabled = !!no;
  if (document.activeElement !== $("toward-az")) $("toward-az").value = side ? Math.round(kept.toward) : "";
  toggle("toward-clear", side);
  $("toward-clear").disabled = !up;
  show("toward-why", towardError);
  const s = kept.stood, straight = kept.camera_points === "up" ? 90 : 0, off = s && s.camera_deg - straight;
  const onWedge = s && s.lean_deg > 15, lat0 = place.site?.lat_deg;
  if (onWedge && lat0 != null) {
    const high = 90 - s.lean_deg - Math.abs(lat0), side = ((s.lean_az - (lat0 < 0 ? 180 : 0) + 540) % 360) - 180;
    show("stood-text", `Last alignment on the wedge: its axis was ${Math.hypot(high, side * Math.cos(lat0 * Math.PI / 180)).toFixed(1)}° from the pole. Next time: `
      + ([Math.abs(high) > 0.3 && `set the wedge ${Math.abs(high).toFixed(1)}° ${high > 0 ? "lower" : "higher"}`,
        Math.abs(side) > 0.3 && `turn the tripod ${Math.abs(side).toFixed(1)}° ${side > 0 ? "to the left (seen from above)" : "to the right (seen from above)"}`].filter(Boolean).join(", and ") || "nothing to change") + ".");
  } else show("stood-text", !s ? "" : `Last alignment: the mount leaned ${s.lean_deg.toFixed(1)}° to the ${compass(s.lean_az)}, and the camera pointed ${Math.abs(off).toFixed(0)}° `
    + `away from ${straight ? "straight up" : "forward"}. Next time: ` + ([s.lean_deg > 1 && `raise the tripod a little on its ${compass(s.lean_az)} side`,
      Math.abs(off) > 5 && `tilt the camera ${Math.abs(off).toFixed(0)}° ${straight ? (off < 0 ? "back, away from the front of the tube" : "toward the front of the tube") : (off < 0 ? "up" : "down")}`]
      .filter(Boolean).join(", and ") || "nothing to change") + ".");
  const lat = place.site?.lat_deg;
  const wedge = kept.stands === "wedge", pole = lat < 0 ? "south" : "north";
  show("wedge-text", lat == null ? "" : wedge
    ? `Set the wedge to ${Math.abs(lat).toFixed(0)}° and point the fork arm at the pole of the sky, due ${pole}. The camera points forward, like the tube. The mount moves by itself only while the Sun is down. It cannot reach objects lower than 5° south of the sky's equator yet, so not M42.`.replace("south of", lat < 0 ? "north of" : "south of").replace(", so not M42", lat < 0 ? "" : ", so not M42")
    : `No wedge needed: keep the top of the tripod level. With photos over about 5 s the corners get sharper on the wedge (${Math.abs(lat).toFixed(0)}° at your site).`);
  toggle("south-row", wedge);
  show("south-set", `It faces due ${equator(place)}`);
  enable("south-set", no || (mount.moving ? "The mount is moving." : ""));
  show("south-text", kept.south == null ? `Not confirmed yet that the camera faces due ${equator(place)}.` : `Due ${equator(place)} is at Az ${kept.south.toFixed(0)}°.`);
}

// The mount goes on while earlier photos are solved: what it does now comes first.
const pointNow = a => a.points.find(p => ["moving", "settling", "photo"].includes(p.state)) || a.points.find(p => p.state === "solving");

function renderAlign(a, why, up) {
  const active = a.state === "running" || a.state === "waiting";
  const failed = a.state === "waiting" && a.points.find(p => p.state === "failed");
  const current = pointNow(a);
  if (alignedBefore !== null && (a.state === "done") !== alignedBefore) {
    if (a.state === "done") offerTab("object");
  }
  alignedBefore = a.state === "done";
  show("align-text", [
    failed ? `Point ${failed.n} was not solved: ${failed.reason}`
      : a.state === "running" ? (current ? `Point ${current.n} of ${a.points.length}: ${STATES[current.state]}.` : a.points.length ? "Finishing." : "Choosing the points.")
      : a.state === "done" ? `Aligned with ${a.points.filter(p => p.state === "solved").length} of ${a.points.length} photos. `
        + `They agree to ${a.error_deg < 0.01 ? "better than 0.01" : a.error_deg.toFixed(2)}° (the full Moon is 0.5° wide).`
      : a.state === "failed" ? `Not aligned: ${a.message}`
      : a.state === "cancelled" ? `Not aligned: ${a.message === "Stopped." ? "alignment was stopped." : a.message}`
      : a.message || "Not aligned.",
    a.settings_error].filter(Boolean).join(" "));
  show("align-notes", a.notes.filter(n => !/squareness|^only 4 points/i.test(n)).join(" "));       // nothing a person can do about it tonight
  const measuring = status.calibration.state === "running";       // the alignment follows by itself: nothing to press
  toggle("align-start", !active && !measuring);
  toggle("align-pattern", !active && !measuring);
  const kept = status.defaults;
  for (const [id, value] of [["default-photos", kept.photos], ["default-stands", kept.stands], ["default-points", kept.camera_points], ["align-low", kept.lowest_deg ?? ""]]) {
    $(id).disabled = !up || !kept.ready;
    if (document.activeElement !== $(id)) $(id).value = value;
  }
  show("default-why", defaultError || kept.problem || (kept.ready ? "Kept for this mount, camera and lens, and used every time." : "Used last time. Connect the mount and the camera to change them."));
  const lens = kept.focal_mm ? ` for ${kept.focal_mm} mm` : "";
  $("connect-both").disabled = $("setup-start").disabled = !up;
  show("align-settings", `${kept.saved ? "Your settings" : "Check once"}: ${kept.stands === "wedge" ? "on the wedge" : "no wedge"}, camera ${kept.camera_points === "up" ? "straight up" : "forward"} when level, `
    + `${kept.photos} photos, lowest at ${a.lowest_deg}°${kept.lowest_deg == null ? ` (automatic${lens})` : lens}`);
  $("align-low").placeholder = a.lowest_deg;
  renderAdvice(a, kept, status.place, status.mount, up);
  show("align-low-why", `Leave the lowest photo empty for automatic${kept.lowest_deg == null ? `, now ${a.lowest_deg}°${lens}` : ""}. In a city, or with trees and houses around, use a higher value. Minimum 30°, maximum 65°.`);
  enable("align-start", why);
  show("align-start", a.state === "done" ? "Align again" : "Start alignment");
  show("align-why", active || measuring ? alignError : why || alignError);
  toggle("align-retry", !!failed);
  toggle("align-skip", !!failed);
  toggle("align-stop", active);
  for (const id of ["align-retry", "align-skip", "align-stop"]) $(id).disabled = !up;
  show("align-dust", !a.dust ? "" : a.dust.state === "running" ? "Checking for dust\u2026" : a.dust.text);
  const dust = a.dust?.photo != null ? [{ id: a.dust.photo, text: "Dust check" }] : [];
  shots($("points"), [...a.points.map(p => ({ id: p.photo, text: `${p.n} ${STATES[p.state]}` })), ...dust]);
}

function renderPlace(place, up) {
  const { site } = place;
  const exact = site ? `[${site.lat_deg.toFixed(2)}, ${site.lon_deg.toFixed(2)}]` : "";
  show("site-text", site ? `${place.fixed ? "Simulated site" : "Site"}: ${place.near ? `${place.near} ${exact}` : exact}`
    : place.problem || "Site: not entered yet.");
  $("site-text").title = site ? `${site.height_m} m high` : "";
  toggle("site-change", !place.fixed && $("site-form").hidden);
  show("site-change", site ? "Change site" : "Enter site");
  const now = new Date(place.now);
  show("time-text", place.fixed ? `Simulated time: ${place.now.slice(0, 16).replace("T", " ")} UTC.`
    : `Computer time: ${now.toLocaleString([], { dateStyle: "medium", timeStyle: "medium" })} (${zone(now)}).`);
  toggle("time-ok", !place.time_ok);
  for (const id of ["site-change", "time-ok"]) $(id).disabled = !up;
}

function zone(date) {
  const m = -date.getTimezoneOffset();
  return `UTC${m < 0 ? "-" : "+"}${Math.floor(Math.abs(m) / 60)}${m % 60 ? `:${String(Math.abs(m) % 60).padStart(2, "0")}` : ""}`;
}

let objects = [];                  // the list from the server
let chosen = "";                   // name of the object
let objectError = "";
let followError = "";
let listed = "";                   // the search text the list belongs to

// "cluster" shows open and globular ones, "nebula" every sort.
const FILTERS = { kind: (o, v) => (o.kind ?? "").includes(v), bright: (o, v) => o.magnitude != null && o.magnitude <= Number(v),
  high: (o, v) => o.alt_deg >= Number(v), way: (o, v) => (o.rising ? "rising" : "sinking") === v };
const passes = o => Object.entries(FILTERS).every(([k, fits]) => !$(`only-${k}`).value || fits(o, $(`only-${k}`).value));
for (const k in FILTERS) $(`only-${k}`).onchange = () => render();

function renderKinds() {
  const pick = $("only-kind"), kinds = [...new Set(objects.map(o => o.kind).filter(Boolean))].sort();
  const all = ["", ...["cluster", "nebula"].filter(g => kinds.filter(k => k.includes(g)).length > 1), ...kinds.filter(k => k !== "nebula" || kinds.filter(x => x.includes(k)).length === 1)];
  if (pick.value && !all.includes(pick.value)) all.push(pick.value);              // stays chosen while the list changes
  if (pick.dataset.shown === all.join()) return;
  pick.dataset.shown = all.join();
  const was = pick.value;
  pick.replaceChildren(...all.map(k => new Option(k === "" ? "all" : ["cluster", "nebula"].includes(k) ? `any ${k}` : k, k)));
  pick.value = was;
}

function renderObject(c, why, up) {
  const active = c.state === "running";
  const list = $("objects");
  renderKinds();
  const seen = objects.filter(passes);
  if (!active && chosen && !seen.some(o => o.name === chosen)) chosen = "";        // never go to what is not on the screen
  const key = JSON.stringify(seen);
  if (list.dataset.shown !== key) {
    list.dataset.shown = key;
    list.replaceChildren(...seen.map(o => {
      const row = document.createElement("li"), label = document.createElement("label"), radio = document.createElement("input");
      const cell = (text, title) => { const s = document.createElement("span"); s.textContent = text; if (title) s.title = title; return s; };
      radio.type = "radio";
      radio.name = "object";
      radio.value = o.name;
      radio.onchange = () => { chosen = o.name; objectError = ""; render(); };
      const no = cell(o.why ?? "");
      no.className = "no";
      no.hidden = !o.why;
      label.append(radio, cell([o.name, o.common].filter(Boolean).join(", ")), cell(o.kind ?? ""),
        cell(o.magnitude == null ? "not known" : `${o.about ? "about " : ""}${o.magnitude.toFixed(1)}`, "Magnitude: smaller is brighter"),
        cell(o.alt_deg == null ? "" : `${o.alt_deg.toFixed(0)}°`, "Degrees above the horizon"), cell(o.alt_deg == null ? "" : o.rising ? "rising" : "sinking"), no);
      row.append(label);
      return row;
    }));
  }
  for (const radio of list.querySelectorAll("input")) { radio.checked = radio.value === chosen; radio.disabled = active; }
  const row = objects.find(o => o.name === chosen);
  show("object-title", listed ? (objects.length ? "Found" : "Nothing found. Try a number like M42, a name like Vega or a type like galaxy.")
    : !objects.length ? "" : seen.length === objects.length ? `Well placed now: ${seen.length}` : `Well placed now: ${seen.length} of ${objects.length}`);
  const no = why || (!row ? "Choose an object from the list." : row.why);
  toggle("object-go", !active);
  enable("object-go", no);
  $("object-go").classList.toggle("primary", !no && !(c.centred && c.name === chosen));
  toggle("object-stop", active);
  toggle("object-photos", c.state === "done" && ($("panel-camera").hidden || $("body-devices").hidden));
  enable("object-photos", up ? status.reasons.shoot : NO_LINK);
  $("object-photos").classList.toggle("primary", c.centred && c.name === chosen);
  show("object-why", active ? "" : no || objectError);
  if (!no && objectError) show("object-why", objectError);
  const now = c.points.at(-1);
  const off = c.off_deg == null ? "" : `${c.off_deg < 0.01 ? "less than 0.01" : c.off_deg.toFixed(2)}°`;
  show("object-text", [
    active ? `Going to ${c.name}. ${now ? `Photo ${now.n} of at most 3: ${STATES[now.state]}.` : "Starting."}`
      : c.state === "done" && c.off_deg == null ? c.message
      : c.state === "done" ? `${c.name} is ${off} from the middle of the photo (the full Moon is 0.5° wide). `
        + (c.centred ? "" : "That is as close as three tries came. Press Go there to try again.")
      : c.state === "failed" ? `Did not reach ${c.name}: ${c.message}`
      : c.state === "cancelled" ? `Stopped on the way to ${c.name}.${c.message === "Stopped." ? "" : ` ${c.message}`}` : "",
    c.settings_error].filter(Boolean).join(" "));
  shots($("tries"), c.points.map(p => ({ id: p.photo,
    text: p.off_deg == null ? `${p.n} ${STATES[p.state]}` : `${p.n}: ${p.off_deg.toFixed(2)}° off` })));
  const lens = status.camera.lens;
  const f = status.following, follows = f.state === "running";
  $("follow").textContent = follows ? (status.queue.state === "running" ? "Stop following and the queue" : "Stop following") : "Follow the sky";
  enable("follow", !up ? NO_LINK : follows ? "" : status.reasons.follow);
  show("follow-text", follows ? `Following ${f.name || "the sky"}. Arrows are off until you stop it. If the computer dies, switch the mount off.`
    : f.state === "failed" ? `Following stopped: ${f.message}` : followError || (up ? status.reasons.follow : ""));
  const trails = follows ? "The mount follows the sky. The picture still turns slowly around its middle"
      + (f.sharp_s ? `, so the corners stay sharp up to about ${sharp(f.sharp_s)} s.` : ".")
    : "The mount does not follow the sky now, so the object drifts away and long exposures show stars as trails. "
    + (lens?.sharp_s ? `At ${lens.focal_mm} mm and f/${lens.fnumber} (last photo) stars stay points up to about ${sharp(lens.sharp_s)} s.`
      : "After the first photo the longest exposure without trails is shown here.");
  show("trails", trails);
  show("photo-trails", f.state === "failed" ? `Following stopped: ${f.message} ${trails}` : trails);
}

const sharp = s => s >= 2 ? Math.floor(s) : s.toFixed(1);
const seconds = v => { const [a, b = 1] = v.split("/").map(Number); return a / b; };

let asked = 0;
async function listObjects() {
  if (document.hidden || $("panel-object").hidden || $("body-targets").hidden || !online()) return;
  const text = $("object-search").value.trim(), mine = ++asked;
  try {
    const reply = await fetch(`/api/objects?q=${encodeURIComponent(text)}`);
    const data = await reply.json();
    if (mine !== asked) return;                        // a newer question is under way
    objects = reply.ok ? data.objects : [];
    listed = text;
  } catch { if (mine === asked) objects = []; }
  if (!objects.some(o => o.name === chosen)) chosen = objects.length === 1 ? objects[0].name : "";
  render();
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
  show("photo-why", active ? photoError : why || photoError);
  toggle("photo-stop", active && status.queue.state !== "running");     // the queue has its own Stop and Skip
  $("photo-stop").disabled = !up;
  const progress = q.count ? `${q.taken} of ${q.count} photos taken` : `${q.taken} ${q.taken === 1 ? "photo" : "photos"} taken`;
  show("photo-text", [
    q.state === "idle" ? `Photos are saved in ${q.folder}.`
      : active ? `${progress}.`
      : q.state === "done" ? `${progress}, saved in ${q.folder}.`
      : q.state === "cancelled" ? `Stopped. ${progress}.` : `${q.message} ${progress}.`,
    q.noise_photo ? "Each photo takes twice as long as it should: switch off Long Exposure NR in the camera's menu, and you get nearly twice the light." : "",
    q.settings_error].filter(Boolean).join(" "));
  const s = status.stack;
  show("stack-text", stackText(s));
  shots($("stack"), s.photo == null ? [] : [{ id: STACK, src: s.photo, text: s.state === "done" ? "Stack" : "Stack so far" }]);
  shots($("photos"), taken().map(p => ({ id: p.id, out: p.state === "left_out",
    text: p.state === "left_out" ? `${files(p)}: left out. ${p.reason}` : [files(p), PHOTO[p.state]].filter(Boolean).join(": ") })));
}

// ---- the queue ----------------------------------------------------------------------------------

let queueError = "", addError = "", added = "", listSaid = "", listFailed = false, ownSaid = "", addingList = false;
const exposure = t => t.shutter ? WORDS.shutter(t.shutter)
  : status.camera.settings.shutter ? `${WORDS.shutter(status.camera.settings.shutter)} (as the camera is set)` : "exposure as the camera is set";
const TARGET = { waiting: "waiting", moving: "going there", photos: "taking photos", done: "done", failed: "not done", skipped: "skipped" };
const minutes = m => {
  const all = Math.round(m);
  return all < 60 ? `${+m.toFixed(1)} min` : `${Math.floor(all / 60)} h${all % 60 ? ` ${all % 60} min` : ""}`;
};
const clock = s => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

function renderQueue(q, camera, why, up) {
  const active = q.state === "running", all = q.targets;
  const waiting = all.filter(t => t.state === "waiting"), now = all.find(t => ["moving", "photos"].includes(t.state));
  const ended = all.length - waiting.length - (now ? 1 : 0);
  show("tab-queue", all.length - ended ? `Queue (${all.length - ended})` : "Queue");

  const left = [...waiting, now].filter(Boolean).reduce((sum, t) => sum + t.minutes - t.spent_s / 60, 0);
  const total = left > 0 ? `${minutes(Math.max(left, 0.1))} of photos to go.` : "";
  show("queue-text", !all.length ? "The queue is empty. Choose an object, set the minutes and add it."
    : active ? [q.waits_for_page ? "Waiting for a page before the mount moves." : now ? `${now.name}: ${now.state === "photos" && status.following.state === "running" ? "following it, " : ""}${TARGET[now.state]}.` : "Next target.", total].join(" ")
    : [q.state === "done" ? `The queue has ended: ${q.message}.`
      : q.state === "cancelled" ? "The queue was stopped. Start goes on from there."
      : q.state === "failed" ? `The queue stopped: ${q.message}` : "", total].filter(Boolean).join(" "));

  const list = $("queue");
  while (list.children.length > all.length) list.lastChild.remove();
  all.forEach((t, i) => {
    let li = list.children[i];
    if (!li || li.dataset.id !== String(t.id)) {
      const fresh = queueRow(t);
      if (li) li.replaceWith(fresh); else list.append(fresh);
      li = fresh;
    }
    const put = (part, text) => { const el = li.querySelector(part); if (el.textContent !== text) el.textContent = text; };
    const busy = t === now, over = !busy && t.state !== "waiting", place = waiting.indexOf(t);
    li.className = busy ? "now" : t.state === "failed" ? "ended missed" : over ? "ended" : "";
    put(".n", `${i + 1}`);
    put(".what", `${t.name} \u00b7 ${minutes(t.minutes)}`);
    put(".how", [exposure(t), TARGET[t.state],
      t.taken || t.spent_s ? `${clock(t.spent_s)} of ${clock(Math.round(t.minutes * 60))}, ${t.taken} ${t.taken === 1 ? "photo" : "photos"}` : "",
      t.reason].filter(Boolean).join(" \u00b7 "));
    const bar = li.querySelector("progress");
    bar.hidden = !t.spent_s;
    bar.value = t.spent_s / (t.minutes * 60);
    const button = (action, visible, can) => { const b = li.querySelector(`[data-do=${action}]`); b.hidden = !visible; b.disabled = !up || !can; };
    button("up", t.state === "waiting", place > 0);
    button("down", t.state === "waiting", place < waiting.length - 1);
    button("again", over, true);
    button("remove", !busy, true);
  });

  toggle("queue-start", !active);
  enable("queue-start", why);
  show("queue-start", waiting.some(t => t.spent_s) ? "Continue queue" : "Start queue");
  toggle("queue-rules", !all.length);
  toggle("queue-skip", active);
  $("queue-skip").disabled = !up || !now;
  toggle("queue-stop", active);
  $("queue-stop").disabled = !up;
  toggle("queue-clear", ended > 0);
  $("queue-clear").disabled = !up;
  show("queue-why", [active || !all.length ? "" : why, queueError].filter(Boolean).join(" "));

  for (const select of [$("queue-shutter"), $("list-shutter")]) {
    const values = camera.choices.shutter || [], had = select.value;
    fill(select, ["", ...values], v => v ? WORDS.shutter(v) : "As the camera is set");
    select.value = values.includes(had) ? had : "";
  }
  for (const id of ["list-open", "list-add", "own-open", "own-save"]) enable(id, up ? "" : NO_LINK);
  toggle("list-open", $("list-form").hidden);
  toggle("own-open", $("own-form").hidden);
  show("list-why", listSaid);
  $("list-why").className = listFailed ? "problem" : "why";
  show("own-why", ownSaid);
  const no = !up ? NO_LINK : !objects.some(o => o.name === chosen) ? "Choose an object from the list." : "";
  enable("queue-add", no);
  show("queue-add-why", addError || added);
}

function queueRow(t) {
  const li = document.createElement("li"), row = document.createElement("div"), text = document.createElement("div");
  li.dataset.id = t.id;
  const part = (tag, name) => { const el = document.createElement(tag); el.className = name; return el; };
  text.append(part("div", "what"), part("div", "how"));
  row.className = "row";
  for (const [action, label, title] of [["up", "\u2191", "Earlier"], ["down", "\u2193", "Later"], ["again", "Again", "Shoot again"], ["remove", "\u00d7", "Remove"]]) {
    const b = document.createElement("button");
    b.dataset.do = action;
    b.textContent = label;
    b.title = title;
    b.setAttribute("aria-label", `${title}: ${t.name}`);
    b.onclick = () => queue(`row/${action}`, { id: t.id });
    row.append(b);
  }
  const bar = document.createElement("progress");
  bar.max = 1;
  bar.setAttribute("aria-label", `Time on ${t.name}`);
  li.append(part("span", "n"), text, row, bar);
  return li;
}

async function queue(action, body) {
  if (!online()) return;
  queueError = listSaid = addError = added = "";
  if (action === "start") pinned = null;
  try { await post(`/api/queue/${action}`, body); } catch (e) { queueError = e.message; }
  render();
}

const files = p => p.raw ? `${p.name} + RAW` : p.name;
const PHOTO = { "": "", waiting: "waiting for the stack", working: "being added", used: "used" };

function stackText(s) {
  if (s.state === "idle") return "";
  if (s.state === "failed") return s.files.length ? `The stack stopped: ${s.message} ${s.files.join(" and ")}, beside the photos.`
    : `No stack: ${s.message} The photos are saved.`;
  const used = `${s.used} of ${s.done} ${s.done === 1 ? "photo" : "photos"} used`;
  const from = s.raw ? " from RAW" : "";
  return [s.state === "done" ? `Stack${from} finished: ${used}.`
      : s.state === "finishing" ? `Finishing the stack${from}: ${used}.`
      : s.done ? `Stacking${from}: ${used} so far.` : `The stack${from} starts with the first photo.`,
    s.files.length && s.state === "done" ? `Saved beside the photos as ${s.files.join(" and ")}.` : "", s.message].filter(Boolean).join(" ");
}

let earlier = { revision: -1, photos: [] };      // the whole sequence; the status has only its last photos
let reading = false;

function taken() {
  const last = status.sequence.photos, first = last[0]?.n ?? 1;
  return first === 1 ? last : [...earlier.photos.filter(p => p.n < first), ...last];
}

async function readSequence() {
  if (reading || (status.sequence.photos[0]?.n ?? 1) === 1 || earlier.revision === status.stack.revision) return;
  reading = true;
  try {
    earlier = await (await fetch("/api/sequence")).json();
    render();
  } catch { /* the next status asks again */ }
  setTimeout(() => { reading = false; }, 1000);
}

function shots(list, items) {
  const chosen = shownPhoto();
  const key = JSON.stringify([items, chosen]);
  if (list.dataset.shown === key) return;
  list.dataset.shown = key;
  while (list.children.length > items.length) list.lastChild.remove();
  items.forEach((item, i) => {
    let li = list.children[i];
    if (!li || li.dataset.id !== String(item.id)) {
      const fresh = document.createElement("li");
      fresh.dataset.id = item.id;
      if (item.id == null) {
        const blank = document.createElement("div");
        blank.className = "blank";
        fresh.append(blank);
      } else {
        const button = document.createElement("button");
        const img = document.createElement("img");
        img.loading = "lazy";
        img.alt = "";
        button.append(img);
        button.onclick = () => look(item.id);
        fresh.append(button);
      }
      fresh.append(document.createElement("p"));
      if (li) li.replaceWith(fresh); else list.append(fresh);
      li = fresh;
    }
    li.lastChild.textContent = item.text;
    li.classList.toggle("out", !!item.out);
    const button = li.querySelector("button");
    if (button) {
      const src = `/api/photos/${item.src ?? item.id}.jpg`, img = button.firstChild;
      if (img.getAttribute("src") !== src) img.src = src;
      button.setAttribute("aria-label", `Show ${item.text}`);
      button.setAttribute("aria-current", item.id === chosen);
    }
  });
}

// The photo to show instead of live view: the chosen one, or the newest while a run is going.
function shownPhoto() {
  if (pinned != null && (pinned !== STACK || status.stack.photo != null)) return pinned;
  const a = status.alignment, q = status.sequence, c = status.centring;
  if (c.state === "running") return c.points.map(p => p.photo).filter(id => id != null).pop() ?? null;
  if (a.state === "running" || a.state === "waiting") return a.points.map(p => p.photo).filter(id => id != null).pop() ?? null;
  if (q.state === "running") return status.stack.photo != null ? STACK : q.photos.at(-1)?.id ?? null;
  return null;
}

// What the viewer needs to know about a photo: its picture, the one with names, and what it is.
function photo(id) {
  if (id === STACK) return { src: status.stack.photo, labelled: status.stack.labelled, name: `Stack of ${status.stack.used} ${status.stack.used === 1 ? "photo" : "photos"}` };
  const point = status.alignment.points.find(p => p.photo === id);
  if (point) return { src: id, labelled: point.labelled, name: `Alignment photo, point ${point.n}` };
  if (id === status.alignment.dust?.photo) return { src: id, name: "Dust check on an alignment photo: spots in yellow, uncertain places (trees or a roof near) in blue with ?" };
  const aim = status.centring.points.find(p => p.photo === id);
  if (aim) return { src: id, labelled: aim.labelled, name: `${status.centring.name}, photo ${aim.n}` };
  const one = taken().find(p => p.id === id);
  if (!one) return { src: id, name: "Earlier photo" };
  return { src: id, labelled: one.labelled, one, name: `Photo ${one.name}${one.state === "left_out" ? `, left out: ${one.reason}` : one.state === "used" ? ", used" : ""}` };
}

// Alignment photos go when the mount is connected again or the site changes, and photos with a new sequence.
function gone(id) {
  if (id == null || id === STACK || id === status.alignment.dust?.photo || [...status.alignment.points, ...status.centring.points].some(p => p.photo === id)) return false;
  const all = taken();
  return all.length === status.sequence.taken && !all.some(p => p.id === id);     // else the list is still being read
}

// The pictures that "Previous" and "Next" go through: those of the same run.
function neighbours(id) {
  for (const run of [status.alignment, status.centring]) {
    const ids = [...run.points.map(p => p.photo), run.dust?.photo].filter(p => p != null);
    if (ids.includes(id)) return ids;
  }
  const ids = taken().map(p => p.id);
  return status.stack.photo != null ? [STACK, ...ids] : ids;
}

function look(id) {
  pinned = id;
  viewError = "";
  for (const [key, how] of drawn) if (how !== true) drawn.delete(key);      // it may work this time
  render();
}

function step(by) {
  if (!online()) return;
  const ids = neighbours(shownPhoto()), at = ids.indexOf(shownPhoto());
  if (at >= 0 && ids[at + by] != null) look(ids[at + by]);
  else if (at < 0 && by < 0 && ids.length) look(ids.at(-1));       // from live view back to the newest
}

// Names are worked out when a photo is first looked at, which can take half a minute. Until then the plain photo is
// shown. One at a time: a browser has few connections, and the computer is busy enough with one.
let namesOn = localStorage.getItem("names") !== "0";
let viewError = "";
const drawn = new Map();           // id of a picture with names: true when ready, or why there is none
let drawing = false;

function drawNames(id) {
  if (drawing || drawn.has(id)) return;
  drawing = true;
  fetch(`/api/photos/${id}.jpg`).then(async reply => {
    if (reply.ok) { await reply.blob(); drawn.set(id, true); }
    else if (reply.status !== 404) drawn.set(id, `No names: ${(await reply.json()).error}`);     // 404: a newer stack is there
  }).catch(() => {}).then(() => setTimeout(() => { drawing = false; render(); }, drawn.has(id) ? 0 : 1000));
}

let inSight;                       // the picture the strip was last moved to
function renderView() {
  if (!status) return;
  const { camera } = status;
  const id = shownPhoto();
  const live = id == null && camera.state === "ready" && !camera.live.error ? liveUrl : null;
  const now = id != null ? photo(id) : null;
  const img = $("view");
  const names = namesOn && now?.labelled != null;
  if (names && online()) drawNames(now.labelled);
  const ready = names && drawn.get(now.labelled);
  let src = now ? `/api/photos/${ready === true ? now.labelled : now.src}.jpg` : live;
  // a growing stack keeps its last names until the new ones are drawn
  if (id === STACK && names && !ready && img.dataset.named === STACK) src = img.getAttribute("src");
  else img.dataset.named = ready === true ? id : "";
  if (!src) img.removeAttribute("src");
  else if (img.getAttribute("src") !== src) img.src = src;
  img.alt = now ? now.name : "Live view";
  toggle("view", !!src);
  toggle("view-empty", !src);
  if (id !== inSight) { inSight = id; document.querySelector(".strip [aria-current=true]")?.scrollIntoView({ block: "nearest", inline: "nearest" }); }
  toggle("back-live", pinned != null);
  const ids = now ? neighbours(id) : [], at = ids.indexOf(id), up = online(), one = now?.one;
  for (const [button, to] of [["view-previous", at - 1], ["view-next", at + 1]]) {
    toggle(button, ids.length > 1 && at >= 0);
    $(button).disabled = !up || ids[to] == null;
  }
  toggle("view-use", !!one && !["idle", "failed"].includes(status.stack.state));
  enable("view-use", !up ? NO_LINK : one && !["used", "left_out"].includes(one.state) ? "The stack has not looked at this photo yet."
    : one && !one.usable ? `This photo cannot be used: ${one.reason}` : "");
  show("view-use", one?.state === "left_out" ? "Use photo" : "Leave out");
  toggle("names", now?.labelled != null);
  $("names").disabled = !up;
  show("names", namesOn ? "Hide names" : "Show names");
  show("view-why", viewError || (typeof ready === "string" ? ready : ""));
  show("view-caption", now ? now.name + (names && !ready ? " (working out the names)" : "")
    : !live ? "" : !online() ? "Last live picture, not current" : camera.live.paused ? "Live view, paused during the photo" : "Live view");
  show("view-empty-text", camera.state === "connecting" ? "Connecting the camera."
    : camera.state !== "ready" ? `The camera is ${DEVICE[camera.state]}, so there is no picture.`
    : camera.live.error || "Waiting for the first live picture.");
}

// ---- actions ----------------------------------------------------------------------------------------

let alignError = "";
let photoError = "";

const connectDevice = device => post("/api/connect", { device }).catch(e => { localError = e.message; render(); });
$("mount-connect").onclick = () => connectDevice("mount");
$("level-ok").onclick = () => tell("/api/mount/confirm-level");
$("camera-connect").onclick = () => connectDevice("camera");
$("connect-both").onclick = () => { connectDevice("mount"); connectDevice("camera"); };
const tell = path => { guideError = ""; return post(path).catch(e => { guideError = e.message; render(); }); };
$("setup-start").onclick = () => tell("/api/setup/start");
$("calibrate").onclick = () => tell("/api/mount/calibrate");
$("calibrate-stop").onclick = stop;
$("camera-on").onclick = () => tell("/api/mount/confirm-camera");
$("back-live").onclick = () => look(null);
$("view").onclick = event => {                    // twice as large, with the place that was clicked in the middle
  const img = event.target, box = img.parentElement;
  const x = event.offsetX / img.clientWidth, y = event.offsetY / img.clientHeight;
  img.title = box.classList.toggle("large") ? "Click to make smaller" : "Click to enlarge";
  box.scrollTo(img.clientWidth * x - box.clientWidth / 2, img.clientHeight * y - box.clientHeight / 2);
};
$("view-previous").onclick = () => step(-1);
$("view-next").onclick = () => step(1);
$("names").onclick = () => {
  if (!online()) return;
  namesOn = !namesOn;
  localStorage.setItem("names", namesOn ? "1" : "0");
  render();
};
$("view-use").onclick = async () => {
  if (!online()) return;
  const { one } = photo(shownPhoto());
  if (!one) return;
  viewError = "";
  try { await post("/api/stack/choose", { n: one.n, use: one.state === "left_out" }); } catch (e) { viewError = e.message; }
  render();
};
// The arrow keys belong to one part of the page, the one with the bright frame: the mount only after its arrows were
// clicked, the tabs and fields while they have the focus, and otherwise the pictures.
const FIELDS = "input, select, textarea, summary, [role=tab]";
const padHasKeys = () => pad.contains(document.activeElement);
function markKeys() {
  const field = document.activeElement?.closest?.(FIELDS);
  pad.classList.toggle("keys", padHasKeys());
  $("viewer").classList.toggle("keys", !padHasKeys() && !field);
  show("keys-now", padHasKeys() ? "The arrow keys move the mount now. Click the picture to end that."
    : "The arrow keys switch pictures. Click an arrow here, and they move the mount.");
}
document.addEventListener("focusin", markKeys);
document.addEventListener("focusout", () => setTimeout(markKeys));
$("viewer").addEventListener("pointerdown", event => { if (!event.target.closest("button")) $("viewer").focus({ preventScroll: true }); });
markKeys();
addEventListener("keydown", event => {
  const letter = { p: -1, n: 1 }[event.key.toLowerCase()], by = letter ?? { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (!by || event.ctrlKey || event.altKey || event.metaKey || event.defaultPrevented || event.target.closest?.(FIELDS)) return;
  if (!letter && (padHasKeys() || hold || event.repeat)) return;     // a key still held for the mount does not turn pages
  event.preventDefault();
  step(by);
});
$("take-over").onclick = connect;

async function align(action) {
  pinned = null;
  alignError = "";
  try { await post(`/api/align/${action}`); } catch (e) { alignError = e.message; }
  render();
}
const keep = async (name, value) => {
  defaultError = "";
  try { await post("/api/defaults", { [name]: value }); } catch (e) { defaultError = e.message; }
  document.activeElement?.blur();
  render();
};
$("default-photos").onchange = e => keep("photos", Number(e.target.value));
$("align-low").onchange = e => e.target.validity.badInput ? render() : keep("lowest_deg", e.target.value === "" ? null : Number(e.target.value));
$("default-stands").onchange = e => keep("stands", e.target.value);
$("default-points").onchange = e => keep("camera_points", e.target.value);
const toward = async az_deg => {
  towardError = "";
  try { await post("/api/align/toward", { az_deg }); } catch (e) { towardError = e.message; }
  document.activeElement?.blur();
  render();
};
$("toward-set").onclick = () => status?.mount.az_deg != null && toward(status.mount.az_deg);
$("toward-az").onchange = e => e.target.validity.badInput ? render() : toward(e.target.value === "" ? null : Number(e.target.value));
$("toward-clear").onclick = () => toward(null);
$("south-set").onclick = () => align("south");
$("align-start").onclick = () => align("start");
$("align-retry").onclick = () => align("retry");
$("align-skip").onclick = () => align("skip");
$("align-stop").onclick = () => align("cancel");

$("site-change").onclick = () => {
  if (!online()) return;
  const { site } = status.place;
  if (site) { $("site-lat").value = site.lat_deg; $("site-lon").value = site.lon_deg; $("site-height").value = site.height_m; }
  toggle("site-form", true);
  render();
  $("site-lat").focus();
};
function siteError(text) { show("site-error", text); toggle("site-error", !!text); }
$("site-here").onclick = () => {
  if (!navigator.geolocation) return siteError("This browser cannot tell the location. Type it in.");
  siteError("");
  show("site-here", "Looking");
  $("site-here").disabled = true;
  const done = text => { show("site-here", "Use this computer's location"); $("site-here").disabled = false; siteError(text); };
  navigator.geolocation.getCurrentPosition(({ coords }) => {
    $("site-lat").value = coords.latitude.toFixed(4);
    $("site-lon").value = coords.longitude.toFixed(4);
    if (coords.altitude != null) $("site-height").value = Math.round(coords.altitude);
    done("");
  }, () => done("The location was not given. Allow it in the browser, or type it in."), { timeout: 20000, maximumAge: 600000 });
};
$("site-cancel").onclick = () => { toggle("site-form", false); siteError(""); render(); };
$("site-form").onsubmit = async event => {
  event.preventDefault();
  try {
    await post("/api/site", { lat_deg: $("site-lat").valueAsNumber, lon_deg: $("site-lon").valueAsNumber,
      height_m: $("site-height").valueAsNumber });
    toggle("site-form", false);
    siteError("");
  } catch (e) { siteError(e.message); }
  render();
};
$("time-ok").onclick = () => post("/api/time/confirm").then(() => siteError(""), e => siteError(e.message));

let typing;
$("object-search").oninput = () => { clearTimeout(typing); typing = setTimeout(listObjects, 300); };
setInterval(() => { if (status?.centring.state !== "running") listObjects(); }, 30000);   // heights change slowly
$("object-go").onclick = async () => {
  pinned = null;
  objectError = "";
  try { await post("/api/object/start", { name: chosen }); } catch (e) { objectError = e.message; }
  render();
};
$("object-stop").onclick = stop;
$("follow").onclick = async () => {
  followError = "";
  try { await post(`/api/follow/${status.following.state === "running" ? "stop" : "start"}`); }
  catch (e) { followError = e.message; }
  render();
};
$("object-photos").onclick = () => {
  if (!online()) return;
  if ($("body-devices").hidden) setSide("devices", true);
  openTab("camera");
  const longest = status.camera.lens?.sharp_s;
  const fits = [...$("photo-shutter").options].map(o => o.value).filter(v => /^[\d./]+$/.test(v) && seconds(v) <= longest);
  if (fits.length) $("photo-shutter").value = fits.reduce((a, b) => seconds(a) > seconds(b) ? a : b);
  $("photo-start").focus();
};

$("queue-form").onsubmit = async event => {
  event.preventDefault();
  if (!online()) return;
  const name = chosen, time = $("queue-minutes").valueAsNumber;
  addError = added = "";
  try {
    await post("/api/queue/add", { name, minutes: time, shutter: $("queue-shutter").value || null });
    added = `${name} added for ${minutes(time)}.`;
  } catch (e) { addError = e.message; }
  render();
};
$("list-open").onclick = () => { if (!online()) return; listSaid = ""; toggle("list-form", true); $("list-text").focus(); render(); };
$("list-close").onclick = () => { listSaid = ""; listFailed = false; toggle("list-form", false); if (status) render(); };
$("list-form").onsubmit = async event => {
  event.preventDefault();
  if (!online() || addingList) return;                 // a second press would add them twice
  addingList = true;
  listFailed = false;
  try {
    const { added: n } = await post("/api/queue/list", { text: $("list-text").value, minutes: $("list-minutes").valueAsNumber,
      shutter: $("list-shutter").value || null });
    listSaid = `${n} ${n === 1 ? "target" : "targets"} added.`;
    $("list-text").value = "";                         // else a second press adds them all again
    toggle("list-form", false);
  } catch (e) { listSaid = e.message; listFailed = true; } finally { addingList = false; }
  render();
  if (listFailed) $("list-why").scrollIntoView({ block: "nearest" });
};
$("own-open").onclick = async () => {
  if (!online()) return;
  ownSaid = "";
  try {
    const reply = await fetch("/api/objects/own"), data = await reply.json();
    if (!reply.ok) throw new Error(data.error);
    $("own-text").value = data.text;
    toggle("own-form", true);
    $("own-text").focus();
  } catch (e) { ownSaid = e.message; }
  render();
};
$("own-close").onclick = () => { ownSaid = ""; toggle("own-form", false); if (status) render(); };
$("own-form").onsubmit = async event => {
  event.preventDefault();
  if (!online()) return;
  try {
    const { objects: n } = await post("/api/objects/own", { text: $("own-text").value });
    ownSaid = n ? `${n} ${n === 1 ? "object" : "objects"} saved. Search for ${n === 1 ? "it" : "them"} by name.` : "Your own objects are empty now.";
    toggle("own-form", false);
    listObjects();
  } catch (e) { ownSaid = e.message; }
  render();
};
for (const action of ["skip", "stop", "clear", "start"]) $(`queue-${action}`).onclick = () => queue(action);
$("queue-find").onclick = () => { openTab("object"); $("object-search").focus(); };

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
  if (!online()) return;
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

const SIDES = { devices: ["setup", "mount", "camera"], targets: ["object", "queue"] };
const sideOf = name => Object.keys(SIDES).find(s => SIDES[s].includes(name));
function openTab(name) {
  const side = sideOf(name);
  if (name === "camera" && status?.alignment.points.some(p => p.photo === pinned)) pinned = null;    // not an old alignment photo
  if (side === "devices" && name !== "mount") leavePad();
  for (const t of SIDES[side]) {
    $(`tab-${t}`).setAttribute("aria-selected", t === name);
    $(`tab-${t}`).tabIndex = t === name ? 0 : -1;
    toggle(`panel-${t}`, t === name);
  }
  localStorage.setItem(`tab-${side}`, name);
  if (name === "object") listObjects();
  if (status) setTimeout(render);
}
// An arrow that goes out of sight is let go, and the keys no longer belong to it.
function leavePad() {
  release();
  if (padHasKeys()) document.activeElement.blur();
}
// The page turns to a tab by itself, but never away from something the person is using.
function offerTab(name) {
  const at = document.activeElement;
  if (hold || $(`side-${sideOf(name)}`).contains(at) && at.closest("input, select, textarea, #pad")) return;
  openTab(name);
}
for (const [side, tabs] of Object.entries(SIDES)) {
  tabs.forEach((t, i) => {
    $(`tab-${t}`).onclick = () => openTab(t);
    $(`tab-${t}`).onkeydown = event => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      const next = tabs[(i + step + tabs.length) % tabs.length];
      openTab(next);
      $(`tab-${next}`).focus();
    };
  });
  const last = localStorage.getItem(`tab-${side}`);
  openTab(tabs.includes(last) ? last : tabs[0]);
}

// ---- both sides can be hidden and stay as they were left; STOP and the status are in neither ----

const SIDE = { devices: { title: "the controls", key: "m", signs: "\u00ab\u00bb" }, targets: { title: "the targets", key: "t", signs: "\u00bb\u00ab" } };
const sideOn = side => !$(`side-${side}`).classList.contains("folded");
function setSide(side, on) {
  if (!on && side === "devices") leavePad();
  $(`side-${side}`).classList.toggle("folded", !on);
  document.body.classList.toggle(`no-${side}`, !on);
  toggle(`body-${side}`, on);
  const b = $(`fold-${side}`), { title, key, signs } = SIDE[side];
  b.textContent = signs[on ? 0 : 1];
  b.title = `${on ? "Hide" : "Show"} ${title} (${key.toUpperCase()})`;
  b.setAttribute("aria-label", b.title);
  b.setAttribute("aria-expanded", on);
  localStorage.setItem(`side-${side}`, on ? "1" : "0");
  if (side === "targets" && on) listObjects();
  if (status) setTimeout(render);
}
for (const side in SIDE) {
  $(`fold-${side}`).onclick = () => setSide(side, !sideOn(side));
  setSide(side, localStorage.getItem(`side-${side}`) !== "0");
}
addEventListener("keydown", event => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.repeat || event.target.closest?.("input, select, textarea")) return;
  const side = Object.keys(SIDE).find(s => SIDE[s].key === event.key.toLowerCase());
  if (side) setSide(side, !sideOn(side));
});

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
