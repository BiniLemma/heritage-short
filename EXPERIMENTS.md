# EXPERIMENTS.md — Jack in the Yard

Each entry is **hypothesis → change → result → decision**. Numbers come from `runs.jsonl` (stage names in brackets) or from measurements described in `FAILURES.md`. Where a result depends on looking or listening, it says so.

---

## E1: How fast does the Amharic TTS voice speak?
**Hypothesis:** narration runs at about 2 words per second (the brief's rule of thumb), so 150–180 words fit in 75–90 s.
**Change:** instead of estimating, generated every line with the real voice (`gemini-3.8-flash-tts`, voice Kore) and measured each one against its shot (`tts_timing`, 11 calls, median 5.0 s latency).
**Result:** the voice speaks about **1.67 words/s**, not 2. 151 words gave **90.4 s of speech for 75 s of shots**, and 7 of 9 lines were longer than their shot. The worst was s09 (14.1 s in an 8 s shot), because "1996" is read aloud as four long Amharic words.
**Decision:** cut the narration from 151 to 106 words (invented lines first, then the spoken year), and let narration length set each shot's duration (`fit_durations.py`: narration + 0.5 s). Rule learned: measure the voice in your own language before writing the storyboard.

## E2: Which Gemini text model is usable on the free tier right now?
**Hypothesis:** the newest model (`gemini-3.8-flash`) is the best choice for writing the storyboard.
**Change:** sent the same short request to several models and logged each (`smoke_text`, `latency_probe`).
**Result:**

| Model | Result |
|---|---|
| gemini-3.8-flash | mostly 503 "high demand"; when it answered, 83–134 s (median 132 s) |
| gemini-3.7-flash | 504 after 88 s |
| gemini-3.5-flash | 1.6–2.0 s at first; an hour later 503s and one 476 s answer |
| gemini-3.5-flash-lite | 0.7–4.9 s |
| gemini-2.5-flash / -lite | 404: listed but retired |

**Decision:** a fallback chain (3.8-flash → 3.5-flash → 3.5-flash-lite) with a 60 s timeout, logging the model that actually answered. Free-tier availability changes by the hour, so the pipeline must not depend on one model.

## E3: Is the timeout causing the slow text calls?
**Hypothesis:** a short client timeout makes calls fail, and removing it would make them succeed.
**Change:** the same call on `gemini-3.5-flash` with a 30 s timeout and with none.
**Result:** with a 30 s timeout the server returns `504 DEADLINE_EXCEEDED` (the SDK sends the timeout as a server deadline). Without it the call was just as slow. The timeout was not the cause; the service was slow either way.
**Decision:** keep short timeouts (60 s pipeline, 30 s smoke test) so the chain moves to the next model quickly instead of waiting.

## E4: Does Cloudflare FLUX honour a fixed seed?
**Hypothesis:** sending the storyboard's seed makes each keyframe reproducible.
**Change:** `flux-1-schnell` rejects a `seed` field (400). Tested `flux-2-klein-4b`, which accepts one: generated seed 42 twice and seed 43 once.
**Result:** mean pixel difference was **56.1/255 between the two seed-42 images** against 76.2/255 between seed 42 and 43, so the same seed does **not** give the same image. Of the text-to-image models on the account, only two Leonardo models declare a seed.
**Decision:** keep FLUX schnell (Apache 2.0) and make the **cache** the source of reproducibility: each keyframe is generated once and reused unless its prompt changes. The storyboard seed is kept as a label, and every keyframe's metadata records `seed_sent: false`. This also means the "keep the seed fixed" advice could not be followed for images. Only the prompt can be controlled.

## E5: Does a shorter TTS instruction stop the model reading it aloud?
**Hypothesis:** the long v1 instruction ("Read aloud in the voice of a warm, calm, unhurried storyteller") was being spoken because it looked like part of the text. A short v2 prefix, `Say in a warm, calm, unhurried voice:` with the Amharic on its own line, will stop the leak.
**Change:** v1 → v2 template, same voice (Kore), same text, shots s02 and s06 only (`--only`), 2 TTS requests.
**Result:** **no.** Both still began with a spoken English preamble, a pause, then the Amharic. Lengths fell (s02 17.7 → 13.5 s, s06 16.5 → 11.7 s) but the preamble was still there (confirmed with `silencedetect` and by ear). The leaked lines were easy to find automatically: 0.385 and 0.376 s per character against about 0.237 for the other lines (1.6×).
**Decision:** stop spending the 10-a-day quota on prompt variations and trim the preamble instead (E6). Keep the s/char check in `narration.py` to flag any future leak.

## E6: Where to cut the leaked preamble?
**Hypothesis:** cutting at the end of the first pause (found with `silencedetect`) removes the English and keeps all the Amharic.
**Change:** first cut s02 at 3.2 s, then at the start of the Amharic. Cut s06 the same way.
**Result:** a 3.2 s cut on s02 still kept the last fraction of the English and the pause. The final cut removes about 5.0 s from s02 (14.9 → 9.9 s) and 3.3 s from s06 (13.7 → 10.4 s), and both start on the Amharic. [CHECK by ear that no English and no Amharic syllable is cut.]
**Decision:** use the trimmed copies (`s02_trimmed.wav`, `s06_trimmed.wav`). `narration.py` picks a trimmed copy when it exists. Limitation: the cut point is not yet stored in `storyboard.json`, so it is not regenerated automatically.

## E7: Should the pipeline retry quota errors?
**Hypothesis:** retrying every 429 with backoff eventually succeeds.
**Change:** split 429s by the quota they name: per-minute (3/min) vs per-day (10/day).
**Result:** a per-minute 429 asked for a 23 s wait; waiting exactly that long and retrying **succeeded**. A per-day 429 asked for ~9 hours, so retrying it only wastes attempts.
**Decision:** `is_transient()` retries per-minute 429s after the server's `retryDelay`, and never retries per-day 429s or any 429 asking for more than 60 s. The budget is counted from `runs.jsonl` since midnight Pacific time, Google's quota day.

## E8: The owner appeared as a woman in s09: does stating the gender fix it?
**Hypothesis:** the owner's description wasn't reaching the s09 prompt, so the model guessed.
**Change:** added the owner character ("a young Ethiopian man in his twenties…") to s09's `characters_in_shot`, so `keyframes.py` puts his description in the prompt.
**Result:** the next s09 image showed a young man. **Correction to an earlier note:** the seed was **not** held fixed. FLUX schnell takes no seed (E4, `seed_sent: false` in the log), so each regeneration is a new random image, and the change cannot be attributed to the prompt alone.
**Decision:** state gender and age in every character description, never rely on neutral words like "owner". The fair test (same seed, one change) needs a model that honours seeds.

## E9: s09: does spelling out the layout put Dad in the right place?
**Problem:** in the man-version of s09, Dad stood in the right foreground with his head cut off by the frame, in a uniform-like outfit, not washing the car.
**Hypothesis:** the prompt didn't say where each person stands, so the model chose its own layout.
**Change:** rewrote s09 as a layered layout: foreground centre, me crouching beside Jack; background right, Dad washing the white Corolla with a sponge, smiling, "his whole body and face visible"; camera "wide shot, eye level, static". s09 was regenerated 7 times between 13:50 and 14:07 EAT (`keyframe`, 2.8–4.3 s each).
**Result:** [CHECK s09.png and fill in: is Dad in the background, washing the car, face visible? How many of the 7 attempts were usable?]
**Decision:** [e.g. kept attempt N]. Positional words (foreground/background, left/right) work better than describing people in one list.

## E10: Does repeating the character description in every prompt keep Jack consistent?
**Hypothesis:** putting the style block and Jack's full description ("mostly white coat with a faint cream tint, upright ears…") at the start of every prompt keeps him the same dog across 9 shots, even without seeds or a reference image.
**Change:** `keyframes.py` prepends the style block and the descriptions of the characters in each shot. No reference image is sent (`reference_sent: null`): the Cloudflare FLUX endpoint used takes text only.
**Result:** [CHECK all 9 keyframes: in how many is Jack white/cream with upright ears?] One clear failure was seen: an s09 version showed a tan, Akita-like dog with a dark muzzle despite the description.
**Decision:** [e.g. "good enough for 8/9; s0X regenerated"]. Without seed or reference control, text alone gives *similar*, not identical, characters. A reference-image model or a LoRA would be the next step.

## E11: How long a Wan 2.2 clip fits on a free Kaggle T4?
**Hypothesis:** with the memory savers on (DiT in fp16, T5 on the CPU, offload before VAE decode), a 5 s clip (121 frames) at 832×480 fits in a T4's 14.56 GiB.
**Change:** 121 frames → 49 frames (~2 s), everything else the same (30 steps, fp16, shots s07, s01, s08).
**Result (`video` stage):**

| Frames | Result | Peak VRAM | Time per clip |
|---|---|---|---|
| 121 (5.0 s) | out of memory on all 3 shots, at the first sampling step | 15.3–15.4 GB | failed after ~250 s |
| 49 (2.0 s) | all 3 succeeded | 14.5–14.7 GB | 686–695 s (~11.5 min), GPU ~690 s |

Model load took 213–232 s on top.
**Decision:** use 2 s Wan clips for the 3 most important shots and Ken Burns moves on the stills for the rest. Memory grows with frames × resolution, so on 16 GB clip length decides whether video is possible at all. At ~11.5 GPU-minutes per 2 s, animating all 9 shots would cost ~1.7 GPU-hours plus queue time (the session first queued at position 801).

## E12: Choosing the score from 3 ACE-Step candidates
**Hypothesis:** a quiet, slow candidate without a strong melody will leave the most room for the Amharic narration.
**Change:** generated 3 instrumental candidates (90 s each) with the same caption ("gentle, warm acoustic instrumental with plucked krar-like strings and soft piano…"), 72 bpm, D major, different seeds ([seeds from runs_music.jsonl]). Listened to each at low volume under the narration.
**Result:** chose **candidate_1**: soft and warm, no drums, and the voice stays clear over it. candidate_2's melody was too low to hear; candidate_3 was too energetic for the mood and competed with the voice.
**Decision:** candidate_1 is the score; it is ducked under the narration in assembly.


## Test 2: near-final cut, 26 Nov, ~20:45

**Who:** Abrham, Tekleab, Nati (sent the vertical 9:16 version on [WhatsApp])
**What they said:**
- A weird sound at 0:08–0:09 and again at 0:43–0:44.
- The Amharic pronunciation was wrong at 0:48–0:50 ([እያለቀሰ] and [ወደ_እኔ]).


**What I found:** both sounds are exactly where s02 and s06 begin, the only two lines whose
leaked English preamble I had cut by hand. 0:48–0:50 is ~5 s into s06.

**What changed because of it:**
- Trim points for s02 and s06 moved into storyboard.json (narration_trim_start_s) and applied by
  the pipeline with a 30 ms fade-in, replacing the hand-cut files. [result: sound gone?]
- s06: "[እያለቀሰ] and [ወደ_እኔ]" → "[እያለቀሰ] and [ወደ_እኔ]" [regenerated].

**Compared with test 1:** the glitch at the end of every line (test 1) is gone; what remained was
only at the two hand-edited lines, which shows that hand edits outside the pipeline caused it.




<!-- ## E: TTS prompt format: does a shorter instruction stop the model reading it aloud?
**Hypothesis:** a short "Say in a … voice:" prefix with the text on its own line will stop the instruction leaking into the audio.
**Change:** old template → new template, same voice (Kore), same text, shots s02 and s06 only.
**Result:** No. Both lines still began with a spoken preamble, then a pause, then the Amharic. Lengths: s02 17.7 s → 13.5 s, s06 16.5 s → 11.7 s (v1 → v2 template); speech, a pause, then the line in both (ffmpeg `silencedetect`). The preamble was cut with FFmpeg (`-ss 3.3`) into `s02_trimmed.wav` (10.2 s) and `s06_trimmed.wav` (10.7 s); each still opens with a ~1.3–1.5 s pause. Cost: 2 TTS requests.

## E: Owner appeared as a woman in s09: does an explicit gender in the character description fix it?
**Hypothesis:** the model guessed the gender because the owner's description / s09 prompt didn't state it.
**Change (try 1):** added "a young Ethiopian man…" to the owner character and "owner" to s09's characters_in_shot. Same seed (50909).
**Result:** fixed on the first try. s09 now shows a young man. Everything else in the frame (dog, yard, light) stayed almost the same, because the seed was fixed.
**Conclusion:** the owner's description was never reaching the s09 prompt, so the model guessed. Neutral words like "owner" don't carry gender; the description must state it.

## E: Choosing the score from 3 ACE-Step candidates
**Hypothesis:** a quiet, slow candidate without a strong melody will leave the most room for the Amharic narration.
**Change:** generated 3 instrumental candidates with the same caption, bpm and key, different seeds ([seed 1], [seed 2], [seed 3]). Listened to each at low volume under the narration.
**Result:** chose candidate_1 because it's soft and warm, no drums, the voice stays clear over it.
candidate_2: melody too low, not hearable.
candidate_3: mood too energetic for a happy reunion and it competed with the voice. -->
