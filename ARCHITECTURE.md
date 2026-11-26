# Architecture

*Jack in the Yard* is built by a chain of small Python stages. Each one reads `storyboard.json`
plus files that earlier stages wrote, writes its own files under `outputs/`, logs every model
call to `runs.jsonl`, and skips any work whose inputs have not changed. `run.py` (or
`make film`) runs them in order.

```mermaid
flowchart LR
    SB[storyboard.json] --> V[validate]
    V --> N[narration<br/>Gemini TTS]
    V --> K[keyframes<br/>Cloudflare FLUX]
    K -. dataset upload .-> W[Wan 2.2 clips<br/>Kaggle T4]
    W -. download .-> S
    K --> S[shots<br/>FFmpeg]
    M[music<br/>ACE-Step, Colab/Kaggle T4] -. download .-> A
    N --> A[assemble<br/>FFmpeg]
    S --> A
    A --> F[film_16x9.mp4<br/>film_9x16.mp4]
```

Solid arrows run on the local machine inside `make film`. Dotted arrows are GPU work done in a
notebook, whose outputs are copied into `outputs/`.

## 1. Stages

| Stage | Script | Reads | Writes | Model / tool |
|---|---|---|---|---|
| validate | `pipeline/validate.py` | `storyboard.json`, `schema/storyboard.schema.json` | nothing (exit code) | jsonschema |
| narration | `pipeline/narration.py` | storyboard `narration` lines | `outputs/narration/<shot>.wav` + `.json` | Gemini TTS (`GEMINI_TTS_MODEL`) |
| keyframes | `pipeline/keyframes.py` | `style_block`, character descriptions, `image_prompt` | `outputs/keyframes/<shot>.png` + `.json` (1280×720); `outputs/reference/` candidates | Cloudflare Workers AI (`CF_IMAGE_MODEL`) |
| clips | `kaggle/wan_shots.ipynb` | storyboard `motion_prompt`, keyframes | `clips/<shot>.mp4` (832×480, 2.04 s), `runs_kaggle.jsonl` | Wan 2.2 TI2V-5B on a Kaggle T4 |
| shots | `pipeline/shots.py` | `outputs/clips/<shot>.mp4` if present, else the keyframe; `duration_s` | `outputs/shots/<shot>.mp4` + `.json` (1280×720, 24 fps, exact length) | FFmpeg |
| music | `kaggle/music_acestep.ipynb` | storyboard `music` caption, bpm, key; film length | `music/candidate_<n>.wav`, `runs_music.jsonl` | ACE-Step 1.5 on a Colab/Kaggle T4 |
| assemble | `pipeline/assemble.py` | shots, narration WAVs, chosen music, `narration_en` | `outputs/final/film_16x9.mp4`, `film_9x16.mp4`, `film.srt`, `film.json` | FFmpeg |

Helper scripts:
- `pipeline/radio_cut.py`: narration over a placeholder music bed on black, for early listening tests.
- `pipeline/fit_durations.py`: sets each shot's `duration_s` to its narration length + 0.5 s.
- `pipeline/costs_report.py`: summarises `runs.jsonl`.
- `pipeline/merge_logs.py`: brings notebook logs into `runs.jsonl`.
- `pipeline/smoke_test.py`: checks that every provider answers.

Shared code:
- `pipeline/common.py`: logging, cache keys, retries, the TTS budget, secrets.
- `pipeline/audio.py`: WAV handling, including the TTS provenance chunk.

## 2. Why storyboard.json is the contract

Every creative decision lives in one file, checked against a JSON Schema before any stage runs:
- the shots, in order, with why each exists (`reason`);
- duration;
- image and motion prompts;
- seed;
- Amharic narration and its English subtitle;
- music cue.

The file also holds the character descriptions and the style block.

- **Stages never talk to each other directly.** Each one reads the storyboard and the files the earlier stages left in `outputs/`. A stage can be rewritten, or swapped for a different model, without touching the others.
- **One edit flows through everything.** Change a line of narration and only that line's audio, and then the final film, are remade. Change a shot's `image_prompt` and only its keyframe, shot and the final film are remade.
- **Rules are checked once, up front.** `validate.py` rejects a bad storyboard before anything costs time or quota:
  - schema errors;
  - duplicate ids;
  - unknown character ids in `characters_in_shot`;
  - a missing subtitle for a narration line;
  - a film outside 60–90 s (shots + 3 s end card).
- **It is reviewable.** Prompts, timing and text are a diff in git, not settings hidden in code.

## 3. The input-hash cache

Every output that costs something has a key: a SHA-256 hash (first 16 hex characters) of
everything that determines it (`common.cache_key`):

```
stage + prompt + seed + model + settings + content hash of every input file
```

The key is stored next to the output (`<shot>.json`, or `outputs/final/film.json`). On the
next run, the stage recomputes the key. If it matches and the output exists, the stage logs
`status: "cached"` and makes no call. Otherwise it regenerates.

| Stage | What goes into the key |
|---|---|
| narration | line text, TTS model, voice, sample rate. The prompt *template* is deliberately left out, so rewording the instruction does not throw away good audio; it is recorded in the metadata instead |
| keyframes | full prompt (style + characters + image prompt), model, steps, output size, and the reference image's hash when a model accepts one |
| shots | content hash of the Wan clip or keyframe, `duration_s`, frame count, and every trim/slow/Ken Burns setting |
| assemble | content hashes of the storyboard, every shot, every narration file used, the music, the font, and `assemble.py` and `audio.py` themselves |

Three consequences:
- **Input files are hashed by content, not by name or date.** So a regenerated keyframe makes every later stage that used it rebuild.
- **Assembly hashes its own code.** So a change to the mix or the subtitles rebuilds the films, while an unchanged `make film` finishes in seconds.
- **Writes are atomic** (temporary file, then rename), so an interrupted run never leaves a half-written file that looks cached.

**Limit:** the configured image model (FLUX.1 schnell) accepts no seed, so a regenerated
keyframe is a *new random image* (EXPERIMENTS.md E4). The cache is what keeps the images stable.
Any change to a character description regenerates every keyframe that character appears in.

## 4. Retries, quota and logging

- **Retries** (`common.retry`, 3 attempts):
  - **Waiting:** backoff starts at 2 s with jitter. When the server sends a `retryDelay`, that is honoured. A wait longer than 60 s is not attempted.
  - **Retried:** server errors (5xx), short rate limits (429 with a short delay), timeouts and network errors.
  - **Not retried:** bad requests (400), auth errors, and daily-quota 429s, because these fail the same way every time.
  - **The SDK's own hidden retries are switched off**, so every attempt is visible in the log (FAILURES.md).
- **Model fallback (text):**
  - **Order:** `with_fallback` tries `GEMINI_TEXT_MODEL`, then `GEMINI_TEXT_FALLBACK_MODELS`.
  - **What moves it on:** a model that stays overloaded, times out, is out of quota or no longer exists (404).
  - **What stops it:** a bad request or a bad key stops immediately, because another model would fail the same way.
- **TTS budget:** the free tier documents 10 TTS requests per day, resetting at midnight Pacific time.
  - **Counting:** `common.tts_budget()` counts requests that reached Google since the last reset, from `runs.jsonl`.
  - **Stopping:** `narration.py` and `smoke_test.py` stop before going over, and spread calls at least 21 s apart.
  - **Override:** a higher `GEMINI_TTS_DAILY_LIMIT` is allowed but prints a warning.
- **Logging:** one JSON line per call, including every failed attempt and every cached skip. Each line records:
  - stage, shot, model, parameters, seed;
  - latency and cost;
  - status and error;
  - Gemini's own token counts and, for TTS, seconds of audio;
  - `gpu_s` for Kaggle/Colab lines.

  Secrets are redacted before writing. Notebook logs are merged with `pipeline/merge_logs.py`. COSTS.md is generated from this log.

## 5. How failures fall back

| Failure | Fallback |
|---|---|
| No Wan clip for a shot (not generated, out of GPU memory, rejected on review) | `shots.py` makes a **Ken Burns** move on the keyframe: zoom in, zoom out and pan, chosen by the shot's position so consecutive shots differ. Delete `outputs/clips/<shot>.mp4` to fall back on purpose |
| Wan clip shorter than the shot (clips are 2.04 s, shots 7.7–12 s) | trim 0.3 s from each end, slow down at most 2×, then play forward/backward ("ping-pong") to fill the shot exactly |
| Wan out of memory on the T4 | the clip is logged as an error and the notebook moves on to the next shot. 121 frames ran out of memory, so the notebook uses `FRAME_NUM = 49` |
| Text model overloaded | next model in the fallback chain |
| TTS daily quota used | the stage stops cleanly. Lines already made stay cached, and the run resumes after the reset |
| TTS read its instruction aloud | the cut point is stored in `storyboard.json` (`narration_trim_start_s`). `narration.py` writes `<shot>_trimmed.wav` from the TTS take with a 30 ms fade-in, cached by the take's hash and the cut, and every stage prefers the trimmed copy. No new TTS call (FAILURES.md #12, DESIGN.md Test 2) |
| TTS audio ends with a provenance chunk played as noise | `audio.py` moves the C2PA manifest out of the audio into its own WAV chunk. Every narration file is checked: a peak above -1 dBFS in the last 0.3 s fails the run (FAILURES.md #13) |
| Any stage fails | `run.py` stops and prints `python run.py --from <stage>` to resume |

## 6. What runs on Kaggle/Colab, and why

| Work | Where | Why |
|---|---|---|
| Wan 2.2 image-to-video | Kaggle notebook, free T4 (16 GB) | needs a CUDA GPU with ~16 GB. Kaggle gives free weekly GPU hours |
| ACE-Step music | Colab (or Kaggle) notebook, free T4 | needs a GPU too. Moved to Colab while Kaggle's GPU was busy with video |
| everything else | local machine | API calls and FFmpeg need no GPU |

To fit the T4:
- **Wan:**
  - the model runs in fp16 (the T4 has no bf16);
  - the text encoder runs on the CPU;
  - the model is moved off the GPU before decoding;
  - PyTorch's built-in attention replaces flash-attn, which needs a newer GPU;
  - 49 frames per clip (2.04 s), because 121 ran out of memory.
- **ACE-Step:** runs without its language model, with CPU offload.

The notebooks pin both repositories to a fixed commit. They log in the same format as
`runs.jsonl`, and save each output as soon as it is done, so a session that times out keeps
what it finished.

GPU outputs come back by hand: download them, copy them to `outputs/clips/` or
`outputs/music/`, then run `python pipeline/merge_logs.py`. From there the local cache
treats them like any other input.
