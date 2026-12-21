#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for ComfyUI's HTTP API, for testing clipgen without a GPU.

It reads the frame count, fps, image, audio and prompt from the workflow the
same way a real graph would receive them, and "generates" a clip by panning
across the start image, with the given audio muxed in.
"""
import base64
import hashlib
import json
import os
import struct
import subprocess
import time
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(sys.argv[2] if len(sys.argv) > 2 else "mock_comfy").resolve()
INP, OUT = ROOT / "input", ROOT / "output"
INP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
HISTORY = {}
CLIENTS = {}   # client_id -> (wfile, lock)
RUNNING = set()
DELAY = float(os.environ.get("MOCK_DELAY", "0"))   # extra seconds per job, to test restarts
LOG = ROOT / "log.jsonl"


def node_val(api, class_type, key):
    for n in api.values():
        if n["class_type"] == class_type:
            return n["inputs"].get(key)


def ws_send(cid, opcode, payload):
    c = CLIENTS.get(cid)
    if not c:
        return
    n = len(payload)
    head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n)
                                     if n < 65536 else bytes([127]) + struct.pack(">Q", n))
    try:
        with c[1]:
            c[0].write(head + payload)
            c[0].flush()
    except OSError:
        CLIENTS.pop(cid, None)


ANIM = ROOT / "anim"


def anim_frames():
    """Eight small moving JPEGs, standing in for VideoHelperSuite's per-frame previews."""
    if not (ANIM / "f07.jpg").exists():
        ANIM.mkdir(exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=8",
                        "-frames:v", "8", str(ANIM / "f%02d.jpg")], check=True)
        for i in range(8):
            (ANIM / f"f{i + 1:02d}.jpg").rename(ANIM / f"f{i:02d}.jpg")
    return [(ANIM / f"f{i:02d}.jpg").read_bytes() for i in range(8)]


def generate(pid, api, cid=None, extra=None):
    RUNNING.add(pid)
    try:
        _generate(pid, api, cid, extra)
    finally:
        RUNNING.discard(pid)


def png_with_prompt(src_png, dst, api):
    """Copy a PNG adding ComfyUI's 'prompt' text chunk, so ancestry can be read back."""
    import zlib
    data = Path(src_png).read_bytes()
    body = b"prompt\0" + json.dumps(api).encode("latin-1", "replace")
    chunk = struct.pack(">I", len(body)) + b"tEXt" + body + struct.pack(">I", zlib.crc32(b"tEXt" + body) & 0xffffffff)
    i = data.index(b"IHDR") + 4 + 13 + 4            # right after the IHDR chunk
    Path(dst).write_bytes(data[:i] + chunk + data[i:])


def generate_images(pid, api, cid):
    save = next(k for k, n in api.items() if n["class_type"] == "SaveImage")
    lat = next((n["inputs"] for n in api.values() if n["class_type"] == "EmptySD3LatentImage"), {})
    batch = int(lat.get("batch_size", 1))
    w, h = int(lat.get("width", 1024)), int(lat.get("height", 1024))
    src = next((n["inputs"]["image"] for n in api.values() if n["class_type"] == "LoadImage"), None)
    prefix = api[save]["inputs"]["filename_prefix"]
    sub = str(Path(prefix).parent); (OUT / sub).mkdir(parents=True, exist_ok=True)
    for step in range(1, 5):
        time.sleep(0.2)
        ws_send(cid, 1, json.dumps({"type": "progress", "data": {"value": step, "max": 4, "prompt_id": pid, "node": "s"}}).encode())
    files = []
    for i in range(batch):
        tmp = OUT / sub / f"tmp_{pid}_{i}.png"
        inp = ["-i", str(INP / src)] if src else ["-f", "lavfi", "-i", f"testsrc2=s={w}x{h}"]
        vf = f"hue=h={(i + 1) * 70}" + ("" if src else "")
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *inp, "-vf", vf, "-frames:v", "1", str(tmp)], check=True)
        name = f"{Path(prefix).name}_{len(list((OUT / sub).glob('*.png'))):05d}_.png"
        png_with_prompt(tmp, OUT / sub / name, api); tmp.unlink()
        files.append({"filename": name, "subfolder": sub, "type": "output"})
    with open(LOG, "a") as f:
        f.write(json.dumps({"pid": pid, "kind": "image", "batch": batch, "size": [w, h],
                            "loads": [n["inputs"]["image"] for n in api.values() if n["class_type"] == "LoadImage"],
                            "prompt": next((n["inputs"].get("prompt") or n["inputs"].get("text") for n in api.values()
                                            if n["_meta"]["title"].startswith("IN_PROMPT")), None),
                            "steps": [n["inputs"].get("steps") for n in api.values() if n["class_type"] == "KSampler"]}) + "\n")
    HISTORY[pid] = {"status": {"status_str": "success", "completed": True, "messages": []},
                    "outputs": {save: {"images": files}}}


def _generate(pid, api, cid=None, extra=None):
    time.sleep(DELAY)
    if any(n["class_type"] == "SaveImage" for n in api.values()):
        return generate_images(pid, api, cid)
    img0 = node_val(api, "LoadImage", "image")
    if (extra or {}).get("VHS_latentpreview"):
        frames = anim_frames()
        ws_send(cid, 1, json.dumps({"type": "VHS_latentpreview", "data": {"length": 8, "rate": 8, "id": "6"}}).encode())
        for step in range(1, 5):
            time.sleep(0.25)
            ws_send(cid, 1, json.dumps({"type": "progress", "data": {"value": step, "max": 4, "prompt_id": pid, "node": "6"}}).encode())
            for k in range(4):     # a few frames per step, cycling through the clip
                idx = ((step - 1) * 4 + k) % 8
                ws_send(cid, 2, struct.pack(">III", 1, 1, idx) + frames[idx])
        img0 = None
    for step in range(1, 5):          # pretend sampling: progress + a preview per step
        time.sleep(0.25)
        ws_send(cid, 1, json.dumps({"type": "progress", "data": {"value": step, "max": 4, "prompt_id": pid, "node": "6"}}).encode())
        if img0 and step % 2 == 0:
            body = (INP / img0).read_bytes()
            if step == 2:   # classic preview: event 1, format 2 (PNG)
                ws_send(cid, 2, struct.pack(">II", 1, 2) + body)
            else:           # preview with metadata: event 4
                meta = json.dumps({"image_type": "image/png", "node_id": "6", "prompt_id": pid}).encode()
                ws_send(cid, 2, struct.pack(">II", 4, len(meta)) + meta + body)
    frames = node_val(api, "EmptyLatentVideo", "length")
    fps = node_val(api, "CreateVideo", "fps") or 24
    img = node_val(api, "LoadImage", "image")
    prev = node_val(api, "LoadLatent", "latent")
    if prev and not img:      # a continued clip: the mock's latents just name the picture they came from
        img = json.loads((INP / prev).read_text())["image"]
    for n in api.values():    # graph must be whole after nodes were left out
        for v in n["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[1], int):
                assert str(v[0]) in api, f"dangling link to {v[0]}"
    aud = node_val(api, "LoadAudio", "audio")
    prompt = node_val(api, "CLIPTextEncode", "text")
    prefix = node_val(api, "SaveVideo", "filename_prefix")
    name = f"{Path(prefix).name}_00001_.mp4"
    sub = str(Path(prefix).parent)
    (OUT / sub).mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(fps), "-i", str(INP / img)]
    if aud:
        cmd += ["-i", str(INP / aud)]
    # pan across the image so motion and frame continuity are visible
    cmd += ["-vf", f"scale=800:450,crop=640:360:x='min(n*2\\,160)':y=45,format=yuv420p",
            "-frames:v", str(frames), "-r", str(fps), "-c:v", "libx264", "-preset", "ultrafast"]
    if aud:
        cmd += ["-map", "0:v", "-map", "1:a", "-c:a", "aac"]
    cmd += [str(OUT / sub / name)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    adur = None
    if aud:
        adur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                     "-of", "csv=p=0", str(INP / aud)], capture_output=True,
                                    text=True).stdout)
    with open(LOG, "a") as f:
        f.write(json.dumps({"pid": pid, "frames": frames, "fps": fps, "image": img, "audio": aud,
                            "loads": {n["_meta"]["title"]: n["inputs"]["image"] for n in api.values() if n["class_type"] == "LoadImage"},
                            "audio_dur": adur, "prompt": prompt, "prev": prev,
                            "nodes": sorted(api), "sampler": api.get("6", {}).get("inputs"),
                            "cut": node_val(api, "LatentCut", "index"), "cut_n": node_val(api, "LatentCut", "amount"),
                            "at": node_val(api, "LTXVAddLatentGuide", "latent_idx"),
                            "seed": node_val(api, "KSampler", "seed")}) + "\n")
    if r.returncode:
        HISTORY[pid] = {"status": {"status_str": "error", "completed": False, "messages": [
            ["execution_error", {"node_type": "SaveVideo", "node_id": "9",
                                 "exception_message": r.stderr[-300:]}]]}, "outputs": {}}
        return
    save_id = next(k for k, n in api.items() if n["class_type"] == "SaveVideo")
    outputs = {save_id: {"images": [{"filename": name, "subfolder": sub, "type": "output"}], "animated": [True]}}
    for k, n in api.items():
        if n["class_type"] == "SaveLatent":
            lname = f"{Path(prefix).name}_00001_.latent"
            (OUT / sub / lname).write_text(json.dumps({"image": img}))
            outputs[k] = {"latents": [{"filename": lname, "subfolder": sub, "type": "output"}]}
    HISTORY[pid] = {"status": {"status_str": "success", "completed": True, "messages": []},
                    "outputs": outputs}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, obj, code=200, raw=None):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
            key = self.headers["Sec-WebSocket-Key"]
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", acc)
            self.end_headers()
            self.wfile.flush()
            cid = parse_qs(u.query).get("clientId", [""])[0]
            CLIENTS[cid] = (self.wfile, threading.Lock())
            ws_send(cid, 1, json.dumps({"type": "status", "data": {"sid": cid}}).encode())
            try:
                while self.rfile.read(1):   # until the client goes away
                    pass
            except OSError:
                pass
            CLIENTS.pop(cid, None)
            return
        if u.path == "/queue":
            return self.send({"queue_running": [[0, p, {}, {}, []] for p in RUNNING], "queue_pending": []})
        if u.path == "/system_stats":
            return self.send({"system": {"comfyui_version": "mock"}})
        if u.path.startswith("/history/"):
            pid = u.path.rsplit("/", 1)[1]
            return self.send({pid: HISTORY[pid]} if pid in HISTORY else {})
        if u.path == "/view":
            q = parse_qs(u.query)
            p = OUT / q.get("subfolder", [""])[0] / q["filename"][0]
            return self.send(None, raw=p.read_bytes())
        self.send({"error": "not found"}, 404)

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        data = self.rfile.read(n)
        if self.path == "/upload/image":
            boundary = self.headers["Content-Type"].split("boundary=")[1].encode()
            for part in data.split(b"--" + boundary):
                if b'name="image"' in part:
                    head, _, body = part.partition(b"\r\n\r\n")
                    fname = head.split(b'filename="')[1].split(b'"')[0].decode()
                    (INP / fname).write_bytes(body[:-2])
                    return self.send({"name": fname, "subfolder": "", "type": "input"})
        if self.path == "/prompt":
            body = json.loads(data)
            api = body["prompt"]
            with open(LOG, "a") as f:
                f.write(json.dumps({"extra_data": body.get("extra_data"), "client": body.get("client_id")}) + "\n")
            if not any(n["class_type"] in ("SaveVideo", "SaveImage") for n in api.values()):
                return self.send({"error": "no output", "node_errors": {"x": "no output"}}, 400)
            pid = str(uuid.uuid4())
            threading.Thread(target=generate, args=(pid, api, body.get("client_id"), body.get("extra_data"))).start()
            return self.send({"prompt_id": pid, "number": 1, "node_errors": {}})
        self.send({"error": "not found"}, 404)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
