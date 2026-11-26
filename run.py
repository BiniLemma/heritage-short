"""Make the whole film: every stage in order, each skipping work whose inputs didn't change.

Usage:
    python run.py                 # or: make film
    python run.py --from shots    # start at a later stage

Stages:
    validate    storyboard.json against the schema, ids and the 60-90 s length rule
    narration   Gemini TTS per line (cached by text, voice, model); repairs WAVs, checks endings
    keyframes   FLUX keyframe per shot (cached by prompt and settings)
    shots       Wan clip or Ken Burns move per shot (cached by input hash)
    music       uses the chosen, cached track; new music is made on Kaggle/Colab (see note)
    assemble    mix, subtitles, loudness, both exports (cached by input hash)

Each stage runs as its own process; the run stops at the first stage that fails.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PIPELINE = ROOT / "pipeline"
sys.path.insert(0, str(PIPELINE))

STAGES = ["validate", "narration", "keyframes", "shots", "music", "assemble"]
COMMANDS = {
    "validate": ["validate.py"],
    "narration": ["narration.py"],
    "keyframes": ["keyframes.py", "shots"],  # reference candidates are a manual pick step
    "shots": ["shots.py"],
    "assemble": ["assemble.py"],
}

MUSIC_NOTE = """\
Note: music is not generated here. ACE-Step needs a GPU, so new candidates are made with
kaggle/music_acestep.ipynb on a free Kaggle or Colab T4. Put the chosen file in outputs/music/
and set DEFAULT_MUSIC in pipeline/assemble.py (or pass --music to assemble.py)."""


def run_script(args: list[str]) -> int:
    return subprocess.run([sys.executable, str(PIPELINE / args[0]), *args[1:]], cwd=ROOT).returncode


def music_stage() -> int:
    import assemble   # noqa: E402  (DEFAULT_MUSIC: the chosen track)
    import narration  # noqa: E402
    import validate   # noqa: E402

    print(MUSIC_NOTE)
    track = assemble.DEFAULT_MUSIC
    if not track.is_file():
        print(f"error: chosen track {track.relative_to(ROOT)} is missing")
        return 1
    film_s = validate.film_length_s(validate.load_json(validate.DEFAULT_STORYBOARD))
    music_s = narration.ffprobe_duration(track)
    print(f"Using cached track {track.relative_to(ROOT)}: {music_s:.1f}s for a {film_s:.1f}s film")
    if music_s < film_s:
        print(f"warning: the track is {film_s - music_s:.1f}s shorter than the film; the end will be silent")
    if not music_logged(track.name):
        print(f"warning: runs.jsonl has no log line for {track.name}, so its GPU time is missing from "
              f"COSTS.md. Run: python pipeline/merge_logs.py (reads the record stored in the WAV or "
              f"a downloaded runs_music.jsonl)")
    return 0


def music_logged(file_name: str) -> bool:
    import json
    log = ROOT / "runs.jsonl"
    if not log.is_file():
        return False
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("stage") == "music" and (r.get("parameters") or {}).get("file") == file_name:
            return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Run every pipeline stage in order.")
    parser.add_argument("--from", dest="start", choices=STAGES, default=STAGES[0], help="first stage to run")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # stage headers appear before each stage's own output

    started = time.time()
    timings = []
    for stage in STAGES[STAGES.index(args.start):]:
        print(f"\n=== {stage} " + "=" * (60 - len(stage)))
        t0 = time.time()
        code = music_stage() if stage == "music" else run_script(COMMANDS[stage])
        timings.append((stage, time.time() - t0))
        if code != 0:
            print(f"\nStopped: stage '{stage}' failed (exit {code}). Fix it, then: python run.py --from {stage}")
            sys.exit(code)

    print("\n=== done " + "=" * 56)
    for stage, seconds in timings:
        print(f"  {stage:<10} {seconds:6.1f}s")
    print(f"  {'total':<10} {time.time() - started:6.1f}s  ->  outputs/final/film_16x9.mp4, film_9x16.mp4")


if __name__ == "__main__":
    main()
