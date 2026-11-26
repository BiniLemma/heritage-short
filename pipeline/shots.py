"""One video per shot, exactly duration_s long, 1280x720 at 24 fps: outputs/shots/<shot_id>.mp4.

Usage:
    python pipeline/shots.py [--only s01,s07] [--force]

Per shot:
  * outputs/clips/<shot_id>.mp4 exists (a Wan 2.2 clip): drop the first and last 0.3 s
    (Wan's start and end frames are the weakest), then fit it to duration_s:
      - slow it down by up to MAX_SLOW (2x); slower than that looks like a slideshow;
      - if it is still too short, play it forward then backward ("ping-pong") as often as
        needed. A plain loop would jump from the last frame back to the first.
  * no clip: a Ken Burns move on outputs/keyframes/<shot_id>.png with FFmpeg zoompan. The
    move follows the shot's position in the storyboard (zoom in, zoom out, pan, repeat), so
    consecutive shots never repeat the same move.

Outputs are cached by input hash: the source file's content, duration_s and every setting
below. Every shot is logged to runs.jsonl ("cached" when skipped).
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import narration  # noqa: E402  (load_storyboard, ffprobe_duration, atomic_write)
import validate  # noqa: E402

STAGE = "shots"
CLIPS_DIR = common.OUTPUTS_DIR / "clips"
KEYFRAMES_DIR = common.OUTPUTS_DIR / "keyframes"
SHOTS_DIR = common.OUTPUTS_DIR / "shots"

WIDTH, HEIGHT, FPS = 1280, 720, 24  # the keyframes' native size; assembly scales up if needed
TRIM_S = 0.3        # cut from each end of a Wan clip
MAX_SLOW = 2.0      # slow a clip down at most this much before ping-ponging it
KB_ZOOM = 0.12      # Ken Burns: 12% zoom over the shot
KB_MOVES = ("zoom_in", "zoom_out", "pan")
KB_SUPERSAMPLE = 4  # zoompan rounds its crop to whole pixels; working at 4x stops the jitter
ENCODE = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-an"]


def run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[-500:]}")


def clip_plan(clip_s: float, duration_s: float) -> dict:
    """How to fit a trimmed clip of clip_s seconds to duration_s."""
    usable = clip_s - 2 * TRIM_S
    if usable <= 0.2:
        raise ValueError(f"clip is {clip_s:.2f}s: too short to trim {TRIM_S}s from each end")
    slow = min(MAX_SLOW, max(1.0, duration_s / usable))
    played = usable * slow
    # Forward, backward, forward... each pass after the first repeats one boundary frame, which
    # is negligible at 24 fps.
    passes = max(1, math.ceil(duration_s / played - 1e-9))
    return {"start_s": TRIM_S, "end_s": round(clip_s - TRIM_S, 3), "usable_s": round(usable, 3),
            "slow": round(slow, 3), "passes": passes}


def wan_filter(plan: dict, frames: int) -> str:
    fit = (f"trim=start={plan['start_s']}:end={plan['end_s']},"
           f"setpts={plan['slow']}*(PTS-STARTPTS),fps={FPS},"
           f"scale={WIDTH}:{HEIGHT}:flags=lanczos,setsar=1")
    if plan["passes"] == 1:
        return f"[0:v]{fit},trim=end_frame={frames}[v]"
    # Split the fitted clip into a forward and a reversed copy; concat them alternately.
    n = plan["passes"]
    n_fwd, n_rev = (n + 1) // 2, n // 2

    def copies(src: str, label: str, count: int, pre: str = "") -> str:
        outs = "".join(f"[{label}{i}]" for i in range(count))
        return f"{src}{pre}split={count}{outs}" if count > 1 else f"{src}{pre}null{outs}"

    parts = [f"[0:v]{fit},split=2[f][r]", copies("[f]", "f", n_fwd), copies("[r]", "r", n_rev, "reverse,")]
    order = "".join(f"[f{i // 2}]" if i % 2 == 0 else f"[r{i // 2}]" for i in range(n))
    parts.append(f"{order}concat=n={n}:v=1:a=0,trim=end_frame={frames}[v]")
    return ";".join(parts)


def ken_burns_filter(move: str, frames: int) -> str:
    last = max(1, frames - 1)
    t = f"(on/{last})"
    z0, z1 = 1.0, 1.0 + KB_ZOOM
    centre_x, centre_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if move == "zoom_in":
        z, x, y = f"{z0}+{KB_ZOOM}*{t}", centre_x, centre_y
    elif move == "zoom_out":
        z, x, y = f"{z1}-{KB_ZOOM}*{t}", centre_x, centre_y
    else:  # pan left to right at a fixed zoom
        z, x, y = f"{z1}", f"(iw-iw/zoom)*{t}", centre_y
    sw, sh = WIDTH * KB_SUPERSAMPLE, HEIGHT * KB_SUPERSAMPLE
    return (f"[0:v]scale={sw}:{sh}:flags=lanczos,setsar=1,"
            f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS},"
            f"trim=end_frame={frames}[v]")


def make_shot(index: int, shot: dict, frames: int, force: bool) -> str:
    """frames comes from the shot's rounded start and end on the film timeline, so cuts never drift."""
    sid, duration = shot["id"], float(shot["duration_s"])
    clip, keyframe = CLIPS_DIR / f"{sid}.mp4", KEYFRAMES_DIR / f"{sid}.png"

    if clip.is_file():
        source, kind = clip, "wan_clip"
        clip_s = narration.ffprobe_duration(clip)
        plan = clip_plan(clip_s, duration)
        settings = {"trim_s": TRIM_S, "max_slow": MAX_SLOW, **plan}
        params_note = (f"Wan clip {clip_s:.2f}s, trimmed to {plan['usable_s']:.2f}s, slowed {plan['slow']:g}x"
                       + (f", ping-pong x{plan['passes']}" if plan["passes"] > 1 else ""))
        build = lambda out: run_ffmpeg(["-i", str(clip), "-filter_complex", wan_filter(plan, frames),
                                        "-map", "[v]", "-frames:v", str(frames), "-r", str(FPS), *ENCODE, str(out)])
    elif keyframe.is_file():
        source, kind = keyframe, "ken_burns"
        move = KB_MOVES[index % len(KB_MOVES)]
        settings = {"move": move, "zoom": KB_ZOOM, "supersample": KB_SUPERSAMPLE}
        params_note = f"Ken Burns {move.replace('_', ' ')} on the keyframe"
        build = lambda out: run_ffmpeg(["-loop", "1", "-i", str(keyframe), "-filter_complex",
                                        ken_burns_filter(move, frames), "-map", "[v]", "-frames:v", str(frames),
                                        "-r", str(FPS), *ENCODE, str(out)])
    else:
        print(f"  {sid}: FAILED  no clip and no keyframe")
        common.log_call(STAGE, sid, "ffmpeg", {"duration_s": duration}, None, 0, status="error",
                        error="no clip and no keyframe")
        return "error"

    settings.update(kind=kind, duration_s=duration, frames=frames, width=WIDTH, height=HEIGHT, fps=FPS,
                    encode=" ".join(ENCODE))
    key = common.cache_key(STAGE, prompt="", seed=None, model="ffmpeg", settings=settings, input_files=[source])
    out, meta = SHOTS_DIR / f"{sid}.mp4", SHOTS_DIR / f"{sid}.json"
    params = {"source": str(source.relative_to(common.REPO_ROOT)), **settings}
    model = f"ffmpeg ({kind})"

    if not force and out.is_file():
        try:
            if json.loads(meta.read_text(encoding="utf-8")).get("cache_key") == key:
                common.log_call(STAGE, sid, model, params, None, 0, status="cached")
                print(f"  {sid}: cached  ({params_note})")
                return "cached"
        except (OSError, ValueError):
            pass

    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{sid}.partial.mp4")
    start = time.time()
    try:
        build(tmp)
        got = narration.ffprobe_duration(tmp)
        if abs(got - frames / FPS) > 1.5 / FPS:
            raise RuntimeError(f"made {got:.3f}s, expected {frames / FPS:.3f}s")
        tmp.replace(out)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        common.log_call(STAGE, sid, model, params, None, time.time() - start, status="error", error=e)
        print(f"  {sid}: FAILED  {common.describe_error(e)}")
        return "error"
    latency = time.time() - start
    common.log_call(STAGE, sid, model, params, None, latency)
    narration.atomic_write(meta, json.dumps({"cache_key": key, **params}, indent=2).encode("utf-8"))
    print(f"  {sid}: made {out.relative_to(common.REPO_ROOT)}  {duration:g}s  ({params_note}, {latency:.1f}s)")
    return "generated"


def main() -> None:
    parser = argparse.ArgumentParser(description="Make one fitted video per shot.")
    parser.add_argument("--storyboard", default=str(validate.DEFAULT_STORYBOARD))
    parser.add_argument("--only", metavar="IDS", help="comma-separated shot ids to remake, ignoring their cache")
    parser.add_argument("--force", action="store_true", help="remake every shot")
    args = parser.parse_args()

    storyboard = narration.load_storyboard(Path(args.storyboard))
    ids = [s["id"] for s in storyboard["shots"]]
    only = None
    if args.only:
        only = {s.strip() for s in args.only.split(",") if s.strip()}
        if not only or only - set(ids):
            sys.exit(f"error: --only: unknown or empty shot ids: {', '.join(sorted(only - set(ids))) or '(none)'}")

    print(f"Shots -> outputs/shots/  ({WIDTH}x{HEIGHT}, {FPS} fps)")
    results = []
    start_s = 0.0
    for index, shot in enumerate(storyboard["shots"]):
        end_s = start_s + float(shot["duration_s"])
        frames = round(end_s * FPS) - round(start_s * FPS)
        start_s = end_s
        if only is not None and shot["id"] not in only:
            continue
        results.append(make_shot(index, shot, frames, args.force or only is not None))
    sys.exit(1 if "error" in results else 0)


if __name__ == "__main__":
    main()
