// SPDX-License-Identifier: GPL-3.0-or-later
// clipgen board: timeline with waveform, beat grid, lyric tapping and cut editing.
// Talks to the board through window.B (state, post, status, selectShot).
{
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = t => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`;
const LANES = { ruler: [0, 16], wave: [16, 84], lyr: [88, 116], shot: [120, 166] };
const H = 168;

const audio = $("tlAudio"), scroll = $("tlscroll"), space = $("tlspace"), cv = $("tlc");
let pps = 0, peaks = { song: null, vocals: null }, beats = [];
let grid = null, gridDirty = false;               // {bpm, first, bpb}
let L = { version: null, lines: [], dirty: false };  // lines: {key, orig, text, start, end}
let selLine = -1, target = 0, holding = false, loopEnd = null, drag = null, taps = [];
let lyricsVersionSeen = null, keyc = 0;
const LAT = () => (+$("tlLat").value || 0) / 1000;

const S = () => window.B && window.B.S;
const dur = () => (S() && S().project.duration) || audio.duration || 0;

// ------------------------------------------------------------------ loading
async function loadPeaks() {
  for (const w of ["song", "vocals"]) {
    try { const d = await (await fetch(`/api/peaks/${w}`)).json(); if (d.peaks) peaks[w] = d; } catch (e) {}
  }
  draw();
}
async function loadLyrics() {
  const d = await (await fetch("/api/lyrics")).json();
  L = { version: d.version, path: d.path, dirty: false,
        lines: d.lines.map(l => ({ key: ++keyc, orig: l.n, text: l.text, start: l.start, end: l.end })) };
  lyricsVersionSeen = d.version;
  target = firstUntimed(); selLine = -1;
  updateButtons(); draw();
}
async function loadBeats() {
  try { const d = await (await fetch("/api/beats")).json(); if (d.beats) beats = d.beats; } catch (e) {}
}
const firstUntimed = () => { const i = L.lines.findIndex(l => l.start == null); return i < 0 ? L.lines.length : i; };

// called by the board after every state refresh
function sync() {
  const st = S(); if (!st) return;
  if (!gridDirty) {
    const g = st.grid;
    grid = g && g.bpm ? { bpm: +g.bpm, first: +g.first_beat || 0, bpb: +g.beats_per_bar || 4 } : grid;
    if (grid) { $("gBpm").value = grid.bpm; $("gFirst").value = grid.first; $("gBpb").value = grid.bpb; }
  }
  if (!L.dirty && st.lyrics_version !== lyricsVersionSeen) loadLyrics();
  if (!pps) fit();
  space.style.width = Math.ceil(dur() * pps) + "px";
  draw();
}

// ------------------------------------------------------------------ geometry
const view0 = () => scroll.scrollLeft / pps;
const X = t => (t - view0()) * pps;
const T = x => view0() + x / pps;
function fit() { const d = dur(); if (d) pps = Math.max(2, (scroll.clientWidth - 4) / d); }
function zoom(f, atX) {
  const x = atX ?? scroll.clientWidth / 2, t = T(x);
  pps = Math.min(400, Math.max((scroll.clientWidth - 4) / Math.max(dur(), 1), pps * f));
  space.style.width = Math.ceil(dur() * pps) + "px";
  scroll.scrollLeft = t * pps - x;
  draw();
}
const period = () => grid ? 60 / grid.bpm : null;
function beatLabel(k) {
  if (!grid || k < 0) return null;
  const bar = Math.floor(k / grid.bpb) + 1, beat = k % grid.bpb + 1;
  return beat === 1 ? `bar ${bar}` : `bar ${bar}.${beat}`;
}
// a cut sits where a shot (or the first part of a split shot) starts
const isCut = s => !s.first && (s.id === s.base || s.id.endsWith("#1"));
// where a cut dragged to time t lands, and how it is written in the shot list
function snap(t, noSnap) {
  const mode = $("snap").value, tol = 12 / pps;
  const sec = { t, at: +t.toFixed(2) };
  if (noSnap || mode === "off") return sec;
  if ((mode === "beat" || mode === "bar") && grid) {
    const p = period(), step = mode === "bar" ? grid.bpb : 1;
    let k = Math.round((t - grid.first) / p / step) * step;
    const tb = grid.first + k * p;
    if (Math.abs(tb - t) <= tol || mode === "bar") {
      const lab = gridDirty ? null : beatLabel(k);
      return { t: tb, at: lab || +tb.toFixed(3), snapped: true };
    }
  }
  if (mode === "line" && !L.dirty) {
    let best = null;
    timedSorted().forEach((l, i) => { if (Math.abs(l.start - t) <= tol && (!best || Math.abs(l.start - t) < Math.abs(best.t - t))) best = { t: l.start, at: `line ${i + 1}`, snapped: true }; });
    if (best) return best;
  }
  return sec;
}
const timedSorted = () => L.lines.filter(l => l.start != null).sort((a, b) => a.start - b.start);

// ------------------------------------------------------------------ drawing
function draw() {
  const st = S(); if (!st || !pps) return;
  const r = devicePixelRatio || 1, w = scroll.clientWidth;
  if (cv.width !== Math.round(w * r) || cv.height !== H * r) { cv.width = Math.round(w * r); cv.height = H * r; cv.style.width = w + "px"; cv.style.height = H + "px"; }
  const c = cv.getContext("2d");
  c.setTransform(r, 0, 0, r, 0, 0);
  c.clearRect(0, 0, w, H);
  c.fillStyle = "#17191c"; c.fillRect(0, 0, w, H);
  const t0 = view0(), t1 = t0 + w / pps;

  // beat grid
  if (grid) {
    const p = period();
    let k = Math.max(Math.floor((t0 - grid.first) / p), -Math.floor(grid.first / p));
    for (; ; k++) {
      const t = grid.first + k * p; if (t > t1) break;
      const x = X(t), isBar = ((k % grid.bpb) + grid.bpb) % grid.bpb === 0;
      if (!isBar && p * pps < 6) continue;
      c.fillStyle = isBar ? "rgba(255,255,255,.16)" : "rgba(255,255,255,.06)";
      c.fillRect(Math.round(x), LANES.ruler[0], 1, H);
      if (isBar && k >= 0 && (grid.bpb * p * pps > 26 || (k / grid.bpb) % 4 === 0)) {
        c.fillStyle = "#8d939a"; c.font = "10px system-ui"; c.fillText(String(k / grid.bpb + 1), x + 3, 11);
      }
    }
  } else {
    c.fillStyle = "#6d737a"; c.font = "10px system-ui";
    const step = pps > 40 ? 1 : pps > 8 ? 5 : 15;
    for (let s = Math.ceil(t0 / step) * step; s <= t1; s += step) { c.fillRect(Math.round(X(s)), 12, 1, 4); c.fillText(fmt(s).replace(/\.0$/, ""), X(s) + 3, 11); }
  }
  c.fillStyle = "#e0b452";
  for (const b of beats) if (b >= t0 && b <= t1) c.fillRect(Math.round(X(b)), 14, 1, 2);

  // waveforms: song in grey, vocals in clay on top
  const wv = LANES.wave, mid = (wv[0] + wv[1]) / 2, half = (wv[1] - wv[0]) / 2 - 1;
  for (const [name, col] of [["song", "#4a5058"], ["vocals", "rgba(217,119,87,.85)"]]) {
    const pk = peaks[name]; if (!pk) continue;
    c.fillStyle = col;
    for (let x = 0; x < w; x++) {
      const a = Math.floor(T(x) * pk.rate), b = Math.max(a + 1, Math.floor(T(x + 1) * pk.rate));
      let m = 0; for (let i = Math.max(0, a); i < Math.min(pk.peaks.length, b); i++) if (pk.peaks[i] > m) m = pk.peaks[i];
      const hgt = m / 255 * half * (name === "vocals" ? 0.9 : 1);
      if (hgt > 0.3) c.fillRect(x, mid - hgt, 1, hgt * 2);
    }
  }

  // lyrics
  const ly = LANES.lyr;
  c.font = "11px system-ui";
  L.lines.forEach((l, i) => {
    if (l.start == null) return;
    const end = l.end ?? (holding && i === target ? audio.currentTime - LAT() : l.start + 0.3);
    if (end < t0 || l.start > t1) return;
    const x0 = X(l.start), x1 = Math.max(x0 + 2, X(end));
    c.fillStyle = i === selLine ? "rgba(107,155,240,.45)" : "rgba(217,119,87,.30)";
    c.fillRect(x0, ly[0], x1 - x0, ly[1] - ly[0]);
    c.fillStyle = i === selLine ? "#6b9bf0" : "#d97757";
    c.fillRect(x0, ly[0], 1.5, ly[1] - ly[0]); c.fillRect(x1 - 1.5, ly[0], 1.5, ly[1] - ly[0]);
    c.save(); c.beginPath(); c.rect(x0, ly[0], x1 - x0, ly[1] - ly[0]); c.clip();
    c.fillStyle = "#e9e6e1"; c.fillText(`${l.text}`, x0 + 4, ly[0] + 18); c.restore();
  });
  if (target < L.lines.length && !holding) {
    c.fillStyle = "#8d939a"; c.font = "10.5px system-ui";
    const upcoming = L.lines.slice(target, target + 3).map(l => l.text.slice(0, 40)).join("  ·  ");
    c.fillStyle = "rgba(20,22,25,.8)"; const tw = c.measureText("next: " + upcoming).width;
    c.fillRect(w - tw - 14, ly[1] - 15, tw + 10, 14);
    c.fillStyle = "#c9c4bd"; c.fillText("next: " + upcoming, w - tw - 9, ly[1] - 4);
  }

  // shots
  const sl = LANES.shot;
  const selId = window.B.selShot();
  for (const s of st.shots) {
    if (s.end < t0 || s.start > t1) continue;
    const x0 = X(s.start), x1 = X(s.end);
    const on = selId === s.id;
    c.fillStyle = on ? "rgba(217,119,87,.22)" : "#202328";
    c.fillRect(x0, sl[0], x1 - x0, sl[1] - sl[0]);
    c.strokeStyle = on ? "#d97757" : "#2e3339"; c.lineWidth = 1; c.strokeRect(x0 + .5, sl[0] + .5, x1 - x0 - 1, sl[1] - sl[0] - 1);
    c.save(); c.beginPath(); c.rect(x0, sl[0], x1 - x0, sl[1] - sl[0]); c.clip();
    c.fillStyle = "#e9e6e1"; c.font = "600 11px system-ui"; c.fillText(s.id, x0 + 5, sl[0] + 14);
    c.fillStyle = "#8d939a"; c.font = "10.5px system-ui"; c.fillText(s.lyrics || s.scene || "", x0 + 5, sl[0] + 28);
    if (s.clip) { c.fillStyle = "#7fb77e"; c.fillText("▶", x0 + 5, sl[0] + 41); }
    c.restore();
    if (isCut(s)) { c.fillStyle = on ? "#d97757" : "#8d939a"; c.fillRect(Math.round(x0) - 1, sl[0], 3, sl[1] - sl[0]); }
  }
  // cut being dragged
  if (drag && drag.kind === "cut") {
    const x = X(drag.to.t);
    c.fillStyle = drag.to.snapped ? "#6b9bf0" : "#e9e6e1"; c.fillRect(Math.round(x) - 1, 0, 2, H);
    c.font = "11px system-ui"; c.fillText(String(drag.to.at), x + 5, sl[0] - 6);
  }
  // playhead
  c.fillStyle = holding ? "#d97757" : "#e9e6e1";
  c.fillRect(Math.round(X(audio.currentTime)), 0, 1.5, H);
}

// ------------------------------------------------------------------ playback
function loop() {
  const t = audio.currentTime;
  if (loopEnd != null && t >= loopEnd) { audio.pause(); loopEnd = null; }
  $("tlTime").textContent = fmt(t);
  if (!audio.paused) {
    const x = X(t);
    if (x > scroll.clientWidth - 40 || x < 0) scroll.scrollLeft = t * pps - 60;
    draw();
  }
  requestAnimationFrame(loop);
}
function seek(t) { audio.currentTime = Math.max(0, Math.min(t, dur() - 0.02)); draw(); }
function playPause() { audio.paused ? audio.play() : audio.pause(); }
audio.onplay = () => { $("tlPlay").textContent = "Pause"; document.querySelectorAll("video").forEach(v => v.pause()); };
audio.onpause = () => { $("tlPlay").textContent = "Play"; draw(); };

// ------------------------------------------------------------------ lyrics editing
function markDirty() { L.dirty = true; updateButtons(); draw(); }
function updateButtons() {
  $("lSave").disabled = !L.dirty;
  $("gSave").disabled = !gridDirty;
  const timed = L.lines.filter(l => l.start != null).length;
  $("lInfo").textContent = L.lines.length ? `${timed}/${L.lines.length} timed` : "no lyrics yet";
}
function tapDown() {
  if (target >= L.lines.length) return window.B.status("Every line is timed. Select one and press T to tap again from there.");
  holding = true;
  const l = L.lines[target]; l.start = Math.max(0, audio.currentTime - LAT()); l.end = null;
  selLine = target; markDirty();
}
function tapUp() {
  if (!holding) return;
  holding = false;
  const l = L.lines[target]; l.end = Math.max(l.start + 0.05, audio.currentTime - LAT());
  target++;
  while (target < L.lines.length && L.lines[target].start != null && L.lines[target].start < l.end) { L.lines[target].start = L.lines[target].end = null; target++; }
  markDirty();
}
function nudge(k, d) {
  const l = L.lines[selLine]; if (!l || l[k] == null) return;
  l[k] = Math.max(0, +(l[k] + d).toFixed(3));
  if (l.end != null && l.end < l.start + 0.05) l.end = l.start + 0.05;
  markDirty(); seek(k === "start" ? l.start - 0.5 : l.end - 1);
}
async function saveLyrics() {
  const timed = timedSorted();
  const map = {};
  for (const l of L.lines) if (l.orig) map[l.orig] = l.start != null ? timed.indexOf(l) + 1 : 0;
  const ordered = [...L.lines].sort((a, b) => (a.start ?? Infinity) - (b.start ?? Infinity) || L.lines.indexOf(a) - L.lines.indexOf(b));
  // keep untimed lines where they were in the text: rebuild in text order instead
  const lines = L.lines.map(l => ({ text: l.text, start: l.start, end: l.end }));
  const d = await window.B.post("/api/lyrics", { version: L.version, yaml_version: S().yaml.version, lines, map });
  if (!d.error) { L.dirty = false; await loadLyrics(); }
}
function openText() {
  const box = $("lyrBox");
  $("lyrText").value = L.lines.map(l => l.text).join("\n");
  box.classList.add("open"); $("lyrText").focus();
}
function applyText() {
  const texts = $("lyrText").value.split(/\r?\n/).map(s => s.trim()).filter(s => s && !/^\[[^\]]*\]$/.test(s));
  L.lines = align(L.lines, texts);
  $("lyrBox").classList.remove("open");
  target = firstUntimed(); selLine = -1; markDirty();
}
// Keep timing through text edits: lines that stayed the same (longest common subsequence) keep
// their times; between those, edited lines pair up in order with the old ones and keep theirs too.
function align(old, texts) {
  const n = old.length, m = texts.length;
  const D = Array.from({ length: n + 1 }, () => new Int16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    D[i][j] = old[i].text === texts[j] ? D[i + 1][j + 1] + 1 : Math.max(D[i + 1][j], D[i][j + 1]);
  const out = [];
  let i = 0, j = 0, gapOld = [], gapNew = [];
  const flush = () => {
    gapNew.forEach((t, k) => {
      const o = gapOld[k];
      out.push(o ? Object.assign(o, { text: t }) : { key: ++keyc, orig: null, text: t, start: null, end: null });
    });
    gapOld = []; gapNew = [];
  };
  while (i < n || j < m) {
    if (i < n && j < m && old[i].text === texts[j]) { flush(); out.push(old[i]); i++; j++; }
    else if (j < m && (i >= n || D[i][j + 1] > D[i + 1][j])) gapNew.push(texts[j++]);   // ties: match old lines to the earliest copy
    else gapOld.push(old[i++]);
  }
  flush();
  return out;
}
async function importText(file) {
  const t = await file.text();
  // .lrc: keep only the words; plain text as is
  $("lyrText").value = t.split(/\r?\n/).map(l => l.replace(/\[\d+:\d+(\.\d+)?\]/g, "").trim())
    .filter(l => l && !/^\[[a-z]+:.*\]$/i.test(l)).join("\n");
}
// a line the singer repeats that isn't in the text: copy the line just tapped, tap it next
function repeatLine() {
  const src = L.lines[Math.max(0, target - 1)];
  if (!src) return;
  L.lines.splice(target, 0, { key: ++keyc, orig: null, text: src.text, start: null, end: null });
  window.B.status(`Added a repeat of "${src.text}"; tap it next.`);
  markDirty();
}
function deleteLine() {
  if (selLine < 0 || !L.lines[selLine]) return;
  const [gone] = L.lines.splice(selLine, 1);
  if (target > selLine) target--;
  selLine = Math.min(selLine, L.lines.length - 1);
  window.B.status(`Removed "${gone.text}".`);
  markDirty();
}
function editLine(i) {
  const l = L.lines[i]; if (!l) return;
  selLine = i;
  $("lineText").value = l.text; $("lineBox").classList.add("open"); $("lineText").focus(); $("lineText").select();
  $("lineOk").onclick = () => { const t = $("lineText").value.trim(); if (t) { l.text = t; markDirty(); } $("lineBox").classList.remove("open"); };
}
$("lineText").addEventListener("keydown", e => { if (e.key === "Enter") $("lineOk").click(); if (e.key === "Escape") $("lineBox").classList.remove("open"); });
$("lineCancel").onclick = () => $("lineBox").classList.remove("open");
$("lyrFile").onchange = e => { if (e.target.files[0]) importText(e.target.files[0]); e.target.value = ""; };
$("lyrImport").onclick = () => $("lyrFile").click();

// ------------------------------------------------------------------ grid
function gridFromInputs() {
  const bpm = +$("gBpm").value, first = +$("gFirst").value, bpb = +$("gBpb").value || 4;
  if (bpm > 20 && bpm < 400) { grid = { bpm, first, bpb }; gridDirty = true; updateButtons(); draw(); }
}
["gBpm", "gFirst", "gBpb"].forEach(id => $(id).addEventListener("input", gridFromInputs));
async function detect() {
  $("gDetect").disabled = true; $("gDetect").textContent = "Detecting…";
  try {
    const r = await fetch("/api/beats/detect", { method: "POST", body: "{}" });
    const d = await r.json();
    if (d.error) window.B.status(d.error, true);
    else {
      beats = d.beats; $("gBpm").value = d.bpm; $("gFirst").value = d.first_beat; $("gBpb").value = d.beats_per_bar;
      gridFromInputs();
      window.B.status(`Found ${d.beats.length} beats: ${d.bpm} bpm, bar 1 at ${fmt(d.first_beat)}. Check it against the waveform, then save the grid.`);
    }
  } catch (e) { window.B.status("Beat detection failed.", true); }
  $("gDetect").disabled = false; $("gDetect").textContent = "Detect";
}
function tapTempo() {
  const t = audio.currentTime - LAT();
  if (taps.length && t - taps[taps.length - 1] > 2.5) taps = [];
  taps.push(t);
  if (taps.length >= 4) {      // least squares through the taps
    const n = taps.length, ks = taps.map((_, i) => i), mk = (n - 1) / 2, mt = taps.reduce((a, b) => a + b) / n;
    let num = 0, den = 0; ks.forEach((k, i) => { num += (k - mk) * (taps[i] - mt); den += (k - mk) ** 2; });
    const p = num / den, first = taps[0] - Math.floor(taps[0] / (p * (+$("gBpb").value || 4))) * p * (+$("gBpb").value || 4);
    $("gBpm").value = (60 / p).toFixed(2); $("gFirst").value = first.toFixed(3); gridFromInputs();
    window.B.status(`Tapped ${n} beats: ${(60 / p).toFixed(1)} bpm, with your first tap as a bar start.`);
  } else window.B.status(`Tap tempo: ${taps.length} (keep tapping B on the beat, starting on a downbeat)`);
}
async function saveGrid() {
  const d = await window.B.post("/api/grid", { version: S().yaml.version, bpm: grid.bpm, first_beat: grid.first, beats_per_bar: grid.bpb });
  if (!d.error) { gridDirty = false; updateButtons(); }
}

// ------------------------------------------------------------------ cuts
async function cutAt(t) {
  const st = S();
  if (st.shots.some(s => Math.abs(s.start - t) < 0.05)) return window.B.status("There is already a cut there.", true);
  const sn = snap(t, false);
  const d = await window.B.post("/api/cut", { t: sn.t, at: sn.at, version: st.yaml.version });
  if (d.new) window.B.selectShot(d.new);
}
async function moveCut(s, to) {
  const d = await window.B.post("/api/shot/edit", { base: s.base, version: S().yaml.version, fields: { at: String(to.at) } }, `Moved the cut of ${s.base} to ${to.at}.`);
  return d;
}

// ------------------------------------------------------------------ mouse
cv.addEventListener("mousedown", e => {
  if (e.button === 1) {          // middle button: drag the view
    e.preventDefault();
    drag = { kind: "pan", x0: e.clientX, s0: scroll.scrollLeft };
    cv.style.cursor = "grabbing";
    return;
  }
  if (e.button !== 0) return;
  const st = S(); if (!st) return;
  const x = e.offsetX, y = e.offsetY, t = T(x), tol = 6 / pps;
  if (y >= LANES.shot[0]) {
    const cutShot = st.shots.find(s => isCut(s) && Math.abs(s.start - t) <= tol);
    if (cutShot) {
      const i = st.shots.indexOf(cutShot);
      const prev = st.shots.slice(0, i).reverse().find(isCut) || st.shots[0];
      const next = st.shots.slice(i + 1).find(isCut);
      drag = { kind: "cut", shot: cutShot, min: prev.start + 0.1, max: (next ? next.start : dur()) - 0.1, to: { t: cutShot.start, at: cutShot.start } };
      return;
    }
    const s = st.shots.find(s => s.start <= t && t < s.end);
    if (s) window.B.selectShot(s.id);
    return;
  }
  if (y >= LANES.lyr[0] && y < LANES.lyr[1]) {
    let hit = -1, edge = null;
    L.lines.forEach((l, i) => {
      if (l.start == null) return;
      const end = l.end ?? l.start + 0.3;
      if (Math.abs(t - l.start) <= tol) { hit = i; edge = "start"; }
      else if (Math.abs(t - end) <= tol) { hit = i; edge = "end"; }
      else if (hit < 0 && t > l.start && t < end) { hit = i; edge = "body"; }
    });
    if (hit >= 0) { selLine = hit; drag = { kind: "line", i: hit, edge, t0: t, s0: L.lines[hit].start, e0: L.lines[hit].end }; draw(); return; }
  }
  seek(t); drag = { kind: "scrub" };
});
window.addEventListener("mousemove", e => {
  if (!drag) return;
  if (drag.kind === "pan") { scroll.scrollLeft = drag.s0 - (e.clientX - drag.x0); return; }
  const rect = cv.getBoundingClientRect(), t = T(e.clientX - rect.left);
  if (drag.kind === "scrub") seek(t);
  else if (drag.kind === "line") {
    const l = L.lines[drag.i], d = t - drag.t0;
    if (drag.edge === "start") l.start = Math.max(0, Math.min(t, (l.end ?? t + 1) - 0.05));
    else if (drag.edge === "end") l.end = Math.max(t, l.start + 0.05);
    else { l.start = Math.max(0, drag.s0 + d); if (drag.e0 != null) l.end = drag.e0 + d; }
    L.dirty = true; draw();
  } else if (drag.kind === "cut") {
    const to = snap(Math.max(drag.min, Math.min(drag.max, t)), e.shiftKey);
    to.t = Math.max(drag.min, Math.min(drag.max, to.t));
    drag.to = to; draw();
  }
});
window.addEventListener("mouseup", async () => {
  const d = drag; drag = null;
  if (!d) return;
  if (d.kind === "pan") { cv.style.cursor = ""; return; }
  if (d.kind === "line") { updateButtons(); markDirty(); }
  if (d.kind === "cut" && Math.abs(d.to.t - d.shot.start) > 0.005) {
    if (L.dirty && String(d.to.at).startsWith("line")) d.to.at = +d.to.t.toFixed(2);
    await moveCut(d.shot, d.to);
  }
  draw();
});
cv.addEventListener("dblclick", e => {
  if (e.offsetY < LANES.lyr[0] || e.offsetY >= LANES.lyr[1]) return;
  const t = T(e.offsetX);
  const i = L.lines.findIndex(l => l.start != null && t >= l.start && t <= (l.end ?? l.start + 0.3));
  if (i >= 0) editLine(i);
});
cv.addEventListener("wheel", e => {
  // wheel zooms around the mouse; sideways scrolling (touchpad, Shift+wheel) moves the view
  e.preventDefault();
  const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? scroll.clientWidth : 1;
  const dx = (e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX) * unit, dy = e.shiftKey ? 0 : e.deltaY * unit;
  if (Math.abs(dx) > Math.abs(dy)) scroll.scrollLeft += dx;
  else if (dy) zoom(Math.exp(-Math.max(-300, Math.min(300, dy)) * 0.0025), e.offsetX);
}, { passive: false });
cv.addEventListener("auxclick", e => { if (e.button === 1) e.preventDefault(); });
scroll.addEventListener("scroll", draw);
window.addEventListener("resize", () => { if (pps * dur() < scroll.clientWidth) fit(); sync(); });

// ------------------------------------------------------------------ keys
const typing = () => { const a = document.activeElement; return a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName); };
document.addEventListener("keydown", e => {
  if (typing() || $("tl").classList.contains("closed")) return;
  const k = e.key, f = e.shiftKey ? 0.01 : 0.05;
  if (k === " ") { e.preventDefault(); if (e.repeat) return; if (document.activeElement && document.activeElement.tagName === "BUTTON") document.activeElement.blur(); if (audio.paused) playPause(); else tapDown(); }
  else if (k === "Enter") { e.preventDefault(); playPause(); }
  else if (k === "ArrowLeft") { e.preventDefault(); seek(audio.currentTime - 2); }
  else if (k === "ArrowRight") { e.preventDefault(); seek(audio.currentTime + 2); }
  else if (k === "ArrowUp") { e.preventDefault(); selLine = Math.max(0, selLine - 1); focusLine(); }
  else if (k === "ArrowDown") { e.preventDefault(); selLine = Math.min(L.lines.length - 1, selLine + 1); focusLine(); }
  else if (k === "t" || k === "T") { if (selLine >= 0) { target = selLine; const prev = L.lines.slice(0, selLine).reverse().find(l => l.start != null); seek(prev ? (prev.end ?? prev.start) - 1.5 : (L.lines[selLine].start ?? 0) - 3); window.B.status(`Tapping again from line ${selLine + 1}.`); draw(); } }
  else if (k === "l" || k === "L") { const l = L.lines[selLine]; if (l && l.start != null) { seek(l.start - 0.3); loopEnd = (l.end ?? l.start + 3) + 0.3; audio.play(); } }
  else if (k === "[" || k === "{") nudge("start", -f);
  else if (k === "]" || k === "}") nudge("start", f);
  else if (k === ";" || k === ":") nudge("end", -f);
  else if (k === "'" || k === '"') nudge("end", f);
  else if (k === "Delete" && e.shiftKey) deleteLine();
  else if (k === "Delete") { const l = L.lines[selLine]; if (l) { l.start = l.end = null; markDirty(); } }
  else if (k === "r" || k === "R") repeatLine();
  else if (k === "b" || k === "B") tapTempo();
  else if (k === "c" || k === "C") cutAt(audio.currentTime);
  else if (k === "+" || k === "=") zoom(1.5);
  else if (k === "-") zoom(1 / 1.5);
  else return;
});
document.addEventListener("keyup", e => { if (e.key === " " && holding) { e.preventDefault(); tapUp(); } });
window.addEventListener("blur", () => { if (holding) tapUp(); });
function focusLine() {
  const l = L.lines[selLine];
  if (l && l.start != null) { const x = X(l.start); if (x < 0 || x > scroll.clientWidth - 80) scroll.scrollLeft = l.start * pps - 100; }
  window.B.status(l ? `Line ${selLine + 1}: ${l.text}${l.start == null ? " (not timed)" : ""}` : "");
  draw();
}

// ------------------------------------------------------------------ buttons
$("tlPlay").onclick = playPause;
$("zIn").onclick = () => zoom(1.5);
$("zOut").onclick = () => zoom(1 / 1.5);
$("zFit").onclick = () => { fit(); sync(); };
$("gDetect").onclick = detect;
$("gSave").onclick = saveGrid;
$("lText").onclick = openText;
$("lyrApply").onclick = applyText;
$("lyrCancel").onclick = () => $("lyrBox").classList.remove("open");
$("lSave").onclick = saveLyrics;
$("tlToggle").onclick = () => { $("tl").classList.toggle("closed"); $("tlToggle").textContent = $("tl").classList.contains("closed") ? "Show timeline" : "Hide timeline"; };
$("tlKeys").onclick = () => $("tlHelp").classList.toggle("open");
window.addEventListener("beforeunload", e => { if (L.dirty || gridDirty) { e.preventDefault(); e.returnValue = ""; } });

audio.src = "/media/song";
loadPeaks(); loadBeats(); loadLyrics();
requestAnimationFrame(loop);
window.TL = { sync, draw };
}
