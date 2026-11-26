"""Radio cut: the narration laid out on the film's timeline over black, to judge pacing by ear.

Usage:
    python pipeline/radio_cut.py [storyboard.json]

Makes outputs/radio_cut.mp4: a black 1920x1080 (16:9) video, each shot's narration placed
at that shot's start time, over a quiet placeholder music bed (a soft low sine pad in the
storyboard's key, made by FFmpeg; no music model). The video runs for every shot plus the
3 s end card. Narration comes from outputs/narration/<shot_id>_trimmed.wav when it exists,
otherwise <shot_id>.wav (run pipeline/narration.py first).

Every line gets a 20 ms fade in and out. Refuses to build if any narration file's last
0.3 s peaks above -1 dBFS (the sign of non-audio bytes at the end; see FAILURES.md).
Prints the timeline, and warns about a line that runs into the next shot.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio  # noqa: E402
import common  # noqa: E402
import narration  # noqa: E402
import validate  # noqa: E402

OUTPUT = common.OUTPUTS_DIR / "radio_cut.mp4"
WIDTH, HEIGHT, FPS = 1920, 1080, 24
SAMPLE_RATE = 48000
MUSIC_GAIN_DB = -24  # measured ~24 dB under the voice (-41 vs -17 dB mean): audible, still a bed
FADE_IN_S, FADE_OUT_S = 2.0, 3.0
LINE_FADE_S = 0.02  # 20 ms in/out on every narration line: no clicks at the edges

# Root, fifth, octave and third of each key's tonic, low enough to sit under a voice.
_NOTE_HZ = {"C": 65.41, "C#": 69.30, "Db": 69.30, "D": 73.42, "D#": 77.78, "Eb": 77.78, "E": 82.41,
            "F": 87.31, "F#": 92.50, "Gb": 92.50, "G": 98.00, "G#": 103.83, "Ab": 103.83, "A": 110.00,
            "A#": 116.54, "Bb": 116.54, "B": 123.47}


def pad_expression(key: str) -> str:
    """aevalsrc expression for a soft pad: tonic, fifth, octave and third, slowly breathing."""
    tonic, mode = key.split()
    root = _NOTE_HZ[tonic]
    third = root * (2 ** (3 / 12) if mode == "minor" else 2 ** (4 / 12)) * 2  # third, an octave up
    partials = [(root, 1.0), (root * 1.5, 0.6), (root * 2, 0.5), (third, 0.35)]
    tone = "+".join(f"{amp}*sin(2*PI*{hz:.2f}*t)" for hz, amp in partials)
    # Slow 0.08 Hz swell so the bed does not sound like a test tone.
    return f"({tone})*(0.75+0.25*sin(2*PI*0.08*t))/2.45"


def build_command(storyboard: dict, lines: list[tuple[float, Path, float]], total_s: float) -> list[str]:
    key = storyboard["music"]["key"]
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=black:s={WIDTH}x{HEIGHT}:r={FPS}:d={total_s:.3f}",
        "-f", "lavfi", "-i", f"aevalsrc='{pad_expression(key)}':s={SAMPLE_RATE}:d={total_s:.3f}",
    ]
    for _, path, _ in lines:
        cmd += ["-i", str(path)]

    filters = [
        f"[1:a]lowpass=f=900,volume={MUSIC_GAIN_DB}dB,"
        f"afade=t=in:d={FADE_IN_S},afade=t=out:st={total_s - FADE_OUT_S:.3f}:d={FADE_OUT_S},"
        f"aformat=sample_rates={SAMPLE_RATE}:channel_layouts=stereo[music]"
    ]
    labels = ["[music]"]
    for i, (start, _, length) in enumerate(lines):
        ms = round(start * 1000)
        filters.append(
            f"[{i + 2}:a]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,"
            f"afade=t=in:d={LINE_FADE_S},afade=t=out:st={max(0.0, length - LINE_FADE_S):.3f}:d={LINE_FADE_S},"
            f"adelay={ms}:all=1[n{i}]"
        )
        labels.append(f"[n{i}]")
    # normalize=0 keeps each input at its own level instead of dividing by the input count.
    # Limit to -1 dB. level=0 turns off alimiter's auto-level, which otherwise raises the
    # limited signal back to 0 dBFS.
    filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=first,"
                   f"alimiter=limit=0.89:level=0[aout]")

    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "30", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-t", f"{total_s:.3f}", "-movflags", "+faststart",
        str(OUTPUT),
    ]
    return cmd


def main() -> None:
    if not shutil.which("ffmpeg"):
        sys.exit("error: ffmpeg not found on PATH (install FFmpeg)")
    storyboard_path = Path(sys.argv[1]) if len(sys.argv) > 1 else validate.DEFAULT_STORYBOARD
    storyboard = narration.load_storyboard(storyboard_path)

    for problem in validate.length_checks(storyboard):
        print(f"WARNING {problem} (making the radio cut anyway)")

    lines: list[tuple[float, Path, float]] = []
    missing = []
    start = 0.0
    print(f"{'shot':<6}{'start':>8}{'length':>8}{'voice':>8}  file")
    for shot in storyboard["shots"]:
        sid, length = shot["id"], float(shot["duration_s"])
        src = narration.audio_for(sid) if shot["narration"].strip() else None
        if src is None:
            if shot["narration"].strip():
                missing.append(sid)
            print(f"{sid:<6}{start:>7.1f}s{length:>7.1f}s{'-':>8}  {'(silent)' if not shot['narration'].strip() else 'MISSING'}")
        else:
            voice = narration.ffprobe_duration(src)
            note = f"  WARNING: runs {voice - length:.1f}s into the next shot" if voice > length else ""
            print(f"{sid:<6}{start:>7.1f}s{length:>7.1f}s{voice:>7.1f}s  {src.name}{note}")
            lines.append((start, src, voice))
        start += length

    total_s = validate.film_length_s(storyboard)
    print(f"{'end':<6}{start:>7.1f}s{validate.END_CARD_S:>7.1f}s{'-':>8}  (end card)")
    if missing:
        sys.exit(f"error: no narration audio for {', '.join(missing)}; run pipeline/narration.py first")

    bad_tails = audio.tail_problems([path for _, path, _ in lines])
    if bad_tails:
        listing = "\n  ".join(bad_tails)
        sys.exit(f"error: narration files end in non-audio bytes (the radio cut would click):\n  {listing}\n"
                 f"Run pipeline/narration.py, which repairs them.")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    result = subprocess.run(build_command(storyboard, lines, total_s), capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"error: ffmpeg failed:\n{result.stderr.strip()}")
    print(f"\nWrote {OUTPUT.relative_to(common.REPO_ROOT)}: {narration.ffprobe_duration(OUTPUT):.1f}s, "
          f"{OUTPUT.stat().st_size // 1024} KB, in {time.perf_counter() - t0:.1f}s")


if __name__ == "__main__":
    main()
