#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Builds a synthetic song + lyrics + workflows and runs clipgen against a mock ComfyUI.
# Usage: sh tests/selftest.sh   (needs ffmpeg, python3, pyyaml; no GPU, no ComfyUI)
set -e
HERE=$(cd "$(dirname "$0")" && pwd); CG="python3 $HERE/../clipgen.py"
T=$(mktemp -d); cd "$T"; mkdir -p workflows stills
G="between(t,3,5.5)+between(t,6,8)+between(t,8.2,10)+between(t,14,17)+between(t,17.2,20)+between(t,24,27)"
ffmpeg -v error -y -f lavfi -i "aevalsrc='0.4*sin(2*PI*660*t)*($G)':s=44100:d=30" -ac 2 vocals.wav
ffmpeg -v error -y -f lavfi -i "aevalsrc='0.2*sin(2*PI*110*t)':s=44100:d=30" -i vocals.wav \
  -filter_complex "[0][1]amix=inputs=2:normalize=0" -ac 2 song.wav
printf '[00:03.00]first line\n[00:05.50]\n[00:06.00]second line\n[00:08.00]\n[00:08.20]third line\n[00:10.00]\n[00:14.00]chorus one\n[00:17.00]\n[00:17.20]chorus two\n[00:20.00]\n[00:24.00]outro\n[00:27.00]\n' > lyrics.lrc
for i in 1 2 3; do ffmpeg -v error -y -f lavfi -i testsrc2=s=1280x720:d=1 -vf hue=h=$((i*80)) -frames:v 1 stills/still$i.png; done
python3 - <<'PY'
import json
n = lambda c, i, t: {"class_type": c, "inputs": i, "_meta": {"title": t}}
sing = {"1": n("LoadImage", {"image": "x.png"}, "Load Image"), "2": n("LoadAudio", {"audio": "x.wav"}, "IN_AUDIO"),
        "3": n("CLIPTextEncode", {"text": "", "clip": ["8", 0]}, "IN_PROMPT"),
        "5": n("EmptyLatentVideo", {"width": 768, "height": 432, "length": 97}, "IN_FRAMES IN_WIDTH IN_HEIGHT"),
        "6": n("KSampler", {"seed": 1, "model": ["8", 0]}, "KSampler"), "7": n("CreateVideo", {"fps": 24, "images": ["6", 0]}, "IN_FPS"),
        "8": n("Loader", {"ckpt": "x"}, "Load"), "9": n("SaveVideo", {"filename_prefix": "video/x", "video": ["7", 0]}, "OUT_VIDEO")}
json.dump(sing, open("workflows/sing.json", "w"))
json.dump({k: v for k, v in sing.items() if k != "2"}, open("workflows/broll.json", "w"))
PY
cat > shots.yaml <<'Y'
song: song.wav
vocals: vocals.wav
lyrics: lyrics.lrc
bpm: 120
output: {width: 1280, height: 720, fps: 24, dir: out}
comfy: {url: "http://127.0.0.1:8199"}
vars: {identity: a woman with a black bob}
workflows:
  sing: {file: workflows/sing.json, fps: 24, frames: 8n+1, audio: vocals, lead_in: 2, max_seconds: 4}
  broll: {file: workflows/broll.json, fps: 16, frames: 4n+1, lead_in: 2, max_seconds: 5}
defaults: {workflow: sing, prompt: "{identity}. {scene} {sung}"}
shots:
  - {id: intro, workflow: broll, image: stills/still1.png, scene: Rooftop.}
  - {id: v1, at: line 1 -0.2, image: "@prev.last", scene: She turns.}
  - {id: v2, at: line 3 -0.2, like: v1, image: stills/still2.png, scene: "Close. {@v1.scene}"}
  - {id: gap, at: bar 6, workflow: broll, image: "@v1.at:1.0", scene: City.}
  - {id: c1, at: line 4 -0.2, image: stills/still3.png, scene: Tunnel.}
  - {id: c2, at: line 5 -0.2, like: c1, image: "@c1.last", seed: 7}
  - {id: inst, at: line 5 end +0.3, reuse: "@v2"}
  - {id: outro, at: line 6 -0.2, image: "@intro.image", scene: "Back. {@v1.lyrics}"}
Y
python3 "$HERE/mock_comfy.py" 8199 mock & MOCK=$!
trap 'kill $MOCK 2>/dev/null || true' EXIT
sleep 1
$CG plan shots.yaml
$CG render shots.yaml | tr '\r' '\n' | grep -E '^\[|Wrote|FAILED'
OUT=$(ls out/*.mp4)
F=$(ffprobe -v error -select_streams v:0 -count_packets -show_entries stream=nb_read_packets -of csv=p=0 "$OUT")
ON=$(ffmpeg -i "$OUT" -af "highpass=f=400,silencedetect=n=-30dB:d=0.1" -f null - 2>&1 | grep -o 'silence_end: [0-9.]*' | cut -d' ' -f2 | head -6 | tr '\n' ' ')
echo "frames: $F (want 720); vocal onsets: $ON(want 3 6 8.2 14 17.2 24)"
[ "$F" = 720 ] && echo PASS || { echo FAIL; exit 1; }

# ---- optional inputs (NEEDS=), character sheet and latent pass-on (continue:)
mkdir -p plus && cd plus && mkdir -p workflows && cp ../vocals.wav ../song.wav ../lyrics.lrc . && cp -r ../stills .
python3 - <<'PY'
import json
n = lambda c, i, t: {"class_type": c, "inputs": i, "_meta": {"title": t}}
w = {"2": n("LoadAudio", {"audio": "x.wav"}, "IN_AUDIO"),
     "3": n("CLIPTextEncode", {"text": "", "clip": ["8", 0]}, "IN_PROMPT"),
     "5": n("EmptyLatentVideo", {"width": 768, "height": 432, "length": 97}, "IN_FRAMES IN_WIDTH IN_HEIGHT"),
     "8": n("Loader", {"ckpt": "x"}, "Load"),
     "1": n("LoadImage", {"image": "x.png"}, "IN_IMAGE NEEDS=IN_IMAGE"),
     "10": n("LTXVImgToVideoInplace", {"latent": ["5", 0], "image": ["1", 0], "vae": ["8", 2]}, "Start NEEDS=IN_IMAGE"),
     "11": n("LoadImage", {"image": "end.png"}, "IN_END_IMAGE NEEDS=IN_END_IMAGE"),
     "12": n("LTXVAddGuide", {"positive": ["3", 0], "negative": ["3", 0], "latent": ["10", 0], "image": ["11", 0]}, "End NEEDS=IN_END_IMAGE"),
     "13": n("LoadImage", {"image": "sheet.png"}, "IN_REF_SHEET NEEDS=IN_REF_SHEET"),
     "14": n("LoraLoaderModelOnly", {"model": ["8", 0], "lora_name": "ingredients"}, "LoRA NEEDS=IN_REF_SHEET"),
     "20": n("GetICLoRAParameters", {"iclora_model": ["14", 0]}, "NEEDS=IN_REF_SHEET"),
     "15": n("LTXVAddGuide", {"positive": ["12", 0], "negative": ["12", 1], "latent": ["12", 2], "image": ["13", 0],
                              "iclora_parameters": ["20", 0]}, "Sheet NEEDS=IN_REF_SHEET"),
     "16": n("LoadLatent", {"latent": "prev.latent"}, "IN_PREV_LATENT=latent NEEDS=IN_PREV_LATENT"),
     "17": n("LatentCut", {"samples": ["16", 0], "dim": "t", "index": -2, "amount": 2}, "IN_PREV_INDEX=index IN_PREV_COUNT=amount NEEDS=IN_PREV_LATENT"),
     "18": n("LTXVAddLatentGuide", {"positive": ["15", 0], "negative": ["15", 1], "latent": ["15", 2], "guiding_latent": ["17", 0],
                                    "latent_idx": -2}, "IN_PREV_AT=latent_idx NEEDS=IN_PREV_LATENT"),
     "6": n("KSampler", {"seed": 1, "model": ["14", 0], "positive": ["18", 0], "latent_image": ["18", 2]}, "KSampler"),
     "7": n("CreateVideo", {"fps": 24, "images": ["6", 0]}, "IN_FPS"),
     "9": n("SaveVideo", {"filename_prefix": "video/x", "video": ["7", 0]}, "OUT_VIDEO"),
     "19": n("SaveLatent", {"samples": ["6", 0], "filename_prefix": "latents/x"}, "OUT_LATENT")}
json.dump(w, open("workflows/plus.json", "w"))
PY
cat > shots.yaml <<'Y'
song: song.wav
vocals: vocals.wav
lyrics: lyrics.lrc
output: {width: 1280, height: 720, fps: 24, dir: out}
comfy: {url: "http://127.0.0.1:8199"}
workflows:
  sing: {file: workflows/plus.json, fps: 24, frames: 8n+1, audio: vocals, lead_in: 2, max_seconds: 4}
defaults: {workflow: sing, prompt: "{scene} {sung}", ref_sheet: stills/still3.png, continue_mode: latent}
shots:
  - {id: a, image: stills/still1.png, scene: One.}
  - {id: b, at: 3.5, continue: "@prev", scene: Two.}
  - {id: c, at: 6, image: stills/still2.png, continue: parts, end_image: stills/still1.png, scene: Three.}
  - {id: d, at: 14, image: stills/still2.png, ref_sheet: "", scene: Four.}
Y
: > ../mock/log.jsonl 2>/dev/null || true
$CG plan -v shots.yaml | grep -E 'continues|sheet|image:' | head -12
$CG render shots.yaml | tr '\r' '\n' | grep -E '^\[|Wrote|FAILED'
python3 - "$T/mock/log.jsonl" <<'PY'
import json, sys
runs = [json.loads(l) for l in open(sys.argv[1]) if '"frames"' in l]
by = {r["prompt"].split()[0]: r for r in runs if r.get("prompt")}
ok = True
def check(cond, what):
    global ok
    print(("ok   " if cond else "FAIL ") + what); ok &= bool(cond)
a = [r for r in runs if (r["prompt"] or "").startswith("One")][0]
b = [r for r in runs if (r["prompt"] or "").startswith("Two")][0]
c = [r for r in runs if (r["prompt"] or "").startswith("Three")]
d = [r for r in runs if (r["prompt"] or "").startswith("Four")][0]
check(a["loads"].get("IN_IMAGE NEEDS=IN_IMAGE") and a["loads"].get("IN_REF_SHEET NEEDS=IN_REF_SHEET") and not a["prev"],
      "a: start image + sheet, nothing to continue")
check("16" not in a["nodes"] and a["sampler"]["positive"] == ["15", 0], "a: continue + end guides bypassed, sampler fed by the sheet guide")
check(b["prev"] and "IN_IMAGE NEEDS=IN_IMAGE" not in b["loads"] and b["at"] == -b["cut_n"] and b["cut"] >= 1,
      f"b: continues a's latent (index {b['cut']}, {b['cut_n']} frames at {b['at']}), no start image")
check(b["sampler"]["latent_image"] == ["18", 2] and "10" not in b["nodes"], "b: start-frame node bypassed")
check(len(c) == 2 and not c[0]["prev"] and c[1]["prev"] and "IN_END_IMAGE NEEDS=IN_END_IMAGE" in c[1]["loads"]
      and "IN_END_IMAGE NEEDS=IN_END_IMAGE" not in c[0]["loads"], "c: part 2 continues part 1 and ends on the end image")
check("14" not in d["nodes"] and d["sampler"]["model"] == ["8", 0], "d: no sheet, IC-LoRA bypassed")
print("PLUS PASS" if ok else "PLUS FAIL"); sys.exit(0 if ok else 1)
PY
ls .clipgen/clips/*.latent | wc -l | sed 's/^/latents kept: /'

# ---- a cut added later inside a rendered shot: the longer take still covers the shorter shot
cd "$T" && mkdir -p cover && cd cover && cp ../vocals.wav ../song.wav ../lyrics.lrc . && cp -r ../stills ../workflows .
cat > shots.yaml <<'Y'
song: song.wav
vocals: vocals.wav
lyrics: lyrics.lrc
output: {width: 1280, height: 720, fps: 24, dir: out}
comfy: {url: "http://127.0.0.1:8199"}
workflows:
  sing: {file: workflows/sing.json, fps: 24, frames: 8n+1, audio: vocals, lead_in: 2}
defaults: {workflow: sing, prompt: "{scene} {sung}"}
shots:
  - {id: a, image: stills/still1.png, scene: Long.}
  - {id: b, at: 12, image: stills/still2.png, scene: After.}
Y
$CG render shots.yaml | tr '\r' '\n' | grep -E '^\[|FAILED'
python3 - <<'PY'
import re
s = open("shots.yaml").read().replace("  - {id: b,", "  - {id: t00_06, at: 6, image: stills/still3.png, scene: Middle.}\n  - {id: b,")
open("shots.yaml", "w").write(s)
PY
$CG plan shots.yaml | grep -E '^(a|t00_06|b) '
$CG render shots.yaml | tr '\r' '\n' | grep -E '^\[|Wrote|FAILED'
OUT=$(ls -t out/*.mp4 | head -1)
F=$(ffprobe -v error -select_streams v:0 -count_packets -show_entries stream=nb_read_packets -of csv=p=0 "$OUT")
N=$(grep -c '"frames"' "$T/mock/log.jsonl")
echo "cover: $F frames (want 720)"; [ "$F" = 720 ] && echo "COVER PASS" || { echo "COVER FAIL"; exit 1; }

# ---- seams: first+last frame, then continuations (overlap and latent); the test audio is a chirp,
# so the mock draws song time and only a correctly timed continuation is seamless
cd "$T" && mkdir -p seam && cd seam && cp ../lyrics.lrc . && cp -r ../stills . && mkdir -p workflows
ffmpeg -y -v error -f lavfi -i "aevalsrc='0.5*sin(2*PI*(1000*t+50*t*t))':s=48000:d=20" -c:a pcm_s16le vocals.wav
cp vocals.wav song.wav
python3 - <<'PY'
import json
w = json.load(open("../plus/workflows/plus.json"))
n = lambda c, i, t: {"class_type": c, "inputs": i, "_meta": {"title": t}}
w["30"] = n("LoadVideo", {"file": "x.mp4"}, "IN_PREV_VIDEO=file NEEDS=IN_PREV_VIDEO")
w["31"] = n("GetVideoComponents", {"video": ["30", 0]}, "NEEDS=IN_PREV_VIDEO")
w["32"] = n("LTXVImgToVideoInplace", {"latent": ["10", 0], "image": ["31", 0], "vae": ["8", 2]}, "Overlap NEEDS=IN_PREV_VIDEO")
w["12"]["inputs"]["latent"] = ["32", 0]
json.dump(w, open("workflows/plus.json", "w"))
PY
cat > shots.yaml <<'Y'
song: song.wav
vocals: vocals.wav
lyrics: lyrics.lrc
output: {width: 1280, height: 720, fps: 24, dir: out}
comfy: {url: "http://127.0.0.1:8199"}
workflows:
  sing: {file: workflows/plus.json, fps: 24, frames: 8n+1, audio: vocals, lead_in: 2}
defaults: {workflow: sing, prompt: "{scene}"}
shots:
  - {id: a, image: stills/still1.png, end_image: stills/still2.png, scene: First and last frame.}
  - {id: b, at: 5, continue: "@prev", end_image: stills/still3.png, scene: Overlap continuation.}
  - {id: c, at: 9.3, continue: "@prev", continue_mode: latent, scene: Latent continuation.}
  - {id: d, at: 13, image: stills/still2.png, scene: Plain cut.}
Y
$CG plan -v shots.yaml | grep -E 'continues'
$CG render shots.yaml | tr '\r' '\n' | grep -E '^\[|FAILED'
$CG seams shots.yaml --out seams | tee seams.txt
python3 - "$T/mock/log.jsonl" <<'PY'
import json, re, sys
runs = [json.loads(l) for l in open(sys.argv[1]) if '"frames"' in l]
b = [r for r in runs if (r.get("prompt") or "").startswith("Overlap")][-1]
rows = {m[0]: float(m[1]) for m in re.findall(r"^(\S+ \| \S+)\s.*?(\d+\.\d)x", open("seams.txt").read(), re.M)}
ok = True
def check(c, what):
    global ok
    print(("ok   " if c else "FAIL ") + what); ok &= bool(c)
check(b["t0"] is not None and b["overlap_mad"] is not None and b["overlap_mad"] < 3,
      f"b got a's last frames as overlap (difference {b['overlap_mad']})")
check(rows.get("a | b", 99) < 1.8, f"a|b (overlap) seamless: {rows.get('a | b')}x")
check(rows.get("b | c", 99) < 1.8, f"b|c (latent) timing right: {rows.get('b | c')}x")
check(rows.get("c | d", 0) > 3, f"c|d (plain cut to another picture) shows as a jump: {rows.get('c | d')}x")
print("SEAMS PASS" if ok else "SEAMS FAIL"); sys.exit(0 if ok else 1)
PY
