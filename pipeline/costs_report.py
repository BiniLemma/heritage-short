"""Summarise runs.jsonl: calls, latency, GPU time and failures per stage, plus the units of
work done (for pricing the same work at a paid provider in COSTS.md).

Usage:
    python pipeline/costs_report.py [path/to/runs.jsonl]

Counting rules:
  calls    attempts that ran (status ok or error). Retries count as separate calls.
  cached   skipped because the output already existed: no call was made, so not a cost.
  latency  wall-clock seconds of the calls that ran (total and average).
  GPU min  gpu_s from Kaggle lines (time inside generation on the T4). "GPU held" also counts
           failed attempts, which occupied the GPU without producing anything.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

# Which provider bills each stage; local stages cost nothing but electricity.
CATEGORY = {
    "smoke_text": "Gemini text", "latency_probe": "Gemini text",
    "smoke_tts": "Gemini TTS", "tts_timing": "Gemini TTS", "narration": "Gemini TTS",
    "smoke_image": "Cloudflare image", "reference": "Cloudflare image", "keyframe": "Cloudflare image",
    "video": "Wan 2.2 on Kaggle T4", "music": "ACE-Step on Colab/Kaggle T4",
    "shots": "local FFmpeg", "assemble": "local FFmpeg",
}
CATEGORY_ORDER = ["Gemini text", "Gemini TTS", "Cloudflare image", "Wan 2.2 on Kaggle T4",
                  "ACE-Step on Colab/Kaggle T4", "local FFmpeg"]


def load(path: Path) -> list[dict]:
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                print(f"warning: {path.name} line {n} is not JSON, skipped", file=sys.stderr)
    return rows


def ran(r: dict) -> bool:
    return r.get("status") in ("ok", "error")


def stage_table(rows: list[dict]) -> None:
    by_stage: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_stage[r["stage"]].append(r)
    order = sorted(by_stage, key=lambda s: (CATEGORY_ORDER.index(CATEGORY.get(s, "local FFmpeg")), s))

    print(f"{'stage':<14}{'provider':<26}{'calls':>6}{'failed':>7}{'cached':>7}"
          f"{'total s':>9}{'avg s':>7}{'GPU min':>9}{'GPU held':>9}")
    tot = Counter()
    for stage in order:
        rs = by_stage[stage]
        done = [r for r in rs if ran(r)]
        failed = sum(r["status"] == "error" for r in rs)
        cached = sum(r["status"] == "cached" for r in rs)
        lat = sum(float(r.get("latency_s") or 0) for r in done)
        gpu = sum(float(r.get("gpu_s") or 0) for r in done) / 60
        held = sum(float(r.get("latency_s") or 0) for r in done if "gpu_s" in r) / 60
        avg = f"{lat / len(done):7.1f}" if done else f"{'-':>7}"
        gpu_txt = f"{gpu:9.1f}" if any("gpu_s" in r for r in rs) else f"{'-':>9}"
        held_txt = f"{held:9.1f}" if any("gpu_s" in r for r in rs) else f"{'-':>9}"
        print(f"{stage:<14}{CATEGORY.get(stage, '?'):<26}{len(done):>6}{failed:>7}{cached:>7}"
              f"{lat:9.1f}{avg}{gpu_txt}{held_txt}")
        tot.update(calls=len(done), failed=failed, cached=cached, lat=lat, gpu=gpu, held=held)
    print(f"{'total':<40}{tot['calls']:>6}{tot['failed']:>7}{tot['cached']:>7}{tot['lat']:9.1f}"
          f"{'':>7}{tot['gpu']:9.1f}{tot['held']:9.1f}")
    paid = sum(float(r.get("cost_usd") or 0) for r in rows)
    print(f"\nRecorded cost_usd: ${paid:.2f} (all free tiers)")


def failures(rows: list[dict]) -> None:
    causes = Counter()
    for r in rows:
        if r.get("status") == "error":
            err = (r.get("error") or "unknown").replace("\n", " ")
            causes[(r["stage"], r.get("model", "?"), err[:70])] += 1
    print("\nFailures by cause:")
    for (stage, model, err), n in causes.most_common():
        print(f"  {n:3}x  {stage:<13} {model:<28} {err}")


def usage_of(r: dict) -> dict:
    return (r.get("parameters") or {}).get("usage") or {}


def token_line(calls: list[dict]) -> str:
    """Token totals from the provider's own counts (logged since usage logging was added)."""
    logged = [usage_of(r) for r in calls if usage_of(r).get("total_tokens") is not None]
    if not logged:
        return f"tokens: not logged for any of these {len(calls)} calls (made before usage logging)"
    inp = sum(u.get("prompt_tokens") or 0 for u in logged)
    out = sum(u.get("output_tokens") or 0 for u in logged)
    note = "" if len(logged) == len(calls) else f"; {len(calls) - len(logged)} older calls not logged"
    return f"tokens (measured, {len(logged)} calls): {inp} in, {out} out{note}"


def film_seconds_per_char() -> tuple[float, int, float] | None:
    """Seconds of narration per character, measured on the film's kept lines."""
    try:
        import narration  # noqa: E402
        sb = json.loads((common.REPO_ROOT / "storyboard.json").read_text(encoding="utf-8"))
        chars = secs = 0
        for shot in sb["shots"]:
            path = narration.audio_for(shot["id"]) if shot["narration"].strip() else None
            if path:
                chars += len(shot["narration"])
                secs += narration.ffprobe_duration(path)
        return (secs / chars, chars, secs) if chars else None
    except Exception:
        return None


def tts_audio(tts: list[dict]) -> None:
    """Audio produced: measured where logged (audio_s), otherwise estimated from characters."""
    measured = [r for r in tts if usage_of(r).get("audio_s") is not None]
    rate = film_seconds_per_char()
    if rate:
        print(f"                     {rate[2]:.1f} s of narration kept in the film ({rate[1]} characters)")
    m_s = sum(usage_of(r)["audio_s"] for r in measured)
    rest = [r for r in tts if r not in measured]
    rest_chars = sum(len((r.get("parameters") or {}).get("text", "")) for r in rest)
    est = rest_chars * rate[0] if rate else None
    parts = []
    if measured:
        parts.append(f"{m_s:.1f} s measured ({len(measured)} calls)")
    if rest:
        parts.append(f"~{est:.0f} s estimated for {len(rest)} older calls ({rest_chars} chars x "
                     f"{rate[0]:.3f} s/char)" if est is not None else f"{len(rest)} older calls not measured")
    print(f"                     audio generated: {', '.join(parts)}")
    per_s = [usage_of(r)["output_tokens"] / usage_of(r)["audio_s"] for r in measured
             if usage_of(r).get("output_tokens") and usage_of(r)["audio_s"]]
    if per_s:
        print(f"                     audio tokens per second (measured): {sum(per_s) / len(per_s):.1f}")


def quota_days(rows: list[dict]) -> None:
    """TTS requests per Gemini quota day, against the documented free-tier limit."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(common.QUOTA_TZ)
    days = Counter()
    for r in rows:
        if CATEGORY.get(r["stage"]) == "Gemini TTS" and common.reached_provider(r):
            days[datetime.fromisoformat(r["timestamp"]).astimezone(tz).date().isoformat()] += 1
    limit = common.TTS_DOCUMENTED_DAILY_LIMIT
    print(f"\nGemini TTS requests per quota day (midnight {common.QUOTA_TZ}; documented limit {limit}):")
    for day, n in sorted(days.items()):
        flag = f"  OVER by {n - limit}: accepted by Google, but not guaranteed" if n > limit else ""
        print(f"  {day}  {n:3}{flag}")


def units(rows: list[dict]) -> None:
    """Billable work done, i.e. successful calls only, in the units paid providers charge by."""
    ok = [r for r in rows if r.get("status") == "ok"]
    cat = lambda r: CATEGORY.get(r["stage"])
    p = lambda r: r.get("parameters") or {}

    text = [r for r in ok if cat(r) == "Gemini text"]
    tts = [r for r in ok if cat(r) == "Gemini TTS"]
    tts_chars = sum(len(p(r).get("text", "")) for r in tts)
    images = [r for r in ok if cat(r) == "Cloudflare image"]
    video = [r for r in ok if r["stage"] == "video"]
    video_s = sum(float(p(r).get("seconds") or 0) for r in video)
    gpu_all = sum(float(r.get("gpu_s") or 0) for r in rows if r["stage"] in ("video", "music") and ran(r))
    held_all = sum(float(r.get("latency_s") or 0) for r in rows if r["stage"] in ("video", "music") and ran(r))
    music = [r for r in ok if r["stage"] == "music"]

    print("\nWork done (successful calls, in the units providers charge by):")
    print(f"  Gemini text        {len(text)} requests; {token_line(text)}")
    print(f"  Gemini TTS         {len(tts)} requests, {tts_chars} characters of text "
          f"({sum(r['stage'] == 'narration' for r in tts)} for the film, the rest tests)")
    print(f"                     {token_line(tts)}")
    tts_audio(tts)
    mp = sum(1024 * 1024 for _ in images) / 1e6  # flux-1-schnell always returns 1024x1024
    print(f"  Cloudflare image   {len(images)} images at 1024x1024 = {mp:.1f} megapixels")
    print(f"  Wan 2.2 video      {len(video)} clips, {video_s:.2f} s of video; "
          f"T4 GPU {gpu_all / 3600:.2f} h generating, {held_all / 3600:.2f} h held incl. failures")
    if music:
        print(f"  ACE-Step music     {len(music)} tracks")
    else:
        files = sorted((common.OUTPUTS_DIR / "music").glob("candidate_*.wav"))
        print(f"  ACE-Step music     not in runs.jsonl (its log was never merged); "
              f"{len(files)} candidate files in outputs/music/")


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else common.REPO_ROOT / "runs.jsonl"
    rows = load(path)
    if not rows:
        sys.exit(f"error: no entries in {path}")
    print(f"{path.name}: {len(rows)} entries, {rows[0]['timestamp'][:16]} to {rows[-1]['timestamp'][:16]} UTC\n")
    stage_table(rows)
    failures(rows)
    units(rows)
    quota_days(rows)


if __name__ == "__main__":
    main()
