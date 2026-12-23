"use strict";

const $ = (id) => document.getElementById(id);
const sources = ["camera", "wifi"];
const localDashboard = document.body.dataset.localDashboard === "1";
$("token-field").hidden = localDashboard;
const words = {
  ready: "S\u1eb5n s\u00e0ng", running: "\u0110ang theo d\u00f5i", stopped: "\u0110\u00e3 k\u1ebft th\u00fac",
  waiting: "Ch\u1edd b\u1eaft \u0111\u1ea7u", live: "\u0110ang nh\u1eadn t\u1ecda \u0111\u1ed9",
  sample: "\u0110ang ph\u00e1t l\u1ea1i", missing: "Ch\u01b0a c\u00f3 t\u1ecda \u0111\u1ed9 m\u1edbi",
  model_missing: "Ch\u01b0a c\u00f3 m\u00f4 h\u00ecnh Wi-Fi", waiting_csi: "Ch\u01b0a \u0111\u1ee7 CSI hai board",
  model_error: "L\u1ed7i m\u00f4 h\u00ecnh Wi-Fi", poll_error: "Kh\u00f4ng \u0111\u1ecdc \u0111\u01b0\u1ee3c API camera",
  access_denied: "Camera t\u1eeb ch\u1ed1i truy c\u1eadp",
  experimental: "M\u00f4 h\u00ecnh th\u1eed LoFi, ch\u01b0a hi\u1ec7u ch\u1ec9nh",
  disabled: "Ch\u01b0a c\u1ea5u h\u00ecnh camera", offline: "Worker kh\u00f4ng ho\u1ea1t \u0111\u1ed9ng",
  auth: "C\u1ea7n API token", rejected: "Token kh\u00f4ng h\u1ee3p l\u1ec7",
  failed: "Kh\u00f4ng \u0111\u1ecdc \u0111\u01b0\u1ee3c d\u1eef li\u1ec7u", command_failed: "Kh\u00f4ng g\u1eedi \u0111\u01b0\u1ee3c l\u1ec7nh CSI",
};
let mode = "demo", active = null, demo = null, elapsed = 0, geometry;
let csi = false, pending = false, connected = false, liveData = null;
const CAMERA_BUFFER_MS = 350;
const CAMERA_MAX_GAP_MS = 250;
const CAMERA_MAX_AGE_MS = 5000;
let cameraClock = null;
const WIFI_BUFFER_MS = 350;
const WIFI_HOLD_MS = 800;
const WIFI_MAX_SPEED = 0.8;
const WIFI_MAX_LEAD_MS = 200;
let wifiDisplay = null;
const wifiHolding = "Gi\u1eef \u0111i\u1ec3m cu\u1ed1i (thi\u1ebfu CSI)";

function grid(width, height) {
  const svg = $("map-grid");
  svg.replaceChildren();
  const scale = Math.min(450 / width, 300 / height);
  const left = (520 - scale * width) / 2, top = 28;
  geometry = {width, height, scale, left, top};
  $("room-size").textContent = `${width} \u00d7 ${height} m`;
  function shape(tag, attrs, text) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text !== undefined) node.textContent = text;
    svg.append(node);
  }
  shape("rect", {x: left, y: top, width: scale * width, height: scale * height, rx: 5, fill: "#fbfcff", stroke: "#aab8ce"});
  for (const x of [...Array.from({length: Math.ceil(width)}, (_, i) => i), width]) {
    const px = left + x * scale;
    if (x > 0 && x < width) shape("line", {x1: px, x2: px, y1: top, y2: top + height * scale, stroke: "#dfe5ef"});
    shape("text", {x: px, y: top + height * scale + 20, "text-anchor": "middle"}, `${x} m`);
  }
  for (const y of [...Array.from({length: Math.ceil(height)}, (_, i) => i), height]) {
    const py = top + y * scale;
    if (y > 0 && y < height) shape("line", {x1: left, x2: left + width * scale, y1: py, y2: py, stroke: "#dfe5ef"});
    shape("text", {x: left - 9, y: py + 4, "text-anchor": "end"}, `${y} m`);
  }
}

function show(source, xy, status, held = false) {
  const dot = $(`${source}-dot`);
  const state = $(`${source}-status`);
  const output = $(`${source}-xy`);
  const value = xy ? `X ${xy[0].toFixed(2)} / Y ${xy[1].toFixed(2)} m` : "\u2013 / \u2013";
  if (state.textContent !== status) state.textContent = status;
  if (output.textContent !== value) output.textContent = value;
  dot.setAttribute("visibility", xy ? "visible" : "hidden");
  dot.setAttribute("opacity", held ? "0.45" : "1");
  if (xy) dot.setAttribute("transform", `translate(${geometry.left + xy[0] * geometry.scale},${geometry.top + xy[1] * geometry.scale})`);
}

function controls(state = csi ? words.running : words.ready) {
  $("run-state").textContent = state;
  $("start").disabled = pending || !connected || csi;
  $("stop").disabled = pending || !connected || !csi;
  $("seek").disabled = mode !== "demo" || !demo;
}

function stop(state = words.stopped) {
  if (active) {
    active.abort();
    cancelAnimationFrame(active.frame);
    clearTimeout(active.timer);
  }
  active = null;
  connected = csi = pending = false;
  liveData = null;
  cameraClock = null;
  wifiDisplay = null;
  controls(state);
  for (const source of sources) show(source, null, state);
}

function updateCameraPreview() {
  const panel = $("camera-preview"), player = $("camera-player");
  const message = $("camera-player-message"), link = $("camera-player-link");
  const session = $("session"), url = panel.dataset.playerUrl;
  panel.hidden = mode !== "live";
  const liveSession = (session.value.trim() || session.placeholder) === session.placeholder;
  const show = !panel.hidden && liveSession && Boolean(url);
  link.hidden = player.hidden = !show;
  message.hidden = show || panel.hidden;
  if (!show) {
    player.replaceChildren();
    message.textContent = liveSession ? "Ch\u01b0a c\u1ea5u h\u00ecnh video cam1. T\u1ecda \u0111\u1ed9 v\u1eabn hi\u1ec3n th\u1ecb b\u00ean d\u01b0\u1edbi."
      : "Video cam1 ch\u1ec9 d\u00e0nh cho phi\u00ean Live hi\u1ec7n t\u1ea1i.";
    return;
  }
  if (player.firstElementChild) return;
  const frame = document.createElement("iframe");
  frame.title = "Video cam1";
  frame.referrerPolicy = "no-referrer";
  frame.allow = "autoplay; fullscreen";
  frame.allowFullscreen = true;
  frame.src = link.href = url;
  player.append(frame);
}

function setMode(next) {
  stop(words.ready);
  mode = next;
  elapsed = 0;
  for (const source of sources) show(source, null, words.waiting);
  $("live-config").hidden = mode === "demo";
  updateCameraPreview();
  $("timeline").hidden = mode === "live";
  $("demo-mode").setAttribute("aria-pressed", mode === "demo");
  $("live-mode").setAttribute("aria-pressed", mode === "live");
  $("seek").value = "0";
  $("clock").textContent = "0.0 s";
  grid(...(mode === "demo" ? [1.8, 4.8] : [4, 4]));
  controls(words.ready);
  connect();
}

async function json(url, signal, token, method = "GET") {
  const options = {signal, cache: "no-store", method};
  if (token) options.headers = {Authorization: `Bearer ${token}`};
  else if (localDashboard) options.headers = {"X-Tracking-Local": "1"};
  const response = await fetch(url, options);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function demoBounds() {
  const end = (demo.frames.length - 1) / demo.rate_hz;
  const shift = csi ? Number($("offset").value) : 0;
  return {end, shift, first: Math.min(0, -shift), last: Math.max(end, end - shift)};
}

function renderDemo(seconds, {end, shift, first, last} = demoBounds()) {
  function at(s, col) {
    const tick = Math.max(0, Math.min(end, s)) * demo.rate_hz;
    const index = Math.floor(tick + 1e-8);
    const frame = demo.frames[index], next = demo.frames[index + 1] || frame;
    const fraction = Math.max(0, Math.min(1, tick - index));
    return frame.slice(col, col + 2).map((v, i) => v + (next[col + i] - v) * fraction);
  }
  show("camera", at(seconds, 0), words.sample);
  const target = seconds + shift;
  const point = csi && target >= -1e-8 && target <= end + 1e-8 ? at(target, 2) : null;
  show("wifi", point, point ? words.sample : csi ? words.missing : words.stopped);
  $("seek").min = first;
  $("seek").max = last;
  $("seek").value = seconds;
  $("clock").textContent = `${seconds.toFixed(1)} s`;
}

function play(run) {
  let last = performance.now();
  function tick(now) {
    if (active !== run) return;
    const bounds = demoBounds();
    elapsed = elapsed >= bounds.last ? bounds.first : Math.min(bounds.last,
        Math.max(bounds.first, elapsed + Math.max(0, now - last) / 1000));
    last = now;
    renderDemo(elapsed, bounds);
    run.frame = requestAnimationFrame(tick);
  }
  renderDemo(elapsed);
  run.frame = requestAnimationFrame(tick);
}

function cameraPoint(rows, target) {
  const next = rows.findIndex(row => row.at > target);
  const left = rows[next < 0 ? rows.length - 1 : next - 1];
  const right = rows[next];
  if (!left?.xy) return null;
  if (left.at === target || !right) return target - left.at <= 125 ? left.xy : null;
  if (!right.xy || right.at - left.at > CAMERA_MAX_GAP_MS) return null;
  const weight = (target - left.at) / (right.at - left.at);
  return left.xy.map((value, i) => value + weight * (right.xy[i] - value));
}

function renderCamera() {
  if (!liveData) return;
  const {state, cameraHistory} = liveData;
  const now = Date.now();
  const fresh = cameraClock && now - cameraClock.latest <= CAMERA_MAX_AGE_MS;
  const xy = connected && state.detail.camera === "ok" && fresh
    ? cameraPoint(cameraHistory, now - cameraClock.delay) : null;
  show("camera", xy, xy ? words.live : !connected ? words.offline : words[state.detail.camera] || words.missing);
}

function updateCameraClock(previous, rows, now) {
  const latest = rows[rows.length - 1]?.at;
  if (!Number.isFinite(latest) || now - latest > CAMERA_MAX_AGE_MS) return null;
  if (previous?.latest === latest) return previous;
  const delay = Math.max(0, now - latest) + CAMERA_BUFFER_MS;
  if (!previous || latest < previous.latest || now - previous.latest > CAMERA_MAX_AGE_MS) {
    return {latest, delay};
  }
  // Increase the buffer when delivery falls behind; shrink it gradually on recovery.
  return {latest, delay: Math.max(delay, previous.delay - (latest - previous.latest) * .1)};
}

function wifiPoint(rows, target, started) {
  let last;
  const recent = [];
  for (const row of rows) {
    if (row.at < started) continue;
    if (row.at > target) break;
    last = row;
    if (row.xy) recent.push(row);
  }
  const previous = recent[recent.length - 1];
  if (!previous || target - previous.at > WIFI_HOLD_MS) return null;
  const median = points => [0, 1].map(axis => {
    const values = points.map(row => row.xy[axis]).sort((a, b) => a - b);
    return (values[Math.floor((values.length - 1) / 2)] + values[Math.floor(values.length / 2)]) / 2;
  });
  const latest = recent.filter(row => previous.at - row.at <= 900).slice(-5);
  const xy = median(latest);
  const held = !last.xy || target - previous.at > 250;
  if (!held && latest.length >= 3) {
    const older = recent.filter(row => previous.at - row.at >= 400 && previous.at - row.at <= 1300).slice(-5);
    if (older.length >= 3) {
      const past = median(older);
      const dt = (previous.at - older[older.length - 1].at) / 1000;
      const lead = Math.min(WIFI_MAX_LEAD_MS, target - previous.at + 100) / 1000;
      const delta = xy.map((v, i) => (v - past[i]) * lead / dt);
      const scale = Math.min(1, WIFI_MAX_SPEED * lead / (Math.hypot(...delta) || 1));
      return {xy: xy.map((v, i) => v + delta[i] * scale), held};
    }
  }
  return {xy, held};
}

function moveWifi(point, previous, now, started) {
  if (!previous || previous.started !== started) return {xy: point.xy, t: now, started};
  const dt = Math.min(.05, Math.max(0, now - previous.t) / 1000);
  const delta = point.xy.map((v, i) => v - previous.xy[i]);
  const advance = Math.min(1 - Math.exp(-dt / .18), WIFI_MAX_SPEED * dt / (Math.hypot(...delta) || 1));
  return {xy: previous.xy.map((v, i) => v + delta[i] * advance), t: now, started};
}

function renderWifi() {
  if (!liveData) return;
  const {state, wifiHistory} = liveData;
  const now = Date.now();
  const edge = now - WIFI_BUFFER_MS;
  const latest = wifiHistory[wifiHistory.length - 1]?.at ?? edge;
  const target = Math.min(edge + Number($("offset").value) * 1000, Math.max(edge, latest));
  const started = Date.parse(state.tracking.started_at);
  const point = csi && connected && Number.isFinite(started) && state.status !== "model_error"
    ? wifiPoint(wifiHistory, target, started) : null;
  if (!point) {
    if (!csi) wifiDisplay = null;
    show("wifi", null, !connected ? words.offline : !csi ? words.stopped : words[state.status] || words.missing);
    return;
  }
  wifiDisplay = moveWifi(point, wifiDisplay, performance.now(), started);
  show("wifi", wifiDisplay.xy, point.held ? wifiHolding : state.status === "experimental" ? words.experimental : words.live, point.held);
}

function renderLive() {
  renderCamera();
  renderWifi();
}

async function poll(run, session, token) {
  const query = new URLSearchParams({session});
  try {
    const since = new Date(Date.now() - 8000).toISOString();
    const cameraSince = new Date(Date.now() - CAMERA_MAX_AGE_MS - CAMERA_BUFFER_MS).toISOString();
    const [state, history, camera] = await Promise.all([
      json(`/api/status?${query}`, run.signal, token),
      json(`/api/positions?${new URLSearchParams({session, source: "wifi", from: since})}`, run.signal, token),
      json(`/api/positions?${new URLSearchParams({session, source: "cam1", from: cameraSince, limit: 500})}`, run.signal, token),
    ]);
    if (active !== run) return;
    if (!pending) csi = state.tracking.active;
    connected = Date.now() - Date.parse(state.updated_at) < 4000 && state.status !== "stopped";
    const ordered = items => items.map(row => ({at: Date.parse(row.event_at),
      xy: row.valid && [row.x_m, row.y_m].every(Number.isFinite) ? [row.x_m, row.y_m] : null,
    })).filter(row => Number.isFinite(row.at)).sort((a, b) => a.at - b.at);
    const cameraHistory = ordered(camera.items);
    cameraClock = updateCameraClock(cameraClock, cameraHistory, Date.now());
    liveData = {state, wifiHistory: ordered(history.items), cameraHistory};
    renderLive();
    controls();
  } catch (err) {
    if (active !== run) return;
    for (const source of sources) show(source, null, words.failed);
    connected = false;
    controls(words.failed);
    if (err.message === "HTTP 401") { stop(words.rejected); return; }
  }
  if (active === run) run.timer = setTimeout(() => poll(run, session, token), 150);
}

async function connect() {
  const session = $("session").value.trim() || $("session").placeholder;
  const token = $("token").value.trim();
  if (mode === "live" && !localDashboard && !token) { stop(words.auth); return; }
  const run = new AbortController();
  active = run;
  if (mode === "live") {
    run.session = session;
    run.token = token;
    function tickCamera() {
      if (active !== run) return;
      renderLive();
      run.frame = requestAnimationFrame(tickCamera);
    }
    run.frame = requestAnimationFrame(tickCamera);
    poll(run, session, token);
    return;
  }
  try {
    demo = demo || await json("/dashboard/lofi.json", run.signal);
    if (active !== run) return;
    connected = true;
    controls();
    play(run);
  } catch (err) {
    if (active !== run) return;
    stop(words.failed);
  }
}

async function command(action) {
  if (pending || !active || !connected) return;
  if (mode === "demo") {
    csi = action === "start";
    const {first, last} = demoBounds();
    elapsed = csi ? first : Math.max(first, Math.min(last, elapsed));
    renderDemo(elapsed);
    controls();
    return;
  }
  const run = active;
  pending = true;
  controls();
  try {
    const state = await json(`/api/tracking?${new URLSearchParams({session: run.session, action})}`,
                             run.signal, run.token, "POST");
    if (active !== run) return;
    csi = state.active;
    if (liveData) liveData.state.tracking = state;
    renderLive();
  } catch (err) {
    if (active === run) show("wifi", null, words.command_failed);
  } finally {
    if (active === run) { pending = false; controls(); }
  }
}
$("start").addEventListener("click", () => command("start"));
$("stop").addEventListener("click", () => command("stop"));
$("demo-mode").addEventListener("click", () => { if (mode !== "demo") setMode("demo"); });
$("live-mode").addEventListener("click", () => { if (mode !== "live") setMode("live"); });
$("seek").addEventListener("input", (event) => { elapsed = Number(event.target.value); renderDemo(elapsed); });
$("offset").addEventListener("input", () => {
  const offset = Number($("offset").value);
  $("offset-value").textContent = `${offset > 0 ? "+" : ""}${offset.toFixed(1)} s`;
  wifiDisplay = null;
  if (mode === "demo" && demo) {
    const bounds = demoBounds();
    elapsed = Math.max(bounds.first, Math.min(bounds.last, elapsed));
    renderDemo(elapsed, bounds);
  }
  if (mode === "live") renderLive();
});
for (const id of ["session", "token"]) {
  $(id).addEventListener("change", () => {
    if (mode === "live") { updateCameraPreview(); stop(words.ready); connect(); }
  });
}
const compactMap = window.matchMedia("(max-width: 680px)");
function fitMap() {
  $("floor").setAttribute("viewBox", compactMap.matches ? "80 0 360 370" : "0 0 520 370");
}
compactMap.addEventListener("change", fitMap);
fitMap();
setMode(new URLSearchParams(location.search).get("mode") === "live" ? "live" : "demo");
