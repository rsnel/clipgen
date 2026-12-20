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
