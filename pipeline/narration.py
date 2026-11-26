"""Generate narration audio for every shot with Gemini TTS, then report its timing.

Usage:
    python pipeline/narration.py [storyboard.json] [--force | --only s02,s06]

For each shot with narration, writes outputs/narration/<shot_id>.wav, plus <shot_id>.json
recording what made it. A line is only sent to TTS again if the line itself changed
(text, voice, model, sample rate). Changing the prompt template does not regenerate
existing audio: use --only to redo specific shots, or --force to redo all of them.

    --force          regenerate every line
    --only s02,s06   regenerate only these shots, ignoring their cache; other shots are
                     left as they are (not generated even if missing)

Every call is logged to runs.jsonl ("cached" when skipped) with the prompt template
version. The free tier allows about 10 TTS requests a day and 3 a minute, so calls are
spaced out and the run stops before going over the budget (GEMINI_TTS_DAILY_LIMIT,
default 10) counted since midnight Pacific.

Afterwards each file is measured with ffprobe and a table compares planned shot length
with actual audio length. A line whose audio is far longer than its text suggests
(more than 1.5x the other lines' seconds per character) gets a warning: that is how the
model reading the style instruction aloud shows up.

Before anything else, every WAV in outputs/narration (hand-trimmed copies too) is checked
for a C2PA provenance chunk inside its audio and repaired in place (pipeline/audio.py).
Afterwards any file whose last 0.3 s peaks above -1 dBFS fails the run.

Exit status: 0 if every line has audio that fits its shot and a clean ending, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio  # noqa: E402
import common  # noqa: E402
import validate  # noqa: E402

STAGE = "narration"
VOICE = "Kore"
SAMPLE_RATE = 24000  # Gemini TTS returns 16-bit mono PCM at 24 kHz
DAILY_LIMIT = common.tts_daily_limit()  # shared with smoke_test.py; warns above the documented 10
MIN_INTERVAL_S = 21.0  # free tier allows 3 TTS requests a minute
TIGHT_S = 0.8  # less spare time than this leaves no breathing room between lines
OUTLIER_RATIO = 1.5  # seconds-per-character this many times the others' average is suspicious

# Gemini TTS takes its style as a plain-language instruction before the text. Keep old
# versions here so runs.jsonl and <shot_id>.json stay readable.
PROMPT_TEMPLATES = {
    # 25 Nov 2026. The model sometimes spoke this instruction aloud in English before the
    # Amharic (s02, s06: audio about twice as long as the text). See FAILURES.md.
    "v1": "Read aloud in the voice of a warm, calm, unhurried storyteller:\n{text}",
    # 26 Nov 2026. Short "Say in a <style> voice:" form; only the Amharic follows the newline.
    "v2": "Say in a warm, calm, unhurried voice:\n{text}",
}
PROMPT_VERSION = "v2"

NARRATION_DIR = common.OUTPUTS_DIR / STAGE


def tts_prompt(text: str, version: str = PROMPT_VERSION) -> str:
    return PROMPT_TEMPLATES[version].format(text=text)


def line_key(text: str, model: str, voice: str = VOICE, sample_rate: int = SAMPLE_RATE) -> str:
    """Cache key for one line: what the audio must contain, not how we asked for it.

    The prompt template is deliberately left out, so improving the wording does not
    throw away good audio. It is recorded in <shot_id>.json and runs.jsonl instead.
    """
    return common.cache_key(STAGE, prompt=text, seed=None, model=model,
                            settings={"voice": voice, "sample_rate": sample_rate})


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
    data = resp.candidates[0].content.parts[0].inline_data.data
    if not data:
        raise RuntimeError("TTS returned no audio")
    # The bytes are PCM followed by a C2PA provenance chunk; keep the chunk out of the sound.
    pcm, _ = audio.split_c2pa(data)
    common.record_usage(resp, audio_s=round(len(pcm) / (2 * SAMPLE_RATE), 2))  # tokens + audio length
    return audio.tts_to_wav(data, SAMPLE_RATE)


def audio_for(shot_id: str) -> Path | None:
    """The narration file a shot uses: a hand-trimmed <id>_trimmed.wav if present, else <id>.wav."""
    for name in (f"{shot_id}_trimmed.wav", f"{shot_id}.wav"):
        path = NARRATION_DIR / name
        if path.is_file():
            return path
    return None


def repair_all() -> None:
    """Move C2PA manifests out of the audio of every WAV in outputs/narration (no TTS calls)."""
    for path in sorted(NARRATION_DIR.glob("*.wav")):
        moved = audio.repair_wav(path)
        if moved:
            print(f"  repaired {path.name}: moved {moved} bytes of C2PA manifest out of the audio "
                  f"({moved / (2 * SAMPLE_RATE) * 1000:.0f} ms of noise removed)")
        cut = audio.trim_trailing_silence(path)
        if cut:
            print(f"  trimmed {path.name}: {cut:.2f}s of trailing silence (keeps {audio.TRAIL_KEEP_S:g}s)")


TRIM_FADE_S = 0.03  # fade-in at the cut, so it never starts with a click


def apply_trims(storyboard: dict) -> None:
    """Write <id>_trimmed.wav from <id>.wav for shots with narration_trim_start_s (no TTS calls).

    The cut point lives in storyboard.json, so the trimmed copy is remade whenever the source
    take or the trim changes, instead of being a hand-made file (DESIGN.md, test 2).
    """
    for shot in storyboard["shots"]:
        sid, start = shot["id"], shot.get("narration_trim_start_s")
        src, out = NARRATION_DIR / f"{sid}.wav", NARRATION_DIR / f"{sid}_trimmed.wav"
        meta = NARRATION_DIR / f"{sid}_trimmed.json"
        if start is None:
            if out.is_file():
                print(f"  warning: {out.name} exists but storyboard.json sets no narration_trim_start_s "
                      f"for {sid}; the film uses this hand-made copy")
            continue
        if not src.is_file():
            continue  # no take yet; generate() reports it
        settings = {"start_s": start, "fade_in_s": TRIM_FADE_S, "sample_rate": SAMPLE_RATE}
        key = common.cache_key("narration_trim", prompt="", seed=None, model="ffmpeg",
                               settings=settings, input_files=[src])
        if out.is_file() and (read_meta(meta) or {}).get("cache_key") == key:
            continue
        tmp = out.with_name(out.stem + ".tmp.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start}", "-i", str(src),
                        "-af", f"afade=t=in:d={TRIM_FADE_S}", "-map_metadata", "-1",
                        "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(tmp)], check=True)
        os.replace(tmp, out)
        atomic_write(meta, (json.dumps({"cache_key": key, "source": src.name, **settings}, indent=2) + "\n").encode())
        print(f"  trimmed {sid}: {src.name} from {start:g}s -> {out.name} ({ffprobe_duration(out):.2f}s)")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def read_meta(meta: Path) -> dict | None:
    try:
        return json.loads(meta.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def is_cached(wav: Path, meta: Path, key: str) -> bool:
    """Existing audio is valid if it was made from the same line, voice, model and rate.

    The key is recomputed from the fields recorded in <shot_id>.json, so files written
    before the key format changed (which hashed the whole prompt) are still recognised.
    """
    if not (wav.is_file() and wav.stat().st_size > 0):
        return False
    m = read_meta(meta)
    if not m:
        return False
    try:
        return line_key(m["text"], m["model"], m["voice"], m["sample_rate"]) == key
    except KeyError:
        return False


def template_of(meta: Path) -> str | None:
    """Prompt template version that made this audio; files from before versioning are v1."""
    m = read_meta(meta)
    return None if m is None else m.get("prompt_template", "v1")


def speakable_chars(text: str) -> int:
    """Letters and digits only: Ethiopic syllables count, spaces and ።፣፤፦«» do not."""
    return sum(1 for c in text if c.isalnum())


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


def parse_only(value: str | None, storyboard: dict) -> set[str] | None:
    if value is None:
        return None
    ids = {s.strip() for s in value.split(",") if s.strip()}
    shots = {s["id"]: s for s in storyboard["shots"]}
    unknown = sorted(ids - shots.keys())
    if unknown:
        sys.exit(f"error: --only: unknown shot id(s): {', '.join(unknown)} (known: {', '.join(shots)})")
    silent = sorted(i for i in ids if not shots[i]["narration"].strip())
    if silent:
        sys.exit(f"error: --only: shot(s) without narration: {', '.join(silent)}")
    if not ids:
        sys.exit("error: --only needs at least one shot id")
    return ids


def generate(storyboard: dict, force: bool, only: set[str] | None = None) -> dict[str, str]:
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

        key = line_key(text, model)
        wav, meta = NARRATION_DIR / f"{sid}.wav", NARRATION_DIR / f"{sid}.json"
        base = {"text": text, "voice": VOICE, "sample_rate": SAMPLE_RATE}
        regenerate = force or (only is not None and sid in only)

        if not regenerate and is_cached(wav, meta, key):
            common.log_call(STAGE, sid, model, {**base, "prompt_template": template_of(meta)}, None, 0,
                            status="cached")
            status[sid] = "cached"
            print(f"  {sid}: cached ({template_of(meta)})")
            continue
        if only is not None and sid not in only:
            status[sid] = not_made(sid, wav, meta, key, "not in --only")
            continue

        used = common.requests_since_reset(model)
        if quota_hit or used >= DAILY_LIMIT:
            why = "Google's daily quota" if quota_hit else f"budget: {used}/{DAILY_LIMIT} requests since reset"
            status[sid] = not_made(sid, wav, meta, key, why)
            continue

        wait = MIN_INTERVAL_S - (time.monotonic() - last_call)
        if last_call and wait > 0:
            time.sleep(wait)
        client = client or common.gemini_client(api_version="v1beta", timeout_s=60)
        params = {**base, "prompt_template": PROMPT_VERSION, "quota_used_before": used, "quota_limit": DAILY_LIMIT}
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
        record = {"cache_key": key, "model": model, **params, "prompt": PROMPT_TEMPLATES[PROMPT_VERSION]}
        atomic_write(meta, json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))
        status[sid] = "generated"
        print(f"  {sid}: generated ({PROMPT_VERSION})")

    return status


def report(storyboard: dict, status: dict[str, str]) -> tuple[bool, dict[str, float]]:
    """Print shot vs planned vs actual duration. Returns (every line fits, {shot_id: seconds})."""
    print(f"\n{'shot':<6}{'planned':>9}{'audio':>9}{'spare':>8}  result")
    total_planned = total_audio = 0.0
    all_fit = True
    durations: dict[str, float] = {}
    for shot in storyboard["shots"]:
        sid, planned = shot["id"], float(shot["duration_s"])
        total_planned += planned
        meta = NARRATION_DIR / f"{sid}.json"
        wav = audio_for(sid) or NARRATION_DIR / f"{sid}.wav"  # what the film uses (trimmed copy if any)
        st = status.get(sid)

        if st == "silent":
            print(f"{sid:<6}{planned:>8.1f}s{'-':>9}{'-':>8}  silent shot")
            continue
        if st not in ("generated", "cached", "stale") or not wav.is_file():
            all_fit = False
            reason = {"error": "not generated (error)", "not in --only": "not generated (not in --only)"}.get(
                st, "not generated (daily TTS budget)")
            print(f"{sid:<6}{planned:>8.1f}s{'-':>9}{'-':>8}  {reason}")
            continue

        actual = durations[sid] = ffprobe_duration(wav)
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
        trimmed = ", trimmed" if wav.stem.endswith("_trimmed") else ""
        print(f"{sid:<6}{planned:>8.1f}s{actual:>8.1f}s{spare:>7.1f}s  {result}  ({st}, {template_of(meta)}{trimmed})")

    print(f"{'total':<6}{total_planned:>8.1f}s{total_audio:>8.1f}s")
    return all_fit, durations


def check_outliers(storyboard: dict, durations: dict[str, float]) -> list[str]:
    """Warn about lines much slower per character than the rest; return their ids."""
    rate = {}
    for shot in storyboard["shots"]:
        chars = speakable_chars(shot["narration"])
        if shot["id"] in durations and chars:
            rate[shot["id"]] = durations[shot["id"]] / chars
    if len(rate) < 3:
        return []  # too few lines to say what "normal" is

    flagged = []
    for sid, r in rate.items():
        others = [v for k, v in rate.items() if k != sid]
        avg = sum(others) / len(others)
        if r > OUTLIER_RATIO * avg:
            flagged.append(sid)
            print(f"WARNING {sid}: {r:.3f} s/char is {r / avg:.1f}x the other lines' average ({avg:.3f} s/char). "
                  f"The model may have spoken the style instruction aloud; listen to "
                  f"{(NARRATION_DIR / f'{sid}.wav').relative_to(common.REPO_ROOT)} and regenerate with --only {sid}.")
    return flagged


def print_budget(when: str) -> None:
    model = common.get_secret("GEMINI_TTS_MODEL")
    used = common.requests_since_reset(model)
    print(f"{when}: {used}/{DAILY_LIMIT} TTS requests reached Google since the last reset "
          f"(midnight {common.QUOTA_TZ}). Next reset: {common.describe_next_reset()}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate narration audio with Gemini TTS.")
    parser.add_argument("storyboard", nargs="?", default=str(validate.DEFAULT_STORYBOARD))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--force", action="store_true", help="regenerate every line, ignoring the cache")
    group.add_argument("--only", metavar="IDS",
                       help="comma-separated shot ids to regenerate (e.g. s02,s06); other shots untouched")
    args = parser.parse_args()

    if not shutil.which("ffprobe"):
        sys.exit("error: ffprobe not found on PATH (install FFmpeg)")

    storyboard = load_storyboard(Path(args.storyboard))
    only = parse_only(args.only, storyboard)
    print(f"Narration: {common.get_secret('GEMINI_TTS_MODEL')}, voice {VOICE}, "
          f"prompt {PROMPT_VERSION}: {PROMPT_TEMPLATES[PROMPT_VERSION].splitlines()[0]!r}")
    if only:
        print(f"Regenerating only: {', '.join(sorted(only))}")
    print_budget("Before")
    repair_all()
    status = generate(storyboard, args.force, only)
    apply_trims(storyboard)
    ok, durations = report(storyboard, status)
    check_outliers(storyboard, durations)
    tail = audio.tail_problems(sorted(NARRATION_DIR.glob("*.wav")))
    for problem in tail:
        print(f"FAIL {problem}: non-audio bytes at the end of the file?")
    ok = ok and not tail
    print_budget("After")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
