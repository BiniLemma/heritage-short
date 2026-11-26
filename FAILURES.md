# FAILURES.md — Jack in the Yard

Every failure hit while building the pipeline, in the order it happened. Each entry has three parts: **what broke**, **what I tried**, and **what fixed it**. Evidence (error messages, latencies) is in `runs.jsonl`.

Status: **Fixed**, **Partly fixed** (worked around, something still to check), **Closed (worked around)** (a decision taken instead of a fix) or **Open** (needs a decision).

| # | Failure | Status |
|---|---|---|
| 1 | [Model names logged as `***`](#1-model-names-logged-as-) | Fixed |
| 2 | [Gemini TTS rejected the speech settings (400)](#2-gemini-tts-rejected-the-speech-settings-400) | Fixed |
| 3 | [Cloudflare FLUX ignores or rejects seeds](#3-cloudflare-flux-ignores-or-rejects-seeds) | Closed (worked around) |
| 4 | [Hidden SDK retries made a call take 134 s](#4-hidden-sdk-retries-made-a-call-take-134-s) | Fixed |
| 5 | [Gemini text overloaded across models](#5-gemini-text-overloaded-across-models) | Fixed |
| 6 | [Retired models still listed](#6-retired-models-still-listed) | Fixed |
| 7 | [Narration longer than the film](#7-narration-longer-than-the-film) | Partly fixed |
| 8 | [TTS daily quota used up](#8-tts-daily-quota-used-up) | Fixed |
| 9 | [Google's TTS quota count does not match its stated limit](#9-googles-tts-quota-count-does-not-match-its-stated-limit) | Open (handled) |
| 10 | [Minor tooling failures](#10-minor-tooling-failures) | Fixed |
| 11 | [TTS daily quota ran out before narration was made](#11-tts-daily-quota-ran-out-before-narration-was-made) | Fixed |
| 12 | [TTS spoke the style instruction aloud](#12-tts-spoke-the-style-instruction-aloud) | Partly fixed |
| 13 | [C2PA manifest played as noise at the end of every line](#13-c2pa-manifest-played-as-noise-at-the-end-of-every-line) | Fixed |
| F5 | [Kaggle GPU queue held up video generation](#f5-kaggle-gpu-queue-held-up-video-generation) | Closed (worked around) |
| F6 | [Wan 2.2 out of memory on a T4](#f6-wan-22-out-of-memory-on-a-t4) | Fixed |

---

## 1. Model names logged as `***`

*25 Nov 2026 · `pipeline/common.py`*

**What broke:** `redact()` treated every value in `.env` as a secret. `.env` also holds the model names (`GEMINI_TEXT_MODEL` etc.), so every `model` field in `runs.jsonl` would have been written as `***`, making the log useless for `COSTS.md` and `EXPERIMENTS.md`. Caught while writing the smoke test, before any real call was logged.

**What I tried:** Listed the `.env` variable names (not values) to see what else lives there.

**What fixed it:** Only variables whose *names* look secret (`KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `AUTH`, `ACCOUNT_ID`, …) are redacted. Model names are now logged as-is; a check of `runs.jsonl` found no secret values in it.

---

## 2. Gemini TTS rejected the speech settings (400)

*25 Nov 2026 · `pipeline/smoke_test.py`*

**What broke:** The TTS call failed with `400 INVALID_ARGUMENT: Unknown name "speechConfig" at 'generation_config'`.

**What I tried:**
1. Checked the installed SDK (`google-genai` 3.6.1): `speech_config` on `GenerateContentConfig` is correct, so the code was not the problem.
2. Looked up the model: `models.get("gemini-3.8-flash-tts")` returned `404 … for api version v1`.
3. Compared model lists: the TTS models (`gemini-3.8-flash-tts`, `gemini-3.1-flash-tts-preview`, …) appear **only** on API version `v1beta`. The SDK defaults to `v1`, where the text model's endpoint does not know about speech settings.

**What fixed it:** TTS uses a client created with `api_version="v1beta"` (`common.gemini_client(api_version="v1beta")`). The next run produced 3.7 s of Amharic audio.

---

## 3. Cloudflare FLUX ignores or rejects seeds

*25 Nov 2026 · `pipeline/smoke_test.py`*

**What broke:** `@cf/black-forest-labs/flux-1-schnell` returned `400: Additional or unevaluated properties '/seed' at '/' not allowed`. The storyboard gives every shot a seed so keyframes can be regenerated exactly; without one, they can't.

**What I tried:**
1. Fetched the model's input schema from Cloudflare: it accepts only `prompt` and `steps` (max 8).
2. Listed every text-to-image model on the account and checked each schema for `seed`: only `@cf/leonardo/phoenix-1.0` and `@cf/leonardo/lucid-origin` declare one.
3. Tested `@cf/black-forest-labs/flux-2-klein-4b` (multipart form) with `seed=42` twice and `seed=43` once. It accepts the seed but does not honour it: mean pixel difference was **56.1/255** between the two seed-42 images versus **76.2/255** between seeds 42 and 43, so the same seed does not give the same image.

**What fixed it:** worked around, not fixed. **Decision taken:** kept FLUX.1 schnell (Apache 2.0, as in `ETHICS.md`) and made the **cache** the source of reproducibility: each keyframe is generated once and reused until its prompt changes. The storyboard seed is kept as a label only, and the log records `seed_sent: false`. The Leonardo models that do take a seed were not used, because they are not Apache 2.0 (EXPERIMENTS.md E4).

**Status:** Closed (worked around).

---

## 4. Hidden SDK retries made a call take 134 s

*25 Nov 2026 · `pipeline/smoke_test.py`, `pipeline/common.py`*

**What broke:** The first text call took 134 s but `runs.jsonl` showed one attempt with no error, so the log was hiding what happened.

**What I tried:** A later traceback showed `tenacity` inside `google/genai/_api_client.py`: the SDK retries failed requests itself, **5 times by default**, silently. Found `HttpRetryOptions(attempts=…)` in the SDK types.

**What fixed it:** All Gemini clients are created through `common.gemini_client()`, which sets `retry_options=HttpRetryOptions(attempts=1)`. Retrying is now done only by `common.retry()`, and `common.logged_call()` writes one `runs.jsonl` line per attempt, failed or not. (The single-attempt calls were still slow; that was #5.)

---

## 5. Gemini text overloaded across models

*25 Nov 2026 · `pipeline/common.py`, `pipeline/smoke_test.py`*

**What broke:** `gemini-3.8-flash` returned `503 UNAVAILABLE: This model is currently experiencing high demand` on most attempts, and when it did answer, a one-word reply took 87–132 s.

**What I tried:**
1. Retrying 3 times with backoff: all 3 attempts got 503.
2. Lower thinking (`thinking_level="low"`): still 503, so the delay was the server, not the model thinking.
3. Other models (logged as stage `latency_probe`):

   | Model | Result |
   |---|---|
   | `gemini-3.8-flash` | 503, or 87–134 s |
   | `gemini-3.7-flash` | 504 `DEADLINE_EXCEEDED` after 88 s |
   | `gemini-3.5-flash` | 1.6 s and 2.0 s at first; an hour later 77 s (503), 504 at 30 s, then **476 s** for "OK" |
   | `gemini-3.5-flash-lite` | 4.9 s |
   | `gemini-2.5-flash`, `gemini-2.5-flash-lite` | 404 (see #6) |

4. A 90 s timeout: the slow call finished at 87 s, just under it, so it did not help.
5. A 30 s timeout: comes back from the server as `504 DEADLINE_EXCEEDED` (the SDK sends it as a server deadline). Compared with and without it on `gemini-3.5-flash`: the timeout was not the cause; the service was slow either way.

**What fixed it:** No code can make Google answer faster, so the pipeline now gives up quickly and moves on:
- **Timeouts:** 60 s for pipeline text calls (`common.TEXT_TIMEOUT_S`), 30 s for the smoke test's one-word reply.
- **Fallback chain:** `common.with_fallback()` tries `GEMINI_TEXT_MODEL` and then `GEMINI_TEXT_FALLBACK_MODELS` (default `gemini-3.5-flash,gemini-3.5-flash-lite`). A timeout moves straight to the next model; a 503 gets the normal retries first. The model that actually answered is the one logged.
- Result: the smoke test passed through the chain (`3.8-flash` → `3.5-flash` → `3.5-flash-lite`, 59 s).

**Still to watch:** Lite writes less well (this matters for Amharic narration). If a storyboard comes from the lite model, check it more carefully, or rerun when the main model is less busy. `runs.jsonl` shows which model wrote it.

---

## 6. Retired models still listed

*25 Nov 2026 · `pipeline/common.py`*

**What broke:** `gemini-2.5-flash` and `gemini-2.5-flash-lite` appear in `models.list()` but every call returns `404 NOT_FOUND`. A retired model in the fallback list would have stopped the chain, because a 404 is not a temporary error.

**What I tried:** Probed each candidate fallback with one short call before adding it.

**What fixed it:** The 2.5 models are not in the fallback list, and `with_fallback()` now treats a 404 as "this model is unavailable, try the next one".

---

## 7. Narration longer than the film

*25 Nov 2026 · `storyboard.json`*

**What broke:** The storyboard assumed about 2 Amharic words per second. Generating every narration line with the real voice (`gemini-3.8-flash-tts`, voice `Kore`) measured about **1.67 words/s**: **90.4 s of speech for 75 s of shots**, with 7 of 9 lines longer than their shot. Worst was s09, 14.1 s in an 8 s shot, because "1996" is read aloud as four long Amharic words.

**What I tried:** Measured each line separately against its shot length instead of estimating from one sample.

**What fixed it:**
- Shots lengthened to 80 s total (the top of the 70–80 s range); music to 83 s to cover the end card.
- Narration cut from 151 to 106 Amharic words, removing invented lines first, then the spoken year.
- Target: each line about 1 s shorter than its shot, for breathing room.
- Re-measured: s01 7.6 s of 9 s, s02 8.3 s of 9 s (tight), s07 7.8 s of 9 s (unchanged).

**Still to do:** The other 6 changed lines were not re-measured because the TTS quota ran out (#8); they are estimated at 5–7.5 s each. 106 words is below the original 150–180-word brief: at this voice's pace, 150 words cannot fit in 80 s.

---

## 8. TTS daily quota used up

*25 Nov 2026 · `pipeline/common.py`, `pipeline/smoke_test.py`*

**What broke:** While re-measuring narration, TTS returned `429 RESOURCE_EXHAUSTED … limit: 10 … Generate content requests per day limit exceeded on Free Tier … retry in 9h16m`, and the per-minute limit (3/min) as well. Three problems:
- `retry()` retried the daily-quota error, which cannot succeed until the reset, wasting attempts.
- It did not wait the 23 s the server asked for on the per-minute limit.
- Those failed attempts were not written to `runs.jsonl`, because the measuring script did not log failures.

**What I tried:** Read the 429 bodies: they name the quota (`…PerDay…` or `…PerMinute…`), the limit, and a `retryDelay`. The reset time (9h16m after 22:38 UTC is 07:54 UTC) matches **midnight Pacific time**.

**What fixed it:**
- `is_transient()` no longer retries a per-day 429, or any 429 asking for more than 60 s. A per-minute 429 is retried after the wait the server asks for (tested: it waited 23 s, then succeeded).
- Quota errors are shortened to one readable line, e.g. `QuotaExceeded: free-tier limit of 10 requests per day reached for gemini-3.8-flash-tts; retry in 9.3h`.
- `common.requests_since_reset(model)` counts requests in `runs.jsonl` since the last midnight `America/Los_Angeles` (via `zoneinfo`). The smoke test and `narration.py` stop when it reaches `GEMINI_TTS_DAILY_LIMIT` (default 10), and `--skip-tts` saves quota on purpose. (First version, `calls_today`, counted only successful calls; from 26 Nov it counts every request that reached Google, including refusals and server errors, and skips cached lines and requests that never connected. Both scripts print the next reset in local time.)
- All pipeline calls go through `common.logged_call()`, which logs every failed attempt.
- Added `tzdata` to `requirements.txt`: Windows Python has no built-in time-zone data, so Pacific time could not be worked out without it.

**Planning rule:** about 10 TTS requests a day, and a full narration pass is 9. Generate narration once and let the cache reuse it; don't re-run TTS for unchanged lines.

---

## 9. Google's TTS quota count does not match its stated limit

*25 Nov 2026*

**What broke:** Google says the limit is 10 TTS requests per day, but `runs.jsonl` records **14 successful** TTS calls in the same Pacific day. In one run TTS was refused twice for the daily quota and then accepted on the third attempt, seconds later.

**What I tried:** Checked the timestamps against the midnight-Pacific reset: all 14 fall in the same quota day, so a reset does not explain it.

**What fixed it:** Not explained; Google's counting looks loose or delayed. Handled conservatively: the pipeline plans for 10 per day, and the smoke test stops asking once `runs.jsonl` shows 10. Don't rely on the extra requests.

---

## 10. Minor tooling failures

*25 Nov 2026*

| What broke | What I tried | What fixed it |
|---|---|---|
| First validator test run: `FileNotFoundError` writing test files | Checked the path | The scratch folder did not exist yet; created it first. |
| `validate.py` printed the whole shots array in its "too short" error | — | Custom messages for `minItems`/`maxItems`: `has 7 items, needs at least 8`. |
| A shell `sed` command to shorten paths in test output failed (`unterminated 's' command`) | — | Backslashes in Windows paths broke the pattern; ran the tests from the scratch folder instead. |
| A model-list probe failed: `RuntimeError: Cannot send a request, as the client has been closed` | Read the traceback | The temporary `genai.Client` was garbage-collected while its result was still being read; kept a reference to the client. |

---

## 11. TTS daily quota ran out before narration was made

*26 Nov 2026, 02:24 EAT (23:24 UTC on 25 Nov) · `pipeline/narration.py` · `gemini-3.8-flash-tts`*

**What broke:**
The first narration request (shot s01) was refused with a daily-quota error (HTTP 429 / `RESOURCE_EXHAUSTED`).
Google's message said to retry in about 8.6 hours (midnight Pacific time = 11:00 EAT).
No audio was produced. The refusal is logged in `runs.jsonl` (stage `narration`, shot `s01`, status `error`).

**Why:**
The free tier allows 10 TTS requests per day. Earlier that same quota day, `runs.jsonl` already recorded 14 successful TTS requests: 3 from smoke tests and 11 from measuring narration timing (#7). Google had accepted 4 more than its stated limit (#9), so the quota was well past used up. This is the same limit as #8, now hit by the real narration stage.

**What I tried:**
1. A normal run first: the script's own budget check (`GEMINI_TTS_DAILY_LIMIT`, default 10) saw 14/10 in `runs.jsonl` and made no requests.
2. Raised the script's own safety limit for one run (`GEMINI_TTS_DAILY_LIMIT=30`), in case Google accepted extras again. This did not help, because the limit is Google's, not the script's.
3. The script stopped after the first refusal instead of sending all 9 requests, so no extra quota was wasted. This behaviour was designed in (#8).

**What fixed it:**
Waited for the quota reset at 11:00 EAT on 26 Nov, then generated all 9 lines in one run: 9 requests between 11:01 and 11:05 EAT, all successful (`runs.jsonl`, stage `narration`). Two of those lines then turned out to have the style instruction read aloud: see #12 and F2/F3.

**Status:** Fixed.

**What I learned:**
- On free tiers, the binding limit for speech is requests per day, not cost.
- Every test call spends the same quota as the real run, so smoke tests should use one short line only.
- Caching matters: once the 9 lines exist, changing one line costs one request, not nine.
- Next time: generate narration early in the day, and count remaining quota before a batch.

## F2: The script's own quota guard blocked narration after Google's quota had reset

**When:** 26 Nov 2026, ~10:50 EAT
**Stage:** narration

**What happened:** narration.py refused to call TTS ("budget: 14/10 TTS requests used today"),
even though Google's daily quota resets at 11:00 EAT.

**Why:** the guard counted requests per local (Nairobi) calendar day. Google's free-tier day
runs midnight to midnight Pacific time. Last night's 14 requests (00:00–02:30 EAT) were on the
same Nairobi date, so the guard counted them against "today".

**What I tried:** reran the script several times; same result each time. No requests were
sent, so no quota was wasted.

**Fix:** ran once with GEMINI_TTS_DAILY_LIMIT=30 after 11:00 EAT. Then changed the guard
to count requests since the last midnight Pacific time, and only those that reached Google.

**What I learned:** a quota guard has to use the provider's definition of "a day",
not mine. Time zones matter when the provider is in another country.

---

## 12. TTS spoke the style instruction aloud

*26 Nov 2026 · `pipeline/narration.py` · `gemini-3.8-flash-tts`*

**What broke:** In the first full narration run (11:01 EAT), s02 and s06 began with the English instruction "Read aloud in the voice of a warm, calm, unhurried storyteller" before the Amharic. Their audio was about twice as long as their text: s02 17.7 s in a 9 s shot, s06 16.5 s in an 8 s shot. Total narration 97.7 s for 80 s of film.

**What I tried:** Compared seconds per spoken character across lines: s02 and s06 were 0.385 and 0.376 s/char against about 0.237 for the rest (1.6×), which separates them from lines that are merely long (s07, s09 run over at a normal rate).

**What fixed it:**
- **Prompt:** new template v2, the short form `Say in a warm, calm, unhurried voice:` followed by a new line and only the Amharic. Templates are versioned in `narration.py` (v1 kept for the record), and every `runs.jsonl` line and `<shot_id>.json` records which one made the audio. A system instruction was not used: whether TTS models accept one is unverified, and testing it would cost a request from the 10-a-day quota.
- **Cache:** the cache key now covers only what the audio must contain (line, voice, model, sample rate), not the prompt wording, so changing the template does not throw away the 7 good lines. Older `<shot_id>.json` files are still recognised.
- **`--only s02,s06`** regenerates just the listed shots, ignoring their cache, and leaves every other shot untouched.
- **Warning:** after each run, any line slower than 1.5× the other lines' average seconds per character is flagged with a suggestion to listen and use `--only`. On the real audio it flags exactly s02 and s06.

**Update, 11:28 EAT:** s02 regenerated with v2 (`--only s02`, the day's last TTS request) came back 13.5 s: speech 0–3.4 s, a 1.5 s silence, then about 8 s of Amharic, the same preamble-pause-line pattern, so v2 apparently did not stop the model speaking the instruction (inferred from `silencedetect`; confirm by ear). Workaround: cut the preamble with ffmpeg (`-ss 4.7` starts at the Amharic; a first cut at 3.2 s kept the instruction's last fraction and the pause). The trimmed file is not yet used by the pipeline. Next idea: a system instruction, or no style instruction at all, tested on one line after the quota reset.

**Still to do:** Regenerate s06 with v2 (1 TTS request), after deciding whether v2 is worth it given s02. Even at a normal speaking rate both are expected to run about 2 s over their shots, as are s07 and s09, so the narration still needs trimming or the "unhurried" style dropping.

## F3: TTS read the style instruction aloud on 2 of 9 lines

**Stage:** narration · **Shots:** s02, s06
**What happened:** the audio for s02 and s06 started with the English instruction
"Read aloud in the voice of a warm, calm unhurried storyteller", then the Amharic line.
The other 7 lines were correct.
**Why:** the style instruction and the line to speak were sent as one text, and the model
sometimes treats the instruction as part of the script.
**What I tried / fix:** changed the prompt to a short "Say in a warm, calm, unhurried
voice:" prefix with the Amharic on its own line, and regenerated only the 2 bad shots
(--only) to save daily quota. Added a duration check that flags suspiciously long audio.
**What I learned:** generated audio has to be listened to or checked automatically;
the API returned "success" for both broken files.

---

## 13. C2PA manifest played as noise at the end of every line

*26 Nov 2026 · `pipeline/narration.py`, `pipeline/smoke_test.py` · `gemini-3.8-flash-tts`*

**What broke:** Testers heard a loud glitch at the end of every narration line in `radio_cut.mp4`: a ~160 ms burst of full-scale noise (peaks clipping) in the last ~0.2 s of every line, e.g. 8.45–8.62 s at the end of s01. The music bed was fine.

**What I tried:**
1. `ffprobe` on every WAV in `outputs/narration/`: all `pcm_s16le`, 24 kHz, mono, with consistent RIFF and `data` sizes. The headers were not wrong.
2. `astats` on the last 0.3 s of each file: peak 0 dBFS, RMS about -8.8 dB, in all 11 files, including the two cut with FFmpeg. So the junk was in the files, not added by `radio_cut.py`.
3. Read the raw bytes: every file ended with ASCII text, `…digitalsourcetype/trainedAlgorithmicMedia`, and `Applied imperceptible SynthID watermark`, `c2pa.edited`.
4. Located the block: the last **7,664 bytes** of each file's audio data start with `C2PA` and a little-endian size of 7,656 that matches the rest exactly. It is a RIFF-style chunk holding a JUMBF/CBOR **C2PA provenance manifest**.

**Why:** Gemini TTS returns raw PCM **followed by a `C2PA` chunk**. `narration.py` (and `smoke_test.py`) wrote all of `inline_data.data` into the WAV's `data` chunk, so the manifest was played as 160 ms of 16-bit noise. Base64 decoding was fine: the bytes arrive exactly as the API sends them.

**What fixed it:**
- New `pipeline/audio.py`: `split_c2pa()` finds a `C2PA` chunk only when its size field reaches exactly to the end (the manifest itself contains the text "C2PA" 11 times, so a plain search is not enough). `tts_to_wav()` writes the PCM to the `data` chunk and the manifest as a separate `C2PA` chunk after it, where players ignore it. The provenance is kept, as `ETHICS.md` promises.
- New generations: `narration.py` and `smoke_test.py` use `tts_to_wav()`.
- Existing files, **no new TTS calls:** `narration.py` now repairs every WAV in `outputs/narration/` at the start of each run (`repair_wav()`), including hand-trimmed copies, which carried the same bytes as samples. All 11 repaired: speech byte-for-byte unchanged, 160 ms removed, manifest kept. `outputs/smoke/tts.wav` repaired with the same function.
- Safety: `radio_cut.py` puts a 20 ms fade-in and fade-out on every line.
- Check: `narration.py` fails, and `radio_cut.py` refuses to build, if any narration file's last 0.3 s peaks above -1 dBFS (`audio.tail_problems()`). Tested: a copy rebuilt in the old broken layout fails (-0.0 dBFS) and passes again after repair.

**Result:** `radio_cut.mp4` rebuilt: 89.2 s, peak -3.5 dBFS (was clipping). The 0.3 s after each line's end now peaks at -28 to -34 dBFS, which is the music bed.

**Also changed to get the film under 90 s:** trailing silence after each line is cut to 0.1 s (`audio.trim_trailing_silence()`, run by `narration.py`; speech untouched, 0.1–0.3 s per line), and each shot is now narration + 0.5 s (`fit_durations.py` default). Film: 86.2 s of shots + 3 s end card = 89.2 s.

**What I learned:** "success" from the API and a valid-looking WAV header are not proof of clean audio. Check the samples, especially at the edges.

## F4: Loud glitch at the end of every narration line (found by testers)

**Found by:** first audience test. All testers mentioned a "disturbing glitch sound" between lines.
**Measured:** a ~0.15–0.2 s full-scale noise burst (clipping, peak ~1.25) at the end of every
narration file, e.g. 8.45–8.62 s at the end of s01. The music bed was 40× quieter.
**Cause:** Gemini TTS returns raw PCM followed by a 7,664-byte C2PA provenance manifest. The manifest was written into the WAV as if it were audio, so it played as a burst of noise at the end of every line (#13).
**Fix:** `audio.py` splits the manifest off and stores it in its own WAV chunk (provenance kept, not stripped), and all 11 existing files were repaired + 20 ms fades on every line + an automatic check on peak levels at
line ends, so this can't come back silently.
**What I learned:** I didn't notice it on laptop speakers; testers did on phones. Test on the
device the audience uses, and check audio levels automatically, not only by ear.

## F5: Kaggle GPU queue held up video generation
**What broke:** at 14:34 EAT on 26 Nov, the interactive Kaggle notebook session asking for a T4 sat in the queue at **position 801**. A first committed run of the notebook (Version #1) was cancelled, because the interactive session already held the account's only GPU slot.
**What I tried:** stopped the duplicate session and kept a single notebook, so only one GPU request was waiting.
**What fixed it:** the GPU became available at about 17:00 EAT, about 2.5 hours later. Meanwhile, the film was made independent of the queue: `shots.py` has a Ken Burns fallback for every shot, so the film builds with or without Wan clips, and Wan was limited to 3 priority shots.
**What I learned:** on free GPUs, the queue can take longer than the run itself. Always keep a CPU fallback so the deadline never depends on the queue.

## F6: Wan 2.2 out of memory on a T4
**What broke:** Wan 2.2 TI2V-5B with these settings ran out of GPU memory on all 3 shots (s07, s08, s01) at the first sampling step:
- 832×480, 121 frames (5 s), 30 steps;
- fp16, T5 on the CPU, model offload on.

`CUDA out of memory. Tried to allocate 142.00 MiB`, on a T4 with 14.56 GiB. The log recorded peaks of 15.33–15.40 GB, and each attempt took about 250 s (246.6–253.8 s, including model load) before failing.
**What I tried:** kept every setting and reduced only the frame count: 121 → 49 frames (2.04 s).
**What fixed it:** at 49 frames all 3 shots succeeded:
- **Peak memory:** 14.51–14.74 GB.
- **Time per clip:** 686–695 s (GPU 683–692 s), plus 213–232 s of model load (EXPERIMENTS.md E11).

`shots.py` extends each 2 s clip to fill its shot by trimming, slowing and ping-ponging it (ARCHITECTURE.md §5). The three failed attempts are logged in `runs.jsonl` (stage `video`).
**What I learned:** on 16 GB, frames × resolution decides whether video is possible at all, before quality is even a question.

## F8: ACE-Step crashed on start: matplotlib backend from the notebook
**What happened:** ace_run.py failed while importing ("Key backend: 'module://matplotlib_inline.backend_inline' is not a valid value"), so no music was generated.
**Why:** the script runs in its own environment but inherited the notebook's MPLBACKEND setting, which points to a package that environment doesn't have.
**Fix:** set MPLBACKEND=Agg for the script. Result: 3 candidates of 90 s were generated (generation time not logged; see COSTS.md §2).
**What I learned:** a subprocess inherits the notebook's environment variables, including ones that only make sense inside the notebook.
## F9: Clean-clone test: the first clone rebuilt the film
**What broke:** two things.
- **Nothing had been pushed:** GitHub had only the initial commit. All 23 project commits existed only on this laptop, so the first clone of the repo link got a one-line README.
- **The clone rebuilt the film:** after pushing, `python run.py` in a fresh clone cached validate, narration, keyframes, shots and music, but rebuilt assemble (134 s, total 139 s). No model calls were made, and the film was byte-identical, but an unchanged clone should rebuild nothing.

**What I tried:**
- **Checked before pushing:**
  - `.env` is ignored and was never committed;
  - none of the `.env` secret values appear in any of the 247 files in history or in `runs.jsonl`;
  - the largest file is 46.6 MB, under GitHub's 100 MB limit.
- **Compared the assemble inputs byte for byte between the two checkouts:** all were the same except `pipeline/audio.py`. Git's `core.autocrlf=true` checked it out with CRLF line endings, while the working copy had LF lines written by editing tools. The cache hashed raw bytes, so the same code got a different key.

**What fixed it:**
- **Push first.** The clone test means nothing until GitHub has the commits.
- **Hash text files by content, not by line endings.** `common._file_digest` now hashes `.py`, `.json` and other text files with CRLF changed to LF; binary files are hashed as before. Assemble was rebuilt once locally to store the new key, and the film came out byte-identical.

**Result:** after pushing the fix, `git pull` and `python run.py` in the clean clone ran every stage from cache: 5.5 s, no model calls, no errors. The only warning was the known missing music log (COSTS.md).

**What I learned:** run the clean-clone test as soon as there is something to clone. A cache key must depend only on what a file means, not on how one checkout stores it.
