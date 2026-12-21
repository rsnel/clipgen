# Tutorial: from a song to a cast of reference images

This walks you from two things you have, **the song as a wav file and its lyrics**, to a
storyboard full of reference images: Claudia in the looks you want her to wear, the other
musicians, their instruments and the objects and places that appear in the clip. Those
references then become start frames and character sheets, which keep everyone looking the same
from the first shot to the last.

After two commands to start (step 1), everything happens in the clipgen board, in the
browser: no editing of `shots.yaml` by hand. Images are made with Qwen-Image 2512 (new images) and
Qwen-Image-Edit 2511 (changes or combines up to three images) running in your ComfyUI. Install
clipgen first as described in the README (venv, `pip install -r requirements.txt`).

```
song.wav + lyrics.txt
   │  1. stems, board, lyrics, beats, cuts
   ▼
shots.yaml with timed shots
   │  2. download Claudia's kit
   │  3. write the cast down as text (vars:)
   │  4. Claudia's looks          (Edit 2511, from her face sheet)
   │  5. musicians                 (2512, then Edit 2511 for turnarounds)
   │  6. instruments and objects   (2512, plain background)
   │  7. places                    (2512, no people)
   │  8. character sheets          (Edit 2511, combining the above)
   ▼
stills/ref/... and stills/sheets/...
   │  9. start frames per shot, ref_sheet: per scene
   ▼
render, check, credit
```

---

## 1. Start the project from the wav files and the lyrics

Put the song in a new folder, for example `~/clips/stargazer/song.wav`, and the lyrics as plain
text next to it (`lyrics.txt`; copy them from Suno, the `[Verse]` and `[Chorus]` labels may
stay in).

**The vocal stem.** Lip sync works on the lead vocals alone. If Suno gave you stems, use its
vocal wav. Otherwise split it off:

```
cd ~/clips/stargazer
python ~/clipgen/clipgen.py stems song.wav          # -> stems/htdemucs/song/vocals.wav
```

**Start the board:**

```
python ~/clipgen/clipgen.py board shots.yaml --song song.wav \
       --vocals stems/htdemucs/song/vocals.wav --comfy ~/ComfyUI
```

and open http://127.0.0.1:8765/. The first run creates `shots.yaml` and an empty `song.lrc`.

1. **Lyrics:** in the timeline, *Edit text*, *Import* `lyrics.txt`, *Apply*. Press Space to
   play and **hold Space while each line is sung**. Suno sometimes sings a line twice where the
   text has it once: press `R` right after tapping it to add the copy. *Save lyrics*.
2. **Beats:** *Detect*, check the bar lines against the waveform, *Save grid*.
3. **Cuts:** play the song and press `C` where a new shot should start; drag cuts to adjust.
   They snap to beats, bars and lyric lines.

Don't write prompts yet. First decide **who and what** appears in the clip. That list is the
rest of this tutorial.

---

## 2. Get Claudia's kit

Claudia is an open character by anabology: you may use her in your own clip without asking,
as long as you keep her canon. Read https://claudia.gallery/claudia/ and
https://claudia.gallery/use once. What matters here:

- **Canon:** glossy black blunt bob to the jaw with heavy straight bangs, **one** clay-orange
  (#D97757) streak on her right side, a small flat clay-orange eight-pointed star clip on her
  left above the ear, pale skin, light freckles, calm blue-grey eyes, a grown woman in her late
  twenties. A thin headset mic at the cheek in most looks, not in every one.
- **Style:** photographic, never illustrated: film stills, grain, cinematic light.
- **Never:** a second streak or other orange on her, logos or text on clothes, an influencer
  smile, anything that reads under-age or sexualised, the word "young" in a prompt, designer or
  celebrity names (describe the piece instead), lettering or UI that you didn't ask for.

Download the two reference sheets of her kit into the project: click **Cast & defaults** in
the board's header, and under *Add an image from a web address* fill in

| Address | Save as |
|---|---|
| `https://claudia.gallery/kit/claudia-face-sheet.png` | `ref/claudia/face-sheet` |
| `https://claudia.gallery/kit/claudia-reference-sheet.png` | `ref/claudia/full-length-sheet` |

and *Download into stills/* for each. Both appear in the gallery (everything under `stills/`
does). Star them (☆ in the inspector) so the *★ Starred* filter finds them later.

---

## 3. Write the cast down as text

Each person and important object gets **one fixed description**, written once and reused in every
prompt. That is half of the consistency; the reference images are the other half. Test each
one: would two strangers draw the same thing from it?

Open **Cast & defaults** and, under *Variables*, use *Add variable* for each: a name (letters,
digits, `_`) and its text. Copy Claudia's identity text from her page; the full form is for
close and medium shots, the short form for full-length and wide shots. *Save* writes them to
`vars:` in `shots.yaml`. The example clip's variables, shown the way they end up there:

```yaml
vars:
  identity: >-
    a 28-year-old Caucasian American woman with a grown-up angular face, pale skin and light
    freckles, a glossy black blunt bob with heavy straight bangs, one clay-orange streak, and a
    small clay-orange eight-pointed star clip
  identity_short: >-
    a Caucasian American woman in her late twenties with pale skin and a glossy black blunt bob
    with one clay-orange streak
  style: photographic film still, cinematic lighting, fine film grain

  # her looks, one per part of the song (wardrobe text from her page, or your own)
  look_verse: >-
    a charcoal wool overcoat over a plain cream turtleneck, dark straight trousers, black ankle
    boots, thin headset mic at the cheek
  look_chorus: >-
    a plain white sleeveless jumpsuit with clay piping at the seams, thin headset mic at the cheek

  # the band: invented people, not real musicians
  drummer: >-
    a broad-shouldered man in his forties with a shaved head, a short grey beard and rectangular
    steel glasses, plain olive work shirt with rolled sleeves
  bassist: >-
    a tall woman in her thirties with dark brown skin and short natural hair, plain black
    t-shirt, silver hoop earrings

  # instruments and objects, described without brand names
  drumkit: >-
    a compact four-piece drum kit with matte black shells, one ride and one hi-hat cymbal
  bass: >-
    a four-string electric bass guitar with a natural ash body and a dark rosewood neck
  radio: >-
    a battered 1970s portable shortwave radio in grey metal with a long telescopic antenna

  # places
  rooftop: a flat gravel rooftop at night, water tanks, a low parapet, city lights far below
```

Rules of thumb:

- **Describe what is seen**, not who it is: no names of real people, brands, models or
  designers. "four-string electric bass with a natural ash body" works; a brand name gives you
  a logo you didn't want (and isn't allowed on Claudia's clothes).
- **Keep colours honest.** Clay is Claudia's only accent colour, so give the band and the props
  other colours, and don't put orange on her outfit beyond her streak and clip.
- **One look per stretch of song.** Changing clothes every shot breaks continuity; two or three
  looks (verse, chorus, bridge) is plenty.
- **People you invent need no permission; real people are out.** Don't describe a real
  musician, not even "looks like".

Every prompt can use them as `{name}`: the shot prompts, and the *Make an image* form, which
lists them as buttons that insert `{name}` where the cursor is (hover one to see its text).
Change a look once in *Cast & defaults* and every prompt that uses it follows. Renaming or
removing a variable that a prompt still uses is refused, so nothing breaks silently.

---

## 4. Claudia's looks (Qwen-Image-Edit 2511)

Start every Claudia image **from her face sheet**, so the model copies her face instead of
inventing one. In the board: *Make an image* > **Edit**.

1. Drag `claudia-face-sheet.png` into the first slot. For full-length looks, drag
   `claudia-reference-sheet.png` into the second slot as well.
2. Size: **3:4 · 880×1184** for a standing figure. (Edit mode has its own sizes, around one
   megapixel, which suits Qwen-Image-Edit 2511; *Same shape as image 1* keeps the shape of the
   image in the first slot.)
3. Prompt (one per look):

   ```
   Full-length photograph of the woman from image 1, standing straight, facing the camera,
   arms relaxed, on a plain light-grey studio background. Keep her face, her black blunt bob
   with heavy bangs, the single clay-orange streak and the small star clip exactly as in
   image 1. She wears {look_chorus}. Soft even studio light, {style}. No text, no logo.
   ```

4. Count **4**, *Run*. Pick the best, star it, write in its note what is good and what is off.
5. **Fix, don't reroll.** If one detail is wrong, *Edit this image* on the best result with a
   short instruction: `Make the streak on her right side only, remove the second streak.` or
   `Remove the logo from the jumpsuit.` Small edits keep the rest.
6. **Turnaround.** With the chosen look in slot 1:

   ```
   Character turnaround of the woman from image 1 on a plain light-grey background: front view,
   three-quarter view and back view side by side, same clothes, same hair, full length,
   evenly lit. No text.
   ```

   at **16:9 · 1344×768**. The back view shows where the streak and clip sit, which shots from
   behind need.

Check every result against the canon list in step 2 before you keep it: one streak, on her
right; star clip on her left; no extra orange; a grown-up face; no lettering.

When you are happy, give each keeper a clear name: select it, and under **Keep in stills/**
type `ref/looks/claudia_chorus_front` (or `ref/looks/claudia_chorus_turnaround`) and *Save*.
That copies it to `stills/ref/looks/…png`; the ancestry keeps the link to where it came from.
(Images the board made live in `images/` under generated names; named keepers are much easier
to find, and to read in the shot list six weeks from now.)

---

## 5. The other musicians (2512, then 2511)

Invented people have no face sheet yet, so make one.

1. *Make an image* > **Generate**, size **1:1** (1328×1328), count 4:

   ```
   Head-and-shoulders portrait of {drummer}, looking straight into the camera, neutral
   expression, plain light-grey background, soft even studio light, {style}. No text.
   ```

2. Choose the face you want for the whole clip and star it. This is now *his* face sheet:
   *Keep in stills/* as `ref/band/drummer_face`.
3. Full length and turnaround with **Edit**, his face in slot 1, exactly as for Claudia:

   ```
   Full-length photograph of the man from image 1, standing, facing the camera, on a plain
   light-grey background. Same face, same beard and glasses as image 1. He wears an olive work
   shirt with rolled sleeves, dark jeans and brown boots. {style}. No text.
   ```

4. **With the instrument** (after step 6, when you have it): face in slot 1, instrument in
   slot 2:

   ```
   The man from image 1 sitting behind the drum kit from image 2, sticks in hand, three-quarter
   view, plain light-grey background. Same face as image 1, same kit as image 2. {style}.
   ```

Repeat for every musician. Two or three people besides Claudia is the practical maximum: every
extra face is one more thing that can drift between shots.

---

## 6. Instruments and objects (2512)

Objects are easiest as clean "product shots": the model sees the whole thing, front-on, with
nothing in front of it.

```
Studio product photograph of {bass}, whole instrument visible, lying flat on a plain
light-grey background, seen from straight above, soft even light, {style}. No text, no logo.
```

- Size 16:9 for long things (guitars, keyboards), 1:1 for compact ones (a radio, a mic).
- Make a second view when the object turns in the clip (`seen from the side`, `three-quarter
  view`).
- Props that Claudia holds or wears: make them alone first, then combine them with her in
  **Edit** (her look in slot 1, the object in slot 2):

  ```
  The woman from image 1 holding the radio from image 2 against her chest with both hands,
  same face and hair as image 1, same radio as image 2, plain light-grey background. {style}.
  ```

Keep the keepers as `ref/props/<name>` (*Keep in stills/*).

---

## 7. Places (2512)

Make each location **empty** first, at the video's aspect ratio (16:9):

```
Wide establishing shot of {rooftop}, no people, {style}, cinematic night light from the city
below. No text, no signs.
```

An empty place can be reused as the background for many shots, and Edit 2511 puts people into
it later (step 9). Keep them as `ref/places/<name>`.

---

## 8. Character sheets for LTX (Edit 2511)

A **character sheet** is one image that shows everything a scene needs: Claudia in that scene's
look, the people and the props, on a plain background. clipgen gives it to LTX-2.3 through the
Ingredients IC-LoRA (`ref_sheet:`; see the README for the LoRA download), which keeps faces,
clothes and objects the same across the clip.

What makes a good sheet:

- **16:9** (in Edit mode 1344×768). The sheet is fitted to the video frame; the same aspect ratio means no
  black bars eat into it.
- **A plain, light background**, every item separate, nothing overlapping.
- **Claudia large**: her face takes the most room, at least one full-length view of the look.
- **Only what the scene needs.** A sheet with five people and ten props makes each of them small.
- **No labels or text.** The template sheets have none, and Claudia's canon forbids lettering
  you didn't ask for.

Edit 2511 takes three images at a time, so build a sheet in two passes:

1. **Pass 1:** slot 1 Claudia's chorus turnaround, slot 2 the drummer with his kit, slot 3 the
   bassist with her bass. Size 16:9:

   ```
   Reference sheet on a plain light-grey background, three separate panels side by side, no
   text: left, the woman from image 1 in a front view and a back view, full length; middle,
   the man from image 2 seated behind his drum kit; right, the woman from image 3 standing
   with her bass. Everyone at the same scale, same faces and clothes as in the images, evenly
   lit. {style}.
   ```

2. **Pass 2:** slot 1 the result, slot 2 Claudia's face sheet (to sharpen her face), slot 3 a
   prop if the scene has one:

   ```
   Keep the reference sheet from image 1 exactly as it is, make the face of the woman on the
   left match image 2 precisely, and add the radio from image 3 in the free space at the
   bottom right. No text.
   ```

3. Check it like the looks in step 4, and keep it as `sheets/chorus`.

Make one sheet per look (or per scene): `stills/sheets/verse.png`, `stills/sheets/chorus.png`, …

Then give the sheets to the shots, all in the board:

1. Select the verse sheet, pick any shot in the shot menu below it, and choose
   **… for all shots**. That makes it the default (it shows in *Cast & defaults* as
   *Character sheet*).
2. In *Cast & defaults*, set the default **Prompt** to
   `{identity}, wearing {look_verse}. {scene} {sung} {style}` and *Save*.
3. For the first chorus shot: select the chorus sheet, pick that shot and choose
   **Use as character sheet**. In the shot's *Edit shot* form, set its *Prompt* to
   `{identity_short}, wearing {look_chorus}. {scene} {sung} {style}` and its *Scene*, *Save*.
4. For the next chorus shots, type that shot's id in *Like shot*: they take its sheet and
   prompt, and you only fill in their own *Scene*. A close-up can override *Prompt* with the
   full `{identity}`.

A shot's *Character sheet* field also takes a path (`stills/sheets/chorus.png`) or `none`.
What the board writes to `shots.yaml` for this:

```yaml
defaults:
  workflow: sing
  ref_sheet: stills/sheets/verse.png
  prompt: "{identity}, wearing {look_verse}. {scene} {sung} {style}"

shots:
  - id: v1
    scene: She walks along the parapet, the city behind her.
  - id: c1
    at: line 9 -0.2
    ref_sheet: stills/sheets/chorus.png
    prompt: "{identity_short}, wearing {look_chorus}. {scene} {sung} {style}"
    scene: She sings at the front of the rooftop while {drummer} plays {drumkit} behind her.
  - id: c2
    at: bar 33
    like: c1                       # same sheet as c1
    prompt: "{identity}, wearing {look_chorus}. {scene} {sung} {style}"   # close: full identity
    scene: Close on her face as she sings.
```

---

## 9. Start frames per shot

The sheet tells LTX who is who; the **start frame** sets the picture the shot opens on. Make
one per shot with *Make a still for this shot* in the shot's panel (it fills in the shot and
its `{scene}`), in **Edit** mode:

- slot 1: the place (`stills/ref/places/rooftop.png`)
- slot 2: Claudia in the look
- slot 3: a musician or a prop

```
Put the woman from image 2 into the scene of image 1, standing at the parapet in the middle
of the frame, three-quarter view, singing; the man from image 3 behind his drum kit on the
left, out of focus. Keep both faces and clothes as in their images, keep the lighting of
image 1. {style}. No text.
```

Results become candidates of the shot; *Start* on the best one (or dragging any gallery image
onto the shot's *Start frame*) makes it the shot's start frame
(`stills/<shot>.png`). For a shot that should flow on from the previous one, leave the start
frame out and write `continue: "@prev"` instead (see the README).

Use the full `{identity}` in close and medium shots and `{identity_short}` in wide ones: change
it in the shot's *Prompt* field.

---

## 10. Render, check, keep going

- Render one shot of each look first. If her face drifts, the sheet is usually too busy (make
  her bigger) or the start frame disagrees with it (make the start frame from the sheet's
  looks, not from scratch).
- If a prop or musician morphs, give it a clearer view on the sheet, or leave it off the sheet
  of scenes where it is small anyway.
- Lower the sheet's grip for a shot with `set: {IN_REF_STRENGTH: 0.7}` if motion gets stiff.
- Write what worked in the notes of the images and takes; the board keeps every take, and
  *Restore* brings an older one back.

## 11. Credit and disclosure

From claudia.gallery/use, for a music video:

- Release it under **your own name**; don't put "feat. Claudia" in the artist field, and don't
  present it as an official Claudia or anabology release.
- Put **"Claudia is an open character by anabology (claudia.gallery)"** in the description
  and on the cover.
- **Say what was generated**, and with which tools (for example Suno for the music, Qwen-Image
  and LTX-2.3 for the images and video). Check each tool's terms for commercial release.
- Leave out third-party material from her films, real public figures and other people's
  brands and marks.

## Where it all ends up

You never have to open these files, but this is what the board wrote:

```
song.wav  song.lrc  lyrics.txt  shots.yaml
stems/htdemucs/song/vocals.wav
stills/
  ref/claudia/   claudia-face-sheet.png  claudia-reference-sheet.png
  ref/looks/     claudia_verse_front.png  claudia_chorus_turnaround.png ...
  ref/band/      drummer_face.png  drummer_kit.png  bassist_face.png ...
  ref/props/     bass_top.png  radio_front.png ...
  ref/places/    rooftop.png ...
  sheets/        verse.png  chorus.png
  v1.png  c1.png ...            start frames, one per shot
images/                         everything the board made (with its ancestry)
```
