"""Generate narration audio for every shot with Gemini TTS, then report its timing.

Usage:
    python pipeline/narration.py [storyboard.json] [--force]

For each shot with narration, writes outputs/narration/<shot_id>.wav. A line is only sent
to TTS again if its inputs changed (text, style, voice, model); the inputs' hash is kept
beside the audio in <shot_id>.json. --force regenerates everything.

Every call is logged to runs.jsonl ("cached" when skipped). The free tier allows about
10 TTS requests a day and 3 a minute, so calls are spaced out and the run stops before
going over today's budget (GEMINI_TTS_DAILY_LIMIT, default 10); rerun after midnight
Pacific to finish. Afterwards each file is measured with ffprobe and a table compares
planned shot length with actual audio length.

Exit status: 0 if every line has audio that fits its shot, 1 otherwise.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import validate  # noqa: E402

STAGE = "narration"
STYLE = "warm, calm, unhurried storyteller"
VOICE = "Kore"
SAMPLE_RATE = 24000  # Gemini TTS returns 16-bit mono PCM at 24 kHz
DAILY_LIMIT = int(os.environ.get("GEMINI_TTS_DAILY_LIMIT", "10"))
MIN_INTERVAL_S = 21.0  # free tier allows 3 TTS requests a minute
TIGHT_S = 0.8  # less spare time than this leaves no breathing room between lines

NARRATION_DIR = common.OUTPUTS_DIR / STAGE


def tts_prompt(text: str) -> str:
    """Gemini TTS takes its style as a natural-language instruction before the text."""
    return f"Read aloud in the voice of a {STYLE}:\n{text}"


def synthesize(client, model: str, text: str) -> bytes:
    resp = client.models.generate_content(
        model=model,
        contents=tts_prompt(text),
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE)
                )
            ),
        ),
    )
    pcm = resp.candidates[0].content.parts[0].inline_data.data
    if not pcm:
        raise RuntimeError("TTS returned no audio")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def is_cached(wav: Path, meta: Path, key: str) -> bool:
    if not (wav.is_file() and wav.stat().st_size > 0 and meta.is_file()):
        return False
    try:
        return json.loads(meta.read_text(encoding="utf-8")).get("cache_key") == key
    except (ValueError, OSError):
        return False


def ffprobe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def load_storyboard(path: Path) -> dict:
    storyboard = validate.load_json(path)
    problems = validate.schema_errors(storyboard, validate.load_json(validate.SCHEMA_PATH))
    problems = problems or validate.extra_checks(storyboard)
    if problems:
        sys.exit(f"storyboard is invalid; run pipeline/validate.py for details ({len(problems)} problem(s))")
    return storyboard


def generate(storyboard: dict, force: bool) -> dict[str, str]:
    """Make or reuse audio for every narrated shot. Returns {shot_id: status}."""
    model = common.get_secret("GEMINI_TTS_MODEL")
    client = None
    last_call = 0.0
    quota_hit = False
    status: dict[str, str] = {}

    def not_made(sid: str, wav: Path, meta: Path, key: str, why: str) -> str:
        """Status for a line that could not be (re)generated: keep audio that still matches."""
        if is_cached(wav, meta, key):
            print(f"  {sid}: kept existing audio ({why})")
            return "cached"
        if wav.is_file():
            print(f"  {sid}: STALE: line changed but not regenerated ({why})")
            return "stale"
        print(f"  {sid}: not generated ({why})")
        return why

    for shot in storyboard["shots"]:
        sid, text = shot["id"], shot["narration"].strip()
        if not text:
            status[sid] = "silent"
            continue

        settings = {"voice": VOICE, "style": STYLE, "sample_rate": SAMPLE_RATE}
        key = common.cache_key(STAGE, prompt=tts_prompt(text), seed=None, model=model, settings=settings)
        wav, meta = NARRATION_DIR / f"{sid}.wav", NARRATION_DIR / f"{sid}.json"
        params = {"text": text, **settings}

        if not force and is_cached(wav, meta, key):
            common.log_call(STAGE, sid, model, params, None, 0, status="cached")
            status[sid] = "cached"
            print(f"  {sid}: cached")
            continue

        used = common.calls_today(model)
        if quota_hit or used >= DAILY_LIMIT:
            why = "Google's daily quota" if quota_hit else f"budget: {used}/{DAILY_LIMIT} TTS requests used today"
            status[sid] = not_made(sid, wav, meta, key, why)
            continue

        wait = MIN_INTERVAL_S - (time.monotonic() - last_call)
        if last_call and wait > 0:
            time.sleep(wait)
        client = client or common.gemini_client(api_version="v1beta", timeout_s=60)
        try:
            audio = common.logged_call(STAGE, sid, model, params, None, lambda: synthesize(client, model, text))
        except Exception as e:
            print(f"  {sid}: FAILED  {common.describe_error(e)}")
            if common.is_daily_quota(e):
                quota_hit = True
                print("  daily quota reached; no more TTS calls this run. Rerun after midnight Pacific.")
            status[sid] = not_made(sid, wav, meta, key, "error")
            continue
        finally:
            last_call = time.monotonic()

        atomic_write(wav, audio)
        atomic_write(meta, json.dumps({"cache_key": key, "model": model, **params}, ensure_ascii=False, indent=2).encode("utf-8"))
        status[sid] = "generated"
        print(f"  {sid}: generated")

    return status


def report(storyboard: dict, status: dict[str, str]) -> bool:
    """Print shot vs planned vs actual duration. Returns True if every line fits."""
    print(f"\n{'shot':<6}{'planned':>9}{'audio':>9}{'spare':>8}  result")
    total_planned = total_audio = 0.0
    all_fit = True
    for shot in storyboard["shots"]:
        sid, planned = shot["id"], float(shot["duration_s"])
        total_planned += planned
        wav = NARRATION_DIR / f"{sid}.wav"
        st = status.get(sid)

        if st == "silent":
            print(f"{sid:<6}{planned:>8.1f}s{'-':>9}{'-':>8}  silent shot")
            continue
        if st not in ("generated", "cached", "stale") or not wav.is_file():
            all_fit = False
            reason = "not generated (error)" if st == "error" else "not generated (daily TTS budget)"
            print(f"{sid:<6}{planned:>8.1f}s{'-':>9}{'-':>8}  {reason}")
            continue

        actual = ffprobe_duration(wav)
        total_audio += actual
        spare = planned - actual
        if st == "stale":
            result, all_fit = "STALE: old audio for a changed line", False
        elif spare < 0:
            result, all_fit = f"OVER by {-spare:.1f}s", False
        elif spare < TIGHT_S:
            result = "tight"
        else:
            result = "fits"
        print(f"{sid:<6}{planned:>8.1f}s{actual:>8.1f}s{spare:>7.1f}s  {result}  ({st})")

    print(f"{'total':<6}{total_planned:>8.1f}s{total_audio:>8.1f}s")
    return all_fit


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate narration audio with Gemini TTS.")
    parser.add_argument("storyboard", nargs="?", default=str(validate.DEFAULT_STORYBOARD))
    parser.add_argument("--force", action="store_true", help="regenerate every line, ignoring the cache")
    args = parser.parse_args()

    if not shutil.which("ffprobe"):
        sys.exit("error: ffprobe not found on PATH (install FFmpeg)")

    storyboard = load_storyboard(Path(args.storyboard))
    print(f"Narration: {common.get_secret('GEMINI_TTS_MODEL')}, voice {VOICE}, style \"{STYLE}\"")
    status = generate(storyboard, args.force)
    ok = report(storyboard, status)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
