# Jack in the Yard

An 89-second AI-generated short film about Jack, our dog, waiting for me every evening in our
yard in Addis Ababa. Narrated in **Amharic**, with burned-in **English** subtitles, and exported
as **16:9** (1920×1080) and **9:16** (1080×1920) for posting.

Everything is made by a reproducible Python pipeline driven by one file, `storyboard.json`:

| Part | Made with |
|---|---|
| Storyboard (9 shots, prompts, narration, timing) | written by me, checked against a JSON Schema |
| Amharic narration | Gemini TTS |
| Keyframes | FLUX.1 [schnell] on Cloudflare Workers AI |
| Motion (3 shots) | Wan 2.2 TI2V-5B on a free Kaggle T4. The other 6 shots use a Ken Burns move |
| Music | ACE-Step 1.5 on a free Colab/Kaggle T4 |
| Editing, mix, subtitles, loudness | FFmpeg |

The film ends with a 3-second **"Made with AI"** card listing these tools. See `ETHICS.md` for
consent, labelling and provenance.

## Requirements

- Python 3.11+ (developed on 3.14)
- **FFmpeg** with `ffprobe`, built with libass and freetype (subtitles and the end card). Developed with FFmpeg 9.1.
- GNU Make, optional: for `make film`
- A Gemini API key (free tier is enough) and a Cloudflare account with Workers AI
- For new video or music only: a Kaggle and/or Google Colab account (free T4 GPU)

## Setup

```bash
git clone https://github.com/BiniLemma/heritage-short.git
cd heritage-short
python -m venv .venv
.venv\Scripts\activate          # Windows;  source .venv/bin/activate on macOS/Linux
pip install -r requirements.txt
```

Create `.env` in the repository root. It is gitignored, so never commit it:

```dotenv
# Google Gemini (https://aistudio.google.com/apikey)
GEMINI_API_KEY=your-gemini-api-key
GEMINI_TEXT_MODEL=gemini-3.8-flash
GEMINI_TTS_MODEL=gemini-3.8-flash-tts

# Cloudflare Workers AI
CF_ACCOUNT_ID=your-cloudflare-account-id
CF_API_TOKEN=your-cloudflare-api-token
CF_IMAGE_MODEL=@cf/black-forest-labs/flux-1-schnell

# Optional
# GEMINI_TEXT_FALLBACK_MODELS=gemini-3.5-flash,gemini-3.5-flash-lite
# GEMINI_TTS_DAILY_LIMIT=10    # documented free tier; higher values print a warning
```

Any of these can also be set as ordinary environment variables. Then check that every provider
answers (one call each, logged):

```bash
python pipeline/smoke_test.py            # add --skip-tts to save the TTS daily quota
```

## Make the film

```bash
make film
# or, without make:
python run.py
```

This runs every stage in order:
1. validate;
2. narration;
3. keyframes;
4. shots;
5. music: uses the chosen track, does not generate one;
6. assemble.

Each stage skips work whose inputs didn't change, so a second run with nothing changed takes
a few seconds and makes no model calls. Output:

```
outputs/final/film_16x9.mp4     1920x1080, H.264 + AAC, 24 fps, -14 LUFS
outputs/final/film_9x16.mp4     1080x1920, same
outputs/final/film.srt          English subtitles
```

If a stage fails, the run stops and tells you how to resume: `python run.py --from <stage>`.

## Regenerate one shot

Edit the shot in `storyboard.json`, then remake only what depends on it. For example, for s04:

```bash
python pipeline/keyframes.py --only s04    # new keyframe (FLUX has no seed: expect a new image)
python pipeline/narration.py --only s04    # new narration line (uses 1 of 10 daily TTS requests)
python pipeline/shots.py --only s04        # re-fit the shot to its duration
make film                                  # re-assembles; everything else stays cached
```

Usually just editing the storyboard and running `make film` is enough: a changed prompt or line
invalidates its own cache entry. `--only` forces a remake even when nothing changed. To swap
a shot's AI clip for a Ken Burns move, delete `outputs/clips/<shot>.mp4` and run `make film`.

## GPU work on Kaggle / Colab

Video and music need a GPU, so they run in notebooks, not in `make film`.

**Wan 2.2 clips: `kaggle/wan_shots.ipynb`**
1. Create a Kaggle dataset containing `storyboard.json` and `outputs/keyframes/s01.png … s09.png`.
2. New notebook, then import `kaggle/wan_shots.ipynb`. Settings: **Accelerator: GPU T4**, **Internet: on**. Add the dataset as input.
3. Optionally change `PRIORITY_SHOTS` in the settings cell. Leave `FRAME_NUM` at 49 (2.04 s per clip): 121 frames runs out of memory on a T4.
4. Run all. Each clip is saved to `/kaggle/working/clips/<shot>.mp4` as soon as it's done, so the priority shots come first.
5. Download the clips into `outputs/clips/`, and `runs_kaggle.jsonl` anywhere under `outputs/`.

**Music: `kaggle/music_acestep.ipynb`** (runs on Kaggle or Colab)
1. Colab: Runtime, then **T4 GPU**, then upload `storyboard.json` to `/content/`. Kaggle: as above.
2. Run all. 3 candidates (`candidate_1..3.wav`) are generated, and the last cell downloads `music.zip`.
3. Put the WAVs in `outputs/music/`. Choose one and set `DEFAULT_MUSIC` in `pipeline/assemble.py`, or pass `--music`.

**Then bring the logs in and rebuild:**

```bash
python pipeline/merge_logs.py   # notebook logs, and the records stored inside the WAVs, into runs.jsonl
make film
```

## Costs

**$0.00 spent.** Every model ran on a free tier. From `runs.jsonl` (see `COSTS.md`):
- **Calls:** 126 model calls, 34 of them failed. Most failures were Gemini text-model overload while testing.
- **Caching:** 200 calls were skipped because their output already existed.
- **GPU:** 34 minutes of Kaggle T4 time generating video (47 including out-of-memory attempts).
- **The real limits were quota and GPU memory, not money:**
  - Gemini TTS documents 10 requests per day;
  - a 16 GB T4 fits only 2-second Wan clips.

`COSTS.md` also prices the same work at paid providers' list prices. Regenerate the numbers
with `python pipeline/costs_report.py`.

## Project documents

| File | Contents |
|---|---|
| `ARCHITECTURE.md` | stages, inputs/outputs, cache, retries, fallbacks, what runs on GPU |
| `DESIGN.md` | audience, intent, ideas considered, and the audience tests |
| `EXPERIMENTS.md` | what was tried, with hypothesis, result and decision |
| `FAILURES.md` | what broke, what was tried, what fixed it |
| `COSTS.md` | measured usage and list-price equivalent |
| `ETHICS.md` | consent, AI labelling, provenance, privacy |
| `runs.jsonl` | one line per model call (stage, model, parameters, seed, latency, status) |

## How this was built

The film is my work: the story, the storyboard (shots, prompts and the Amharic narration),
the creative decisions, and the audience tests.

**Claude Code** (Anthropic's coding agent) was used as the coding agent, working in this
repository from my instructions:
- writing the pipeline code and notebooks;
- diagnosing failures (for example, the provenance chunk played as noise, FAILURES.md #13);
- drafting documentation, which I reviewed and edited.

Commits it wrote are marked `Co-Authored-By: Claude`.
