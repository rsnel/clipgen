#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""clipgen board: a local storyboard and image-ancestry browser.

    python clipgen.py board shots.yaml --comfy ~/ComfyUI

Indexes ComfyUI's output and input folders, the project's stills and
clipgen's clips and frames. Ancestry comes from the workflow ComfyUI embeds
in each PNG: every Load Image in it is resolved (by file content) to the
image it loaded. Nothing is uploaded anywhere; the page runs on localhost.
"""
import contextlib
import hashlib
import io
import json
import os
import queue
import re
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
import urllib.request

import clipgen as cg

try:
    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap
    from ruamel.yaml.scalarstring import LiteralScalarString
except ImportError:          # editing the shot list from the board needs ruamel.yaml
    YAML = None

DEFAULTS_EDITABLE = {"workflow", "image", "end_image", "ref_sheet", "continue", "continue_mode", "prompt", "negative",
                     "scene", "action", "audio"}
VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EDITABLE = {"at", "workflow", "image", "end_image", "ref_sheet", "continue", "continue_mode", "scene", "action", "prompt", "negative", "seed", "like", "reuse", "audio"}

IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
HERE = Path(__file__).resolve().parent


# ----------------------------------------------------------------- metadata

def png_meta(path):
    """(width, height, {key: text}) from a PNG, reading only its chunks."""
    w = h = None
    texts = {}
    with open(path, "rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            return None, None, {}
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            ln, typ = struct.unpack(">I4s", hdr)
            if typ in (b"IHDR", b"tEXt", b"iTXt", b"zTXt"):
                d = f.read(ln)
                f.seek(4, 1)
                try:
                    if typ == b"IHDR":
                        w, h = struct.unpack(">II", d[:8])
                    elif typ == b"tEXt":
                        k, _, v = d.partition(b"\0")
                        texts[k.decode("latin-1")] = v.decode("latin-1")
                    elif typ == b"zTXt":
                        k, _, v = d.partition(b"\0")
                        texts[k.decode("latin-1")] = zlib.decompress(v[1:]).decode("latin-1")
                    else:
                        k, _, rest = d.partition(b"\0")
                        comp, rest = rest[0], rest[2:]
                        _, _, rest = rest.partition(b"\0")
                        _, _, v = rest.partition(b"\0")
                        texts[k.decode("latin-1")] = (zlib.decompress(v) if comp else v).decode("utf-8", "replace")
                except Exception:
                    pass
            elif typ == b"IEND":
                break
            else:
                f.seek(ln + 4, 1)
    return w, h, texts


TEXT_KEYS = ("text", "prompt", "text_g", "value", "string")
MODEL_KEYS = {"unet_name": "model", "ckpt_name": "model", "model_name": "model",
              "lora_name": "lora", "clip_name": "text encoder", "clip_name1": "text encoder",
              "clip_name2": "text encoder", "vae_name": "vae"}


def is_link(v):
    return isinstance(v, list) and len(v) == 2 and isinstance(v[1], int)


def find_text(api, nid, seen):
    nid = str(nid)
    if nid in seen or nid not in api:
        return None
    seen.add(nid)
    inp = api[nid].get("inputs", {})
    for k in TEXT_KEYS:
        v = inp.get(k)
        if isinstance(v, str):
            return v
        if is_link(v):
            t = find_text(api, v[0], seen)
            if t is not None:
                return t
    for k, v in inp.items():
        if is_link(v):
            t = find_text(api, v[0], seen)
            if t is not None:
                return t
    return None


def find_value(api, start, keys, depth=3):
    """First literal value for one of keys, searching from start along links."""
    frontier, seen = [str(start)], set()
    for _ in range(depth + 1):
        nxt = []
        for nid in frontier:
            if nid in seen or nid not in api:
                continue
            seen.add(nid)
            inp = api[nid].get("inputs", {})
            for k in keys:
                if k in inp and not is_link(inp[k]):
                    return inp[k]
            nxt += [str(v[0]) for v in inp.values() if is_link(v)]
        frontier = nxt
    return None


def summarize(api):
    """What a person wants to know about a ComfyUI API-format prompt."""
    out = {"loads": [], "models": [], "loras": []}
    samplers = [nid for nid, n in api.items() if "Sampler" in n.get("class_type", "")
                and ("positive" in n.get("inputs", {}) or "guider" in n.get("inputs", {})
                     or "noise" in n.get("inputs", {}))]
    for nid in samplers[:1]:
        inp = api[nid]["inputs"]
        pos = inp.get("positive") or inp.get("guider")
        if is_link(pos):
            out["prompt"] = find_text(api, pos[0], set())
        neg = inp.get("negative")
        if is_link(neg):
            out["negative"] = find_text(api, neg[0], set())
        for key, names in (("seed", ("seed", "noise_seed")), ("steps", ("steps",)),
                           ("cfg", ("cfg",)), ("sampler", ("sampler_name",)),
                           ("scheduler", ("scheduler",))):
            v = find_value(api, nid, names)
            if v is not None:
                out[key] = v
    if "prompt" not in out:
        texts = [v for n in api.values() for k, v in n.get("inputs", {}).items()
                 if k in ("text", "prompt") and isinstance(v, str)]
        if texts:
            out["prompt"] = max(texts, key=len)
    for nid, n in api.items():
        ct = n.get("class_type", "")
        inp = n.get("inputs", {})
        if ct.startswith("LoadImage") and isinstance(inp.get("image"), str):
            out["loads"].append({"name": inp["image"], "node": nid,
                                 "title": (n.get("_meta") or {}).get("title", ct)})
        for k, role in MODEL_KEYS.items():
            v = inp.get(k)
            if isinstance(v, str) and v not in ("None", ""):
                name = re.split(r"[\\/]", v)[-1]
                if role == "lora":
                    s = inp.get("strength_model", inp.get("strength"))
                    out["loras"].append(f"{name} @ {s}" if isinstance(s, (int, float)) else name)
                else:
                    out["models"].append({"role": role, "name": name})
        if ct in ("EmptyLatentImage", "EmptySD3LatentImage") and isinstance(inp.get("width"), int):
            out["latent"] = f"{inp['width']}×{inp['height']}"
    return out


# --------------------------------------------------------------------- index

class Board:
    def __init__(self, shots_path, comfy_dir=None):
        self.shots_path = Path(shots_path).resolve()
        self.root = self.shots_path.parent
        self.lock = threading.RLock()
        self.version = 0
        self.project = None
        self.project_error = None
        cfg = {}
        try:
            import yaml
            cfg = yaml.safe_load(self.shots_path.read_text()) or {}
        except Exception:
            pass
        comfy = (cfg.get("comfy") or {})
        cdir = comfy_dir or comfy.get("dir")
        self.comfy = Path(cdir).expanduser().resolve() if cdir else None
        self.comfy_lost = None          # why the ComfyUI folder can't be read right now
        self.work = (self.root / cfg.get("workdir", ".clipgen")).resolve()
        (self.work / "thumbs").mkdir(parents=True, exist_ok=True)
        self.cache_file = self.work / "board_cache.json"
        self.state_file = self.work / "board.json"
        try:
            self.cache = json.loads(self.cache_file.read_text())
        except Exception:
            self.cache = {}
        try:
            self.state = json.loads(self.state_file.read_text())
        except Exception:
            self.state = {}
        for k, d in (("stars", {}), ("notes", {}), ("cand", {}), ("edges", []), ("history", []), ("rejected", {}), ("made", {})):
            self.state.setdefault(k, d)
        self.nodes = {}
        self.by_path = {}
        self.sig = None
        self.shots_json = []
        self.pending = {}
        self.jobs_file = self.work / "board_jobs.json"
        try:
            self.jobs = json.loads(self.jobs_file.read_text())
        except Exception:
            self.jobs = []
        for j in self.jobs:          # the server stopped while these were waiting or running
            if j.get("state") in ("queued", "running", "cancelling"):
                j["state"] = "interrupted"
                j["log"] = (j.get("log") or []) + ["(the board stopped; a job still running in "
                                                   "ComfyUI is collected when it finishes)"]
            j.update({"pv": None, "frames": {}, "fv": {}, "anim": None, "live": ""})
        self.render_lock = threading.Lock()
        self.jq = queue.Queue()
        threading.Thread(target=self.worker, daemon=True).start()

    # ---- files
    def roots(self):
        r = []
        if self.comfy:
            for sub, kind in (("output", "output"), ("input", "input")):
                if (self.comfy / sub).is_dir():
                    r.append((self.comfy / sub, kind, True))
        stills = self.root / "stills"
        if stills.is_dir():
            r.append((stills, "still", True))
        made = self.root / "images"
        if made.is_dir():
            r.append((made, "made", True))
        if (self.work / "frames").is_dir():
            r.append((self.work / "frames", "frame", False))
        if self.project:
            dirs = {s.image[1].parent for s in self.project.shots
                    if not s.reuse and s.image and s.image[0] == "file"}
            for d in dirs:
                if d.is_dir() and not any(d == x[0] or x[0] in d.parents for x in r):
                    r.append((d, "still", False))
        return r

    def file_record(self, p):
        st = p.stat()
        key = str(p)
        c = self.cache.get(key)
        if c and c["size"] == st.st_size and c["mtime"] == st.st_mtime:
            return c
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        rec = {"size": st.st_size, "mtime": st.st_mtime, "sha": h.hexdigest()[:16],
               "w": None, "h": None, "meta": None}
        if p.suffix.lower() == ".png":
            w, hh, texts = png_meta(p)
            rec["w"], rec["h"] = w, hh
            if "prompt" in texts:
                try:
                    rec["meta"] = summarize(json.loads(texts["prompt"]))
                except Exception:
                    pass
            elif "parameters" in texts:
                rec["meta"] = {"prompt": texts["parameters"], "loads": [], "models": [], "loras": []}
        self.cache[key] = rec
        return rec

    def load_project(self):
        try:
            self.project = cg.Project(self.shots_path)
            self.project_error = None
        except Exception as e:  # keep the board usable while the shot list is broken
            self.project = None
            self.project_error = str(e)

    def scan(self, force=False):
        with self.lock:
            try:
                sig_proj = self.shots_path.stat().st_mtime
            except FileNotFoundError:
                sig_proj = None
            self.load_project()
            files = []
            for base, kind, rec in self.roots():
                it = base.rglob("*") if rec else base.glob("*")
                for p in it:
                    if p.suffix.lower() in IMG_EXT and p.is_file() and "thumbs" not in p.parts:
                        files.append((p, kind))
            clip_files = sorted((self.work / "clips").glob("*.mp4")) if (self.work / "clips").is_dir() else []
            pend = cg.pending_read(self.project) if self.project else []
            sig = (sig_proj, tuple((str(p), p.stat().st_mtime, p.stat().st_size) for p, _ in files),
                   tuple((str(p), p.stat().st_mtime) for p in clip_files),
                   tuple(e["prompt_id"] for e in pend), json.dumps(self.state["edges"]))
            self.pending = {e["hash"]: e for e in pend}
            if sig == self.sig and not force:
                return False
            nodes, by_path = {}, {}
            for p, kind in files:
                try:
                    r = self.file_record(p)
                except OSError:
                    continue
                nid = "i" + r["sha"]
                n = nodes.get(nid)
                if not n:
                    n = nodes[nid] = {"id": nid, "type": "image", "paths": [], "w": r["w"], "h": r["h"],
                                      "time": r["mtime"], "meta": None, "parents": []}
                n["paths"].append({"path": str(p), "kind": kind, "rel": self.rel(p)})
                n["time"] = min(n["time"], r["mtime"])
                if r["meta"] and not n["meta"]:
                    n["meta"] = r["meta"]
                by_path[str(p.resolve())] = nid
            self.nodes, self.by_path = nodes, by_path
            # parents from Load Image nodes
            for n in nodes.values():
                for ld in (n["meta"] or {}).get("loads", []):
                    pid = self.resolve_load(ld["name"])
                    n["parents"].append({"id": pid, "via": ld["title"], "name": ld["name"]})
            # clipgen frames come from clips
            for n in nodes.values():
                for pth in n["paths"]:
                    if pth["kind"] == "frame":
                        m = re.match(r"^(.+)_([0-9a-f]{16})_(\d+)\.png$", Path(pth["path"]).name)
                        if m:
                            n["parents"].append({"id": "c" + m[2], "via": f"frame {m[3]}",
                                                 "name": f"older take of {m[1]}"})
            # clips: every take in .clipgen/clips, current or not, explained by its .json record
            pr = self.project
            current = {}
            if pr:
                for sh in pr.order:
                    if not sh.reuse and sh.hash:
                        current[sh.clip_hash] = sh
            for path in clip_files:
                m = re.match(r"^(.+)_([0-9a-f]{16})$", path.stem)
                if not m:
                    continue
                h = m[2]
                try:
                    meta = json.loads(path.with_suffix(".json").read_text())
                except (OSError, ValueError):
                    meta = {}
                sh = current.get(h)
                start = meta.get("start_id")
                if sh and not start:
                    if sh.image and sh.image[0] == "file" and sh.image[1].exists():
                        start = by_path.get(str(sh.image[1].resolve()))
                    elif sh.image and sh.image[0] == "ref":
                        g, idx = pr.ref_frame(sh.image)
                        fp = pr.work / "frames" / f"{cg.safe(g.id)}_{g.clip_hash}_{idx}.png"
                        start = by_path.get(str(fp.resolve())) if fp.exists() else "c" + g.clip_hash
                if sh:
                    info = {"prompt": pr.text(sh, "prompt"), "negative": pr.text(sh, "negative"),
                            "seed": sh.seed, "frames": sh.total, "workflow": sh.wf.name}
                else:
                    info = {k: meta.get(k) for k in ("prompt", "negative", "seed", "frames", "workflow")}
                info.update({"models": [], "loras": [], "loads": [], "image": meta.get("image")})
                shot_id = sh.id if sh else meta.get("shot") or m[1]
                nodes["c" + h] = {
                    "id": "c" + h, "type": "clip", "time": meta.get("created") or path.stat().st_mtime,
                    "paths": [{"path": str(path), "kind": "clip", "rel": self.rel(path)}],
                    "w": None, "h": None, "shot": shot_id,
                    "base": sh.base if sh else meta.get("base") or shot_id.split("#")[0],
                    "current": bool(sh), "restorable": bool(meta.get("entry")) and not sh,
                    "meta": info,
                    "parents": ([{"id": start, "via": "start frame", "name": ""}] if start else []) +
                               ([{"id": meta["end_id"], "via": "end frame", "name": ""}] if meta.get("end_id") else
                                [{"id": self.by_path.get(str(sh.end_image[1].resolve())), "via": "end frame", "name": ""}]
                                if sh and sh.end_image and sh.end_image[0] == "file" and sh.end_image[1].exists() else []) +
                               self.sheet_parent(meta, sh) +
                               ([{"id": meta["cont_id"], "via": "continues", "name": ""}] if meta.get("cont_id") else
                                [{"id": "c" + sh.cont[1].clip_hash, "via": "continues", "name": ""}] if sh and sh.cont else [])}
            for child, parent, label in self.state["edges"]:
                if child in nodes:
                    nodes[child]["parents"].append({"id": parent, "via": label, "name": ""})
            for n in nodes.values():
                n["children"] = []
            for n in nodes.values():
                for p in n["parents"]:
                    if p["id"] in nodes:
                        nodes[p["id"]]["children"].append(n["id"])
            self.shots_json = self.shots_state()
            self.sig = sig
            self.version += 1
            try:
                self.cache_file.write_text(json.dumps(self.cache))
            except OSError:
                pass
            return True

    def rel(self, p):
        p = Path(p)
        for base, label in ((self.root, ""), (self.comfy, "ComfyUI/") if self.comfy else (None, None)):
            if base and (p == base or base in p.parents):
                return label + str(p.relative_to(base))
        return str(p)

    def resolve_load(self, name):
        ref = re.search(r"clipgen_ref_([0-9a-f]{16})\.", name)
        if ref:
            return "i" + ref[1]
        m = re.match(r"^(.*?)(?: \[(input|output|temp)\])?$", name)
        rel, kind = m[1], m[2] or "input"
        if not self.comfy:
            return None
        p = (self.comfy / kind / rel).resolve()
        if str(p) in self.by_path:
            return self.by_path[str(p)]
        if p.exists() and p.suffix.lower() in IMG_EXT:
            try:
                return "i" + self.file_record(p)["sha"]
            except OSError:
                return None
        return None

    def sheet_parent(self, meta, sh):
        p = None
        if meta.get("ref_sheet"):
            p = Path(meta["ref_sheet"])
            p = p if p.is_absolute() else self.root / p
        elif sh and sh.ref_sheet and sh.ref_sheet[0] == "file":
            p = sh.ref_sheet[1]
        nid = self.by_path.get(str(p.resolve())) if p and p.exists() else None
        return [{"id": nid, "via": "character sheet", "name": ""}] if nid else []

    # ---- shots
    def shots_state(self):
        pr = self.project
        if not pr:
            return []
        out = []
        for s in pr.shots:
            g = pr.gen_source(s)
            raw = s.f.get("image") if not s.reuse else None
            img = {"kind": "none"}
            if s.reuse:
                img = {"kind": "reuse", "text": f"reuses {s.reuse}"}
            elif isinstance(raw, str) and raw.startswith("@"):
                img = {"kind": "ref", "text": raw}
            elif s.image and s.image[0] == "file":
                p = s.image[1]
                img = {"kind": "file", "rel": self.rel(p), "exists": p.exists(),
                       "id": self.by_path.get(str(p.resolve()))}
            clip = "c" + g.clip_hash if g.hash and pr.have(s) else None
            end = None
            last = pr.groups[s.base][-1]
            if not s.reuse and last.f.get("end_image"):
                raw_end = str(last.f.get("end_image"))
                if raw_end.startswith("@"):
                    end = {"kind": "ref", "text": raw_end}
                    if last.end_image and last.end_image[0] == "file" and last.end_image[1].exists():
                        end["id"] = self.by_path.get(str(last.end_image[1].resolve()))
                elif last.end_image:
                    p = last.end_image[1]
                    end = {"kind": "file", "rel": self.rel(p), "exists": p.exists(), "id": self.by_path.get(str(p.resolve()))}
            out.append({
                "id": s.id, "base": s.base, "start": s.start, "end": s.end,
                "lyrics": " / ".join(ln.text for ln in s.lyrics),
                "scene": "" if s.reuse else self.project.text(s, "scene"),
                "prompt": "" if s.reuse else pr.text(s, "prompt"),
                "workflow": s.wf.name if s.wf else "reuse",
                "image": img, "endframe": end, "clip": clip, "problem": s.problem,
                "sheet": ({"rel": self.rel(s.ref_sheet[1]), "exists": s.ref_sheet[1].exists(),
                           "id": self.by_path.get(str(s.ref_sheet[1].resolve()))}
                          if s.ref_sheet and s.ref_sheet[0] == "file" else
                          {"text": str(s.f.get("ref_sheet"))} if s.ref_sheet else None),
                "continues": s.cont[0].id if s.cont else None,
                "assignable": img["kind"] == "file", "ready": self.readiness(s),
                "first": s.index == 0, **self.fields_of(s)})
        return out

    def fields_of(self, s):
        """The shot's own fields in shots.yaml, and what it inherits (for placeholders)."""
        pr = self.project
        own_raw = pr.raw.get(s.base, {})
        merged = pr.merged(s.base)
        scal = lambda v: isinstance(v, (str, int, float)) and not isinstance(v, bool)
        own = {k: v for k, v in own_raw.items() if k in EDITABLE and scal(v)}
        eff = {k: v for k, v in merged.items() if k in EDITABLE and k not in own and scal(v)}
        if "seed" not in own and not s.reuse:
            eff["seed"] = s.seed - s.part + 1
        if s.index == 0:
            eff["at"] = 0
        return {"own": json.loads(json.dumps(own, default=str)),
                "eff": json.loads(json.dumps(eff, default=str))}

    def readiness(self, s):
        """Can this shot's clip be rendered now, and what else has to render first?"""
        pr = self.project
        g = pr.gen_source(s)
        if pr.have(s):
            return {"state": "rendered"}
        if g.hash in getattr(self, "pending", {}):
            return {"state": "pending"}
        also, blocked = [], []

        def walk(x):
            x = pr.gen_source(x)
            if x.problem:
                blocked.append(x.problem if x is g else f"{x.id}: {x.problem}")
            for d in sorted(x.deps):
                dd = pr.gen_source(pr.by_id[d])
                if not pr.have(dd) and dd.id not in also:
                    also.append(dd.id)
                    walk(dd)
        walk(g)
        if blocked:
            return {"state": "blocked", "reason": blocked[0]}
        return {"state": "ready", "also": also, "source": g.id if s.reuse else None}

    def snapshot(self):
        with self.lock:
            pr = self.project
            return {"version": self.version,
                    "project": {"name": self.shots_path.name,
                                "song": pr.song.name if pr else None,
                                "duration": pr.song_dur if pr else None,
                                "error": self.project_error,
                                "warnings": pr.warnings if pr else [],
                                "comfy": str(self.comfy) if self.comfy else None},
                    "shots": self.shots_json,
                    "nodes": sorted(self.nodes.values(), key=lambda n: -n["time"]),
                    "board": {k: self.state[k] for k in ("stars", "notes", "cand", "history", "rejected", "made")},
                    "grid": {"bpm": self.cfg_value("bpm"), "first_beat": self.cfg_value("first_beat", 0.0),
                             "beats_per_bar": self.cfg_value("beats_per_bar", 4)},
                    "has_vocals": bool(pr and pr.vocals),
                    "vars": sorted(pr.vars) if pr else [],
                    "project_text": self.project_text(),
                    "image_workflows": self.image_workflows(),
                    "lyrics_version": self.lyrics_state()["version"] if pr else None,
                    "yaml": {"version": self.yaml_version(), "editable": YAML is not None,
                             "workflows": sorted(pr.workflows) if pr else []}}

    # ---- actions
    def save_state(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        tmp.replace(self.state_file)
        self.version += 1

    def star(self, nid, on):
        with self.lock:
            if on:
                self.state["stars"][nid] = True
            else:
                self.state["stars"].pop(nid, None)
            self.save_state()

    def reject(self, nid, on):
        """Hide an image for good (from the gallery, candidates and results); on=False takes it back."""
        n = self.nodes.get(nid)
        if on:
            if not n or n["type"] != "image":
                raise ValueError("only images can be rejected")
            used = [f"{s['id']} ({role})" for s in self.shots_json
                    for role, x in (("start frame", s["image"]), ("end frame", s.get("endframe")),
                                    ("character sheet", s.get("sheet")))
                    if x and x.get("id") == nid]
            if used:
                raise ValueError(f"this image is in use: {', '.join(used)}; give those shots another image first")
        with self.lock:
            if on:
                self.state["rejected"][nid] = time.time()
                self.state["stars"].pop(nid, None)
                for shot in list(self.state["cand"]):
                    lst = self.state["cand"][shot]
                    if nid in lst:
                        lst.remove(nid)
                    if not lst:
                        self.state["cand"].pop(shot)
            else:
                self.state["rejected"].pop(nid, None)
            self.save_state()
        return "Rejected; it won't be shown again (the Rejected filter has it, to take it back)." if on else "Taken back."

    def note(self, nid, text):
        with self.lock:
            if text.strip():
                self.state["notes"][nid] = text
            else:
                self.state["notes"].pop(nid, None)
            self.save_state()

    def candidate(self, shot, nid, on):
        with self.lock:
            lst = self.state["cand"].setdefault(shot, [])
            if on and nid not in lst:
                lst.append(nid)
            if not on and nid in lst:
                lst.remove(nid)
            if not lst:
                self.state["cand"].pop(shot, None)
            self.save_state()

    def assign(self, shot_id, nid, role="start"):
        if role == "end":
            return self.assign_end(shot_id, nid)
        if role in ("sheet", "sheet_all"):
            return self.assign_sheet(shot_id, nid, role == "sheet_all")
        with self.lock:
            pr = self.project
            if not pr or shot_id not in pr.by_id:
                raise ValueError(f"no shot {shot_id}")
            s = pr.by_id[shot_id]
            if not s.image or s.image[0] != "file" or s.reuse:
                raise ValueError(f"{shot_id} takes its start frame from "
                                 f"{s.f.get('image') or s.f.get('reuse')}; change image: in "
                                 f"{self.shots_path.name} to give it a still of its own")
            n = self.nodes.get(nid)
            if not n or n["type"] != "image":
                raise ValueError("pick an image")
            src = Path(n["paths"][0]["path"])
            dest = s.image[1]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                if self.by_path.get(str(dest.resolve())) == nid:
                    return f"{shot_id} already uses this image"
                old = dest.parent / ".old" / f"{dest.stem}_{datetime.now():%Y%m%d-%H%M%S}_{secrets.token_hex(2)}{dest.suffix}"
                old.parent.mkdir(exist_ok=True)
                shutil.move(dest, old)
            if src.suffix.lower() == dest.suffix.lower():
                shutil.copyfile(src, dest)
            else:
                cg.run(["ffmpeg", "-y", "-v", "error", "-i", src, dest], "ffmpeg")
                new = "i" + self.file_record(dest)["sha"]
                self.state["edges"].append([new, nid, "converted"])
            self.state["history"].append({"shot": shot_id, "image": nid, "time": time.time(),
                                          "path": self.rel(dest)})
            self.save_state()
        self.scan(force=True)
        return f"{self.rel(dest)} is now {shot_id}'s start frame"

    # ---- jobs
    def enqueue(self, kind, shot=None, spec=None):
        with self.lock:
            if kind == "render":
                if not self.project or shot not in self.project.by_id:
                    raise ValueError(f"no shot {shot}")
                r = self.readiness(self.project.by_id[shot])
                if r["state"] == "rendered":
                    raise ValueError(f"{shot} is already rendered")
                if r["state"] == "blocked":
                    raise ValueError(f"{shot} can't render yet: {r['reason']}")
            for j in self.jobs:
                if kind != "image" and j["kind"] == kind and j["shot"] == shot and j["state"] in ("queued", "running"):
                    raise ValueError("that is already queued")
            job = {"id": secrets.token_hex(4), "kind": kind, "shot": shot, "state": "queued", "spec": spec,
                   "result_ids": [],
                   "log": [], "live": "", "t0": None, "t1": None, "queued": time.time(), "result": None,
                   "cur": shot, "progress": None, "pvn": 0, "pv": None, "pvmime": None,
                   "anim": None, "frames": {}, "fv": {}}
            self.jobs.append(job)
            self.jobs = self.jobs[-50:]
        self.save_jobs()
        self.jq.put(job)
        return job

    def cancel(self, jid):
        job = next((j for j in self.jobs if j["id"] == jid), None)
        if not job:
            raise ValueError("no such job")
        if job["state"] == "queued":
            job["state"] = "cancelled"
            return "Removed from the queue."
        if job["state"] == "running":
            job["state"] = "cancelling"
            if self.project:
                try:
                    rq = urllib.request.Request(self.project.comfy_url.rstrip("/") + "/interrupt",
                                                data=b"{}", headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(rq, timeout=10).read()
                except Exception as e:
                    job["log"].append(f"could not interrupt ComfyUI: {e}")
            return "Stopping…"
        return "That job has already finished."

    def worker(self):
        while True:
            job = self.jq.get()
            if job["state"] == "cancelled":
                continue
            job["state"], job["t0"] = "running", time.time()
            self.save_jobs()
            out = JobLog(job)
            ok = False
            try:
                with self.render_lock, contextlib.redirect_stdout(out):
                    pr = cg.Project(self.shots_path)
                    if job["kind"] == "image":
                        ok = self.run_image(pr, job)
                    elif job["kind"] == "render":
                        failed = cg.render(pr, only=[job["shot"]],
                                           stop=lambda: job["state"] == "cancelling",
                                           on_event=lambda k, d: self.job_event(job, k, d))
                        ok = not failed
                    else:
                        missing = [x.id for x in pr.shots if not pr.have(x)]
                        res = cg.join(pr, preview=bool(missing))
                        job["result"] = res.name
                        ok = True
            except Exception as e:
                out.finish()
                job["log"].append(f"error: {e}")
            out.finish()
            job["live"] = ""
            job["state"] = "cancelled" if job["state"] == "cancelling" else ("done" if ok else "failed")
            job["t1"] = time.time()
            self.save_jobs()
            try:
                self.scan(force=True)
            except Exception:
                pass

    def run_image(self, pr, job):
        sp_ = job["spec"]
        refs = []
        for rid in sp_.get("refs") or []:
            if not rid:
                continue
            p = self.node_path(rid)
            if not p:
                raise ValueError(f"reference image {rid} is gone")
            refs.append(p)
        shot = pr.by_id.get(sp_.get("shot")) if sp_.get("shot") else None
        paths, seed = cg.make_images(pr, sp_["mode"], sp_.get("prompt") or "", sp_.get("negative"), refs,
                                     sp_.get("width"), sp_.get("height"), sp_.get("seed"), sp_.get("batch", 1),
                                     shot=shot, on_event=lambda k, d: self.job_event(job, k, d))
        job["result_ids"] = ["i" + cg.sha_file(p)[:16] for p in paths]
        job["seed"] = seed
        with self.lock:          # how each image was asked for, so it can be made again
            for k, rid in enumerate(job["result_ids"]):
                self.state["made"][rid] = {**{x: sp_.get(x) for x in ("mode", "prompt", "negative", "refs",
                                                                      "width", "height", "shot")},
                                           "seed": int(seed) + k, "time": time.time()}
            self.save_state()
        if shot:
            for rid in job["result_ids"]:
                self.candidate(shot.id, rid, True)
        return True

    def image_workflows(self):
        pr = self.project
        out = {}
        for kind, default in cg.IMAGE_WORKFLOWS.items():
            spec = ((pr.cfg.get("images") or {}).get(kind) if pr else None) or default
            f = spec.get("file") if isinstance(spec, dict) else spec
            p = (self.root / f).expanduser()
            out[kind] = {"file": f, "ok": p.exists() or (cg.BUILTIN_WORKFLOWS / f).exists()}
        return out

    def save_jobs(self):
        keep = [{k: (v[-80:] if k == "log" else v) for k, v in j.items() if k not in ("pv", "frames", "fv")}
                for j in self.jobs[-50:]]
        try:
            tmp = self.jobs_file.with_name(f"board_jobs.{secrets.token_hex(3)}.tmp")
            tmp.write_text(json.dumps(keep))
            tmp.replace(self.jobs_file)
        except OSError:
            pass

    def recover(self):
        """Collect clips of jobs that finished in ComfyUI while no one was waiting."""
        if not self.project or not cg.pending_read(self.project):
            return
        if not self.render_lock.acquire(blocking=False):
            return                      # a running job collects its own
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                got = cg.recover(self.project)
            msg = out.getvalue().strip()
            if msg:
                job = {"id": secrets.token_hex(4), "kind": "recover", "shot": ", ".join(got) or None,
                       "state": "done" if got else "failed", "log": msg.splitlines(), "live": "",
                       "t0": time.time(), "t1": time.time(), "queued": time.time(), "result": None,
                       "cur": None, "progress": None, "pvn": 0, "pv": None, "pvmime": None,
                       "anim": None, "frames": {}, "fv": {}}
                self.jobs.append(job)
                self.save_jobs()
            if got:
                for j in self.jobs:
                    if j.get("kind") == "render" and j.get("state") == "interrupted" and \
                            (j.get("shot") in got or j.get("cur") in got):
                        j["state"] = "done"
                        j["log"] = (j.get("log") or []) + ["collected from ComfyUI after the restart"]
                self.save_jobs()
                self.scan(force=True)
        finally:
            self.render_lock.release()

    def job_event(self, job, kind, data):
        if kind == "shot":
            job["cur"], job["progress"] = data, None
            job["anim"], job["frames"], job["fv"] = None, {}, {}
        elif kind == "anim":
            n = int(data.get("length") or 0)
            if not job["anim"] or job["anim"]["length"] != n:
                job["frames"], job["fv"] = {}, {}
            job["anim"] = {"length": n, "rate": max(4, min(30, float(data.get("rate") or 8)))}
        elif kind == "frame":
            idx, jpeg = data
            job["frames"][idx] = jpeg
            job["fv"][idx] = job["fv"].get(idx, 0) + 1
        elif kind == "progress":
            job["progress"] = [data.get("value"), data.get("max")]
        elif kind == "preview":
            job["pvmime"], job["pv"] = data
            job["pvn"] += 1

    def jobs_state(self):
        return [{k: (v[-60:] if k == "log" else v) for k, v in j.items() if k not in ("pv", "frames")}
                for j in self.jobs[-30:]]

    def frame(self, jid, idx):
        job = next((j for j in self.jobs if j["id"] == jid), None)
        return job and job["frames"].get(idx)

    def preview(self, jid):
        job = next((j for j in self.jobs if j["id"] == jid), None)
        return (job["pvmime"], job["pv"]) if job and job["pv"] else None

    def out_file(self, name):
        if not self.project or "/" in name or name.startswith("."):
            return None
        p = self.project.out_dir / name
        return p if p.is_file() else None

    # ---- timeline: audio, lyrics, beats
    def cfg_value(self, key, default=None):
        pr = self.project
        return pr.cfg.get(key, default) if pr else default

    def media(self, which):
        pr = self.project
        if not pr:
            return None
        return pr.song if which == "song" else pr.vocals if which == "vocals" else None

    def peaks(self, which, rate=100):
        """Loudness envelope (0-255 per 1/rate s) for drawing a waveform, cached."""
        src = self.media(which)
        if not src or not src.exists():
            return None
        dst = self.work / f"peaks_{cg.sha_file(src)[:16]}_{rate}.json"
        if dst.exists():
            return json.loads(dst.read_text())
        sr = 8000
        r = cg.sp(["ffmpeg", "-v", "error", "-i", str(src), "-ac", "1", "-ar", str(sr),
                            "-f", "s16le", "-"], capture_output=True)
        import array
        a = array.array("h", r.stdout[: len(r.stdout) // 2 * 2])
        step = sr // rate
        vals = [max(abs(min(a[i:i + step])), abs(max(a[i:i + step]))) for i in range(0, len(a) - step + 1, step)]
        top = max(vals) or 1
        out = {"rate": rate, "peaks": [min(255, round(255 * v / top)) for v in vals]}
        dst.write_text(json.dumps(out))
        return out

    def lyrics_state(self):
        pr = self.project
        if not pr or not pr.lyrics_path:
            return {"version": None, "lines": [], "path": None}
        p = pr.lyrics_path
        ver = hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else "none"
        return {"version": ver, "path": self.rel(p), "lines": cg.read_lyrics(p, pr.song_dur)}

    def save_lyrics(self, version, lines, mapping, yaml_version):
        """Write the .lrc and keep 'at: line N' in the shot list pointing at the same lines."""
        pr = self.project
        if not pr:
            raise ValueError("no project")
        with self.lock:
            cur = self.lyrics_state()
            if version and cur["version"] not in (version, None) and version != "none":
                raise ValueError("the lyrics file changed on disk; reload the board and tap again")
            path = pr.lyrics_path or pr.song.with_suffix(".lrc")
            old_lines = {ln.n: ln for ln in pr.lines}
            backup = None
            if path.exists():
                bdir = self.work / "lrc_backups"
                bdir.mkdir(parents=True, exist_ok=True)
                backup = bdir / f"{path.stem}_{datetime.now():%Y%m%d-%H%M%S}_{secrets.token_hex(2)}.lrc"
                shutil.copyfile(path, backup)
            clean = []
            for l in lines:
                t = str(l.get("text", "")).strip()
                if t:
                    a, b = l.get("start"), l.get("end")
                    clean.append((None if a is None else float(a), None if b is None or a is None else float(b), t))
            cg.write_lrc(path, clean, pr.song.stem)
            mapping = {int(k): (int(v) if v else None) for k, v in (mapping or {}).items()}
            line_re = re.compile(r"^\s*line\s+(\d+)(\s+end)?(.*)$")

            def change(doc):
                if "lyrics" not in doc:
                    doc.insert(1, "lyrics", os.path.relpath(path, self.root))
                n_fixed = 0
                for _, _, e in self.entries(doc):
                    at = e.get("at")
                    m = line_re.match(str(at)) if isinstance(at, str) else None
                    if not m:
                        continue
                    old = int(m[1])
                    new = mapping.get(old, old)
                    if new == old:
                        continue
                    if new:
                        e["at"] = f"line {new}{m[2] or ''}{m[3]}"
                    else:          # that line is gone: keep the cut where it was, in seconds
                        ln = old_lines.get(old)
                        e["at"] = round(pr.anchor(at, "lyrics"), 2) if ln else e["at"]
                    n_fixed += 1
                return n_fixed
            try:
                fixed = self.edit(yaml_version, change)
            except ValueError:
                if backup:
                    shutil.copyfile(backup, path)
                raise
        n = sum(1 for l in clean if l[0] is not None)
        return f"Saved {n} timed lines to {self.rel(path)}" + (f"; renumbered {fixed} cuts" if fixed else "")

    def detect_beats(self):
        pr = self.project
        if not pr:
            raise ValueError("no project")
        cache = self.work / f"beats_{cg.sha_file(pr.song)[:16]}.json"
        if cache.exists():
            return json.loads(cache.read_text())
        try:
            import librosa
            import numpy as np
        except ImportError:
            raise ValueError("beat detection needs librosa: pip install librosa (or tap the tempo with B)")
        y, sr = librosa.load(str(pr.song), sr=22050, mono=True)
        onset = librosa.onset.onset_strength(y=y, sr=sr)
        _, frames = librosa.beat.beat_track(onset_envelope=onset, sr=sr)
        times = librosa.frames_to_time(frames, sr=sr)
        if len(times) < 8:
            raise ValueError("found too few beats to make a grid; tap the tempo with B instead")
        k = np.arange(len(times))
        period, t0 = np.polyfit(k, times, 1)                 # a straight grid through all beats
        strength = onset[frames]
        phase = int(np.argmax([strength[p::4].mean() for p in range(4)]))   # loudest of every 4th: bar starts
        first = t0 + phase * period
        bar = 4 * period
        first -= np.floor(first / bar) * bar                 # bar 1 = the first bar start at or after 0:00
        out = {"bpm": round(60 / period, 3), "first_beat": round(float(first), 3), "beats_per_bar": 4,
               "beats": [round(float(t), 3) for t in times]}
        cache.write_text(json.dumps(out))
        return out

    def beats_cached(self):
        pr = self.project
        if not pr:
            return None
        cache = self.work / f"beats_{cg.sha_file(pr.song)[:16]}.json"
        return json.loads(cache.read_text()) if cache.exists() else None

    def save_grid(self, version, bpm, first_beat, bpb):
        def change(doc):
            keys = list(doc.keys())
            pos = keys.index("lyrics") + 1 if "lyrics" in keys else 1
            for i, (k, v) in enumerate((("bpm", round(float(bpm), 3)), ("first_beat", round(float(first_beat), 3)),
                                        ("beats_per_bar", int(bpb)))):
                if k in doc:
                    doc[k] = v
                else:
                    doc.insert(pos + i, k, v)
            return f"Saved the beat grid: {float(bpm):g} bpm, bar 1 at {cg.fmt_t(float(first_beat))}."
        return self.edit(version, change)

    def add_cut(self, t, at, version):
        """Start a new shot at time t (written as 'at'), splitting the shot that runs there."""
        pr = self.project
        if not pr:
            raise ValueError("no project")
        t = float(t)
        host = None
        for base, parts in pr.groups.items():
            if parts[0].start < t < parts[-1].end:
                host = base
        if not host:
            raise ValueError("there is already a cut there")
        new = self.new_id(t)

        def change(doc):
            i, _ = self.find(doc, host)
            m = CommentedMap()
            m["id"] = new
            m["at"] = self.coerce("at", at)
            m["scene"] = ""
            doc["shots"].insert(i + 1, m)
            return f"Cut at {cg.fmt_t(t)}: new shot {new}."
        return self.edit(version, change), new

    def new_id(self, t):
        """A new shot is named after where it starts: t01_12 for 1:12, t01_12_5 for 1:12.5.

        The name stays when the cut moves later; it is a name, not a position, so adding a cut
        before it never changes it (as numbering s01, s02, ... would)."""
        taken = set(self.project.groups) if self.project else set()
        tenths = int(round(float(t) * 10))
        m, rest = divmod(tenths, 600)
        sec, tenth = divmod(rest, 10)
        base = f"t{m:02d}_{sec:02d}" + (f"_{tenth}" if tenth else "")
        return next(x for x in [base] + [base + c for c in "bcdefghijklmnopqrstuvwxyz"] if x not in taken)

    # ---- editing the shot list
    def yaml_version(self):
        try:
            return hashlib.sha256(self.shots_path.read_bytes()).hexdigest()[:16]
        except OSError:
            return None

    def edit(self, version, change):
        """Apply change(doc) to shots.yaml, keeping comments; refuse if the result doesn't plan."""
        if YAML is None:
            raise ValueError("editing needs ruamel.yaml: pip install ruamel.yaml")
        with self.lock:
            text = self.shots_path.read_text()
            if version and hashlib.sha256(text.encode()).hexdigest()[:16] != version:
                raise ValueError(f"{self.shots_path.name} changed on disk since you opened this shot; "
                                 f"it has been reloaded, so make your change again")
            y = YAML()
            y.preserve_quotes = True
            y.width = 4096
            seq = re.search(r"^( *)- ", text, re.M)          # keep the file's own list indentation
            off = len(seq[1]) if seq else 2
            y.indent(mapping=2, sequence=off + 2, offset=off)
            doc = y.load(text)
            msg = change(doc)
            buf = io.StringIO()
            y.dump(doc, buf)
            new = buf.getvalue()
            check = self.shots_path.with_name(f".{self.shots_path.stem}.check-{secrets.token_hex(3)}.yaml")
            check.write_text(new)
            try:
                cg.Project(check)
            except cg.PlanError as e:
                raise ValueError(f"not saved: {e}")
            finally:
                check.unlink(missing_ok=True)
            bdir = self.work / "yaml_backups"
            bdir.mkdir(parents=True, exist_ok=True)
            (bdir / f"{self.shots_path.stem}_{datetime.now():%Y%m%d-%H%M%S}_{secrets.token_hex(2)}.yaml").write_text(text)
            tmp = self.shots_path.with_name(f".{self.shots_path.stem}.{secrets.token_hex(3)}.tmp")
            tmp.write_text(new)
            os.replace(tmp, self.shots_path)
        self.scan(force=True)
        return msg

    @staticmethod
    def entries(doc):
        shots = doc.get("shots") or []
        return [(str(e.get("id") or f"s{i + 1:02d}"), i, e) for i, e in enumerate(shots)]

    def find(self, doc, base):
        for sid, i, e in self.entries(doc):
            if sid == base:
                if "id" not in e:
                    e.insert(0, "id", sid)        # pin auto ids so references keep working
                return i, e
        raise ValueError(f"no shot {base} in {self.shots_path.name}")

    @staticmethod
    def coerce(key, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        if key == "seed":
            return int(str(v).strip())
        v = str(v).strip() if key != "scene" and key != "prompt" and key != "action" else str(v).rstrip()
        if key == "at" and re.fullmatch(r"\d+(\.\d+)?", v):
            return float(v)
        if "\n" in v:
            return LiteralScalarString(v + "\n")
        return v

    NODE_ID = re.compile(r"^i[0-9a-f]{16}$")

    def image_field(self, nid, name):
        """A gallery image (dropped on a field) as a path the shot list can use.

        An image already in the project folder is used where it is; one from ComfyUI's folders
        is copied to stills/<name>.<ext> (an older, different file there goes to stills/.old)."""
        n = self.nodes.get(nid)
        if not n or n["type"] != "image":
            raise ValueError(f"{nid} isn't an image the board knows")
        root = self.root.resolve()
        for pth in n["paths"]:
            q = Path(pth["path"]).resolve()
            if q.is_relative_to(root) and not q.is_relative_to(root / ".clipgen"):
                return os.path.relpath(q, root)
        src = Path(n["paths"][0]["path"])
        dest = self.stills_dest(name, src.suffix.lower() if src.suffix.lower() in IMG_EXT else ".png")
        if dest.exists() and self.by_path.get(str(dest.resolve())) == nid:
            return self.rel(dest)
        self.keep_file(src, dest, overwrite=True, parent=nid)
        return self.rel(dest)

    def ids_to_paths(self, fields, name_of):
        out = dict(fields)
        for k, role in (("image", ""), ("end_image", "_end"), ("ref_sheet", "_sheet")):
            v = str(out.get(k) or "").strip()
            if self.NODE_ID.match(v):
                out[k] = self.image_field(v, name_of(role))
        return out

    def edit_shot(self, base, version, fields):
        bad = set(fields) - EDITABLE
        if bad:
            raise ValueError(f"can't edit {', '.join(sorted(bad))} here")
        fields = self.ids_to_paths(fields, lambda role: f"{cg.safe(base)}{role}")
        if fields.get("image") and self.project and base in self.project.by_id:
            with self.lock:
                self.state["history"].append({"shot": base, "image": self.by_path.get(
                    str((self.root / fields["image"]).resolve())), "time": time.time(), "path": fields["image"]})

        def change(doc):
            i, e = self.find(doc, base)
            for k, v in fields.items():
                if k == "at" and i == 0:
                    continue
                v = self.coerce(k, v)
                if v is None:
                    e.pop(k, None)
                else:
                    e[k] = v
            return f"Saved {base}."
        return self.edit(version, change)

    def project_text(self):
        """vars: and defaults: as written in the shot list, for the Cast & defaults panel."""
        pr = self.project
        if not pr:
            return None
        cfg = pr.cfg
        scal = lambda v: isinstance(v, (str, int, float)) and not isinstance(v, bool)
        return {"vars": {k: str(v) for k, v in (cfg.get("vars") or {}).items()},
                "defaults": {k: v for k, v in (cfg.get("defaults") or {}).items()
                             if k in DEFAULTS_EDITABLE and scal(v)},
                "other_defaults": sorted(k for k in (cfg.get("defaults") or {}) if k not in DEFAULTS_EDITABLE)}

    def edit_project(self, version, vars_=None, defaults=None):
        """Change vars: (name -> text, None deletes) and defaults: (field -> value, empty deletes)."""
        vars_, defaults = vars_ or {}, defaults or {}
        for k in vars_:
            if not VAR_NAME.match(k):
                raise ValueError(f"{k!r}: a variable name is letters, digits and _, not starting with a digit")
        bad = set(defaults) - DEFAULTS_EDITABLE
        if bad:
            raise ValueError(f"can't edit {', '.join(sorted(bad))} here")
        defaults = self.ids_to_paths(defaults, lambda role: f"sheets/default{role}")

        def change(doc):
            if vars_:
                if doc.get("vars") is None:
                    doc["vars"] = CommentedMap()
                v = doc["vars"]
                for k, text in vars_.items():
                    text = None if text is None else str(text).strip()
                    if text is None or text == "":
                        v.pop(k, None)
                    else:
                        v[k] = LiteralScalarString(text + "\n") if "\n" in text else text
            if defaults:
                if doc.get("defaults") is None:
                    doc["defaults"] = CommentedMap()
                d = doc["defaults"]
                for k, val in defaults.items():
                    val = self.coerce(k, val)
                    if val is None:
                        d.pop(k, None)
                    else:
                        d[k] = val
            return "Saved the cast and defaults."
        return self.edit(version, change)

    def add_shot(self, after, version):
        pr = self.project
        if not pr or after not in pr.groups:
            raise ValueError(f"no shot {after}")
        g = pr.groups[after]
        mid = round((g[0].start + g[-1].end) / 2, 2)
        new = self.new_id(mid)

        def change(doc):
            i, _ = self.find(doc, after)
            m = CommentedMap()
            m["id"], m["at"], m["scene"] = new, mid, ""
            doc["shots"].insert(i + 1, m)
            return f"Added {new} at {cg.fmt_t(mid)}, halfway through {after}."
        return self.edit(version, change), new

    def delete_shot(self, base, version):
        def change(doc):
            i, _ = self.find(doc, base)
            del doc["shots"][i]
            return f"Deleted {base}."
        return self.edit(version, change)

    def restore_take(self, clip_id, version):
        n = self.nodes.get(clip_id)
        if not n or n["type"] != "clip":
            raise ValueError("pick a clip")
        meta = json.loads(Path(n["paths"][0]["path"]).with_suffix(".json").read_text())
        entry, base = meta.get("entry") or {}, meta.get("base")
        if not entry or not base:
            raise ValueError("this take has no record of its settings (it was made before clipgen kept one)")

        def change(doc):
            _, e = self.find(doc, base)
            for k in [k for k in e if k != "id"]:
                del e[k]
            for k, v in entry.items():
                if k != "id":
                    e[k] = self.coerce(k, v) if isinstance(v, str) and k in EDITABLE else v
            return None
        self.edit(version, change)
        sh = self.project.by_id.get(meta.get("shot")) if self.project else None
        if sh and meta.get("hash") in (sh.hash, sh.clip_hash):
            return f"Restored {base}'s take from {datetime.fromtimestamp(n['time']):%d %b %H:%M}; its clip is in use again."
        return (f"Restored {base}'s settings from that take, but the clip doesn't match any more: something "
                f"outside the shot changed (defaults, workflow, a still, or the shots around it).")

    def with_audio(self, nid):
        """A clip with the song under it, for watching in the board (the clip file itself stays silent).

        The song starts where the clip's audio slice started, lead-in frames included, so lips
        and music line up the same way they will in the final cut."""
        n = self.nodes.get(nid)
        pr = self.project
        if not n or n["type"] != "clip" or not pr:
            return None
        clip = Path(n["paths"][0]["path"])
        h = nid[1:]
        try:
            meta = json.loads(clip.with_suffix(".json").read_text())
            a0 = float(meta["start"]) - float(meta["lead"]) / float(meta["fps"])
        except (OSError, ValueError, KeyError, ZeroDivisionError):
            sh = next((x for x in pr.order if not x.reuse and h in (x.hash, x.clip_hash)), None)
            if not sh:
                return None
            a0 = sh.a0
        dst = self.work / "preview" / f"{h}_{cg.sha_file(pr.song)[:8]}.mp4"
        if dst.exists():
            return dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f"{dst.stem}.{secrets.token_hex(3)}.tmp.mp4")
        src = ["-ss", f"{a0:.4f}", "-i", str(pr.song)] if a0 >= 0 else ["-i", str(pr.song)]
        af = ["-af", f"adelay={round(-a0 * 1000)}:all=1"] if a0 < 0 else []
        r = cg.sp(["ffmpeg", "-y", "-v", "error", "-i", str(clip), *src, "-map", "0:v:0", "-map", "1:a:0",
                            "-c:v", "copy", *af, "-c:a", "aac", "-b:a", "192k", "-shortest",
                            "-movflags", "+faststart", str(tmp)], capture_output=True)
        if r.returncode or not tmp.exists():
            tmp.unlink(missing_ok=True)
            return None
        tmp.replace(dst)
        return dst

    def assign_sheet(self, shot_id, nid, everywhere):
        """Use an image as character sheet (ref_sheet:) for one shot, or for all (defaults:)."""
        pr = self.project
        if not pr or (not everywhere and shot_id not in pr.by_id):
            raise ValueError(f"no shot {shot_id}")
        n = self.nodes.get(nid)
        if not n or n["type"] != "image":
            raise ValueError("pick an image")
        src = Path(n["paths"][0]["path"])
        if src.resolve().is_relative_to(self.root.resolve()):
            rel = os.path.relpath(src.resolve(), self.root.resolve())
        else:                    # keep a copy next to the stills, so the project has it
            ext = src.suffix.lower() if src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else ".png"
            rel = f"stills/sheet_{nid[1:9]}{ext}"
            dest = self.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                if src.suffix.lower() == ext:
                    shutil.copyfile(src, dest)
                else:
                    cg.run(["ffmpeg", "-y", "-v", "error", "-i", src, dest], "ffmpeg")
                    with self.lock:
                        self.state["edges"].append(["i" + self.file_record(dest)["sha"], nid, "converted"])
                        self.save_state()

        def change(doc):
            if everywhere:
                if doc.get("defaults") is None:
                    doc["defaults"] = {}
                doc["defaults"]["ref_sheet"] = rel
            else:
                self.find(doc, pr.by_id[shot_id].base)[1]["ref_sheet"] = rel
        self.edit(self.yaml_version(), change)
        self.scan(force=True)
        return f"{rel} is now the character sheet for " + ("every shot" if everywhere else pr.by_id[shot_id].base)

    def stills_dest(self, name, ext):
        """stills/<name><ext> for a name like ref/looks/claudia_chorus (no .., no absolute paths)."""
        name = str(name or "").strip().strip("/")
        if name.lower().startswith("stills/"):
            name = name[7:]
        if not name or not re.fullmatch(r"[A-Za-z0-9_\-./ ]+", name) or ".." in name.split("/"):
            raise ValueError("name it like ref/looks/claudia_chorus_front (letters, digits, - _ /)")
        stem = Path(name)
        if stem.suffix.lower() in IMG_EXT:
            ext, stem = stem.suffix.lower(), stem.with_suffix("")
        return self.root / "stills" / f"{stem}{ext}"

    def keep_file(self, data_or_src, dest, overwrite, parent=None):
        if dest.exists() and not overwrite:
            raise ValueError(f"{self.rel(dest)} already exists: pick another name, or tick Replace")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            old = dest.parent / ".old" / f"{dest.stem}_{datetime.now():%Y%m%d-%H%M%S}_{secrets.token_hex(2)}{dest.suffix}"
            old.parent.mkdir(exist_ok=True)
            shutil.move(dest, old)
        tmp = dest.with_name(f".{dest.stem}.{secrets.token_hex(3)}{dest.suffix}")
        if isinstance(data_or_src, bytes):
            tmp.write_bytes(data_or_src)
        else:
            shutil.copyfile(data_or_src, tmp)
        os.replace(tmp, dest)
        if parent:
            with self.lock:
                self.state["edges"].append(["i" + self.file_record(dest)["sha"], parent, "saved as"])
                self.save_state()
        self.scan(force=True)
        return f"Saved {self.rel(dest)}."

    def save_as(self, nid, name, overwrite=False):
        """Copy an image into stills/ under a name of your choosing (references, sheets)."""
        n = self.nodes.get(nid)
        if not n or n["type"] != "image":
            raise ValueError("pick an image")
        src = Path(n["paths"][0]["path"])
        dest = self.stills_dest(name, src.suffix.lower())
        if dest.exists() and self.by_path.get(str(dest.resolve())) == nid:
            return f"{self.rel(dest)} is this image already"
        if dest.suffix.lower() != src.suffix.lower():
            tmp = self.work / f"convert_{secrets.token_hex(3)}{dest.suffix}"
            cg.run(["ffmpeg", "-y", "-v", "error", "-i", src, tmp], "ffmpeg")
            try:
                return self.keep_file(tmp.read_bytes(), dest, overwrite, parent=nid)
            finally:
                tmp.unlink(missing_ok=True)
        return self.keep_file(src, dest, overwrite, parent=nid)

    def fetch_image(self, url, name, overwrite=False):
        """Download an image (e.g. Claudia's kit sheets) into stills/."""
        u = urlparse(str(url or "").strip())
        if u.scheme not in ("http", "https") or not u.netloc:
            raise ValueError("give a web address that starts with https://")
        ext = Path(u.path).suffix.lower()
        if not name:
            name = Path(u.path).stem or "download"
        req = urllib.request.Request(u.geturl(), headers={"User-Agent": "clipgen-board"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read(64 << 20)
            ctype = r.headers.get("Content-Type", "")
        sniff = (".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg" if data[:3] == b"\xff\xd8\xff"
                 else ".webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None)
        if not sniff:
            raise ValueError(f"that address gave no PNG, JPEG or WebP image ({ctype or 'unknown type'})")
        return self.keep_file(data, self.stills_dest(name, sniff if ext not in IMG_EXT or ext != sniff else ext),
                              overwrite)

    def assign_end(self, shot_id, nid):
        """Make an image the shot's last frame (first-to-last frame)."""
        pr = self.project
        if not pr or shot_id not in pr.by_id:
            raise ValueError(f"no shot {shot_id}")
        base = pr.by_id[shot_id].base
        last = pr.groups[base][-1]
        if last.reuse:
            raise ValueError(f"{base} reuses another clip; it has no frames of its own")
        raw = last.f.get("end_image")
        if raw and str(raw).startswith("@"):
            raise ValueError(f"{base} ends on {raw}; clear its end frame in the shot form to give it a still")
        n = self.nodes.get(nid)
        if not n or n["type"] != "image":
            raise ValueError("pick an image")
        src = Path(n["paths"][0]["path"])
        if not raw:              # no end frame yet: give the shot one, next to its stills
            rel = f"stills/{base}_end{src.suffix.lower() if src.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp') else '.png'}"
            self.edit(self.yaml_version(), lambda doc: self.find(doc, base)[1].__setitem__("end_image", rel))
            dest = (self.root / rel)
        else:
            dest = last.end_image[1]
        with self.lock:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                if self.by_path.get(str(dest.resolve())) == nid:
                    return f"{base} already ends on this image"
                old = dest.parent / ".old" / f"{dest.stem}_{datetime.now():%Y%m%d-%H%M%S}_{secrets.token_hex(2)}{dest.suffix}"
                old.parent.mkdir(exist_ok=True)
                shutil.move(dest, old)
            if src.suffix.lower() == dest.suffix.lower():
                shutil.copyfile(src, dest)
            else:
                cg.run(["ffmpeg", "-y", "-v", "error", "-i", src, dest], "ffmpeg")
                self.state["edges"].append(["i" + self.file_record(dest)["sha"], nid, "converted"])
            self.state["history"].append({"shot": base, "image": nid, "time": time.time(), "path": self.rel(dest), "role": "end"})
            self.save_state()
        self.scan(force=True)
        return f"{self.rel(dest)} is now {base}'s end frame"

    # ---- media
    def node_path(self, nid):
        n = self.nodes.get(nid)
        if not n:
            return None
        for p in n["paths"]:
            if Path(p["path"]).exists():
                return Path(p["path"])
        return None

    def thumb(self, nid):
        dst = self.work / "thumbs" / f"{nid}.jpg"
        if dst.exists():
            return dst
        src = self.node_path(nid)
        if not src:
            return None
        tmp = dst.with_name(f"{nid}_{secrets.token_hex(3)}.tmp.jpg")
        pre = ["-ss", "0.3"] if src.suffix.lower() == ".mp4" else []
        r = cg.sp(["ffmpeg", "-y", "-v", "error", *pre, "-i", str(src), "-frames:v", "1",
                            "-vf", "scale='min(400,iw)':-2", "-q:v", "4", str(tmp)],
                           capture_output=True)
        if r.returncode or not tmp.exists():
            return src if src.suffix.lower() != ".mp4" else None
        tmp.replace(dst)
        return dst


class JobLog:
    """Collects a job's printed output; a carriage return updates the live line."""
    def __init__(self, job):
        self.job, self.buf = job, ""

    def write(self, text):
        for part in re.split(r"(\r|\n)", text):
            if part == "\n":
                if self.buf.strip():
                    self.job["log"].append(self.buf.rstrip())
                self.buf = ""
                self.job["live"] = ""
            elif part == "\r":
                if self.buf.strip():
                    self.job["live"] = self.buf.strip()
                self.buf = ""
            else:
                self.buf += part
        return len(text)

    def flush(self):
        pass

    def finish(self):
        if self.buf.strip():
            self.job["log"].append(self.buf.rstrip())
        self.buf = ""


# ------------------------------------------------------------------- server

CTYPE = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
         ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
         ".mp4": "video/mp4", ".html": "text/html; charset=utf-8",
         ".js": "text/javascript; charset=utf-8"}


def make_handler(board):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_file(self, path, cache=True):
            size = path.stat().st_size
            ctype = CTYPE.get(path.suffix.lower(), "application/octet-stream")
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
            if m and (m[1] or m[2]):
                if m[1]:
                    start = int(m[1])
                    end = int(m[2]) if m[2] else size - 1
                else:
                    start = size - int(m[2])
                end = min(end, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    left -= len(chunk)

        def do_GET(self):
            u = urlparse(self.path)
            parts = [unquote(x) for x in u.path.split("/") if x]
            if not parts:
                return self.send_file(HERE / "board.html", cache=False)
            if parts == ["timeline.js"]:
                return self.send_file(HERE / "timeline.js", cache=False)
            if parts == ["api", "state"]:
                q = parse_qs(u.query)
                if q.get("v", [""])[0] == str(board.version):
                    return self.send_json({"same": True, "version": board.version})
                return self.send_json(board.snapshot())
            if len(parts) == 3 and parts[:2] == ["api", "preview"]:
                pv = board.preview(parts[2])
                if pv:
                    self.send_response(200)
                    self.send_header("Content-Type", pv[0])
                    self.send_header("Content-Length", str(len(pv[1])))
                    self.send_header("Cache-Control", "max-age=600")
                    self.end_headers()
                    self.wfile.write(pv[1])
                    return
            if len(parts) == 4 and parts[:2] == ["api", "frame"] and parts[3].isdigit():
                fr = board.frame(parts[2], int(parts[3]))
                if fr:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(fr)))
                    self.send_header("Cache-Control", "max-age=600")
                    self.end_headers()
                    self.wfile.write(fr)
                    return
            if len(parts) == 2 and parts[0] == "media":
                p = board.media(parts[1])
                if p and p.exists():
                    return self.send_file(p)
            if len(parts) == 3 and parts[:2] == ["api", "peaks"]:
                return self.send_json(board.peaks(parts[2]) or {"error": "no audio"})
            if parts == ["api", "lyrics"]:
                return self.send_json(board.lyrics_state())
            if parts == ["api", "beats"]:
                return self.send_json(board.beats_cached() or {})
            if parts == ["api", "jobs"]:
                return self.send_json({"jobs": board.jobs_state()})
            if len(parts) == 2 and parts[0] == "out":
                p = board.out_file(parts[1])
                if p:
                    return self.send_file(p)
            if len(parts) == 2 and parts[0] in ("file", "thumb"):
                p = None
                if parts[0] == "file" and parts[1].startswith("c"):
                    p = board.with_audio(parts[1])        # clips play with the song under them
                p = p or (board.node_path(parts[1]) if parts[0] == "file" else board.thumb(parts[1]))
                if p:
                    return self.send_file(p)
            self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self.send_json({"error": "bad json"}, 400)
            path = urlparse(self.path).path
            try:
                if path == "/api/reject":
                    msg = board.reject(body["id"], bool(body.get("on", True)))
                elif path == "/api/star":
                    board.star(body["id"], bool(body.get("on")))
                    msg = "ok"
                elif path == "/api/note":
                    board.note(body["id"], str(body.get("text", "")))
                    msg = "ok"
                elif path == "/api/candidate":
                    board.candidate(body["shot"], body["id"], bool(body.get("on", True)))
                    msg = "ok"
                elif path == "/api/assign":
                    msg = board.assign(body["shot"], body["id"], body.get("role", "start"))
                elif path == "/api/render":
                    board.enqueue("render", body["shot"])
                    msg = f"Queued {body['shot']}."
                elif path == "/api/image":
                    spec = {k: body.get(k) for k in ("mode", "prompt", "negative", "refs", "width", "height",
                                                     "seed", "batch", "shot")}
                    if spec["mode"] not in ("generate", "edit"):
                        raise ValueError("mode is generate or edit")
                    job = board.enqueue("image", spec.get("shot"), spec)
                    return self.send_json({"ok": True, "message": "Queued.", "job": job["id"], "version": board.version})
                elif path == "/api/join":
                    board.enqueue("join")
                    msg = "Queued a join."
                elif path == "/api/cancel":
                    msg = board.cancel(body["id"])
                elif path == "/api/shot/edit":
                    msg = board.edit_shot(body["base"], body.get("version"), body.get("fields") or {})
                elif path == "/api/saveas":
                    msg = board.save_as(body["id"], body.get("name"), bool(body.get("overwrite")))
                elif path == "/api/fetch":
                    msg = board.fetch_image(body.get("url"), body.get("name"), bool(body.get("overwrite")))
                elif path == "/api/project/edit":
                    msg = board.edit_project(body.get("version"), body.get("vars"), body.get("defaults"))
                elif path == "/api/shot/add":
                    msg, new = board.add_shot(body["after"], body.get("version"))
                    return self.send_json({"ok": True, "message": msg, "new": new, "version": board.version})
                elif path == "/api/shot/delete":
                    msg = board.delete_shot(body["base"], body.get("version"))
                elif path == "/api/take/restore":
                    msg = board.restore_take(body["id"], body.get("version"))
                elif path == "/api/lyrics":
                    msg = board.save_lyrics(body.get("version"), body.get("lines") or [], body.get("map"),
                                            body.get("yaml_version"))
                elif path == "/api/beats/detect":
                    return self.send_json(board.detect_beats())
                elif path == "/api/grid":
                    msg = board.save_grid(body.get("version"), body["bpm"], body["first_beat"],
                                          body.get("beats_per_bar", 4))
                elif path == "/api/cut":
                    msg, new = board.add_cut(body["t"], body["at"], body.get("version"))
                    return self.send_json({"ok": True, "message": msg, "new": new, "version": board.version})
                elif path == "/api/rescan":
                    why = comfy_problem(board.comfy) if board.comfy else None
                    if why:
                        raise ValueError(f"not rescanning: the ComfyUI folder {board.comfy} {why}")
                    board.scan(force=True)
                    msg = "ok"
                else:
                    return self.send_json({"error": "not found"}, 404)
            except (ValueError, KeyError, OSError, RuntimeError) as e:
                return self.send_json({"error": str(e)}, 400)
            self.send_json({"ok": True, "message": msg, "version": board.version})
    return H


def comfy_problem(path, timeout=8.0):
    """None if path looks like a ComfyUI folder, else why not.

    Checks that it can be read at all (a dropped sshfs mount either fails or hangs, so the
    look runs in a thread with a time limit) and that output/ and input/ are there and not
    both empty (an unmounted mount point is just an empty folder)."""
    result = {}

    def look():
        try:
            if not path.is_dir():
                result["err"] = "doesn't exist (or isn't a folder)"
                return
            subs = {d: (path / d).is_dir() and any((path / d).iterdir()) for d in ("output", "input")}
            if not (path / "output").is_dir() or not (path / "input").is_dir():
                names = sorted(x.name for x in path.iterdir())[:8]
                result["err"] = ("is empty: is the drive mounted?" if not names else
                                 f"has no output/ and input/ folders (it has: {', '.join(names)})")
            elif not any(subs.values()):
                result["err"] = "has empty output/ and input/ folders: is the drive mounted?"
        except OSError as e:
            result["err"] = f"can't be read ({e.strerror or e}): is the drive mounted?"
    t = threading.Thread(target=look, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return f"doesn't answer within {timeout:.0f} s: is the drive mounted?"
    return result.get("err")


def serve(shots, comfy=None, host="127.0.0.1", port=8765, interval=5.0, song=None, vocals=None):
    if not Path(shots).exists():
        if not song:
            sys.exit(f"clipgen: {shots} doesn't exist; to start a new project give --song (and --vocals "
                     f"from clipgen.py stems)")
        cg.new_project(shots, song, vocals)
        print(f"Started a new project in {shots}")
    board = Board(shots, comfy)
    if board.comfy:
        why = comfy_problem(board.comfy)
        if why:
            sys.exit(f"clipgen: not starting: the ComfyUI folder {board.comfy} {why}\n"
                     f"(it comes from {'--comfy' if comfy else 'comfy: dir: in ' + Path(shots).name})")
    print("Indexing images…", flush=True)
    board.scan(force=True)
    imgs = sum(1 for n in board.nodes.values() if n["type"] == "image")
    print(f"{imgs} images, {len(board.shots_json)} shots"
          + (f"; ComfyUI folder: {board.comfy}" if board.comfy else
             "; no ComfyUI folder (pass --comfy or set comfy: dir: in the shots file)"))
    if board.project_error:
        print(f"shot list problem: {board.project_error}")

    def loop():
        n = 0
        while True:
            time.sleep(interval)
            n += 1
            try:
                if board.comfy:
                    why = comfy_problem(board.comfy)
                    if why != board.comfy_lost:
                        print(f"ComfyUI folder {board.comfy} {why}; not rescanning until it is back" if why
                              else f"ComfyUI folder {board.comfy} is back", file=sys.stderr if why else sys.stdout)
                        board.comfy_lost = why
                    if why:
                        continue           # keep what we know rather than lose every ComfyUI image
                board.scan()
                if n % 3 == 1:
                    board.recover()
            except Exception as e:
                print(f"rescan failed: {e}", file=sys.stderr)
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer((host, port), make_handler(board))
    print(f"Storyboard at http://{host}:{port}/  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print()
