# Costs

What making *Jack in the Yard* cost, from `runs.jsonl` (326 entries, 25–26 Nov 2026).
Regenerate the numbers with:

```
python pipeline/costs_report.py
```

## 1. What we paid: $0.00

Every model ran on a free tier, and `cost_usd` is 0 on every logged call.

| Provider | Used for | Free tier used |
|---|---|---|
| Google Gemini API | narration voice (TTS); text-model tests | free tier (TTS: 10 requests/day documented) |
| Cloudflare Workers AI | keyframes and character reference (FLUX.1 schnell) | daily free allocation |
| Kaggle | Wan 2.2 image-to-video on a T4 GPU | free weekly GPU hours |
| Google Colab | ACE-Step music on a T4 GPU | free T4 runtime |
| Local machine | FFmpeg: shots, radio cut, assembly | own electricity |

The real costs were **time and quota**, not money (sections 3 and 4).

## 2. Calls per stage

"Calls" are attempts that actually ran (ok + failed; retries count separately). "Cached" lines
were skipped because the output already existed: no call, no cost.

| Stage | Provider | Calls | Failed | Cached | Total time | Avg per call | GPU min | GPU held min |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| latency_probe | Gemini text | 12 | 8 | 0 | 688.6 s | 57.4 s | – | – |
| smoke_text | Gemini text | 22 | 17 | 0 | 593.2 s | 27.0 s | – | – |
| narration | Gemini TTS | 15 | 2 | 94 | 82.4 s | 5.5 s | – | – |
| smoke_tts | Gemini TTS | 6 | 3 | 0 | 13.2 s | 2.2 s | – | – |
| tts_timing | Gemini TTS | 11 | 0 | 0 | 58.6 s | 5.3 s | – | – |
| keyframe | Cloudflare image | 19 | 0 | 42 | 72.6 s | 3.8 s | – | – |
| reference | Cloudflare image | 4 | 0 | 8 | 14.6 s | 3.7 s | – | – |
| smoke_image | Cloudflare image | 8 | 1 | 0 | 31.1 s | 3.9 s | – | – |
| video | Wan 2.2, Kaggle T4 | 6 | 3 | 0 | 2,823.8 s | 470.6 s | 34.4 | 47.1 |
| shots | local FFmpeg | 11 | 0 | 52 | 30.3 s | 2.8 s | – | – |
| assemble | local FFmpeg | 12 | 0 | 4 | 488.3 s | 40.7 s | – | – |
| **total** | | **126** | **34** | **200** | **4,897 s (82 min)** | | **34.4** | **47.1** |

- **GPU min:** time inside generation on the T4 (`gpu_s` from the Kaggle log).
- **GPU held min:** also counts the 3 failed attempts, which held the GPU for about 4 minutes each before running out of memory.
- **Music is missing from this table, and this run's figures can't be recovered.** The Colab run wrote `runs_music.jsonl` next to the WAVs, but only the 3 WAVs were downloaded. The WAVs carry no run details (checked: their only tag is the encoder name), and no copy exists on this machine. The only remaining copy would be `/content/music/runs_music.jsonl` in that Colab session, if it is still open. What is known: 3 candidates of 90 s each, in `outputs/music/`.
- **Fixed for next time:** `kaggle/music_acestep.ipynb` now stores each candidate's log line inside its WAV (comment tag) and prints it in the notebook output. `python pipeline/merge_logs.py` copies those records, and any downloaded `runs_kaggle.jsonl` / `runs_music.jsonl`, into `runs.jsonl` without duplicates. `run.py` warns while the chosen track has no log line.

## 3. Where time and calls were wasted

34 of 126 calls failed (27%).

| Cause | Calls | What it cost |
|---|---:|---|
| Gemini text overloaded (503) or too slow (504) | 22 | about 7.4 min of waiting; text models were tested, not used in the film |
| Text models no longer served (404) | 3 | a few seconds |
| Wan 2.2 out of GPU memory at 121 frames | 3 | 12.7 min of T4 time; clips cut to 49 frames (2.04 s) |
| Gemini TTS daily quota (429) | 4 | nothing billed, but work waited for the quota reset (FAILURES.md #11) |
| Bad request (TTS config, image seed field) | 2 | seconds |

Caching saved the most: **200 skipped calls**, including 94 narration lines that would otherwise
have used up the TTS quota many times over.

## 4. Free-tier limits that shaped the film

- **Gemini TTS, 10 requests/day documented.** Requests that reached Google, per quota day (midnight Pacific; refused and failed ones included, the same rule `narration.py`'s budget uses):

  | Quota day | Reached Google | Succeeded | Over the documented 10 |
  |---|---:|---:|---:|
  | 25 Nov | 18 | 14 | 8 |
  | 26 Nov | 14 | 13 | 4 |

  **How it went over:** on 25 Nov a one-off timing test (`tts_timing`, 11 calls) ran outside the pipeline, with no budget check. On 26 Nov `GEMINI_TTS_DAILY_LIMIT` was raised to 30 for a narration run. Google accepted the extra requests, which is undocumented, so the film must not depend on it.

  **Fixed:** `narration.py` and `smoke_test.py` now share one budget, `common.tts_budget()`. The limit stays at the documented 10, and setting it higher prints a warning that requests past 10 may be refused or billed. Each narration log line records `quota_used_before` and `quota_limit`. `costs_report.py` lists every quota day and flags any over the limit. A one-off test must call `common.tts_budget()` before calling TTS.

  The 9 film lines need 9 requests, and the leaked-instruction fixes were done by cutting audio, not re-generating (FAILURES.md #11, #12).
- **Kaggle T4, 16 GB:** Wan 2.2 TI2V-5B fits only at 49 frames (2 s) per clip. So 3 of 9 shots are AI video and 6 use a Ken Burns move on the keyframe.
- **Cloudflare FLUX.1 schnell:** no seed input, so images can't be reproduced. The cache is what keeps them stable (EXPERIMENTS.md E4).

## 5. List-price equivalent

What the same work would cost at a paid provider's published prices. Units come from the log.
Prices from the providers' published pricing pages, **checked 26 Nov 2026** (sources below).
Only successful calls are counted, assuming failed calls are not billed.

| Work | Units used | Paid option priced | Price per unit | Cost |
|---|---|---|---|---|
| Narration voice (Gemini 3.8 Flash TTS) | 27 requests, 1,701 characters in; about 269 s of audio out (**estimate**, see below; 81.5 s kept in the film) | Gemini TTS paid tier | $0.50 / 1M text tokens in, $9.00 / 1M audio tokens out (introductory price through 31 Dec 2026); 25 audio tokens per second of audio | out: 269 s × 25 = 6,725 tokens ≈ **$0.06**; in ≈ $0.00 |
| Text model tests (Gemini 3.8 Flash) | 9 successful requests. 1 measured: 8 tokens in, 1 out. The other 8 sent prompts of about 30 characters, so a similar size | Gemini 3.8 Flash paid tier | $0.75 / 1M tokens in, $3.75 / 1M out (through 31 Dec 2026) | ≈ **$0.00** |
| Keyframes and references (FLUX.1 schnell) | 30 images at 1024×1024: 23 at 8 steps, 7 at 4 steps (from the log) | Cloudflare Workers AI paid usage | $0.0000528 per 512×512 tile + $0.0001056 per step: $0.00106 per image at 8 steps (96 Neurons), $0.00063 at 4 steps | 23 × $0.00106 + 7 × $0.00063 ≈ **$0.03** |
| Shot video (Wan 2.2 TI2V-5B) | 3 clips, 6.12 s of 480p video; 0.57 h of T4 generating, 0.78 h held (47.1 min, incl. the 3 out-of-memory attempts) | **A:** Google Cloud NVIDIA T4 on demand, or **B:** hosted Wan 2.2 API per second of video | A: $0.35 / GPU-hour (GPU only); B: not priced | A: 0.785 h × $0.35 ≈ **$0.27**; B: not priced |
| Music (ACE-Step 1.5) | 3 tracks × 90 s = 270 s of audio | Google Cloud NVIDIA T4 on demand | $0.35 / GPU-hour (GPU only) | not recoverable (GPU time not logged, see §2) |
| Editing (FFmpeg) | 23 runs, 8.6 min of local CPU | local | $0 | $0 |
| **Total** | | | | **≈ $0.36 + music** |

Total, unrounded: $0.0605 (TTS out) + under $0.003 (TTS in) + $0.0287 (FLUX) + $0.2747 (T4) ≈ $0.364.
The GPU is by far the largest part (75%). The model calls themselves cost about 9 cents.

**Free tiers, for scale:**
- **Cloudflare Workers AI:** 10,000 Neurons per day free, then $0.011 per 1,000 Neurons. At 96 Neurons per 8-step image, that is about 104 keyframes a day for free, more than 3× this project's total.
- **Kaggle:** the 0.78 T4-hours used came out of the free weekly allowance.

**Frontier comparison:** not done. No frontier-lane key and no paid billing were available, so no paid or frontier model was run for comparison.

**Sources** (checked 26 Nov 2026):
- Cloudflare Workers AI pricing: https://developers.cloudflare.com/workers-ai/platform/pricing/
- Google Cloud Text-to-Speech pricing: https://cloud.google.com/text-to-speech/pricing
- Vertex AI generative AI pricing (Gemini): https://cloud.google.com/vertex-ai/generative-ai/pricing
- Google Cloud GPU pricing: https://cloud.google.com/products/compute/gpus-pricing

### Token counts: measured from now on, estimated before

Until 26 Nov 18:00 UTC the log kept no token counts: `logged_call` wrote its line before it saw the response. Google does not keep per-request counts that could be looked up later, so those calls stay estimates:

- **TTS audio out:** 1,701 characters × 0.158 s per character (the rate measured on the film's 9 kept lines: 81.5 s for 516 characters) ≈ 269 s.
- **Text:** prompts of about 30 characters.

**Fixed:** every Gemini call now logs the provider's own `usage_metadata` (prompt, output and total tokens, output by modality), and TTS calls also log `audio_s`, the seconds of audio returned. The first measured call was a text call: 8 tokens in, 1 out. The first TTS call after the quota reset will give the measured audio tokens per second, and `costs_report.py` will print it. Use that rate for the TTS price row instead of the estimate.

### For a re-run, or a longer film

- **Re-running `make film` with nothing changed** makes no model calls: everything is cached (7 s).
- **Giving all 9 shots AI video** at today's clip length would take about 9 × 11.5 min ≈ **1.7 h of T4** (from the 690 s per clip measured). Longer clips need a GPU with more memory than 16 GB.
- **Re-voicing every line** is 9 TTS requests: one free-tier day, or about $0.02 paid (81.5 s × 25 = 2,038 audio tokens × $9.00 / 1M).
