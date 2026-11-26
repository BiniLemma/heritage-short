"""Merge logs written on Kaggle/Colab into runs.jsonl, without duplicates.

Usage:
    python pipeline/merge_logs.py [files...] [--dry-run]

With no files, it looks in outputs/ for:
  * *.jsonl other than runs.jsonl (runs_kaggle.jsonl from wan_shots.ipynb, runs_music.jsonl
    from music_acestep.ipynb);
  * WAVs in outputs/music/ carrying their log record in the comment tag (music_acestep.ipynb
    stores it there, so the log survives downloading only the WAVs).
Files given on the command line can be .jsonl or .wav.

Music records are converted to the runs.jsonl shape (stage "music", shot_id "cand<N>"). A line
already in runs.jsonl (same timestamp, stage and shot) is skipped, so merging twice is harmless.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

FIELDS = ("timestamp", "stage", "shot_id", "model", "parameters", "seed", "latency_s", "cost_usd",
          "status", "error")


def normalise(rec: dict) -> dict | None:
    """Return a runs.jsonl-shaped record, or None if the line isn't a log record."""
    if "stage" in rec:                      # already runs.jsonl shape (Wan notebook)
        return rec
    if "candidate" in rec and "seed" in rec:  # music notebook
        params = {k: rec[k] for k in ("file", "caption", "bpm", "key", "platform", "gpu", "output_seconds")
                  if k in rec}
        params["duration_s"] = rec.get("duration")
        return {"timestamp": rec.get("timestamp"), "stage": "music", "shot_id": f"cand{rec['candidate']}",
                "model": rec.get("model", "ACE-Step-1.5"), "parameters": params, "seed": rec["seed"],
                "latency_s": rec.get("latency_s", 0), "gpu_s": rec.get("gpu_s", 0),
                "cost_usd": rec.get("cost_usd", 0), "status": rec.get("status", "ok"), "error": rec.get("error")}
    return None


def read_jsonl(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                print(f"  warning: skipped a non-JSON line in {path.name}")
    return out


def read_wav_comment(path: Path) -> list[dict]:
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=comment", "-of", "json", str(path)],
                          capture_output=True, text=True, encoding="utf-8")
    comment = (json.loads(proc.stdout or "{}").get("format", {}).get("tags", {}) or {}).get("comment")
    if not comment:
        return []
    try:
        return [json.loads(comment)]
    except ValueError:
        return []


def key(rec: dict) -> tuple:
    return rec.get("timestamp"), rec.get("stage"), rec.get("shot_id")


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge Kaggle/Colab logs into runs.jsonl.")
    parser.add_argument("files", nargs="*", help=".jsonl logs or tagged .wav files (default: search outputs/)")
    parser.add_argument("--dry-run", action="store_true", help="show what would be added")
    args = parser.parse_args()

    if args.files:
        sources = [Path(f) for f in args.files]
    else:
        sources = sorted(p for p in common.OUTPUTS_DIR.rglob("*.jsonl") if p.resolve() != common.RUNS_LOG.resolve())
        sources += sorted((common.OUTPUTS_DIR / "music").glob("*.wav"))

    existing = {key(r) for r in read_jsonl(common.RUNS_LOG)} if common.RUNS_LOG.is_file() else set()
    new, untagged = [], []
    for src in sources:
        if not src.is_file():
            sys.exit(f"error: {src} not found")
        raw = read_wav_comment(src) if src.suffix.lower() == ".wav" else read_jsonl(src)
        if src.suffix.lower() == ".wav" and not raw:
            untagged.append(src.name)
            continue
        added = 0
        for rec in filter(None, map(normalise, raw)):
            if key(rec) not in existing:
                existing.add(key(rec))
                new.append(rec)
                added += 1
        print(f"  {src.relative_to(common.REPO_ROOT) if src.is_relative_to(common.REPO_ROOT) else src}: "
              f"{len(raw)} record(s), {added} new")
    if untagged:
        print(f"  no log record inside: {', '.join(untagged)} (made before the notebook stored it)")

    new.sort(key=lambda r: r.get("timestamp") or "")
    if args.dry_run or not new:
        print(f"{len(new)} line(s) to add" + (" (dry run, nothing written)" if args.dry_run and new else ""))
        return
    with common.RUNS_LOG.open("a", encoding="utf-8") as f:
        for rec in new:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"added {len(new)} line(s) to runs.jsonl")


if __name__ == "__main__":
    main()
