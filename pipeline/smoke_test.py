"""Smoke test: one Gemini text call, one Gemini TTS call (Amharic), one Cloudflare image call.

Usage:
    python pipeline/smoke_test.py [--skip-tts]

Every attempt is logged to runs.jsonl with its latency. Temporary errors are retried;
text falls back to GEMINI_TEXT_FALLBACK_MODELS when the main model is overloaded.
TTS is skipped when today's free-tier budget looks used up (or with --skip-tts), because
the free tier allows only about 10 TTS requests a day and the pipeline needs 9 per film.
Prints OK, SKIP or the error for each call; exits 1 if any call failed. The audio and
image are saved to outputs/smoke/.
"""

from __future__ import annotations

import argparse
import base64
import sys
import time
from pathlib import Path

import requests
from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio  # noqa: E402
import common  # noqa: E402

SMOKE_DIR = common.OUTPUTS_DIR / "smoke"

TEXT_PROMPT = "Reply with the single word OK."
TTS_TEXT = "ጃክ በየምሽቱ በግቢያችን ውስጥ ይጠብቀኛል።"  # "Jack waits for me in our yard every evening."
TTS_VOICE = "Kore"
TTS_DAILY_LIMIT = common.tts_daily_limit()  # shared with narration.py
IMAGE_PROMPT = "A white dog lying on a concrete yard in warm late-afternoon light, soft and natural"
IMAGE_STEPS = 4
# No seed: @cf/black-forest-labs/flux-1-schnell rejects one, and FLUX.2 klein accepts
# but ignores it (same seed gave different images when tested), so images are not reproducible.

# Gemini TTS returns raw 16-bit mono PCM at 24 kHz.
TTS_SAMPLE_RATE = 24000


def gemini_text(client, model: str) -> str:
    resp = client.models.generate_content(model=model, contents=TEXT_PROMPT)
    common.record_usage(resp)
    reply = (resp.text or "").strip()
    if not reply:
        raise RuntimeError("empty reply")
    return f"reply: {reply[:60]!r}"


def gemini_tts(client, model: str) -> str:
    resp = client.models.generate_content(
        model=model,
        contents=TTS_TEXT,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=TTS_VOICE)
                )
            ),
        ),
    )
    data = resp.candidates[0].content.parts[0].inline_data.data
    if not data:
        raise RuntimeError("no audio returned")

    # PCM followed by a C2PA provenance chunk: keep the chunk out of the sound (audio.py).
    pcm, c2pa = audio.split_c2pa(data)
    common.record_usage(resp, audio_s=round(len(pcm) / (2 * TTS_SAMPLE_RATE), 2))
    path = SMOKE_DIR / "tts.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(audio.tts_to_wav(data, TTS_SAMPLE_RATE))

    seconds = len(pcm) / (2 * TTS_SAMPLE_RATE)
    manifest = "with C2PA manifest" if c2pa else "no C2PA manifest"
    return f"{seconds:.1f}s of audio ({manifest}) -> {path.relative_to(common.REPO_ROOT)}"


def cloudflare_image(model: str, params: dict) -> str:
    account_id = common.get_secret("CF_ACCOUNT_ID")
    token = common.get_secret("CF_API_TOKEN")
    resp = requests.post(
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}",
        headers={"Authorization": f"Bearer {token}"},
        json=params,
        timeout=120,
    )
    if resp.status_code != 200:
        raise common.HTTPStatusError(resp.status_code, resp.text)
    body = resp.json()
    image_b64 = (body.get("result") or {}).get("image")
    if not image_b64:
        raise RuntimeError(f"no image in response: {str(body)[:300]}")

    data = base64.b64decode(image_b64)
    ext = ".png" if data.startswith(b"\x89PNG") else ".jpg"
    path = SMOKE_DIR / f"image{ext}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return f"{len(data) // 1024} KB image -> {path.relative_to(common.REPO_ROOT)}"


def report(stage: str, call) -> bool:
    """Run call() -> (model, detail) and print OK or FAIL. Returns whether it passed."""
    start = time.perf_counter()
    try:
        model, detail = call()
    except Exception as e:
        print(f"FAIL  {stage:<12} ({time.perf_counter() - start:.1f}s)\n      {common.describe_error(e)}")
        return False
    print(f"OK    {stage:<12} {model}  ({time.perf_counter() - start:.1f}s)  {detail}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--skip-tts", action="store_true", help="save today's TTS quota")
    args = parser.parse_args()

    # A one-word reply should take seconds; anything slower means the model is overloaded.
    text_client = common.gemini_client(timeout_s=30)
    tts_client = common.gemini_client(api_version="v1beta", timeout_s=60)
    tts_model = common.get_secret("GEMINI_TTS_MODEL")
    image_model = common.get_secret("CF_IMAGE_MODEL")
    image_params = {"prompt": IMAGE_PROMPT, "steps": IMAGE_STEPS}

    results = [
        report("smoke_text", lambda: common.with_fallback(
            common.text_models(), lambda m: gemini_text(text_client, m),
            stage="smoke_text", shot_id=None, params={"prompt": TEXT_PROMPT})),
    ]

    used = common.requests_since_reset(tts_model)
    budget = (f"{used}/{TTS_DAILY_LIMIT} TTS requests reached Google since the last reset; "
              f"next reset {common.describe_next_reset()}")
    if args.skip_tts or used >= TTS_DAILY_LIMIT:
        reason = "--skip-tts" if args.skip_tts else "daily budget used up"
        print(f"SKIP  smoke_tts    {tts_model}  ({reason}; {budget})")
    else:
        results.append(report("smoke_tts", lambda: (tts_model, common.logged_call(
            "smoke_tts", None, tts_model, {"text": TTS_TEXT, "voice": TTS_VOICE}, None,
            lambda: gemini_tts(tts_client, tts_model)))))
        print(f"      {common.requests_since_reset(tts_model)}/{TTS_DAILY_LIMIT} TTS requests since the last reset")

    results.append(report("smoke_image", lambda: (image_model, common.logged_call(
        "smoke_image", None, image_model, image_params, None,
        lambda: cloudflare_image(image_model, image_params)))))

    print(f"\n{sum(results)}/{len(results)} passed; logged to {common.RUNS_LOG.name}")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
