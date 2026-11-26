"""Assemble the finished film from storyboard.json.

Usage:
    python pipeline/assemble.py [--music outputs/music/candidate_1.wav] [--force] [--keep-work]

Cached: skipped when the storyboard, shots, narration files, music, font and this script
(and audio.py) are unchanged since the last good build (outputs/final/film.json).

Writes:
    outputs/final/film.srt        English subtitles (narration_en), one or more cues per shot
    outputs/final/film_16x9.mp4   1920x1080
    outputs/final/film_9x16.mp4   1080x1920: centre crop over a blurred fill of the same frame
Both: H.264 + AAC, constant 24 fps, burned-in subtitles, a 3 s "Made with AI" end card.

Steps:
  1. Video: outputs/shots/<id>.mp4 (pipeline/shots.py) concatenated in storyboard order.
     Cut points use the same frame rounding as shots.py, so narration and subtitles land on them.
  2. Subtitles from narration_en, timed to each shot, at most 2 lines of ~40 characters.
     A long line is split into several cues, timed by length.
  3. Audio: narration lines at each shot's start (20 ms fades) are the main track. The music is
     loudness-normalised (two-pass loudnorm to MUSIC_LUFS), then ducked under the voice with
     sidechaincompress (threshold 0.02, ratio 6, attack 300 ms, release 1500 ms).
  4. Whole mix normalised with two-pass loudnorm to -14 LUFS, true peak -1 dBTP.
  5. End card: "Made with AI" and the tools used (ETHICS.md section 5).
  6. Final length printed; exit 1 if either export is outside 60-90 s.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio  # noqa: E402
import common  # noqa: E402
import narration  # noqa: E402
import validate  # noqa: E402

FINAL_DIR = common.OUTPUTS_DIR / "final"
SHOTS_DIR = common.OUTPUTS_DIR / "shots"
DEFAULT_MUSIC = common.OUTPUTS_DIR / "music" / "candidate_1.wav"  # chosen in EXPERIMENTS.md

FPS = 24
SAMPLE_RATE = 48000
END_CARD_S = validate.END_CARD_S
LINE_FADE_S = 0.02

MUSIC_LUFS = -24.0           # music level before ducking; the narration is about -17 LUFS
MUSIC_FADE_IN_S, MUSIC_FADE_OUT_S = 2.0, 3.0
DUCK = "sidechaincompress=threshold=0.02:ratio=6:attack=300:release=1500"
TARGET_LUFS, TARGET_TP = -14.0, -1.0
AAC_HEADROOM_DB = 0.5       # AAC encoding overshoots true peak a little; aim the WAV this much lower
TARGET_LRA = 20.0            # loose, so loudnorm can stay linear and keep the ducking's shape

SUB_CHARS = 40               # per line
SUB_LINES = 2
SUB_GAP_S = 0.10             # gap before the next shot's subtitle

# The end card. ETHICS.md promises "Made with AI" and the models used.
END_CARD_TITLE = "Made with AI"
END_CARD_TOOLS = [
    "Storyboard drafted with Claude",
    "Narration voice: Gemini TTS",
    "Images: FLUX.1 [schnell]",
    "Motion: Wan 2.2",
    "Music: ACE-Step 1.5",
    "Edited with FFmpeg",
]

FONT_CANDIDATES = [Path("C:/Windows/Fonts/arial.ttf"),
                   Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                   Path("/System/Library/Fonts/Supplemental/Arial.ttf")]

# Per format: frame size, subtitle style, end-card sizes. Margins keep text inside the safe area:
# 16:9 inside the 90% title-safe box; 9:16 above the bottom ~22% that phone apps cover with UI.
FORMATS = {
    "16x9": {"w": 1920, "h": 1080, "font": 52, "margin_v": 108, "margin_lr": 192,
             "title": 96, "tools": 38},
    "9x16": {"w": 1080, "h": 1920, "font": 44, "margin_v": 420, "margin_lr": 80,
             "title": 88, "tools": 36},
}
FG_SIZE_9X16 = 1080  # the 9:16 picture: a 1080x1080 centre crop of the 16:9 frame
ENCODE_V = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
            "-r", str(FPS), "-fps_mode", "cfr"]
ENCODE_A = ["-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE)]


# --------------------------------------------------------------------------- helpers
def ffmpeg(args: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-y", *args], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{proc.stderr.strip()[-1500:]}")
    return proc.stderr


def loudnorm_json(stderr: str) -> dict:
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr)
    if not blocks:
        raise RuntimeError("loudnorm printed no measurement")
    return json.loads(blocks[-1])


def two_pass_loudnorm(src: Path, dst: Path, lufs: float, tp: float, lra: float, extra: str = "") -> dict:
    """Measure, then normalise linearly with the measured values. Returns the second pass's JSON.

    loudnorm only stays linear (one even gain change) if the gain does not push the true peak
    over `tp`; otherwise it switches to dynamic mode, which pumps. So when the peaks are in the
    way, a limiter first holds them that far below the target (with 0.5 dB to spare), and the
    measurement is repeated.
    """
    target = f"I={lufs}:TP={tp}:LRA={lra}"
    pre = f"{extra}," if extra else ""
    measure = lambda chain: loudnorm_json(ffmpeg(["-i", str(src), "-af", f"{chain}loudnorm={target}:print_format=json",
                                                  "-f", "null", "-"]))
    m = measure(pre)
    for _ in range(3):
        gain = lufs - float(m["input_i"])
        if float(m["input_tp"]) + gain <= tp - 0.1:
            break
        ceiling_db = tp - gain - 0.5
        pre = f"{extra + ',' if extra else ''}alimiter=limit={10 ** (ceiling_db / 20):.4f}:level=0:attack=2:release=50,"
        m = measure(pre)
    apply = (f"{pre}loudnorm={target}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
             f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:"
             f"linear=true:print_format=json,aresample={SAMPLE_RATE}")
    out = loudnorm_json(ffmpeg(["-i", str(src), "-af", apply, "-c:a", "pcm_f32le", str(dst)]))
    return {"measured": m, "result": out}


def measure_audio(path: Path) -> tuple[float, float]:
    """Integrated loudness (LUFS) and true peak (dBTP) of a file's audio."""
    err = ffmpeg(["-i", str(path), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"])
    summary = err[err.rfind("Summary:"):]
    i = float(re.search(r"I:\s+(-?[\d.]+) LUFS", summary).group(1))
    tp = float(re.search(r"Peak:\s+(-?[\d.inf]+) dBFS", summary).group(1))
    return i, tp


def probe_duration(path: Path) -> float:
    return narration.ffprobe_duration(path)


def find_font() -> Path:
    for f in FONT_CANDIDATES:
        if f.is_file():
            return f
    sys.exit("error: no font found for the subtitles and end card; add one to FONT_CANDIDATES")


# --------------------------------------------------------------------------- timeline
def timeline(storyboard: dict) -> list[dict]:
    """Each shot's start and end in seconds, on the same 24 fps frame grid as pipeline/shots.py."""
    rows, cum = [], 0.0
    for shot in storyboard["shots"]:
        a, b = round(cum * FPS), round((cum + float(shot["duration_s"])) * FPS)
        rows.append({"shot": shot, "start": a / FPS, "end": b / FPS, "frames": b - a})
        cum += float(shot["duration_s"])
    return rows


# --------------------------------------------------------------------------- subtitles
def wrap(text: str, width: int) -> list[str]:
    return textwrap.wrap(text, width, break_long_words=False, break_on_hyphens=False)


def balanced_lines(text: str) -> list[str]:
    """One line if it fits, otherwise at most SUB_LINES lines, as evenly as possible."""
    if len(text) <= SUB_CHARS:
        return [text]
    for width in range(math.ceil(len(text) / SUB_LINES), SUB_CHARS + 1):
        lines = wrap(text, width)
        if len(lines) <= SUB_LINES:
            return lines
    return wrap(text, SUB_CHARS)


def fits(text: str) -> bool:
    return len(wrap(text, SUB_CHARS)) <= SUB_LINES


def break_bonus(page: str) -> float:
    """Reward for ending a cue here: most at a sentence end, some at a clause end."""
    end = page.rstrip("”\"'")[-1:]
    return 900.0 if end in ".!?" else 300.0 if end in ",;:" else 0.0


def pages(text: str) -> list[str]:
    """Split text into the fewest cues that each fit SUB_LINES x SUB_CHARS.

    Among splits with that many cues, prefer equal lengths and breaks after punctuation
    (a small dynamic programme over word boundaries).
    """
    words = text.split()
    if fits(text):
        return [text]
    for k in range(2, len(words) + 1):
        target = len(text) / k
        best: dict[tuple[int, int], tuple[float, list[int]]] = {(0, 0): (0.0, [])}
        for used in range(k):
            for (start, n), (cost, cuts) in list(best.items()):
                if n != used:
                    continue
                for end in range(start + 1, len(words) + 1):
                    page = " ".join(words[start:end])
                    if not fits(page):
                        break
                    if (end == len(words)) != (used + 1 == k):
                        continue
                    c = cost + (len(page) - target) ** 2 - break_bonus(page)
                    if (end, used + 1) not in best or c < best[(end, used + 1)][0]:
                        best[(end, used + 1)] = (c, cuts + [end])
        if (len(words), k) in best:
            cuts = [0] + best[(len(words), k)][1]
            return [" ".join(words[a:b]) for a, b in zip(cuts, cuts[1:])]
    return wrap(text, SUB_CHARS)


def srt_time(t: float) -> str:
    ms = round(t * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build_srt(rows: list[dict]) -> tuple[str, int]:
    cues = []
    for row in rows:
        text = " ".join(row["shot"]["narration_en"].split())
        if not text:
            continue
        start, end = row["start"], row["end"] - SUB_GAP_S
        parts = pages(text)
        total = sum(len(p) for p in parts)
        t = start
        for p in parts:
            t_end = end if p is parts[-1] else t + (end - start) * len(p) / total
            cues.append((t, t_end, "\n".join(balanced_lines(p))))
            t = t_end
    body = "\n".join(f"{n}\n{srt_time(a)} --> {srt_time(b)}\n{txt}\n" for n, (a, b, txt) in enumerate(cues, 1))
    return body, len(cues)


# --------------------------------------------------------------------------- audio
def build_audio(rows: list[dict], music: Path, total_s: float, work: Path) -> dict:
    # Music: normalise first (two passes), then trim and fade to the film.
    music_norm = work / "music_norm.wav"
    music_ln = two_pass_loudnorm(music, music_norm, MUSIC_LUFS, -2.0, TARGET_LRA)

    inputs, chains = ["-i", str(music_norm)], []
    lines = []
    for row in rows:
        sid = row["shot"]["id"]
        if not row["shot"]["narration"].strip():
            continue
        src = narration.audio_for(sid)
        if src is None:
            sys.exit(f"error: no narration audio for {sid}; run pipeline/narration.py")
        lines.append((row["start"], src, probe_duration(src)))
    bad = audio.tail_problems([p for _, p, _ in lines])
    if bad:
        sys.exit("error: narration files end in non-audio bytes:\n  " + "\n  ".join(bad))

    fmt = f"aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo"
    for i, (start, src, length) in enumerate(lines):
        inputs += ["-i", str(src)]
        chains.append(f"[{i + 1}:a]{fmt},afade=t=in:d={LINE_FADE_S},"
                      f"afade=t=out:st={max(0.0, length - LINE_FADE_S):.3f}:d={LINE_FADE_S},"
                      f"adelay={round(start * 1000)}:all=1[n{i}]")
    n = len(lines)
    chains.append("".join(f"[n{i}]" for i in range(n)) +
                  f"amix=inputs={n}:normalize=0:duration=longest,apad=whole_dur={total_s},"
                  f"atrim=0:{total_s}[voice]")
    chains.append("[voice]asplit=2[v_mix][v_side]")
    chains.append(f"[0:a]{fmt},atrim=0:{total_s},apad=whole_dur={total_s},"
                  f"afade=t=in:d={MUSIC_FADE_IN_S},afade=t=out:st={total_s - MUSIC_FADE_OUT_S}:d={MUSIC_FADE_OUT_S}[music]")
    chains.append(f"[music][v_side]{DUCK}[ducked]")
    chains.append("[v_mix][ducked]amix=inputs=2:normalize=0:duration=first[mix]")
    mix = work / "mix.wav"
    ffmpeg([*inputs, "-filter_complex", ";".join(chains), "-map", "[mix]", "-c:a", "pcm_f32le", str(mix)])

    final = work / "final_audio.wav"
    final_ln = two_pass_loudnorm(mix, final, TARGET_LUFS, TARGET_TP - AAC_HEADROOM_DB, TARGET_LRA)
    return {"path": final, "lines": n, "music_in_lufs": float(music_ln["measured"]["input_i"]),
            "mix_in_lufs": float(final_ln["measured"]["input_i"]),
            "normalization": final_ln["result"].get("normalization_type")}


# --------------------------------------------------------------------------- video
def build_master(rows: list[dict], work: Path) -> Path:
    """Shots concatenated at 1920x1080, 24 fps, no subtitles (both formats start from this)."""
    listing = work / "shots.txt"
    entries = []
    for row in rows:
        p = SHOTS_DIR / f"{row['shot']['id']}.mp4"
        if not p.is_file():
            sys.exit(f"error: {p.relative_to(common.REPO_ROOT)} missing; run pipeline/shots.py")
        entries.append(f"file '{p.as_posix()}'")
    listing.write_text("\n".join(entries) + "\n", encoding="utf-8")
    master = work / "master.mp4"
    ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing),
            "-vf", f"scale=1920:1080:flags=lanczos,setsar=1,fps={FPS}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "14", "-pix_fmt", "yuv420p", "-an", str(master)])
    return master


def end_card_filter(f: dict, label_in: str, label_out: str) -> str:
    """Title and tool list, centred as one block, fading in over 0.6 s."""
    fade = "alpha='min(1,t/0.6)'"
    n, gap, spacing = len(END_CARD_TOOLS), f["title"] * 0.7, round(f["tools"] * 0.55)
    block = f["title"] + gap + n * f["tools"] + (n - 1) * spacing
    title_y = f"(h-{block:.0f})/2"
    tools_y = f"(h-{block:.0f})/2+{f['title'] + gap:.0f}"
    return (f"{label_in}drawtext=fontfile=font.ttf:textfile=card_title.txt:fontcolor=white:"
            f"fontsize={f['title']}:x=(w-tw)/2:y={title_y}:{fade},"
            f"drawtext=fontfile=font.ttf:textfile=card_tools.txt:fontcolor=0xCCCCCC:fontsize={f['tools']}:"
            f"line_spacing={spacing}:x=(w-tw)/2:y={tools_y}:text_align=center:{fade},"
            f"format=yuv420p{label_out}")


def subtitle_filter(f: dict) -> str:
    style = (f"PlayResX={f['w']},PlayResY={f['h']},WrapStyle=2,FontName=Arial,FontSize={f['font']},"
             f"PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H80000000,"
             f"BorderStyle=1,Outline=3,Shadow=1,Alignment=2,MarginV={f['margin_v']},"
             f"MarginL={f['margin_lr']},MarginR={f['margin_lr']}")
    return f"subtitles=film.srt:fontsdir=fonts:force_style='{style}'"


def export(name: str, master: Path, final_audio: Path, work: Path) -> Path:
    f = FORMATS[name]
    out = FINAL_DIR / f"film_{name}.mp4"
    if name == "16x9":
        picture = f"[0:v]{subtitle_filter(f)}[main]"
    else:
        small_w, small_h = f["w"] // 4, f["h"] // 4
        picture = (f"[0:v]split=2[bgsrc][fgsrc];"
                   f"[bgsrc]scale=-2:{small_h},crop={small_w}:{small_h},gblur=sigma=6,"
                   f"scale={f['w']}:{f['h']}:flags=bicubic,eq=brightness=-0.08,setsar=1[bg];"
                   f"[fgsrc]crop=ih:ih,scale={FG_SIZE_9X16}:{FG_SIZE_9X16}:flags=lanczos,setsar=1[fg];"
                   f"[bg][fg]overlay=(W-w)/2:(H-h)/2,{subtitle_filter(f)}[main]")
    graph = ";".join([picture, end_card_filter(f, "[1:v]", "[card]"),
                      "[main]format=yuv420p,setsar=1[m];[m][card]concat=n=2:v=1:a=0[v]"])
    tmp = work / out.name
    ffmpeg(["-i", str(master), "-f", "lavfi", "-i", f"color=c=black:s={f['w']}x{f['h']}:r={FPS}:d={END_CARD_S}",
            "-i", str(final_audio), "-filter_complex", graph, "-map", "[v]", "-map", "2:a",
            *ENCODE_V, *ENCODE_A, "-shortest", "-movflags", "+faststart", tmp.name], cwd=work)
    FINAL_DIR.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp), out)
    return out


# --------------------------------------------------------------------------- main
def input_key(storyboard_path: Path, rows: list[dict], music: Path) -> str:
    """Hash of everything the films are made from, including this script's own code."""
    files = [storyboard_path, music, find_font(), Path(__file__), Path(audio.__file__)]
    for row in rows:
        files.append(SHOTS_DIR / f"{row['shot']['id']}.mp4")
        line = narration.audio_for(row["shot"]["id"]) if row["shot"]["narration"].strip() else None
        if line is not None:
            files.append(line)
    missing = [f for f in files if not f.is_file()]
    if missing:
        listing = "\n  ".join(str(m) for m in missing)
        sys.exit(f"error: missing inputs:\n  {listing}")
    return common.cache_key("assemble", prompt="", seed=None, model="ffmpeg", input_files=files)


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble the final 16:9 and 9:16 films.")
    parser.add_argument("--storyboard", default=str(validate.DEFAULT_STORYBOARD))
    parser.add_argument("--music", default=str(DEFAULT_MUSIC), help="score to use (default: candidate_1)")
    parser.add_argument("--keep-work", action="store_true", help="keep the intermediate files (printed)")
    parser.add_argument("--force", action="store_true", help="rebuild even if nothing changed")
    args = parser.parse_args()

    storyboard = narration.load_storyboard(Path(args.storyboard))
    music = Path(args.music)
    if not music.is_file():
        sys.exit(f"error: music file not found: {music}")
    rows = timeline(storyboard)
    shots_s = rows[-1]["end"]
    total_s = round(shots_s + END_CARD_S, 6)
    started = time.time()

    key, cache_meta = input_key(Path(args.storyboard), rows, music), FINAL_DIR / "film.json"
    outputs = [FINAL_DIR / f"film_{name}.mp4" for name in FORMATS]
    if not args.force and all(o.is_file() for o in outputs) and cache_meta.is_file():
        try:
            meta = json.loads(cache_meta.read_text(encoding="utf-8"))
        except ValueError:
            meta = {}
        if meta.get("cache_key") == key:
            for r in meta["results"]:
                common.log_call("assemble", None, "ffmpeg", r, None, 0, status="cached")
                print(f"{r['output']}: cached, {r['duration_s']:.2f}s, {r['lufs']:.1f} LUFS, "
                      f"true peak {r['true_peak_db']:.1f} dBTP")
            sys.exit(0)

    work = Path(tempfile.mkdtemp(prefix="assemble_"))
    try:
        shutil.copyfile(find_font(), work / "font.ttf")
        (work / "fonts").mkdir()
        shutil.copyfile(find_font(), work / "fonts" / "font.ttf")
        # bytes, not write_text: on Windows "\n" would become "\r\n", and drawtext breaks at both
        (work / "card_title.txt").write_bytes(END_CARD_TITLE.encode("utf-8"))
        (work / "card_tools.txt").write_bytes("\n".join(END_CARD_TOOLS).encode("utf-8"))

        srt, n_cues = build_srt(rows)
        FINAL_DIR.mkdir(parents=True, exist_ok=True)
        (FINAL_DIR / "film.srt").write_text(srt, encoding="utf-8")
        (work / "film.srt").write_text(srt, encoding="utf-8")
        print(f"subtitles: {n_cues} cues -> outputs/final/film.srt")

        print("audio: music normalise, duck, mix, two-pass loudnorm ...")
        mixed = build_audio(rows, music, total_s, work)
        print(f"  music {mixed['music_in_lufs']:.1f} -> {MUSIC_LUFS:g} LUFS; mix {mixed['mix_in_lufs']:.1f} -> "
              f"{TARGET_LUFS:g} LUFS ({mixed['normalization']} normalisation), {mixed['lines']} narration lines")

        print("video: concatenating shots ...")
        master = build_master(rows, work)

        ok, results = True, []
        for name in FORMATS:
            t0 = time.time()
            out = export(name, master, mixed["path"], work)
            dur = probe_duration(out)
            lufs, tp = measure_audio(out)
            inside = validate.MIN_FILM_S <= dur <= validate.MAX_FILM_S
            loud_ok = abs(lufs - TARGET_LUFS) <= 0.5 and tp <= TARGET_TP
            if not loud_ok:
                print(f"FAIL {out.name}: {lufs:.1f} LUFS / {tp:.1f} dBTP, target {TARGET_LUFS:g} LUFS / {TARGET_TP:g} dBTP")
            ok = ok and loud_ok
            ok = ok and inside
            params = {"output": str(out.relative_to(common.REPO_ROOT)), "duration_s": round(dur, 3),
                      "music": str(music.relative_to(common.REPO_ROOT)) if music.is_relative_to(common.REPO_ROOT) else str(music),
                      "lufs": lufs, "true_peak_db": tp, "subtitle_cues": n_cues,
                      "size": f"{FORMATS[name]['w']}x{FORMATS[name]['h']}", "fps": FPS}
            results.append(params)
            common.log_call("assemble", None, "ffmpeg", params, None, time.time() - t0,
                            status="ok" if inside else "error",
                            error=None if inside else f"duration {dur:.2f}s outside {validate.MIN_FILM_S:g}-{validate.MAX_FILM_S:g}s")
            print(f"{out.relative_to(common.REPO_ROOT)}: {dur:.2f}s, {lufs:.1f} LUFS, true peak {tp:.1f} dBTP"
                  + ("" if inside else f"  FAIL: outside {validate.MIN_FILM_S:g}-{validate.MAX_FILM_S:g}s"))
    finally:
        if args.keep_work:
            print(f"work files kept in {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)

    if ok:  # cache only a good build, so a failed one is retried next time
        cache_meta.write_text(json.dumps({"cache_key": key, "results": results}, indent=2), encoding="utf-8")
    print(f"done in {time.time() - started:.0f}s (shots {shots_s:.3f}s + {END_CARD_S:g}s end card = {total_s:.3f}s)")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
