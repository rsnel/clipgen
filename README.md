# clipgen

clipgen builds a music video shot by shot with your local ComfyUI. You time the lyrics,
cut the song into shots, write a prompt per shot (or point at other shots), and clipgen
renders every shot through ComfyUI's API and joins them on the song, frame-exactly.

## Install

Needs Python 3.9 or newer and ffmpeg/ffprobe on the PATH. Install the Python packages in a
virtual environment in the clipgen folder:

```
cd clipgen
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/pip install -r requirements-stems.txt   # only for 'clipgen.py stems' (demucs, PyTorch)
```

Then run clipgen with that environment's Python, for example `venv/bin/python clipgen.py board …`
(or `source venv/bin/activate` once per terminal and use `python clipgen.py …`). The examples
below write just `python`.

## Quick start: everything in the storyboard

New to it? [TUTORIAL.md](TUTORIAL.md) goes from the wav files and the lyrics to a full set of
reference images: Claudia's looks, other musicians, instruments, objects, places and character
sheets.

```
python clipgen.py stems song.wav                    # split off the vocals (demucs), once
python clipgen.py board shots.yaml --song song.wav \
       --vocals stems/htdemucs/song/vocals.wav --comfy ~/ComfyUI
```

and open http://127.0.0.1:8765/. The board refuses to start when the `--comfy` folder is missing, unreadable or
empty (an sshfs mount that dropped), and stops rescanning while it is gone, so it never forgets
the ComfyUI images. The first run creates `shots.yaml` and an empty `song.lrc`. The
board's timeline then does the rest:

1. **Lyrics:** *Edit text*, paste the lyrics or *Import* a text or .lrc file (Suno's `[Verse]`
   labels are skipped), *Apply*. Edit freely: lines you keep or only correct keep their timing.
   If the singer repeats a line the text doesn't have, press `R` while tapping to add a copy of
   the line you just tapped. Double-click a line to change its text; Shift+Del removes one. Press Space to play and **hold Space
   for as long as each line is sung**. Fix lines by dragging their edges or with `[` `]` `;` `'`.
   *Save lyrics* writes `song.lrc`. If you add or remove lines later, the cuts that point at
   lyric lines (`at: line 7`) are renumbered so they stay on the same words.
2. **Beat grid:** *Detect* finds the tempo and the bar starts (needs `pip install librosa`), or
   tap the tempo with `B`. Check the bar lines against the waveform, correct *bar 1 at* if
   needed, and *Save grid*. That writes `bpm`, `first_beat` and `beats_per_bar` to the shot list.
3. **Cuts:** press `C` to start a new shot at the playhead, and drag a cut (the bar at a shot's
   left edge) to move it. Cuts snap to beats, bars or lyric lines, and are written as
   `at: bar 9.3` or `at: line 4`, so they stay put when the grid or lyric timing changes.
   Hold Shift while dragging to place a cut freely. New shots are named after where they start (`t01_12` for 1:12,
   `t01_12_5` for 1:12.5), so you can work on the important parts first and fill in the rest
   in any order. A cut added inside a shot that is already rendered doesn't throw its clip
   away: the longer take still covers the now shorter shot (trimmed at the new cut), as long
   as nothing else about the shot changed; only the new shot needs rendering.
4. **Stills:** *Make an image* (or *Make a still for this shot* in a shot) runs Qwen-Image 2512
   (*Generate*) or Qwen-Image-Edit 2511 (*Edit*, with up to three images dragged in from the
   gallery: the image to change, then references). Both run as 4-step turbo workflows. Prompts
   can use the shot list's variables (`{identity}`, `{style}`, and with a shot `{scene}`,
   `{lyrics}`). Results are saved in `images/`, appear in the gallery with their ancestry, and
   become candidates of the chosen shot; *Use* makes one its start frame. *Edit this image* on
   any image starts an edit from it. Click the image in the inspector to see it at **real size** (one
   image pixel per screen pixel, also on HiDPI screens): drag to look around, `F` switches
   between real size and fit, a click or `Esc` closes. **Make again…** opens the form with an image's
   prompt (with its `{variables}` when the board made it), mode, references, size and seed;
   change what you want and make it. Keeping the seed shows exactly what your change did. **✕ Reject** (or `X`) hides an image for good: from the gallery,
   the candidates and the results, and the board moves on to the next one. The *Rejected*
   filter shows them again, with *Take back*. The files stay where they are; images a shot
   uses can't be rejected. Edits get their own *Size* (about one megapixel, or *Same shape as image
   1*): the output frame changes, the reference images go in whole.
5. **Cast & defaults** (header button): the shot list's variables (`{identity}`, looks, band,
   props: fixed descriptions to use in any prompt) and the defaults every shot inherits, edited
   in the browser; a change that would leave a prompt with an unknown `{name}` is refused. It
   also downloads an image from a web address into `stills/` (Claudia's kit sheets). Any image
   can be copied into `stills/` under a clear name with *Keep in stills/*.
6. **Shots:** click a shot to give it a scene, a start frame and a prompt, then *Render clip*.
   To set its start frame, end frame or character sheet, **drag an image from the gallery** onto
   that section of the shot (or onto the field in *Edit shot*), or select the image and use the
   buttons under it. An image from ComfyUI's folders is copied into `stills/` first
   (`stills/<shot>.png`, `<shot>_end`, `<shot>_sheet`); one already in the project is used where
   it is.
7. **End frames (first to last frame):** give a shot an end frame and its clip is steered to
   finish on it: *End* on a candidate, *Use as end frame* on any image, or `end_image:` in the
   form, e.g. `@next.image` to end exactly on the next shot's start frame. Shots with an end
   frame use the workflow's `end_file:` variant (`ltx23_ia2v_halfres_f2lf_api.json`, which adds
   an LTXVAddGuide on the last frame and crops it off again after sampling; its strength is
   `IN_END_STRENGTH`, 1.0, settable per shot with `set: {IN_END_STRENGTH: 0.8}`). The combined
   workflow `ltx23_ia2v_halfres_plus_api.json` does end frames by itself, without `end_file:`.
8. **Character sheet (keeps Claudia consistent):** pick a sheet image (her face from a few
   angles, outfit, props, on a plain background) and choose *Use as character sheet* (one shot)
   or *… for all shots* (writes `ref_sheet:` under `defaults:`). The sheet goes to LTX-2.3 through
   Lightricks' **Ingredients IC-LoRA**, wired like ComfyUI's "LTX-2.3 IC-LoRA: Reference Sheet
   Control" template: the sheet is repeated as a still video, fitted to the frame and added as
   an IC-LoRA guide (LTXVAddGuide with the LoRA's own parameters) next to the start frame.
   Download `ltx-2.3-22b-ic-lora-ingredients-0.9.safetensors` from Lightricks on Hugging Face
   (accept the licence there first) into `models/loras`. `ref_sheet: none` switches it off for
   a shot. Strengths: `set: {IN_REF_STRENGTH: 0.8}` (guide) and `IN_REF_LORA` (LoRA). The guide
   is as long as the clip, so sampling holds about twice as many video tokens: expect more
   VRAM and time per shot.
9. **Continuing a clip (continue:):** `continue: "@prev"` (or `"@v1"`) makes a shot carry on
   from the end of that clip instead of starting from a still. Two ways, `continue_mode:`:
   - `overlap` (default): the last 9 frames of that clip (`continue_frames: 17` for more) go in
     place at the start of the new clip (LoadVideo → LTXVImgToVideoInplace, strength 1). The new
     clip starts by repeating them and the join cuts that repeat away, so the first new frame
     follows straight on from the last old one, in picture and in time.
   - `latent`: the clip's last latent frames (`continue_latents: 2`) are put just *before* the
     new clip's frame 0 as a guide (LoadLatent → LatentCut → LTXVAddLatentGuide), without
     decoding. The new clip's first frame is still a fresh start for LTX (its first latent frame
     always holds a single picture), so this seam can show a jump; use it to compare.
   Every clip keeps its video latent next to it (`.clipgen/clips/*.latent`, from `OUT_LATENT`).
   `continue: parts` only chains the parts of a long shot that clipgen splits; put it under
   `defaults:` to do that everywhere. All core ComfyUI nodes, nothing extra to install.

   **Checking the cuts:** `python clipgen.py seams shots.yaml` compares, for every cut between
   two rendered clips, the change across the cut with the frame-to-frame change just before and
   after it. About 1x is as smooth as the motion itself; several times more is a visible jump
   (expected at a real cut, a problem at a continuation). It also writes a contact sheet per cut
   (last 4 frames | first 4 frames) to `out/seams_<random>/`.

The command-line route below (tapper.html, `init`, editing YAML by hand) still works the same.

```
tapper.html  ->  lyrics.lrc  ->  shots.yaml  ->  clipgen.py render  ->  out/<song>_<time>_<rand>.mp4
```

## Black images or clips

A black result means the numbers became NaN somewhere; clipgen warns when an image or clip
comes out black. Find out where before changing anything:

- **Watch the live preview in the board while it samples.** Black (or noise that never turns
  into a picture) from the first steps: it goes wrong in **sampling**. A good preview and a black
  result: it goes wrong in the **VAE decode**.
- **Sampling:** check how ComfyUI is started. `--use-sage-attention` and `--fast` (fp8 matrix
  multiply) are known to give black Qwen-Image results; start without them. An fp8 model with a
  LoRA that only partly fits on the card (`loaded partially ... lowvram patches` in the log) is
  the other usual suspect: try the bf16 model or the fp8 one without the LoRA once.
- **Decode:** `--fp16-vae` causes black images; use the default or `--fp32-vae`.
- A ComfyUI that gave good images before and only black ones now can be stuck in a bad state;
  restart it.

## 1. Time the lyrics

Open `tapper.html` in a browser, open the song and paste the lyrics (blank rows and `[Chorus]`
labels are skipped). Press Space to play, then **hold Space for as long as each line is sung**.
Fine-tune with `[` `]` and `;` `'`, or drag the edges in the zoomed view. Then use **Save .lrc**.
The file is plain LRC: `[01:02.50]text`, plus an empty `[01:05.10]` where a line ends.

Line numbers in the tapper are the numbers you use in `at: line 7`.

## 2. Split off the vocals

```
python clipgen.py stems song.wav          # -> stems/htdemucs/song/vocals.wav
```

Lip-synced shots get the lead-vocal stem cut to the exact length of the shot. Without the
backing track, the mouth follows the voice and not the drums.

## 3. Prepare the workflows (once per model)

clipgen comes with workflows in `workflows/`; a `file:` that isn't found next to the shot list is
looked up there:

| file | what | notes |
|---|---|---|
| `ltx23_ia2v_halfres_plus_api.json` | LTX-2.3 image+audio to video, all options | the half-res workflow below plus optional end frame (`end_image:`), character sheet (`ref_sheet:`, Ingredients IC-LoRA) and latent pass-on (`continue:`); the start frame is optional too. Parts whose input isn't given are left out (see *Optional parts*) |
| `ltx23_ia2v_halfres_f2lf_api.json` | the same, with an end frame | for shots with `end_image:` (set as `end_file:`) |
| `ltx23_ia2v_halfres_api.json` | LTX-2.3 image+audio to video | one stage at half of IN_WIDTH × IN_HEIGHT, no prompt enhancer, no audio track, *Unload All Models* (SeanScripts/ComfyUI-Unload-Model) before an untiled decode |
| `qwen_image_2512_turbo_api.json` | Qwen-Image 2512 | 4-step Lightning LoRA on; *Unload All Models* before the VAE decode |
| `qwen_image_edit_2511_turbo_api.json` | Qwen-Image-Edit 2511 | 4 steps, CFG 1 with its Lightning LoRA; IN_IMAGE / IN_IMAGE2 / IN_IMAGE3, unused references are unplugged; output size from IN_WIDTH × IN_HEIGHT; *Unload All Models* before the VAE decode |

All of them use *Unload All Models* from SeanScripts/ComfyUI-Unload-Model: on 16 GB, ComfyUI
otherwise keeps most of the diffusion model on the card and the VAE decode runs out of memory.
The model then loads again for the next job (a few seconds when it is still in the RAM cache).

They name the model files they were made with; if yours differ, open them in ComfyUI, fix the
loaders and export them again under your own name. To use your own workflows:

clipgen drives any ComfyUI workflow. It finds the nodes to change by their **titles**.

1. In ComfyUI, open the workflow you want to use, for example the LTX audio-to-video template
   or Wan 2.2 image-to-video from Template Library > Video. Get it working once by hand.
2. Rename (double-click the title) the nodes below. Several markers can share one title, as in
   `IN_FRAMES IN_WIDTH IN_HEIGHT` on an empty-latent node.
3. Use Workflow > **Export (API)** and save it as, for example, `workflows/ltx23_a2v_api.json`.
4. Run `python clipgen.py check workflows/ltx23_a2v_api.json` to see exactly what will be set.

| title         | gets                                     | needed?                                   |
|---------------|------------------------------------------|-------------------------------------------|
| `IN_PROMPT`   | the positive prompt text                 | yes                                       |
| `IN_NEGATIVE` | the negative prompt                      | if you use one                            |
| `IN_IMAGE`    | the start frame (a Load Image node)      | found by itself if there is one LoadImage |
| `IN_AUDIO`    | the vocal slice (a Load Audio node)      | found by itself if there is one LoadAudio |
| `IN_FRAMES`   | frame count (`length` and similar)       | yes, or `IN_SECONDS`                      |
| `IN_SECONDS`  | clip length in seconds                   | for nodes that want seconds               |
| `IN_FPS`      | frame rate (for example Create Video)    | recommended                               |
| `IN_SEED`     | seed                                     | found by itself on `seed`/`noise_seed`    |
| `IN_WIDTH`, `IN_HEIGHT` | generation size, if set in the workflow config | optional              |
| `OUT_VIDEO`   | the Save Video node whose file to use    | if more than one node saves video         |
| `IN_END_IMAGE` | the end frame (a Load Image node)       | for `end_image:`                          |
| `IN_REF_SHEET` | the character sheet (a Load Image node) | for `ref_sheet:`                          |
| `IN_PREV_LATENT=latent`, `IN_PREV_INDEX=index`, `IN_PREV_COUNT=amount`, `IN_PREV_AT=latent_idx` | the earlier clip's latent (LoadLatent), which latent frames to take (LatentCut) and where they go (LTXVAddLatentGuide) | for `continue:` |
| `OUT_LATENT`  | a Save Latent node with the clip's video latent | so later shots can continue from it |
| `IN_<ANYTHING>` | whatever you put under `set:`          | for example a second reference image      |

If clipgen can't tell which input of a node to set, add it to the title as `IN_FRAMES=length`.
For a node inside a subgraph, rename it inside the subgraph, or unpack the subgraph first.

**Optional parts.** Add `NEEDS=<marker>` to the title of every node that only makes sense when
that input is given, e.g. `End frame guide IN_END_STRENGTH=strength NEEDS=IN_END_IMAGE`. When a
shot doesn't give it, clipgen takes those nodes out before queueing: guides (LTXVAddGuide,
LTXVAddLatentGuide, LTXVCropGuides, LTXVImgToVideoInplace) and LoRA loaders are bypassed, so what
goes in comes straight out; other nodes (loaders, resizers) are removed, and so is anything that
only fed them. `check` lists these per marker. One workflow can so serve shots with and without
a start frame, end frame, sheet or earlier clip.

## 4. Write the shot list

```
python clipgen.py init song.wav lyrics.lrc --vocals stems/htdemucs/song/vocals.wav
```

This writes a first `shots.yaml`: one shot per sung line (short lines are merged up to 3 s),
plus b-roll shots in the instrumental gaps. Fill in the scenes and put a first frame for each
shot in `stills/<id>.png`.

**Each shot runs until the next one starts**, and the last one runs to the end of the song,
so the song is always covered with no gaps. You only place the cuts.

```yaml
song: song.wav
vocals: stems/htdemucs/song/vocals.wav
lyrics: lyrics.lrc
bpm: 112            # optional: enables at: bar 9 / bar 9.3
first_beat: 0.42    # time of beat 1 of bar 1

output: {width: 1920, height: 1080, fps: 24, fit: crop, loudness: -14, dir: out}
comfy: {url: "http://127.0.0.1:8188"}

vars:                       # use anywhere as {identity}, {style}
  identity: >-
    a 28-year-old Caucasian American woman with ...   # paste from claudia.gallery/claudia/
  style: photographic, cinematic lighting, fine film grain

workflows:
  sing:
    file: workflows/ltx23_a2v_api.json
    fps: 24             # the frame rate the model makes
    frames: 8n+1        # LTX wants 8n+1 frames, Wan 4n+1
    audio: vocals       # vocals | mix | none
    lead_in: 2          # extra frames made first and cut away (the first frames are often off)
    max_seconds: 8      # longer shots are split into parts that continue each other
    width: 960          # optional, sets IN_WIDTH / IN_HEIGHT
    height: 544
  broll:
    file: workflows/wan22_i2v_api.json
    fps: 24
    frames: 4n+1
    audio: none
    lead_in: 2
    max_seconds: 5

defaults:                   # every shot gets these unless it says otherwise
  workflow: sing
  image: stills/{id}.png
  prompt: "{identity}. {scene} {sung} {style}"
  negative: blurry, distorted face, extra fingers, text, watermark

shots:
  - id: intro
    workflow: broll
    scene: A rooftop at dusk, slow push in.
  - id: v1
    at: line 1 -0.2         # 0.2 s before line 1 is sung
    image: "@prev.last"     # continue from the intro's last frame
    scene: She turns to the camera.
  - id: v2
    at: line 3 -0.2
    like: v1                # everything from v1 ...
    image: stills/v2.png    # ... except these
    scene: "Close-up. {@v1.scene}"
  - id: chorus1
    at: bar 17
    scene: Neon tunnel, she dances.
  - id: chorus2
    at: line 9 -0.2
    like: chorus1
    image: "@chorus1.last"
    seed: 7                 # a different take: change the seed
  - id: break
    at: line 10 end +0.3
    reuse: "@v2"            # the same clip again, no new render
```

### Where a shot starts (`at:`)

`12.5` · `1:02.5` · `line 7` · `line 7 end` · `bar 9` · `bar 9.3` (bar 9, beat 3).
Each of these can be followed by `+0.25` or `-0.2`. The first shot always starts at 0:00.

### References

| write                         | means                                                       |
|-------------------------------|-------------------------------------------------------------|
| `image: "@v1.last"`           | start from the last frame of shot v1 as it appears in the cut |
| `image: "@v1.first"`          | its first frame                                             |
| `image: "@v1.at:1.5"`         | its frame 1.5 s into the shot                               |
| `image: "@v1.image"`          | the same start image v1 used                                |
| `@prev` / `@next`             | the shot before / after this one                            |
| `like: v1`                    | take every field of v1 that this shot doesn't set           |
| `reuse: "@v1"`                | show v1's clip again (cut short, or held on its last frame) |
| `continue: "@prev"`           | carry on from the last latent frames of the shot before (no start frame; earlier shots only) |
| `continue: parts`             | only chain the parts of this shot that clipgen splits off   |
| `ref_sheet: stills/sheet.png` | character sheet for the Ingredients IC-LoRA; `none` to switch off |
| `{@v1.scene}` in any text     | v1's `scene` (any field: `prompt`, `lyrics`, your own fields) |

Quote values that start with `@` in YAML. Shots may refer forwards as well as back; clipgen
renders them in an order that works, and tells you if two shots depend on each other.

### Text fields

You can add any field (`scene`, `action`, `outfit`, ...) and use it as `{name}`. Built in:

- `{lyrics}`: the lines sung in this shot, joined with ` / `
- `{sung}`: the same with timing in the clip, as in `At 0.4 s she sings "..."; at 3.4 s she sings "..."`
- `{id}`, `{part}`, `{start}`, `{end}`, `{duration}`

Use `{{` and `}}` for literal braces.

## 5. Render

```
python clipgen.py plan shots.yaml -v        # timing, lyrics, prompts, references, problems
python clipgen.py render shots.yaml --dry-run   # what goes into which node, nothing sent
python clipgen.py render shots.yaml          # render what's missing, then join
python clipgen.py render shots.yaml --only chorus1 chorus2
python clipgen.py join shots.yaml --preview  # animatic: stills (or grey) for shots not rendered yet
```

- Each clip is stored under `.clipgen/clips/` by a hash of everything that went into it: the
  prompt, image, audio slice, seed, frame count and workflow. Running again renders only what
  changed, plus the shots that continue from a changed shot. Old takes stay, so switching a
  seed back brings the old take back without a new render.
- If a shot fails, the rest go on, and you get a preview with stills in the gaps.
- The join cuts each clip to its exact frame range (round(start × fps) to round(end × fps)),
  so the cuts never drift from the song. It then puts the song under it, normalized to
  `loudness` LUFS (`null` keeps your master as it is), and writes an `.srt` of the lyrics next
  to it. A `--preview` cut also shows the shot ids in the `.srt`.

## Storyboard and image ancestry

```
python clipgen.py board shots.yaml --comfy ~/ComfyUI      # then open http://127.0.0.1:8765/
```

(or put `dir: ~/ComfyUI` under `comfy:` in the shots file.)

- **Strip at the top:** your shots in song order, each showing its start frame (or its clip once
  rendered), the sung line, and badges for candidates (blue), a rendered clip (▶) and problems (!).
- **Gallery:** everything in ComfyUI's `output/` and `input/`, your `stills/`, and clipgen's
  clips and frames, newest first. Search covers prompts, file names and your notes. *Family of
  selected* shows only the ancestors and descendants of the selected image.
- **Ancestry:** for each image, the board reads the workflow ComfyUI stored in the PNG. Every
  Load Image in it is matched by file *content* to the image it loaded, so an output you dragged
  into a Load Image (which ComfyUI copies into `input/`) still links back to the original. The
  inspector draws the chain, for example face sheet + 2512 frame → 2511 edit → fix → still →
  clip, along with the prompt, seed, models, LoRAs and steps of each step. A load whose file is
  gone appears as a dashed box.
- **Choosing frames:** drag images onto a shot to collect candidates. Click the shot to compare
  them, then press *Use*. The image is copied to that shot's `image:` path (for example
  `stills/v2.png`), and the old still is moved to `stills/.old/` with a time and a random suffix.
  Because the copy has the same content, it keeps its ancestry. Shots whose start frame is a
  reference (`@prev.last`) or a `reuse:` can't take a still until you change `image:` in the
  shot list.
- **Rendering from the board:** click a shot and press *Render clip*. This shows up when
  everything the shot needs is known: a prompt, a start frame that exists, and any vocals it
  needs. If the shot starts from another shot's frame (`@prev.last`, `@v1.at:1.5`) that isn't
  rendered yet, the board renders that one first and tells you so. Otherwise it says what's
  missing. Jobs run one at a time through the same ComfyUI as `clipgen.py render`. The header
  shows the running job with *Cancel* (which also interrupts ComfyUI), and the shot shows a
  live log. *Join* builds the cut from what's rendered (shots that aren't are shown as stills)
  and links the result. For a different take, change the shot's `seed:` in the shot list; the
  board notices and the shot becomes renderable again, and the old take stays cached.
- **Live preview:** while a shot renders, its card and its job panel show the sampler's
  preview image and a step bar, the same preview the KSampler shows in ComfyUI. clipgen
  follows ComfyUI's websocket for this and asks for previews per job (`preview_method`).
  The method comes from `comfy: preview:` in the shot list: `auto` (the default),
  `latent2rgb` (fast and rough), `taesd` (better, if the decoder for that model is
  installed) or `none`. If no preview appears, start ComfyUI with `--preview-method auto`.
  ComfyUI on its own previews only the first frame of a video, which in an image-to-video
  workflow is your start image, so it barely changes. With ComfyUI-VideoHelperSuite installed,
  clipgen asks it for animated previews: it then sends every frame, and the board plays them
  as a loop.
  `clipgen.py render` doesn't request previews, but shows the sampler step next to the time.
- **Editing shots:** the shot panel has a form for its start (`at:`), workflow, start frame,
  scene, prompt, negative, seed, `like:` and `reuse:`. Empty fields inherit (the inherited
  value is shown greyed out). *Save* writes the shot list with your comments and layout intact,
  but only if the result still plans: a broken reference or a line that doesn't exist is
  refused with the reason. Each save leaves a backup in `.clipgen/yaml_backups/`. If the file
  changed on disk meanwhile (you edited it in an editor), the save is refused, so nothing is
  overwritten. *Add shot after* splits a shot in half, and *Delete shot* removes one. Editing needs
  `pip install ruamel.yaml`.
- **Takes:** every clip ever rendered stays in `.clipgen/clips/` with a `.json` record of how it was
  made: prompt, seed, start frame, and the shot's own entry in the shot list. The shot panel
  lists them; *Restore* puts that take's entry back into the shot list, so its clip is in use
  again without rendering. Clips rendered before this version have no record and can't be
  restored this way.
- **Restarts:** jobs and their logs survive a restart of the board. Jobs that ComfyUI was still
  running are listed in `.clipgen/pending.json`. The board (every 15 s) and `clipgen.py render`
  collect them when they finish, instead of rendering them again.
- **Sound in previews:** clips are rendered without audio (the song goes under the final cut),
  so the board plays each clip with the song muxed in, lined up with the clip's frames,
  including the lead-in. These preview copies are cached in `.clipgen/preview/`; the clips
  themselves stay silent.
- Stars, notes and candidates are kept in `.clipgen/board.json`. The board rescans every few
  seconds, so new ComfyUI outputs appear on their own. It listens on 127.0.0.1 only.
- Ancestry needs PNGs saved with metadata (ComfyUI's default). JPEG/WebP files are shown but
  have no ancestry.

## A starting point for 16 GB

- **Singing shots:** an LTX-2.3 audio-to-video workflow (image + audio), using the distilled
  model in fp8 or GGUF and a quantized Gemma text encoder. Use 960×544 or 768×448, and keep
  shots at 8 s or under. Some people report better singing lip sync from 2.3 than from 2.5.
  Settings: `fps: 24`, `frames: 8n+1`, `audio: vocals`.
- **B-roll:** Wan 2.2 TI2V-5B (24 fps, `frames: 4n+1`) fits easily. The 14B image-to-video
  fp8 models (16 fps) work with ComfyUI's offloading if you have plenty of system RAM.
- **Wan 2.2 S2V-14B** is an alternative for singing shots (16 fps, Apache 2.0). Its template
  extends in chunks of 77 frames, so keep `max_seconds` under 4.8 for a single chunk.
  This hasn't been tested with clipgen.
- Keep her identity text the same in every prompt and give her a clear first frame. Show her
  mouth unobstructed in sung shots.

## Credits for a Claudia video

From claudia.gallery/use: release under your own name, credit "Claudia is an open character
by anabology (claudia.gallery)", label what was AI-made, and name the tools you used
(for example the models above, ComfyUI and clipgen).

## License

clipgen is free software: you can redistribute it and/or modify it under the terms of the GNU
General Public License as published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version. See [LICENSE](LICENSE).
