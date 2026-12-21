#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""clipgen: build a music video shot by shot with a local ComfyUI.

  stems   split the song into lead vocals + the rest (demucs)
  init    write a first shots.yaml from the song and a timed .lrc
  plan    check the shot list: timing, lyrics, prompts, references
  check   show which nodes of an API-format workflow clipgen will drive
  render  generate every shot that is missing or changed, then join
  join    join what is there (--preview fills missing shots with stills)
  board   storyboard and image ancestry in the browser

See README.md for the shot-list format.
"""
import argparse
import array
import base64
import os
import copy
import hashlib
import json
import math
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("clipgen: needs PyYAML (pip install pyyaml)")

HASH_VERSION = 1


class PlanError(Exception):
    pass


class ComfyError(Exception):
    pass


# --------------------------------------------------------------------- utils

def sp(cmd, **kw):
    """subprocess.run for ffmpeg & co. that keeps its hands off the terminal: no stdin, and
    ffmpeg's own key handling off (-nostdin). Without that, an ffmpeg interrupted by Ctrl+C
    leaves the terminal without echo."""
    cmd = [str(c) for c in cmd]
    if Path(cmd[0]).name == "ffmpeg" and "-nostdin" not in cmd:
        cmd.insert(1, "-nostdin")
    kw.setdefault("stdin", subprocess.DEVNULL)
    return subprocess.run(cmd, **kw)


def run(cmd, what=None):
    r = sp(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{what or cmd[0]} failed:\n{' '.join(map(str, cmd))}\n"
                           f"{r.stderr[-3000:]}")
    return r


def probe(path):
    r = run(["ffprobe", "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", path], "ffprobe")
    return json.loads(r.stdout)


def media_duration(path):
    return float(probe(path)["format"]["duration"])


def count_frames(path):
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
             "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path],
            "ffprobe")
    return int(r.stdout.strip().split(",")[0])


_sha_cache = {}


def sha_file(path):
    p = Path(path)
    st = p.stat()
    key = (str(p), st.st_mtime_ns, st.st_size)
    if key not in _sha_cache:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        _sha_cache[key] = h.hexdigest()
    return _sha_cache[key]


def sha_obj(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def fmt_t(t):
    m, s = divmod(max(t, 0.0), 60)
    return f"{int(m)}:{s:05.2f}"


def parse_clock(s):
    v = 0.0
    for part in str(s).split(":"):
        v = v * 60 + float(part)
    return v


def safe(sid):
    return sid.replace("#", "-")


def stamp_name(stem, suffix=""):
    return f"{stem}_{datetime.now():%Y%m%d-%H%M%S}_{secrets.token_hex(2)}{suffix}"


# ----------------------------------------------------------------- lyrics

TS = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")


@dataclass
class Line:
    n: int
    start: float
    end: float
    text: str


def load_lrc(path, song_dur):
    """LRC lines; an empty timestamped line marks where the previous line ends."""
    events = []
    for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
        stamps = TS.findall(raw)
        if not stamps:
            continue  # [ar:...] tags, section labels, blank lines
        text = TS.sub("", raw).strip()
        for mm, ss in stamps:
            events.append((int(mm) * 60 + float(ss), text))
    events.sort(key=lambda e: e[0])
    lines = []
    for i, (t, text) in enumerate(events):
        if not text:
            continue
        end = events[i + 1][0] if i + 1 < len(events) else song_dur
        lines.append(Line(len(lines) + 1, t, max(end, t), text))
    return lines


def lrc_time(t):
    cs = max(0, round(t * 100))
    return f"[{cs // 6000:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}]"


def write_lrc(path, lines, title=""):
    """lines in sung order: (start, end, text); start None = not timed yet (kept as bare text,
    which LRC readers and load_lrc skip). An empty stamp marks where a line ends."""
    out = [f"[ti:{title}]"] if title else []
    for i, (a, b, text) in enumerate(lines):
        if a is None:
            out.append(text)
            continue
        out.append(lrc_time(a) + text)
        nxt = next((l[0] for l in lines[i + 1:] if l[0] is not None), None)
        if b is not None and (nxt is None or nxt - b > 0.03):
            out.append(lrc_time(b))
    Path(path).write_text("\n".join(out) + "\n", encoding="utf-8")


def read_lyrics(path, song_dur):
    """All lines in file order, timed or not: [{n, start, end, text}] (n numbers timed lines)."""
    timed = {(round(l.start, 2), l.text): l for l in load_lrc(path, song_dur)} if Path(path).exists() else {}
    out = []
    if not Path(path).exists():
        return out
    for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
        stamps = TS.findall(raw)
        text = TS.sub("", raw).strip()
        if stamps:
            if not text:
                continue
            for mm, ss in stamps:
                l = timed.get((round(int(mm) * 60 + float(ss), 2), text))
                if l:
                    out.append({"n": l.n, "start": l.start, "end": l.end, "text": text})
        elif text and not re.match(r"^\[[^\]]*\]$", text):
            out.append({"n": None, "start": None, "end": None, "text": text})
    return out


NEW_PROJECT = """# clipgen shot list. Each shot runs until the next one starts.
song: {song}
vocals: {vocals}
lyrics: {lyrics}
# bpm, first_beat and beats_per_bar are set from the board's beat grid

output: {{width: 1920, height: 1080, fps: 24, fit: crop, loudness: -14, dir: out}}
comfy: {{url: "http://127.0.0.1:8188", dir: ~/ComfyUI}}

vars:
  identity: >-
    PASTE the "Her identity" text from claudia.gallery/claudia/ here
  style: photographic, cinematic lighting, fine film grain

workflows:
  sing:                          # LTX-2.3 image+audio to video (comes with clipgen; or your own Export (API))
    file: ltx23_ia2v_halfres_plus_api.json   # also does end_image:, ref_sheet: and continue:
    fps: 24
    frames: 8n+1
    audio: vocals
    lead_in: 2
    max_seconds: 8

images:                          # for making stills in the board (these come with clipgen)
  generate: qwen_image_2512_turbo_api.json
  edit: qwen_image_edit_2511_turbo_api.json

defaults:
  workflow: sing
  image: stills/{{id}}.png         # first frame; end_image: (per shot) gives a last frame too
  # ref_sheet: stills/claudia_sheet.png   # character sheet for the Ingredients IC-LoRA (keeps her consistent)
  # continue: parts                       # split shots carry on from the latent of the part before
  prompt: "{{identity}}. {{scene}} {{sung}} {{style}}"
  negative: blurry, distorted face, extra fingers, text, watermark

shots:
  - id: t00_00                   # the board names new shots after where they start
    scene: ""
"""


def new_project(path, song, vocals=None, lyrics=None):
    path = Path(path).resolve()
    rel = lambda p: os.path.relpath(Path(p).resolve(), path.parent)
    lyr = Path(lyrics) if lyrics else path.with_name(Path(song).stem + ".lrc")
    if not lyr.exists():
        lyr.write_text("")
    path.write_text(NEW_PROJECT.format(song=rel(song), lyrics=rel(lyr),
                                       vocals=rel(vocals) if vocals else "stems/vocals.wav    # clipgen.py stems"))
    return path


# --------------------------------------------------------------- workflows

MARKER_KEYS = {
    "IN_IMAGE": ["image"],
    "IN_AUDIO": ["audio", "audio_file", "file"],
    "IN_PROMPT": ["text", "prompt", "positive", "text_g"],
    "IN_NEGATIVE": ["text", "prompt", "negative", "text_g"],
    "IN_FRAMES": ["length", "num_frames", "frames", "frame_count", "video_length"],
    "IN_SECONDS": ["duration", "seconds", "length_seconds"],
    "IN_FPS": ["fps", "frame_rate"],
    "IN_SEED": ["seed", "noise_seed"],
    "IN_WIDTH": ["width"],
    "IN_HEIGHT": ["height"],
    "OUT_VIDEO": ["filename_prefix"],
}
MARK_TOKEN = re.compile(r"^((?:IN|OUT)_[A-Z0-9_]+)(?:=(\w+))?$")
NEEDS_TOKEN = re.compile(r"^NEEDS=((?:IN)_[A-Z0-9_]+)$")
# what a bypassed node passes on: output slot -> the input that goes through instead
BYPASS = {"LTXVAddGuide": ["positive", "negative", "latent"],
          "LTXVAddLatentGuide": ["positive", "negative", "latent"],
          "LTXVCropGuides": ["positive", "negative", "latent"],
          "LTXVImgToVideoInplace": ["latent"],
          "LoraLoaderModelOnly": ["model"],
          "LoraLoader": ["model", "clip"]}
VIDEO_EXT = [".mp4", ".webm", ".mov", ".mkv", ".gif"]


def is_link(v):
    return isinstance(v, list) and len(v) == 2 and isinstance(v[1], int)


def find_markers(api):
    """{marker: [(node_id, explicit_input_or_None)]} from node titles."""
    found = {}
    for nid, node in api.items():
        title = (node.get("_meta") or {}).get("title", "")
        for tok in re.split(r"[\s,|;]+", title.strip()):
            m = MARK_TOKEN.match(tok)
            if m:
                found.setdefault(m[1], []).append((nid, m[2]))
    return found


def input_key(api, nid, marker, explicit):
    node = api[nid]
    inputs = node.get("inputs", {})
    if marker in ("IN_IMAGE", "IN_AUDIO") and not explicit:
        want = "image" if marker == "IN_IMAGE" else "audio"
        if not (want in inputs and isinstance(inputs[want], str)):
            loader = "Load Image" if marker == "IN_IMAGE" else "Load Audio"
            raise PlanError(f"node {nid} ({node.get('class_type')}) is titled {marker}, but clipgen "
                            f"uploads a file and needs a {loader} node to read it. Give the "
                            f"{marker} title to a {loader} node and connect that instead")
    lits = [k for k, v in inputs.items() if not is_link(v)]
    if explicit:
        if explicit not in inputs:
            raise PlanError(f"node {nid} ({node.get('class_type')}) has no input "
                            f"'{explicit}'; it has: {', '.join(inputs)}")
        return explicit
    for c in MARKER_KEYS.get(marker, []):
        if c in inputs and not is_link(inputs[c]):
            return c
    if len(lits) == 1:
        return lits[0]
    raise PlanError(f"node {nid} ({node.get('class_type')}) is titled {marker}, but it is "
                    f"not clear which input to set. Title it {marker}=<input>; "
                    f"its inputs are: {', '.join(lits) or '(none that are not links)'}")


def find_needs(api):
    """{marker: [node_id]} for nodes titled NEEDS=<marker>: left out when that input isn't given."""
    found = {}
    for nid, node in api.items():
        for tok in re.split(r"[\s,|;]+", (node.get("_meta") or {}).get("title", "").strip()):
            m = NEEDS_TOKEN.match(tok)
            if m:
                found.setdefault(m[1], []).append(nid)
    return found


def is_output(nid, node):
    t = (node.get("_meta") or {}).get("title", "")
    return bool(re.search(r"(^|\s)OUT_", t)) or node.get("class_type", "").startswith("Save") \
        or node.get("class_type") == "VHS_VideoCombine"


def leave_out(api, markers):
    """Take the NEEDS=<marker> nodes of the markers not given out of the graph.

    Guides and LoRA loaders are bypassed (what comes in goes straight through); other nodes
    (loaders, resizers) are removed. Nodes left pointing at a removed node are removed as well,
    as long as no output depends on them."""
    needs = find_needs(api)
    gone = [nid for m in markers for nid in needs.get(m, []) if nid in api]
    if not gone:
        return []
    passes = {}
    for nid in gone:
        cls = api[nid].get("class_type")
        if cls in BYPASS:
            passes[nid] = [api[nid]["inputs"].get(k) for k in BYPASS[cls]]

    def resolve(v):
        seen = 0
        while is_link(v) and str(v[0]) in passes and seen < 100:
            p = passes[str(v[0])]
            v = p[v[1]] if v[1] < len(p) else None
            seen += 1
        return v

    for nid in gone:
        api.pop(nid, None)
    for n in api.values():
        for k, v in list(n.get("inputs", {}).items()):
            if is_link(v) and str(v[0]) in passes:
                n["inputs"][k] = resolve(v)
    # whatever still feeds an output must be complete
    needed, stack = set(), [nid for nid, n in api.items() if is_output(nid, n)]
    while stack:
        nid = stack.pop()
        if nid in needed or nid not in api:
            continue
        needed.add(nid)
        stack += [str(v[0]) for v in api[nid].get("inputs", {}).values() if is_link(v)]
    removed = list(gone)
    changed = True
    while changed:
        changed = False
        for nid in list(api):
            bad = [k for k, v in api[nid].get("inputs", {}).items()
                   if v is None or (is_link(v) and str(v[0]) not in api)]
            if not bad:
                continue
            if nid in needed:
                raise PlanError(f"node {nid} ({api[nid].get('class_type')}) needs input "
                                f"'{bad[0]}', which comes from a node left out because "
                                f"{', '.join(markers)} was not given")
            api.pop(nid)
            removed.append(nid)
            changed = True
    return removed


def nodes_of(api, class_type):
    return [nid for nid, n in api.items() if n.get("class_type") == class_type]


@dataclass
class Workflow:
    name: str
    path: Path
    api: dict
    sha: str
    fps: float
    step: int
    offset: int
    audio: str
    lead_in: int
    max_seconds: float
    width: int = None
    height: int = None
    sets: dict = field(default_factory=dict)
    missing: str = None
    end: "Workflow" = None          # variant with an end-frame guide (end_file:), for shots with end_image:

    def frames(self, dur, lead_in=None):
        need = max(1, math.ceil(dur * self.fps - 1e-6))
        total = need + (self.lead_in if lead_in is None else lead_in)
        if self.step > 1:
            k = math.ceil(max(total - self.offset, 0) / self.step)
            total = self.offset + self.step * k
        return need, total

    def targets(self, marker):
        """[(node_id, input)] for a marker, with fallbacks for common nodes."""
        marks = find_markers(self.api)
        if marker in marks:
            return [(nid, input_key(self.api, nid, marker, ex)) for nid, ex in marks[marker]]
        fallback = {"IN_IMAGE": ("LoadImage", "image"), "IN_AUDIO": ("LoadAudio", "audio")}
        if marker in fallback:
            ids = nodes_of(self.api, fallback[marker][0])
            if len(ids) == 1:
                return [(ids[0], fallback[marker][1])]
        if marker == "IN_SEED":
            return [(nid, k) for nid, n in self.api.items()
                    for k in ("seed", "noise_seed")
                    if k in n.get("inputs", {}) and isinstance(n["inputs"][k], int)]
        return []

    def optional(self, marker):
        """True if the workflow can do without this input (its nodes are titled NEEDS=marker)."""
        return marker in find_needs(self.api)


BUILTIN_WORKFLOWS = Path(__file__).resolve().parent / "workflows"
IMAGE_WORKFLOWS = {"generate": "qwen_image_2512_turbo_api.json", "edit": "qwen_image_edit_2511_turbo_api.json"}


def load_workflow(name, spec, base):
    if isinstance(spec, str):
        spec = {"file": spec}
    path = (base / spec["file"]).expanduser().resolve()
    if not path.exists() and (BUILTIN_WORKFLOWS / spec["file"]).exists():
        path = BUILTIN_WORKFLOWS / spec["file"]      # one of the workflows that come with clipgen
    missing = None
    if path.exists():
        api = json.loads(path.read_text())
    else:                     # keep planning; shots that use it just can't render yet
        api, missing = {}, f"{spec['file']} not found"
    if "nodes" in api and "links" in api:
        raise PlanError(f"workflow '{name}': {path.name} is in UI format. In ComfyUI use "
                        f"Workflow > Export (API) and point clipgen at that file.")
    if "prompt" in api and isinstance(api["prompt"], dict):
        api = api["prompt"]
    rule = str(spec.get("frames", "any")).replace(" ", "")
    m = re.match(r"^(\d+)n(?:\+(\d+))?$", rule)
    if rule == "any":
        step, offset = 1, 0
    elif m:
        step, offset = int(m[1]), int(m[2] or 0)
    else:
        raise PlanError(f"workflow '{name}': frames must be like 8n+1, 4n+1 or any")
    if "fps" not in spec:
        raise PlanError(f"workflow '{name}': set fps (the frame rate the model makes)")
    audio = str(spec.get("audio", "none"))
    if audio not in ("vocals", "mix", "none"):
        raise PlanError(f"workflow '{name}': audio must be vocals, mix or none")
    wf = Workflow(name, path, api, sha_obj(api), float(spec["fps"]), step, offset, audio,
                  int(spec.get("lead_in", 0)), float(spec.get("max_seconds") or 0),
                  spec.get("width"), spec.get("height"), dict(spec.get("set") or {}), missing)
    if spec.get("end_file"):
        wf.end = load_workflow(name, dict(spec, file=spec["end_file"], end_file=None), base)
    return wf


# ------------------------------------------------------------------ project

ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ANCHOR = re.compile(
    r"^\s*(?:(?P<line>line)\s+(?P<ln>\d+)(?P<lend>\s+end)?"
    r"|(?P<bar>bar)\s+(?P<bn>\d+)(?:\.(?P<beat>\d+))?"
    r"|(?P<clock>\d+(?::\d+)*(?:\.\d+)?))"
    r"\s*(?:(?P<sign>[+-])\s*(?P<off>\d+(?:\.\d+)?))?\s*$")
TXT_REF = re.compile(r"\{(@?[A-Za-z0-9_#-]+(?:\.[A-Za-z_]+)?)\}")
IMG_REF = re.compile(r"^@([A-Za-z0-9_#-]+)(?:\.(first|last|image|at:\d+(?:\.\d+)?))?$")


@dataclass
class Shot:
    id: str
    base: str
    part: int
    nparts: int
    index: int
    start: float
    end: float
    f: dict
    wf: Workflow = None
    reuse: str = None
    lyrics: list = field(default_factory=list)
    need: int = 0
    total: int = 0
    lead: int = 0
    seed: int = 0
    image: tuple = None
    end_image: tuple = None
    ref_sheet: tuple = None
    cont: tuple = None              # (shot whose clip we continue, its generator, latent index, count)
    deps: set = field(default_factory=set)
    hash: str = None
    core: str = None                # hash of everything but the length (None: length matters)
    clip_hash: str = None           # hash of the clip used: hash, or a longer take that covers it
    cover: bool = False
    problem: str = None

    @property
    def dur(self):
        return self.end - self.start

    @property
    def a0(self):
        return self.start - self.lead / self.wf.fps


class Project:
    def __init__(self, cfg_path):
        self.path = Path(cfg_path).resolve()
        self.root = self.path.parent
        cfg = yaml.safe_load(self.path.read_text()) or {}
        self.cfg = cfg
        self.warnings = []
        self._records = None
        self._lengthless = False
        self.work = self.p(cfg.get("workdir", ".clipgen"))
        if not cfg.get("song"):
            raise PlanError("shots file needs song:")
        self.song = self.p(cfg["song"])
        if not self.song.exists():
            raise PlanError(f"song not found: {self.song}")
        self.song_dur = media_duration(self.song)
        self.vocals = self.p(cfg["vocals"]) if cfg.get("vocals") else None
        if self.vocals and not self.vocals.exists():
            raise PlanError(f"vocals not found: {self.vocals}")
        self.lyrics_path = self.p(cfg["lyrics"]) if cfg.get("lyrics") else None
        self.lines = load_lrc(self.lyrics_path, self.song_dur) \
            if self.lyrics_path and self.lyrics_path.exists() else []
        self.vars = {k: str(v) for k, v in (cfg.get("vars") or {}).items()}
        self.bpm = cfg.get("bpm")
        self.first_beat = float(cfg.get("first_beat", 0))
        self.bpb = int(cfg.get("beats_per_bar", 4))
        out = cfg.get("output") or {}
        self.W = int(out.get("width", 1920))
        self.H = int(out.get("height", 1080))
        self.F = out.get("fps", 24)
        self.fit = out.get("fit", "crop")
        self.loudness = out.get("loudness", -14)
        self.out_dir = self.p(out.get("dir", "out"))
        comfy = cfg.get("comfy") or {}
        self.comfy_url = comfy.get("url", "http://127.0.0.1:8188")
        self.comfy_input = comfy.get("input_dir")
        self.comfy_preview = comfy.get("preview", "auto")
        self.workflows = {n: load_workflow(n, s, self.root)
                          for n, s in (cfg.get("workflows") or {}).items()}
        self.defaults = dict(cfg.get("defaults") or {})
        self.build()

    def p(self, x):
        return (self.root / str(x)).expanduser().resolve()

    def warn(self, msg):
        self.warnings.append(msg)

    # ---- timing
    def anchor(self, at, who):
        if isinstance(at, (int, float)):
            return float(at)
        m = ANCHOR.match(str(at))
        if not m:
            raise PlanError(f"{who}: can't read at: {at!r} (use 12.5, 1:02.5, 'line 4', "
                            f"'line 4 end' or 'bar 9.3', optionally followed by +0.2 or -0.2)")
        if m["line"]:
            n = int(m["ln"])
            if not 1 <= n <= len(self.lines):
                raise PlanError(f"{who}: line {n} does not exist "
                                f"(the lyrics have {len(self.lines)} timed lines)")
            ln = self.lines[n - 1]
            t = ln.end if m["lend"] else ln.start
        elif m["bar"]:
            if not self.bpm:
                raise PlanError(f"{who}: 'bar' needs bpm: (and first_beat:) in the shots file")
            beat = int(m["beat"] or 1)
            if not 1 <= beat <= self.bpb:
                raise PlanError(f"{who}: beat {beat} is not in 1..{self.bpb}")
            t = self.first_beat + ((int(m["bn"]) - 1) * self.bpb + beat - 1) * 60 / self.bpm
        else:
            t = parse_clock(m["clock"])
        if m["sign"]:
            t += float(m["off"]) * (1 if m["sign"] == "+" else -1)
        return t

    # ---- building the shot list
    def merged(self, sid, seen=()):
        if sid in seen:
            raise PlanError(f"like: loop through {' -> '.join(seen + (sid,))}")
        s = self.raw[sid]
        out = dict(self.defaults)
        out["set"] = dict(self.defaults.get("set") or {})
        if s.get("like"):
            lk = str(s["like"]).lstrip("@")
            if lk not in self.raw:
                raise PlanError(f"{sid}: like: {lk} - no such shot")
            for k, v in self.merged(lk, seen + (sid,)).items():
                if k not in ("id", "at", "like"):
                    out[k] = dict(v) if k == "set" else v
        for k, v in s.items():
            if k == "set":
                out["set"].update(v or {})
            elif k != "like":
                out[k] = v
        return out

    def build(self):
        raw = self.cfg.get("shots") or []
        if not raw:
            raise PlanError("shots: is empty")
        entries, self.raw = [], {}
        for i, s in enumerate(raw):
            s = dict(s or {})
            sid = str(s.get("id") or f"s{i + 1:02d}")
            if not ID_RE.match(sid):
                raise PlanError(f"shot id {sid!r}: use letters, digits, - and _ only")
            if sid in self.raw:
                raise PlanError(f"shot id {sid} is used twice")
            self.raw[sid] = s
            entries.append(sid)
        starts = []
        for i, sid in enumerate(entries):
            s = self.raw[sid]
            if i == 0:
                if "at" in s and abs(self.anchor(s["at"], sid)) > 1e-6:
                    self.warn(f"{sid}: the first shot always starts at 0:00")
                starts.append(0.0)
            else:
                if "at" not in s:
                    raise PlanError(f"{sid}: needs at: (where the shot starts)")
                starts.append(self.anchor(s["at"], sid))
        for a, b, sa, sb in zip(starts, starts[1:], entries, entries[1:]):
            if b <= a + 0.05:
                raise PlanError(f"{sb} starts at {fmt_t(b)}, not after {sa} ({fmt_t(a)})")
        if starts[-1] >= self.song_dur:
            raise PlanError(f"{entries[-1]} starts after the song ends ({fmt_t(self.song_dur)})")
        ends = starts[1:] + [self.song_dur]

        self.shots, self.groups, self.by_id = [], {}, {}
        for sid, a, b in zip(entries, starts, ends):
            f = self.merged(sid)
            reuse = f.get("reuse")
            wf = None
            if reuse:
                n = 1
            else:
                name = f.get("workflow")
                if not name:
                    if len(self.workflows) != 1:
                        raise PlanError(f"{sid}: say which workflow: "
                                        f"{', '.join(self.workflows) or '(none defined)'}")
                    name = next(iter(self.workflows))
                if name not in self.workflows:
                    raise PlanError(f"{sid}: no workflow named {name}")
                wf = self.workflows[name]
                n = max(1, math.ceil((b - a) / wf.max_seconds - 1e-9)) if wf.max_seconds else 1
            parts = []
            for k in range(n):
                pf = dict(f)
                if k > 0:
                    pf["image"] = f"@{sid}#{k}.last"
                    if f.get("continue") not in (None, False, "", "no"):
                        pf["continue"] = f"@{sid}#{k}"      # later parts carry on from the part before
                elif str(f.get("continue")).strip() == "parts":
                    pf.pop("continue")
                shot = Shot(id=sid if n == 1 else f"{sid}#{k + 1}", base=sid, part=k + 1,
                            nparts=n, index=len(self.shots), start=a + (b - a) * k / n,
                            end=a + (b - a) * (k + 1) / n, f=pf, wf=wf)
                shot.lyrics = [ln for ln in self.lines
                               if shot.start <= (ln.start + ln.end) / 2 < shot.end]
                self.shots.append(shot)
                self.by_id[shot.id] = shot
                parts.append(shot)
            self.groups[sid] = parts

        for shot in self.shots:
            if shot.f.get("reuse"):
                self.setup_reuse(shot)
        for shot in self.shots:
            if not shot.reuse:
                self.setup_gen(shot)
        self.order = self.topo()
        for shot in self.order:
            self.compute_hash(shot)

    def lookup(self, name, ctx, which="first"):
        if name in ("prev", "next"):
            j = ctx.index + (-1 if name == "prev" else 1)
            if not 0 <= j < len(self.shots):
                raise PlanError(f"{ctx.id}: there is no {name} shot")
            return self.shots[j]
        if name in self.by_id and "#" in name:
            return self.by_id[name]
        if name in self.groups:
            g = self.groups[name]
            return g[-1] if which == "last" else g[0]
        raise PlanError(f"{ctx.id}: @{name} - no such shot")

    def setup_reuse(self, shot):
        m = re.match(r"^@?([A-Za-z0-9_#-]+)$", str(shot.f["reuse"]).strip())
        if not m:
            raise PlanError(f"{shot.id}: reuse: {shot.f['reuse']!r} - write reuse: @shotid")
        src = self.lookup(m[1], shot)
        if src.nparts > 1 and "#" not in m[1]:
            raise PlanError(f"{shot.id}: {m[1]} is split into parts; reuse one part "
                            f"(@{m[1]}#1) or give it a larger max_seconds")
        if src.f.get("reuse"):
            raise PlanError(f"{shot.id}: reuse a generated shot, not another reuse")
        if src is shot:
            raise PlanError(f"{shot.id}: reuses itself")
        shot.reuse = src.id
        shot.wf = None
        shot.deps = {src.id}

    def gen_source(self, shot):
        return self.by_id[shot.reuse] if shot.reuse else shot

    def setup_continue(self, shot):
        """continue: @shot - carry on from the end of that clip instead of starting from an image.

        continue_mode: overlap (default) puts that clip's last frames (continue_frames, 9) in place
        at the start of this one and starts the shot after them: the new clip begins by repeating
        them, and the join cuts that repeat away. continue_mode: latent puts its last latent frames
        (continue_latents, 2) as a guide just before frame 0, without decoding them."""
        v = shot.f.get("continue")
        if v in (None, False, "", "no", "parts"):
            return
        wf = shot.wf
        mode = str(shot.f.get("continue_mode") or "overlap").strip().lower()
        if mode not in ("overlap", "latent"):
            raise PlanError(f"{shot.id}: continue_mode: {mode!r} - write overlap or latent")
        need = "IN_PREV_VIDEO" if mode == "overlap" else "IN_PREV_LATENT"
        if not wf.targets(need):
            shot.problem = shot.problem or (f"continue: workflow {wf.name} can't continue a clip this way "
                                            f"(continue_mode: {mode} needs a node titled {need})")
            return
        name = "prev" if v is True or str(v).strip() in ("yes", "true", "@prev") else str(v).strip()
        m = re.match(r"^@?([A-Za-z0-9_#-]+)$", name)
        if not m:
            raise PlanError(f"{shot.id}: continue: {v!r} - write continue: \"@prev\" or \"@shotid\"")
        t = self.lookup(m[1], shot, "last")
        if t.index >= shot.index:
            raise PlanError(f"{shot.id}: continue: can only carry on from an earlier shot, not {t.id}")
        g, last = self.ref_frame(("ref", t.id, ("last", 0)))
        if g.reuse or not g.wf:
            raise PlanError(f"{shot.id}: continue: {t.id} has no clip of its own")
        if mode == "overlap":
            n = int(shot.f.get("continue_frames") or 9)
            n = max(1, (n - 1) // 8 * 8 + 1)               # 8k+1: whole latent frames
            first = last - n + 1
            if first < 0:
                shot.problem = shot.problem or f"continue: {t.id} has fewer than {n} frames to carry on from"
                return
            shot.cont = (t, g, first, n, mode)
            shot.deps.add(g.id)
            return
        # latent frame 0 is the first video frame alone; latent frame k holds frames 8k-7 .. 8k
        tscale = 8
        lend = -(-last // tscale)
        count = min(int(shot.f.get("continue_latents") or 2), lend)
        if count < 1:
            shot.problem = shot.problem or f"continue: {t.id} is too short to continue from"
            return
        shot.cont = (t, g, lend - count + 1, count, mode)
        shot.deps.add(g.id)

    def setup_gen(self, shot):
        wf = shot.wf
        if wf.missing:
            shot.problem = f"workflow {wf.name}: {wf.missing}"
        self.setup_continue(shot)
        if shot.cont:
            # carry straight on: the overlap frames (or none) lead in, spare frames go at the end
            lead = shot.cont[3] if shot.cont[4] == "overlap" else 0
            shot.need, shot.total = wf.frames(shot.dur, lead_in=lead)
            shot.lead = lead
        else:
            shot.need, shot.total = wf.frames(shot.dur)
            shot.lead = shot.total - shot.need if wf.step > 1 else wf.lead_in
            # extra frames the frame rule forces on us go to the front, as lead-in
        seed = shot.f.get("seed")
        if seed is None:
            seed = int(hashlib.sha1(shot.base.encode()).hexdigest()[:8], 16) % 1_000_000_000
        shot.seed = int(seed) + shot.part - 1
        shot.image = None if shot.cont else self.image_spec(shot, shot.f.get("image"))
        if not shot.image and not shot.cont and wf.targets("IN_IMAGE") and not wf.optional("IN_IMAGE"):
            shot.problem = f"workflow {wf.name} needs a start image (image:)"
        if shot.image and shot.image[0] == "ref":
            shot.deps.add(self.gen_source(self.by_id[shot.image[1]]).id)
        if shot.f.get("end_image") and shot.part == shot.nparts:
            # first-to-last frame: the last part of the shot ends on this image
            if not wf.end and wf.targets("IN_END_IMAGE"):
                pass                    # the workflow does end frames itself
            elif not wf.end:
                shot.problem = shot.problem or (f"workflow {wf.name} has no end-frame variant "
                                                f"(add end_file: to it in the shot list)")
            else:
                shot.wf = wf = wf.end
                if wf.missing:
                    shot.problem = shot.problem or f"workflow {wf.name} (end frame): {wf.missing}"
            shot.end_image = self.image_spec(shot, shot.f.get("end_image"))
            if shot.end_image and shot.end_image[0] == "ref":
                shot.deps.add(self.gen_source(self.by_id[shot.end_image[1]]).id)
        if shot.f.get("ref_sheet") and str(shot.f["ref_sheet"]).strip().lower() not in ("none", "no", "off"):
            shot.ref_sheet = self.image_spec(shot, shot.f.get("ref_sheet"))
            if shot.ref_sheet and shot.ref_sheet[0] == "ref":
                shot.deps.add(self.gen_source(self.by_id[shot.ref_sheet[1]]).id)
            if not wf.targets("IN_REF_SHEET"):
                shot.problem = shot.problem or (f"ref_sheet: workflow {wf.name} takes no reference "
                                                f"sheet (no node titled IN_REF_SHEET)")
        for k, v in self.sets(shot).items():
            if isinstance(v, tuple) and v[0] == "ref":
                shot.deps.add(self.gen_source(self.by_id[v[1]]).id)
        audio = shot.f.get("audio", wf.audio)
        if audio not in ("vocals", "mix", "none"):
            raise PlanError(f"{shot.id}: audio must be vocals, mix or none")
        if audio == "vocals" and not self.vocals:
            raise PlanError(f"{shot.id}: workflow {wf.name} wants the vocal stem; "
                            f"add vocals: to the shots file (clipgen.py stems makes one)")
        shot.f["audio"] = audio
        if shot.lyrics and audio == "none":
            self.warn(f"{shot.id}: has sung lines but workflow {wf.name} gets no audio, "
                      f"so her lips won't follow the song")

    # ---- text
    def field_text(self, shot, name, stack):
        key = (shot.id, name)
        if key in stack:
            raise PlanError(f"text references loop: "
                            f"{' -> '.join(f'{a}.{b}' for a, b in stack + (key,))}")
        stack = stack + (key,)
        if name in ("lyrics", "sung", "duration", "end") and self._lengthless:
            return "*"                  # for the length-free key: these change when a cut moves in
        if name == "lyrics":
            return " / ".join(ln.text for ln in shot.lyrics)
        if name == "sung":
            return self.sung(shot)
        if name == "id":
            return shot.base
        if name == "part":
            return str(shot.part)
        if name in ("start", "end", "duration"):
            return f"{getattr(shot, 'dur' if name == 'duration' else name):.2f}"
        if name in shot.f and isinstance(shot.f[name], (str, int, float)) \
                and name not in ("image", "end_image", "ref_sheet", "continue", "reuse", "like", "at"):
            return self.expand(str(shot.f[name]), shot, stack)
        if name in self.vars:
            return self.expand(self.vars[name], shot, stack)
        if name in ("prompt", "negative", "scene", "action"):
            return ""
        return None

    def sung(self, shot):
        if not shot.lyrics:
            return ""
        t0 = shot.a0 if shot.wf else shot.start
        bits = [f'at {max(ln.start - t0, 0):.1f} s she sings "{ln.text}"' for ln in shot.lyrics]
        s = "; ".join(bits)
        return s[0].upper() + s[1:] + "."

    def expand(self, s, shot, stack=()):
        s = s.replace("{{", "\0").replace("}}", "\1")

        def rep(m):
            tok = m[1]
            if tok.startswith("@"):
                name, _, fld = tok[1:].partition(".")
                fld = fld or "prompt"
                if fld == "lyrics" and name in self.groups:
                    return " / ".join(ln.text for p in self.groups[name] for ln in p.lyrics)
                v = self.field_text(self.lookup(name, shot), fld, stack)
            else:
                v = self.field_text(shot, tok, stack)
            if v is None:
                raise PlanError(f"{shot.id}: unknown {{{tok}}}")
            return v

        out = TXT_REF.sub(rep, s)
        return re.sub(r"\s+", " ", out.replace("\0", "{").replace("\1", "}")).strip()

    def text(self, shot, name):
        return self.field_text(shot, name, ()) or ""

    # ---- images
    def image_spec(self, shot, val, stack=()):
        if val is None or val == "":
            return None
        v = str(val).strip()
        if not v.startswith("@"):
            return ("file", self.p(self.expand(v, shot)))
        m = IMG_REF.match(v)
        if not m:
            raise PlanError(f"{shot.id}: can't read {v!r} (use @shot.last, @shot.first, "
                            f"@shot.image, @shot.at:1.5, @prev.last)")
        name, which = m[1], m[2] or "last"
        if (shot.id, v) in stack:
            raise PlanError(f"{shot.id}: image reference loop via {v}")
        if which == "image":
            t = self.lookup(name, shot, "first")
            if t is shot:
                raise PlanError(f"{shot.id}: @{name}.image points at itself")
            return self.image_spec(t, t.f.get("image"), stack + ((shot.id, v),))
        if which.startswith("at:"):
            sec = float(which[3:])
            grp = self.groups[name] if name in self.groups else [self.lookup(name, shot)]
            g0 = grp[0].start
            part = next((p for p in grp if p.start - g0 <= sec < p.end - g0), grp[-1])
            t, k = part, ("at", sec - (part.start - g0))
        else:
            t = self.lookup(name, shot, which)
            k = (which, 0)
        if t is shot:
            raise PlanError(f"{shot.id}: {v} points at the shot itself")
        return ("ref", t.id, k)

    def ref_frame(self, ref):
        """(generator shot, frame index in its clip) for ('ref', id, (which, sec))."""
        t = self.by_id[ref[1]]
        g = self.gen_source(t)
        which, sec = ref[2]
        if t.reuse:
            need = max(1, math.ceil(t.dur * g.wf.fps - 1e-6))
        else:
            need = t.need
        if which == "first":
            k = 0
        elif which == "last":
            k = need - 1
        else:
            k = min(int(sec * g.wf.fps), need - 1)
        return g, g.lead + min(k, g.need - 1)

    def sets(self, shot):
        out = {}
        merged = dict(shot.wf.sets)
        merged.update(shot.f.get("set") or {})
        for k, v in merged.items():
            if not str(k).startswith("IN_"):
                raise PlanError(f"{shot.id}: set: keys must be IN_ markers, got {k}")
            if isinstance(v, str) and v.startswith("@"):
                out[k] = self.image_spec(shot, v)
            elif isinstance(v, str) and re.search(r"\.(png|jpe?g|webp|wav|mp3|flac|mp4)$", v, re.I):
                out[k] = ("file", self.p(self.expand(v, shot)))
            elif isinstance(v, str):
                out[k] = self.expand(v, shot)
            else:
                out[k] = v
        return out

    # ---- order and hashes
    def topo(self):
        indeg = {s.id: 0 for s in self.shots}
        users = {s.id: [] for s in self.shots}
        for s in self.shots:
            for d in s.deps:
                indeg[s.id] += 1
                users[d].append(s.id)
        ready = [s.id for s in self.shots if indeg[s.id] == 0]
        order = []
        while ready:
            ready.sort(key=lambda i: self.by_id[i].index)
            sid = ready.pop(0)
            order.append(self.by_id[sid])
            for u in users[sid]:
                indeg[u] -= 1
                if indeg[u] == 0:
                    ready.append(u)
        if len(order) != len(self.shots):
            stuck = [s for s in indeg if indeg[s] > 0]
            raise PlanError(f"shots depend on each other in a loop: {', '.join(stuck)}")
        return order

    def file_id(self, path, shot):
        if not path.exists():
            shot.problem = shot.problem or f"missing {path.relative_to(self.root) if path.is_relative_to(self.root) else path}"
            return None
        return sha_file(path)

    def compute_hash(self, shot):
        if shot.reuse:
            shot.hash = self.by_id[shot.reuse].hash
            shot.clip_hash = self.by_id[shot.reuse].clip_hash
            if self.by_id[shot.reuse].problem:
                shot.problem = f"reuses {shot.reuse}: {self.by_id[shot.reuse].problem}"
            return
        wf = shot.wf
        d = {"v": HASH_VERSION, "wf": wf.sha, "prompt": self.text(shot, "prompt"),
             "negative": self.text(shot, "negative"), "seed": shot.seed,
             "frames": shot.total, "fps": wf.fps, "w": wf.width, "h": wf.height}
        d["image"] = self.input_id(shot, shot.image)
        if shot.end_image:
            d["end"] = self.input_id(shot, shot.end_image)
        if shot.ref_sheet:
            d["ref"] = self.input_id(shot, shot.ref_sheet)
        if shot.cont:
            t, g, idx, n, mode = shot.cont
            if g.problem:
                shot.problem = shot.problem or f"continues {t.id}, which has: {g.problem}"
            d["cont"] = [g.clip_hash, idx, n] + ([] if mode == "latent" else [mode])
        d["sets"] = {k: self.input_id(shot, v) if isinstance(v, tuple) else v
                     for k, v in self.sets(shot).items()}
        if shot.f["audio"] != "none":
            src = self.vocals if shot.f["audio"] == "vocals" else self.song
            d["audio"] = [sha_file(src), round(shot.a0, 4), round(shot.total / wf.fps, 4)]
        if not self.text(shot, "prompt"):
            shot.problem = shot.problem or "no prompt"
        shot.hash = shot.clip_hash = sha_obj(d)[:16]
        # the same shot, made longer: a cut added later shortens a shot, and its clip still
        # fits (trimmed), as long as it starts at the same moment and needn't end on a frame
        if not shot.end_image:
            core = {k: v for k, v in d.items() if k not in ("frames", "audio", "prompt", "negative")}
            self._lengthless = True
            try:
                core["prompt"], core["negative"] = self.text(shot, "prompt"), self.text(shot, "negative")
            finally:
                self._lengthless = False
            core["start"] = round(shot.start, 4)
            core["audio"] = d["audio"][0] if "audio" in d else None
            shot.core = sha_obj(core)[:16]
            self.find_cover(shot)

    def clip_records(self):
        if self._records is None:
            self._records = []
            for j in sorted((self.work / "clips").glob("*.json")) if (self.work / "clips").is_dir() else []:
                try:
                    r = json.loads(j.read_text())
                except (OSError, ValueError):
                    continue
                if r.get("core") and j.with_suffix(".mp4").exists():
                    r["_path"] = j.with_suffix(".mp4")
                    self._records.append(r)
        return self._records

    def find_cover(self, shot):
        """Use a longer take of this shot if there is no clip of exactly this length."""
        if self.clip_path(shot).exists():
            return
        fits = [r for r in self.clip_records()
                if r["core"] == shot.core and not r.get("black") and r.get("need", 0) >= shot.need
                and (r.get("frames_got") or r.get("frames", 0)) >= r.get("lead", 0) + shot.need]
        if not fits:
            return
        r = max(fits, key=lambda r: r.get("created") or 0)
        shot.clip_hash, shot.lead, shot.total, shot.cover = r["hash"], int(r.get("lead", 0)), int(r["frames"]), True

    def input_id(self, shot, spec):
        if spec is None:
            return None
        if spec[0] == "file":
            return self.file_id(spec[1], shot)
        g, idx = self.ref_frame(spec)
        if g.problem:
            shot.problem = shot.problem or f"needs {g.id}, which has: {g.problem}"
        return [g.clip_hash, idx]

    # ---- paths
    def clip_path(self, shot):
        g = self.gen_source(shot)
        return self.work / "clips" / f"{safe(g.id)}_{g.clip_hash or g.hash}.mp4"

    def latent_path(self, shot):
        return self.clip_path(shot).with_suffix(".latent")

    def have(self, shot):
        return self.clip_path(shot).exists()


# ------------------------------------------------------------------- comfyui

class WebSocket:
    """Just enough of a WebSocket client (RFC 6455) to listen to ComfyUI."""

    def __init__(self, url, path, timeout=10):
        u = urllib.parse.urlparse(url)
        port = u.port or (443 if u.scheme == "https" else 80)
        sock = socket.create_connection((u.hostname, port), timeout=timeout)
        if u.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        key = base64.b64encode(uuid.uuid4().bytes).decode()
        sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {u.hostname}:{port}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                      f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise OSError("connection closed during handshake")
            buf += chunk
        head, _, self.buf = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise OSError("no websocket upgrade")
        sock.settimeout(None)
        self.sock = sock
        self.lock = threading.Lock()

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, opcode, payload=b""):
        mask = uuid.uuid4().bytes[:4]
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self.lock:
            self.sock.sendall(head + mask + data)

    def recv(self):
        """(opcode, payload) of the next whole message; None when closed."""
        parts, op = [], None
        while True:
            b0, b1 = self._read(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 8:
                return None
            if opcode == 9:
                self.send(10, data)
                continue
            if opcode == 10:
                continue
            if opcode:
                op = opcode
            parts.append(data)
            if fin:
                return op, b"".join(parts)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Comfy:
    def __init__(self, url, input_dir=None, timeout=4 * 3600, on_event=None, preview=None):
        self.url = url.rstrip("/")
        self.input_dir = Path(input_dir).expanduser() if input_dir else None
        self.timeout = timeout
        self.client_id = str(uuid.uuid4())
        self.on_event = on_event
        self.preview = preview
        self.ws = None
        self.progress = None

    def listen(self):
        """Follow progress and previews over ComfyUI's websocket; fine if that fails."""
        if self.ws:
            return
        try:
            self.ws = WebSocket(self.url, f"/ws?clientId={self.client_id}")
        except OSError:
            return
        threading.Thread(target=self._listen, args=(self.ws,), daemon=True).start()

    def _listen(self, ws):
        while True:
            try:
                msg = ws.recv()
            except (OSError, ValueError):
                msg = None
            if msg is None:
                if self.ws is ws:
                    self.ws = None
                return
            op, data = msg
            try:
                if op == 1:
                    m = json.loads(data)
                    if m.get("type") == "progress":
                        d = m["data"]
                        self.progress = (d.get("value"), d.get("max"), d.get("node"))
                        self.emit("progress", d)
                    elif m.get("type") == "executing":
                        self.emit("executing", m.get("data") or {})
                    elif m.get("type") == "VHS_latentpreview":
                        self.emit("anim", m.get("data") or {})
                elif op == 2 and len(data) > 8:
                    kind = struct.unpack(">I", data[:4])[0]
                    if kind == 1:
                        soi = data.find(b"\xff\xd8\xff", 8, 32)
                        if soi > 8:
                            # VideoHelperSuite frame: a frame index sits just before the JPEG
                            idx = struct.unpack(">I", data[soi - 4:soi])[0]
                            self.emit("frame", (idx, data[soi:]))
                        else:
                            fmt = struct.unpack(">I", data[4:8])[0]
                            self.emit("preview", ("image/png" if fmt == 2 else "image/jpeg", data[8:]))
                    elif kind == 4:
                        ml = struct.unpack(">I", data[4:8])[0]
                        meta = json.loads(data[8:8 + ml])
                        self.emit("preview", (meta.get("image_type", "image/jpeg"), data[8 + ml:]))
            except (ValueError, KeyError, struct.error):
                pass

    def emit(self, kind, data):
        if self.on_event:
            try:
                self.on_event(kind, data)
            except Exception:
                pass

    def close(self):
        ws, self.ws = self.ws, None
        if ws:
            ws.close()

    def req(self, path, data=None, headers=None):
        rq = urllib.request.Request(self.url + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(rq, timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            raise ComfyError(f"ComfyUI {path}: HTTP {e.code}\n{body[:4000]}")
        except urllib.error.URLError as e:
            raise ComfyError(f"can't reach ComfyUI at {self.url} ({e.reason}); is it running?")

    def upload(self, path, name):
        if self.input_dir:
            shutil.copyfile(path, self.input_dir / name)
            return name
        boundary = uuid.uuid4().hex
        body = b"".join([
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
            f"filename=\"{name}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode(),
            Path(path).read_bytes(),
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\n"
            f"true\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\n"
            f"input\r\n--{boundary}--\r\n".encode()])
        r = json.loads(self.req("/upload/image", body,
                                {"Content-Type": f"multipart/form-data; boundary={boundary}"}))
        return f"{r['subfolder']}/{r['name']}" if r.get("subfolder") else r["name"]

    def queue(self, api):
        self.listen()
        self.progress = None
        body = {"prompt": api, "client_id": self.client_id}
        if self.preview:
            # VideoHelperSuite, if installed, then sends every frame instead of only the first
            body["extra_data"] = {"preview_method": self.preview, "VHS_latentpreview": True,
                                  "VHS_latentpreviewrate": 0}
        r = json.loads(self.req("/prompt", json.dumps(body).encode(),
                                {"Content-Type": "application/json"}))
        if r.get("node_errors"):
            raise ComfyError(f"ComfyUI rejected the workflow: {json.dumps(r['node_errors'])[:3000]}")
        return r["prompt_id"]

    def status(self, pid):
        """('done', outputs), ('error', message), ('waiting', None) or ('gone', None)."""
        h = json.loads(self.req(f"/history/{pid}"))
        if pid in h:
            st = h[pid].get("status") or {}
            if st.get("status_str") == "error":
                msgs = [m[1] for m in st.get("messages", []) if m and m[0] == "execution_error"]
                detail = "; ".join(f"{m.get('node_type')} (node {m.get('node_id')}): "
                                   f"{m.get('exception_message', '').strip()}" for m in msgs)
                if any(m and m[0] == "execution_interrupted" for m in st.get("messages", [])):
                    detail = detail or "interrupted"
                return "error", f"generation failed: {detail or st}"
            if st.get("completed", True):
                return "done", h[pid].get("outputs") or {}
        q = json.loads(self.req("/queue"))
        ids = [x[1] for x in q.get("queue_running", []) + q.get("queue_pending", []) if len(x) > 1]
        return ("waiting", None) if pid in ids else ("gone", None)

    def wait(self, pid, label):
        t0 = last_q = time.time()
        while True:
            h = json.loads(self.req(f"/history/{pid}"))
            if pid in h or time.time() - last_q > 15:
                last_q = time.time()
                st, data = self.status(pid)
                if st == "error":
                    raise ComfyError(data)
                if st == "done":
                    print(f"\r    {label}: done in {time.time() - t0:.0f} s" + " " * 20)
                    return data
                if st == "gone":
                    raise ComfyError("ComfyUI no longer has this job (was it restarted or cleared?)")
            if time.time() - t0 > self.timeout:
                raise ComfyError("timed out waiting for ComfyUI")
            step = f", step {self.progress[0]}/{self.progress[1]}" if self.progress else ""
            print(f"\r    {label}: {time.time() - t0:.0f} s{step}   ", end="", flush=True)
            time.sleep(1)

    def run(self, api, label):
        return self.wait(self.queue(api), label)

    def download(self, info, dest):
        q = urllib.parse.urlencode({"filename": info["filename"], "subfolder": info.get("subfolder", ""),
                                    "type": info.get("type", "output")})
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(self.req("/view?" + q))
        return tmp


def pick_video(outputs, out_nodes):
    files = []
    for nid in (out_nodes or list(outputs)):
        for v in (outputs.get(nid) or {}).values():
            if isinstance(v, list):
                files += [it for it in v if isinstance(it, dict) and "filename" in it
                          and Path(it["filename"]).suffix.lower() in VIDEO_EXT]
    if not files:
        return None
    return sorted(files, key=lambda it: (it.get("type") != "output",
                                         VIDEO_EXT.index(Path(it["filename"]).suffix.lower())))[0]


# ------------------------------------------------------------------ media

def wav48(src, work):
    """The stem converted once to 48 kHz 16-bit stereo, for exact slicing."""
    dst = work / "audio" / f"{sha_file(src)[:16]}.wav"
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vn", "-ac", "2", "-ar", "48000",
             "-c:a", "pcm_s16le", dst.with_suffix(".tmp.wav")], "ffmpeg")
        dst.with_suffix(".tmp.wav").rename(dst)
    return dst


def slice_wav(src, dst, t0, dur):
    with wave.open(str(src)) as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        f0, fn = round(t0 * sr), round(dur * sr)
        a, b = max(0, f0), min(n, f0 + fn)
        w.setpos(min(a, n))
        data = w.readframes(max(0, b - a))
    pre = max(0, -f0)
    post = max(0, fn - pre - max(0, b - a))

    def hiss(samples):
        # +-1 LSB instead of exact digital silence: log-mel audio encoders can turn
        # exact zeros into -inf, and that ends up as NaN in the generated audio
        if sw != 2:
            return b"\0" * (samples * sw)
        return array.array("h", [(x % 3) - 1 for x in os.urandom(samples)]).tobytes()
    if data and not any(data):
        data = hiss(len(data) // sw)
    with wave.open(str(dst), "wb") as o:
        o.setnchannels(ch)
        o.setsampwidth(sw)
        o.setframerate(sr)
        o.writeframes(hiss(pre * ch) + data + hiss(post * ch))


def mean_luma(path):
    """Average brightness (0-255) over a few frames, or None if it can't be measured."""
    r = sp(["ffmpeg", "-v", "info", "-i", str(path), "-vf",
                        "select='not(mod(n\\,12))',signalstats,metadata=print:key=lavfi.signalstats.YAVG",
                        "-an", "-f", "null", "-"], capture_output=True, text=True)
    vals = [float(v) for v in re.findall(r"lavfi\.signalstats\.YAVG=([\d.]+)", r.stderr)]
    return sum(vals) / len(vals) if vals else None


def extract_frame(clip, idx, dst):
    n = count_frames(clip)
    idx = max(0, min(idx, n - 1))
    run(["ffmpeg", "-y", "-v", "error", "-i", clip, "-vf", f"select=eq(n\\,{idx})",
         "-frames:v", "1", "-fps_mode", "passthrough", dst], "ffmpeg")


# ------------------------------------------------------------------ images

REF_MARKERS = ["IN_IMAGE", "IN_IMAGE2", "IN_IMAGE3"]


def drop_node(api, nid):
    """Remove a loader and every input that links to it (for optional reference images)."""
    api.pop(nid, None)
    for n in api.values():
        for k in [k for k, v in n.get("inputs", {}).items() if is_link(v) and str(v[0]) == str(nid)]:
            del n["inputs"][k]


# the sizes ComfyUI's FluxKontextImageScale picks from (about one megapixel)
KONTEXT_SIZES = [(672, 1568), (688, 1504), (720, 1456), (752, 1392), (800, 1328), (832, 1248), (880, 1184),
                 (944, 1104), (1024, 1024), (1104, 944), (1184, 880), (1248, 832), (1328, 800), (1392, 752),
                 (1456, 720), (1504, 688), (1568, 672)]


def edit_size(path):
    """The output size an edit gets when none is asked: the Kontext size nearest image 1's shape."""
    try:
        st = probe(path)["streams"][0]
        aspect = int(st["width"]) / int(st["height"])
    except (KeyError, IndexError, ValueError, ZeroDivisionError, RuntimeError, TypeError):
        return 1024, 1024
    return min(KONTEXT_SIZES, key=lambda wh: abs(wh[0] / wh[1] - aspect))


def make_images(pr, kind, prompt, negative=None, refs=(), width=None, height=None, seed=None,
                batch=1, shot=None, on_event=None):
    """Run an image workflow (generate: Qwen-Image 2512, edit: Qwen-Image-Edit 2511 by default).

    refs are image files for IN_IMAGE, IN_IMAGE2, IN_IMAGE3; unused ones are unplugged. Returns
    (paths of the saved images in the project's images/ folder, seed)."""
    spec = (pr.cfg.get("images") or {}).get(kind) or {"file": IMAGE_WORKFLOWS[kind]}
    spec = dict(spec) if isinstance(spec, dict) else {"file": spec}
    wf = load_workflow(kind, dict(spec, fps=spec.get("fps", 1)), pr.root)
    if wf.missing:
        raise PlanError(f"image workflow {kind}: {wf.missing}")
    text = pr.expand(prompt, shot) if shot else re.sub(r"\{(\w+)\}", lambda m: pr.vars.get(m[1], m[0]), prompt)
    if not text.strip():
        raise PlanError("write a prompt first")
    api = copy.deepcopy(wf.api)
    comfy = Comfy(pr.comfy_url, pr.comfy_input, on_event=on_event,
                  preview=pr.comfy_preview if on_event else None)
    comfy.req("/system_stats")
    seed = int(seed) if seed not in (None, "") else int.from_bytes(os.urandom(6), "big")
    # several images are made one after another (seed, seed+1, ...), not as one batch: a batch
    # samples and decodes them all at once, which needs several times the memory on 16 GB
    count = max(1, min(8, int(batch or 1)))
    values = {"IN_PROMPT": text, "IN_SEED": seed, "IN_BATCH": 1}
    if negative is not None and str(negative).strip():
        values["IN_NEGATIVE"] = str(negative)
    refs = [Path(r) for r in refs if r]
    if not (width and height) and refs and wf.targets("IN_WIDTH"):
        width, height = edit_size(refs[0])       # no size asked: follow the image to change
    if width and height:
        values["IN_WIDTH"], values["IN_HEIGHT"] = int(width) // 16 * 16, int(height) // 16 * 16
    for i, m in enumerate(REF_MARKERS):
        targets = wf.targets(m)
        if i < len(refs):
            if not targets:
                raise PlanError(f"the {kind} workflow takes {i} reference image{'s' if i != 1 else ''}, not {len(refs)}")
            # named after the content, so the board can tell which image this was
            name = f"clipgen_ref_{sha_file(refs[i])[:16]}{refs[i].suffix.lower()}"
            values[m] = comfy.upload(refs[i], name)
        elif targets:
            if i == 0:
                raise PlanError(f"the {kind} workflow needs an image to work on")
            for nid, _ in targets:
                drop_node(api, nid)
    for marker, val in values.items():
        for nid, key in wf.targets(marker):
            if nid in api:
                api[nid]["inputs"][key] = val
    outs = [nid for nid, _ in find_markers(api).get("OUT_IMAGE", [])]
    for nid in outs or list(api):
        if "filename_prefix" in api[nid].get("inputs", {}):
            api[nid]["inputs"]["filename_prefix"] = f"clipgen/{kind}"
    print(f"{kind}: {text[:100]}{'...' if len(text) > 100 else ''}  (seed {seed})")
    out_dir = pr.root / "images"
    out_dir.mkdir(exist_ok=True)
    paths = []
    stem = stamp_name(kind)
    try:
        for k in range(count):
            job = copy.deepcopy(api)
            for nid, key in wf.targets("IN_SEED"):
                if nid in job:
                    job[nid]["inputs"][key] = seed + k
            label = kind if count == 1 else f"{kind} {k + 1}/{count}"
            outputs = comfy.wait(comfy.queue(job), label)
            files = [it for nid in (outs or list(outputs)) for it in (outputs.get(nid) or {}).get("images", [])
                     if isinstance(it, dict) and it.get("type", "output") == "output"]
            if not files:
                raise ComfyError("the workflow finished but saved no image (needs a Save Image node)")
            for it in files:
                dst = out_dir / f"{stem}_{len(paths) + 1}{Path(it['filename']).suffix or '.png'}"
                comfy.download(it, dst).rename(dst)
                paths.append(dst)
                luma = mean_luma(dst)
                if luma is not None and luma < 19:      # 16 is black after the YUV conversion
                    print(f"    warning: {dst.name} (seed {seed + k}) came out black: the numbers went NaN, "
                          f"in sampling or in the VAE decode; see 'Black images' in the README")
        print(f"saved {len(paths)} image{'s' if len(paths) != 1 else ''} in {out_dir.name}/")
        return paths, seed
    finally:
        comfy.close()


# ------------------------------------------------------------------ render

def materialize(pr, spec, shot):
    if spec[0] == "file":
        if not spec[1].exists():
            raise PlanError(f"{shot.id}: missing {spec[1]}")
        return spec[1]
    g, idx = pr.ref_frame(spec)
    clip = pr.clip_path(g)
    if not clip.exists():
        raise PlanError(f"{shot.id}: needs a frame of {g.id}, which isn't rendered")
    dst = pr.work / "frames" / f"{safe(g.id)}_{g.clip_hash}_{idx}.png"
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        extract_frame(clip, idx, dst)
    return dst


def patch(pr, shot, comfy, dry=False):
    wf = shot.wf
    api = copy.deepcopy(wf.api)
    h = shot.hash[:12]
    tag = f"clipgen_{safe(shot.id)}_{h}"
    values = {}

    def upload(path, kind):
        name = f"{tag}_{kind}{path.suffix}"
        return name if dry else comfy.upload(path, name)

    if shot.image:
        values["IN_IMAGE"] = upload(materialize(pr, shot.image, shot) if not dry else Path("x.png"), "img")
    if shot.end_image:
        values["IN_END_IMAGE"] = upload(materialize(pr, shot.end_image, shot) if not dry else Path("x.png"), "end")
    if shot.ref_sheet:
        values["IN_REF_SHEET"] = upload(materialize(pr, shot.ref_sheet, shot) if not dry else Path("x.png"), "sheet")
    if shot.cont and shot.cont[4] == "overlap":
        t, g, idx, n, _ = shot.cont
        if dry:
            values["IN_PREV_VIDEO"] = f"{tag}_prev.mp4"
        else:
            ov = pr.work / "frames" / f"{safe(g.id)}_{g.clip_hash}_overlap_{idx}_{n}.mp4"
            if not ov.exists():
                ov.parent.mkdir(parents=True, exist_ok=True)
                tmp = ov.with_name(f".{ov.stem}_{secrets.token_hex(3)}.mp4")
                run(["ffmpeg", "-y", "-v", "error", "-nostdin", "-i", pr.clip_path(g),
                     "-vf", f"select='between(n\\,{idx}\\,{idx + n - 1})',setpts=N/FRAME_RATE/TB",
                     "-frames:v", str(n), "-c:v", "libx264", "-crf", "4", "-pix_fmt", "yuv420p", "-an", tmp], "ffmpeg")
                os.replace(tmp, ov)
            values["IN_PREV_VIDEO"] = upload(ov, "prev")
    elif shot.cont:
        t, g, idx, n, _ = shot.cont
        lat = pr.latent_path(g)
        if not dry and not lat.exists():
            raise PlanError(f"{shot.id}: continues {t.id}, but there is no latent of that clip "
                            f"(it was made before latents were kept, or by a workflow without "
                            f"OUT_LATENT): render {g.id} again")
        values["IN_PREV_LATENT"] = upload(lat, "prev") if not dry else f"{tag}_prev.latent"
        values["IN_PREV_INDEX"] = idx
        values["IN_PREV_COUNT"] = n
        values["IN_PREV_AT"] = -n
    if shot.f["audio"] != "none":
        src = pr.vocals if shot.f["audio"] == "vocals" else pr.song
        if dry:
            values["IN_AUDIO"] = f"{tag}_audio.wav"
        else:
            wav = pr.work / "audio" / f"{tag}.wav"
            slice_wav(wav48(src, pr.work), wav, shot.a0, shot.total / wf.fps)
            values["IN_AUDIO"] = upload(wav, "audio")
    values["IN_PROMPT"] = pr.text(shot, "prompt")
    neg = pr.text(shot, "negative")
    if neg:
        values["IN_NEGATIVE"] = neg
    values["IN_FRAMES"] = shot.total
    values["IN_SECONDS"] = round(shot.total / wf.fps, 4)
    values["IN_FPS"] = wf.fps if wf.fps != int(wf.fps) else int(wf.fps)
    values["IN_SEED"] = shot.seed
    if wf.width:
        values["IN_WIDTH"] = int(wf.width)
    if wf.height:
        values["IN_HEIGHT"] = int(wf.height)
    for k, v in pr.sets(shot).items():
        if isinstance(v, tuple):
            values[k] = upload(materialize(pr, v, shot) if not dry else Path("x.png"), k.lower())
        else:
            values[k] = v

    applied = []
    for marker, val in values.items():
        targets = wf.targets(marker)
        if not targets:
            if marker in ("IN_PROMPT", "IN_IMAGE", "IN_AUDIO", "IN_END_IMAGE") \
                    or marker in (shot.f.get("set") or {}) or marker in wf.sets:
                raise PlanError(f"{shot.id}: workflow {wf.name} has no node titled {marker}")
            continue
        for nid, key in targets:
            api[nid]["inputs"][key] = val
            applied.append((marker, nid, key, val))
    skip = [m for m in find_needs(api) if m not in values]
    for nid in leave_out(api, skip):
        applied.append(("(left out)", nid, "-", ", ".join(skip)))
    out_nodes = [nid for nid, _ in find_markers(api).get("OUT_VIDEO", [])]
    for nid in out_nodes or list(api):
        if "filename_prefix" in api[nid].get("inputs", {}) and not is_link(api[nid]["inputs"]["filename_prefix"]):
            api[nid]["inputs"]["filename_prefix"] = f"clipgen/{tag}"
    return api, out_nodes, applied


_pending_lock = threading.Lock()


def pending_read(pr):
    try:
        return json.loads((pr.work / "pending.json").read_text())
    except (OSError, ValueError):
        return []


def pending_update(pr, fn):
    """Change the list of jobs queued in ComfyUI but not yet collected, atomically."""
    with _pending_lock:
        lst = fn(pending_read(pr))
        path = pr.work / "pending.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"pending.{secrets.token_hex(3)}.tmp")
        tmp.write_text(json.dumps(lst, indent=1))
        tmp.replace(path)


def end_meta(pr, s):
    if not s.end_image:
        return {}
    if s.end_image[0] == "file":
        p = s.end_image[1]
        return {"end_image": str(p.relative_to(pr.root)) if p.is_relative_to(pr.root) else str(p),
                "end_id": "i" + sha_file(p)[:16] if p.exists() else None}
    g, idx = pr.ref_frame(s.end_image)
    fp = pr.work / "frames" / f"{safe(g.id)}_{g.clip_hash}_{idx}.png"
    return {"end_image": f"{g.id} frame {idx}", "end_id": "i" + sha_file(fp)[:16] if fp.exists() else "c" + g.clip_hash}


def spec_name(pr, spec):
    if spec[0] == "file":
        p = spec[1]
        return str(p.relative_to(pr.root)) if p.is_relative_to(pr.root) else str(p)
    g, idx = pr.ref_frame(spec)
    return f"{g.id} frame {idx}"


def clip_meta(pr, s):
    """What a clip was made from; stored next to it so older takes stay explainable."""
    image, start_id = None, None
    if s.image and s.image[0] == "file":
        image = str(s.image[1].relative_to(pr.root)) if s.image[1].is_relative_to(pr.root) else str(s.image[1])
        if s.image[1].exists():
            start_id = "i" + sha_file(s.image[1])[:16]
    elif s.image:
        g, idx = pr.ref_frame(s.image)
        fp = pr.work / "frames" / f"{safe(g.id)}_{g.clip_hash}_{idx}.png"
        image = f"{g.id} frame {idx}"
        start_id = "i" + sha_file(fp)[:16] if fp.exists() else "c" + g.clip_hash
    return {"v": 1, "shot": s.id, "base": s.base, "hash": s.hash, "core": s.core, "seed": s.seed,
            "prompt": pr.text(s, "prompt"), "negative": pr.text(s, "negative"),
            "workflow": s.wf.name, "frames": s.total, "lead": s.lead, "need": s.need,
            "fps": s.wf.fps, "start": s.start, "end": s.end, "image": image, "start_id": start_id,
            **end_meta(pr, s),
            **({"ref_sheet": spec_name(pr, s.ref_sheet)} if s.ref_sheet else {}),
            **({"continues": s.cont[0].id, "cont_id": "c" + s.cont[1].clip_hash} if s.cont else {}),
            "entry": json.loads(json.dumps(pr.raw.get(s.base, {}), default=str))}


def collect(pr, comfy, entry, outputs):
    """Download a finished job's video to its clip path and write the clip's record."""
    info = pick_video(outputs, entry.get("out_nodes"))
    if not info:
        raise ComfyError("the workflow finished but saved no video (needs a SaveVideo / Video Combine node)")
    dst = Path(entry["clip"])
    dst.parent.mkdir(parents=True, exist_ok=True)
    comfy.download(info, dst).rename(dst)
    lat = next((x for o in outputs.values() for x in (o.get("latents") or [])), None)
    if lat:              # the clip's latent, for shots that continue from it (continue:)
        comfy.download(lat, dst.with_suffix(".latent")).rename(dst.with_suffix(".latent"))
    meta = dict(entry.get("meta") or {})
    meta.update({"created": time.time(), "prompt_id": entry["prompt_id"], "frames_got": count_frames(dst)})
    luma = mean_luma(dst)
    if luma is not None and luma < 19:        # 16 is black in limited-range video
        print(f"    warning: {entry['shot']} came out black (average brightness {luma:.1f}); "
              f"this usually means NaNs during sampling: try another seed, or check the model precision")
        meta["black"] = True
    dst.with_suffix(".json").write_text(json.dumps(meta, indent=1))
    return dst


def recover(pr, comfy=None):
    """Collect jobs that finished in ComfyUI while nobody was waiting for them."""
    comfy = comfy or Comfy(pr.comfy_url, pr.comfy_input)
    done = []
    for e in pending_read(pr):
        if e.get("comfy") != comfy.url:
            continue
        try:
            st, data = comfy.status(e["prompt_id"])
        except ComfyError:
            return done            # ComfyUI not reachable now; try again later
        if st == "waiting":
            continue
        if st == "done" and not Path(e["clip"]).exists():
            try:
                collect(pr, comfy, e, data)
                print(f"recovered {e['shot']} from ComfyUI")
                done.append(e["shot"])
            except (ComfyError, OSError, RuntimeError) as err:
                print(f"could not recover {e['shot']}: {err}")
        elif st == "error":
            print(f"{e['shot']}: {data}")
        pending_update(pr, lambda lst: [x for x in lst if x["prompt_id"] != e["prompt_id"]])
    return done


def render(pr, only=None, dry=False, stop=None, on_event=None):
    want = None
    if only:
        want = set()

        def add(sid):
            s = pr.by_id[sid]
            g = pr.gen_source(s)
            if g.id in want:
                return
            want.add(g.id)
            for d in g.deps:
                if not pr.have(pr.by_id[d]):
                    add(d)
        for o in only:
            ids = [p.id for p in pr.groups[o]] if o in pr.groups else [o] if o in pr.by_id else None
            if not ids:
                raise PlanError(f"--only {o}: no such shot")
            for i in ids:
                add(i)
    todo = [s for s in pr.order if not s.reuse and not pr.have(s) and (want is None or s.id in want)]
    if not todo:
        print("Every shot is already rendered.")
        return []
    comfy = Comfy(pr.comfy_url, pr.comfy_input, on_event=on_event,
                  preview=pr.comfy_preview if on_event else None)
    if not dry:
        comfy.req("/system_stats")
        if recover(pr, comfy):
            todo = [x for x in todo if not pr.have(x)]
    try:
        return _render(pr, todo, comfy, dry, stop, on_event)
    finally:
        comfy.close()


def _render(pr, todo, comfy, dry, stop, on_event):
    failed = set()
    for i, s in enumerate(todo, 1):
        if stop and stop():
            print("Stopped.")
            failed.update(x.id for x in todo[i - 1:])
            break
        label = f"[{i}/{len(todo)}] {s.id}"
        if on_event:
            on_event("shot", s.id)
        print(f"{label}  {fmt_t(s.start)}-{fmt_t(s.end)}  {s.wf.name}  {s.total} frames  seed {s.seed}")
        bad = [d for d in s.deps if d in failed]
        if bad or s.problem:
            print(f"    skipped: {s.problem or 'needs ' + ', '.join(bad)}")
            failed.add(s.id)
            continue
        entry = None
        try:
            if dry:
                api, out_nodes, applied = patch(pr, s, comfy, dry)
                for m, nid, key, val in applied:
                    sval = str(val)
                    print(f"    {m:<11} node {nid}.{key} = {sval[:90]}{'...' if len(sval) > 90 else ''}")
                continue
            # a job for exactly this clip may still be running from an earlier session
            entry = next((e for e in pending_read(pr) if e["hash"] == s.hash and e.get("comfy") == comfy.url), None)
            if entry and comfy.status(entry["prompt_id"])[0] in ("waiting", "done"):
                print("    already queued in ComfyUI earlier; waiting for that job")
            else:
                if entry:
                    pending_update(pr, lambda lst: [x for x in lst if x["prompt_id"] != entry["prompt_id"]])
                api, out_nodes, applied = patch(pr, s, comfy, dry)
                pid = comfy.queue(api)
                entry = {"prompt_id": pid, "shot": s.id, "hash": s.hash, "clip": str(pr.clip_path(s)),
                         "out_nodes": out_nodes, "comfy": comfy.url, "queued": time.time(),
                         "meta": clip_meta(pr, s)}
                pending_update(pr, lambda lst: lst + [entry])
            outputs = comfy.wait(entry["prompt_id"], label)
            dst = collect(pr, comfy, entry, outputs)
            pending_update(pr, lambda lst: [x for x in lst if x["prompt_id"] != entry["prompt_id"]])
            got = count_frames(dst)
            if got < s.lead + s.need:
                print(f"    note: got {got} frames, asked for {s.total}; the end is held on the last frame")
        except (ComfyError, PlanError, RuntimeError) as e:
            print(f"    FAILED: {e}")
            failed.add(s.id)
            if entry:
                pending_update(pr, lambda lst: [x for x in lst if x["prompt_id"] != entry["prompt_id"]])
    return sorted(failed)


# --------------------------------------------------------------------- join

def norm_clip(pr, shot, N, preview):
    F, W, H = pr.F, pr.W, pr.H
    if pr.fit == "pad":
        scale = (f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,"
                 f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2")
    else:
        scale = (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
                 f"crop={W}:{H}")
    tail = f"{scale},setsar=1,tpad=stop_mode=clone:stop={N},trim=end_frame={N},format=yuv420p"
    enc = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-r", str(F),
           "-video_track_timescale", "90000"]
    if pr.have(shot):
        g = pr.gen_source(shot)
        clip = pr.clip_path(shot)
        key = sha_obj([g.clip_hash, g.lead, N, F, W, H, pr.fit])[:16]
        dst = pr.work / "norm" / f"{key}.mp4"
        if not dst.exists():
            vf = f"trim=start_frame={g.lead},setpts=N/({g.wf.fps}*TB),fps={F},{tail}"
            run(["ffmpeg", "-y", "-v", "error", "-i", clip, "-vf", vf, *enc, dst], "ffmpeg")
        return dst, "clip"
    if not preview:
        return None, "missing"
    img = None
    if not shot.reuse and shot.image and shot.image[0] == "file" and shot.image[1].exists():
        img = shot.image[1]
    dst = pr.work / "norm" / f"still_{sha_obj([str(img), img and sha_file(img), N, F, W, H, pr.fit])[:16]}.mp4"
    if not dst.exists():
        if img:
            run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(F), "-i", img,
                 "-vf", f"fps={F},{tail}", "-frames:v", str(N), *enc, dst], "ffmpeg")
        else:
            run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x202020:s={W}x{H}:r={F}",
                 "-vf", tail, "-frames:v", str(N), *enc, dst], "ffmpeg")
    return dst, "still" if img else "blank"


def srt_time(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def join(pr, preview=False):
    for d in ("norm", "tmp"):
        (pr.work / d).mkdir(parents=True, exist_ok=True)
    F = pr.F
    bounds = [round(s.start * F) for s in pr.shots] + [round(pr.song_dur * F)]
    parts, kinds, missing = [], {}, []
    for s, f0, f1 in zip(pr.shots, bounds, bounds[1:]):
        path, kind = norm_clip(pr, s, f1 - f0, preview)
        if path is None:
            missing.append(s.id)
            continue
        parts.append(path)
        kinds[kind] = kinds.get(kind, 0) + 1
    if missing:
        raise PlanError(f"not rendered yet: {', '.join(missing)} (render them, or join --preview)")
    lst = pr.work / "tmp" / f"{stamp_name('concat')}.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    video = pr.work / "tmp" / f"{stamp_name('video')}.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", video], "ffmpeg")
    pr.out_dir.mkdir(parents=True, exist_ok=True)
    out = pr.out_dir / (stamp_name(pr.song.stem, "_preview" if preview else "") + ".mp4")
    af = []
    if pr.loudness is not None:
        r = sp(["ffmpeg", "-hide_banner", "-i", str(pr.song), "-af",
                            f"loudnorm=I={pr.loudness}:TP=-1:LRA=11:print_format=json",
                            "-f", "null", "-"], capture_output=True, text=True)
        m = re.findall(r"\{[^{}]*\}", r.stderr)
        if m:
            j = json.loads(m[-1])
            af = ["-af", f"loudnorm=I={pr.loudness}:TP=-1:LRA=11:measured_I={j['input_i']}:"
                         f"measured_TP={j['input_tp']}:measured_LRA={j['input_lra']}:"
                         f"measured_thresh={j['input_thresh']}:offset={j['target_offset']}:linear=true"]
    run(["ffmpeg", "-y", "-v", "error", "-i", video, "-i", pr.song, "-map", "0:v:0", "-map", "1:a:0",
         "-c:v", "copy", *af, "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
         "-t", f"{pr.song_dur:.6f}", "-movflags", "+faststart", out], "ffmpeg")
    video.unlink()
    lst.unlink()
    cues = [(ln.start, ln.end, ln.text) for ln in pr.lines]
    if preview:
        cues += [(s.start, min(s.start + 1.5, s.end), f"[{s.id}]") for s in pr.shots]
        cues.sort()
    out.with_suffix(".srt").write_text("".join(
        f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{t}\n\n" for i, (a, b, t) in enumerate(cues, 1)))
    n = count_frames(out)
    print(f"Wrote {out}  ({n} frames at {F} fps, {fmt_t(n / F)}; "
          + ", ".join(f"{v} {k}{'s' if v > 1 else ''}" for k, v in kinds.items()) + ")")
    if n != bounds[-1]:
        print(f"warning: expected {bounds[-1]} frames")
    return out


# --------------------------------------------------------------------- plan

def show_plan(pr, verbose=False):
    print(f"{pr.song.name}: {fmt_t(pr.song_dur)}, {len(pr.lines)} timed lines, "
          f"{len(pr.shots)} shots, output {pr.W}x{pr.H} @ {pr.F} fps\n")
    print(f"{'shot':<12}{'start':>8}{'len':>7}  {'workflow':<10}{'frames':>7}  {'status':<10} lyrics / source")
    for s in pr.shots:
        if s.reuse:
            wfn, fr = "reuse", ""
        else:
            wfn, fr = s.wf.name, str(s.total)
        status = "ready" if pr.have(s) else ("PROBLEM" if s.problem else "to do")
        what = f"= {s.reuse}" if s.reuse else " / ".join(ln.text for ln in s.lyrics)
        print(f"{s.id:<12}{fmt_t(s.start):>8}{s.dur:>6.2f}s  {wfn:<10}{fr:>7}  {status:<10} {what[:60]}")
        if s.problem:
            print(f"{'':<12}  ! {s.problem}")
        if verbose and not s.reuse:
            img = s.image
            src = "none (carries on from the clip before)" if s.cont else "none" if not img else (str(img[1].name) if img[0] == "file" else
                                         f"{img[1]} frame {pr.ref_frame(img)[1]}")
            print(f"{'':<12}  image:  {src}")
            if s.end_image:
                e = s.end_image
                print(f"{'':<12}  ends on: {e[1].name if e[0] == 'file' else f'{e[1]} frame {pr.ref_frame(e)[1]}'}")
            if s.ref_sheet:
                print(f"{'':<12}  sheet:  {spec_name(pr, s.ref_sheet)}")
            if s.cont:
                c = s.cont
                print(f"{'':<12}  continues {c[0].id} " + (f"(its frames {c[2]}..{c[2] + c[3] - 1}, repeated as lead-in)"
                      if c[4] == "overlap" else f"(its latent frames {c[2]}..{c[2] + c[3] - 1})"))
            print(f"{'':<12}  prompt: {pr.text(s, 'prompt')}")
            if s.deps:
                print(f"{'':<12}  after:  {', '.join(sorted(s.deps))}")
    for w in pr.warnings:
        print(f"warning: {w}")
    todo = [s for s in pr.order if not s.reuse and not pr.have(s)]
    secs = sum(s.total / s.wf.fps for s in todo)
    print(f"\n{len(todo)} shots to render ({secs:.0f} s of video).")


def check_workflow(path):
    wf = load_workflow("check", {"file": str(path), "fps": 24}, Path.cwd())
    print(f"{path}: {len(wf.api)} nodes")
    for marker in ["IN_PROMPT", "IN_NEGATIVE", "IN_IMAGE", "IN_AUDIO", "IN_FRAMES", "IN_SECONDS",
                   "IN_FPS", "IN_SEED", "IN_WIDTH", "IN_HEIGHT"] + \
            sorted(m for m in find_markers(wf.api) if m not in MARKER_KEYS):
        try:
            t = wf.targets(marker)
        except PlanError as e:
            print(f"  {marker:<12} ERROR: {e}")
            continue
        if t:
            desc = ", ".join(f"node {nid} {wf.api[nid].get('class_type')}.{k}"
                             f" (now {str(wf.api[nid]['inputs'][k])[:40]!r})" for nid, k in t)
            auto = "" if marker in find_markers(wf.api) else "  [found without a title]"
            print(f"  {marker:<12} {desc}{auto}")
        else:
            print(f"  {marker:<12} -")
    for m, ids in sorted(find_needs(wf.api).items()):
        print(f"  optional     without {m} these are left out: {', '.join(ids)}")
    outs = find_markers(wf.api).get("OUT_VIDEO")
    savers = [nid for nid, n in wf.api.items() if "filename_prefix" in n.get("inputs", {})]
    print(f"  {'OUT_VIDEO':<12} " + (", ".join(f"node {nid}" for nid, _ in outs) if outs else
                                     f"(untitled: any video saved by node {', '.join(savers) or '?'})"))
    if "IN_PROMPT" not in find_markers(wf.api):
        print("  -> title the positive prompt node IN_PROMPT")
    if not wf.targets("IN_FRAMES") and not wf.targets("IN_SECONDS") and "OUT_IMAGE" not in find_markers(wf.api):
        print("  -> title the node that sets the clip length IN_FRAMES (or IN_SECONDS)")


# --------------------------------------------------------------------- init

# ---------------------------------------------------------------- seams
SEAM_W, SEAM_H = 192, 108          # size the frames are compared at


def clip_frames(path, first, n, w=SEAM_W, h=SEAM_H):
    """n frames from first on, as grey w x h bytes each (frames past the end are left out)."""
    r = sp(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-vf",
            f"select='between(n\\,{first}\\,{first + n - 1})',scale={w}:{h}:flags=area,format=gray",
            "-fps_mode", "passthrough", "-f", "rawvideo", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[-2000:])
    size = w * h
    return [r.stdout[i:i + size] for i in range(0, len(r.stdout) - size + 1, size)]


def mad(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def seams(pr, out_dir=None, k=4):
    """How clean each cut between two rendered clips is.

    For every cut the frame difference across the cut is compared with the frame-to-frame
    differences just before and after it (motion as usual). Around 1x: as smooth as the motion
    itself; several times more: a visible jump. Contact sheets (last k frames | first k frames)
    are written for a look."""
    out_dir = Path(out_dir or pr.root / "out" / f"seams_{secrets.token_hex(2)}")
    out_dir.mkdir(parents=True, exist_ok=True)
    order = [s for s in pr.order]
    rows = []
    for a, b in zip(order, order[1:]):
        if not (pr.have(a) and pr.have(b)):
            continue
        ga, gb = pr.gen_source(a), pr.gen_source(b)
        _, a_last = pr.ref_frame(("ref", a.id, ("last", 0)))
        _, b_first = pr.ref_frame(("ref", b.id, ("first", 0)))
        fa = clip_frames(pr.clip_path(ga), max(0, a_last - k + 1), k)
        fb = clip_frames(pr.clip_path(gb), b_first, k)
        if not fa or not fb:
            continue
        inside = [mad(x, y) for x, y in zip(fa, fa[1:])] + [mad(x, y) for x, y in zip(fb, fb[1:])]
        usual = sorted(inside)[len(inside) // 2] if inside else 0.0
        jump = mad(fa[-1], fb[0])
        ratio = jump / max(usual, 0.5)
        how = ("continues" if b.cont and b.cont[0] is a else "reuse" if b.reuse else "cut")
        sheet = out_dir / f"{safe(a.id)}__{safe(b.id)}.png"
        tw = 384
        vf = lambda first: (f"select='between(n\\,{first}\\,{first + k - 1})',scale={tw}:-2,"
                            f"setsar=1,tile={k}x1:padding=4:color=black")
        ta, tb = out_dir / f".a_{secrets.token_hex(3)}.png", out_dir / f".b_{secrets.token_hex(3)}.png"
        try:
            run(["ffmpeg", "-y", "-v", "error", "-nostdin", "-i", pr.clip_path(ga), "-vf",
                 vf(max(0, a_last - k + 1)), "-frames:v", "1", ta], "ffmpeg")
            run(["ffmpeg", "-y", "-v", "error", "-nostdin", "-i", pr.clip_path(gb), "-vf",
                 vf(b_first), "-frames:v", "1", tb], "ffmpeg")
            run(["ffmpeg", "-y", "-v", "error", "-nostdin", "-i", ta, "-i", tb, "-filter_complex",
                 "[0]pad=iw+12:ih:0:0:color=0xD97757[l];[l][1]hstack", sheet], "ffmpeg")
        finally:
            ta.unlink(missing_ok=True)
            tb.unlink(missing_ok=True)
        rows.append({"a": a.id, "b": b.id, "at": b.start, "how": how, "jump": jump, "usual": usual,
                     "ratio": ratio, "sheet": sheet})
    print(f"{'cut':<22} {'at':>8}  {'how':<9} {'across':>7} {'usual':>6} {'ratio':>6}")
    for r in rows:
        flag = "  <- visible jump" if r["ratio"] >= 3 and r["how"] != "cut" else ""
        print(f"{r['a'] + ' | ' + r['b']:<22} {fmt_t(r['at']):>8}  {r['how']:<9} {r['jump']:7.2f} "
              f"{r['usual']:6.2f} {r['ratio']:5.1f}x{flag}")
    if rows:
        print(f"Contact sheets (last {k} frames | first {k} frames): {out_dir}")
    else:
        print("No cut between two rendered clips yet.")
    return rows


def cmd_init(a):
    song = Path(a.song)
    dur = media_duration(song)
    lines = load_lrc(a.lrc, dur)
    if not lines:
        sys.exit("clipgen: no timed lines in the .lrc")
    out = Path(a.output)
    if out.exists() and not a.force:
        sys.exit(f"clipgen: {out} exists (use --force)")
    rel = lambda p: str(Path(p).resolve().relative_to(out.parent.resolve())) \
        if Path(p).resolve().is_relative_to(out.parent.resolve()) else str(Path(p).resolve())
    groups, i = [], 0
    while i < len(lines):
        g = [lines[i]]
        while i + len(g) < len(lines):
            nxt = lines[i + len(g)]
            span = g[-1].end - g[0].start
            if span >= a.min or nxt.end - g[0].start > a.max or nxt.start - g[-1].end > 1.5:
                break
            g.append(nxt)
        groups.append(g)
        i += len(g)
    shots = []
    if lines[0].start > 1.0:
        shots.append(("intro", None, "broll", [], 0.0, lines[0].start - a.pre))
    for gi, g in enumerate(groups):
        start = g[0].start - a.pre
        nxt = groups[gi + 1][0].start - a.pre if gi + 1 < len(groups) else dur
        shots.append((f"l{g[0].n:02d}", f"line {g[0].n} -{a.pre:g}", "sing", g, start, nxt))
        gap_start = g[-1].end + 0.3
        if nxt - gap_start > 2.5:
            n = max(1, math.ceil((nxt - gap_start) / a.max))
            for k in range(n):
                t = gap_start + (nxt - gap_start) * k / n
                at = f"line {g[-1].n} end +0.3" if k == 0 else f"{t:.2f}"
                shots.append((f"i{g[-1].n:02d}{'abcdefgh'[k] if n > 1 else ''}", at, "broll", [], t, None))
    body = []
    for sid, at, wf, g, *_ in shots:
        body.append(f"  - id: {sid}")
        if at:
            body.append(f"    at: {at}")
        if wf == "broll":
            body.append("    workflow: broll")
        for ln in g:
            body.append(f"    # {fmt_t(ln.start)} {ln.text}")
        body.append("    scene: TODO describe the shot")
        body.append("")
    text = f"""# clipgen shot list. See README.md. Each shot runs until the next one starts.
song: {rel(song)}
vocals: {rel(a.vocals) if a.vocals else 'stems/vocals.wav    # lead-vocal stem: clipgen.py stems ' + rel(song)}
lyrics: {rel(a.lrc)}
# bpm: 120              # lets you write at: bar 9 or bar 9.3
# first_beat: 0.00
# beats_per_bar: 4

output: {{width: 1920, height: 1080, fps: 24, fit: crop, loudness: -14, dir: out}}
comfy: {{url: "http://127.0.0.1:8188", dir: ~/ComfyUI}}   # dir: for clipgen.py board

vars:
  identity: >-
    PASTE the "Her identity" text from claudia.gallery/claudia/ here
  style: photographic, cinematic lighting, fine film grain

workflows:
  sing:                          # LTX-2.3 image+audio to video, exported with Export (API)
    file: workflows/ltx23_a2v_api.json
    fps: 24
    frames: 8n+1
    audio: vocals
    lead_in: 2
    max_seconds: 8
    # width: 960
    # height: 544
  broll:                         # Wan 2.2 image to video (5B: fps 24; 14B: fps 16)
    file: workflows/wan22_i2v_api.json
    fps: 24
    frames: 4n+1
    audio: none
    lead_in: 2
    max_seconds: 5

defaults:
  workflow: sing
  image: stills/{{id}}.png         # first frame for each shot; or @prev.last to continue
  prompt: "{{identity}}. {{scene}} {{sung}} {{style}}"
  negative: blurry, distorted face, extra fingers, text, watermark

shots:
""" + "\n".join(body)
    out.write_text(text)
    print(f"Wrote {out} with {len(shots)} shots. Fill in the scenes and put a still per shot "
          f"in stills/<id>.png, then run: clipgen.py plan {out}")


def cmd_stems(a):
    out = Path(a.out)
    r = subprocess.run([sys.executable, "-m", "demucs", "--two-stems=vocals", "-n", a.model,
                        "-o", str(out), str(a.song)])
    if r.returncode != 0:
        sys.exit("clipgen: demucs failed (install it with: pip install demucs)")
    d = out / a.model / Path(a.song).stem
    print(f"\nvocals: {d / 'vocals.wav'}\nthe rest: {d / 'no_vocals.wav'}\n"
          f"Add to shots.yaml:  vocals: {d / 'vocals.wav'}")


# --------------------------------------------------------------------- main

def keep_terminal():
    """Put the terminal back the way it was when clipgen exits, however it exits."""
    try:
        import atexit
        import termios
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return
        saved = termios.tcgetattr(fd)
        atexit.register(lambda: termios.tcsetattr(fd, termios.TCSANOW, saved))
    except (ImportError, OSError, ValueError):
        pass


def main():
    keep_terminal()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stems", help="split vocals with demucs")
    s.add_argument("song")
    s.add_argument("--out", default="stems")
    s.add_argument("--model", default="htdemucs")
    s = sub.add_parser("init", help="first shots.yaml from song + lrc")
    s.add_argument("song")
    s.add_argument("lrc")
    s.add_argument("-o", "--output", default="shots.yaml")
    s.add_argument("--vocals")
    s.add_argument("--min", type=float, default=3.0, help="merge lines into shots of at least this many seconds")
    s.add_argument("--max", type=float, default=8.0, help="never merge beyond this many seconds")
    s.add_argument("--pre", type=float, default=0.2, help="start a sung shot this long before the line")
    s.add_argument("--force", action="store_true")
    s = sub.add_parser("plan", help="check and show the shot list")
    s.add_argument("shots")
    s.add_argument("-v", "--verbose", action="store_true", help="also show images and prompts")
    s = sub.add_parser("check", help="show what clipgen will set in a workflow")
    s.add_argument("workflow")
    s = sub.add_parser("render", help="render missing shots, then join")
    s.add_argument("shots")
    s.add_argument("--only", nargs="+", help="only these shots (and what they need)")
    s.add_argument("--dry-run", action="store_true", help="show what would be sent, send nothing")
    s.add_argument("--no-join", action="store_true")
    s = sub.add_parser("board", help="storyboard and image ancestry in the browser")
    s.add_argument("shots")
    s.add_argument("--comfy", help="ComfyUI folder (the one with output/ and input/)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--song", help="start a new project for this song (when the shots file doesn't exist)")
    s.add_argument("--vocals", help="the song's vocal stem, from clipgen.py stems")
    s = sub.add_parser("seams", help="how clean the cuts between rendered clips are (numbers + contact sheets)")
    s.add_argument("shots")
    s.add_argument("--out", help="folder for the contact sheets (default out/seams_<random>)")
    s = sub.add_parser("join", help="join rendered shots with the song")
    s.add_argument("shots")
    s.add_argument("--preview", action="store_true", help="stills or grey for shots not rendered yet")
    a = ap.parse_args()
    try:
        if a.cmd == "stems":
            cmd_stems(a)
        elif a.cmd == "init":
            cmd_init(a)
        elif a.cmd == "check":
            check_workflow(a.workflow)
        elif a.cmd == "board":
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import board
            board.serve(a.shots, a.comfy, a.host, a.port, song=a.song, vocals=a.vocals)
        else:
            pr = Project(a.shots)
            if a.cmd == "plan":
                show_plan(pr, a.verbose)
            elif a.cmd == "render":
                for w in pr.warnings:
                    print(f"warning: {w}")
                failed = render(pr, a.only, a.dry_run)
                if a.dry_run or a.no_join:
                    return
                missing = [s.id for s in pr.shots if not pr.have(s)]
                if failed:
                    print(f"Failed or skipped: {', '.join(failed)}")
                join(pr, preview=bool(missing))
            elif a.cmd == "join":
                join(pr, a.preview)
            elif a.cmd == "seams":
                seams(pr, a.out)
    except (PlanError, ComfyError) as e:
        sys.exit(f"clipgen: {e}")
    except KeyboardInterrupt:
        sys.exit("\nclipgen: stopped (rendered shots are kept; run again to continue)")


if __name__ == "__main__":
    main()
