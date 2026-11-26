"""Set each shot's duration_s to its narration audio + padding (default 0.5 s), rounded up to 0.1 s.

Usage:
    python pipeline/fit_durations.py [storyboard.json] [--padding 0.5] [--at-least] [--dry-run]

--at-least only lengthens shots that are too short and leaves longer shots alone.

Uses outputs/narration/<shot_id>_trimmed.wav when it exists (a hand-trimmed version),
otherwise <shot_id>.wav. Silent shots and shots without audio keep their duration.
Edits only the duration_s values in the file, so its formatting is preserved. Run
pipeline/validate.py afterwards: it checks the film's total length.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import narration  # noqa: E402
import validate  # noqa: E402

PADDING_S = 0.5  # default breathing room after each line


audio_for = narration.audio_for  # trimmed copy if present, else the original


def fitted(seconds: float, padding: float = PADDING_S) -> float:
    """seconds + padding, rounded up to 0.1 s (rounding first so 8.6 + 0.5 stays 9.1)."""
    return math.ceil(round((seconds + padding) * 10, 6)) / 10


def main() -> None:
    parser = argparse.ArgumentParser(description="Fit shot durations to narration audio.")
    parser.add_argument("storyboard", nargs="?", default=str(validate.DEFAULT_STORYBOARD))
    parser.add_argument("--padding", type=float, default=PADDING_S, help="seconds after each line (default 0.5)")
    parser.add_argument("--at-least", action="store_true", help="only lengthen shots; never shorten one")
    parser.add_argument("--dry-run", action="store_true", help="print the table without changing the file")
    args = parser.parse_args()

    path = Path(args.storyboard)
    storyboard = narration.load_storyboard(path)
    text = path.read_text(encoding="utf-8")

    print(f"{'shot':<6}{'audio':>9}{'old':>8}{'new':>8}  source")
    for shot in storyboard["shots"]:
        sid, old = shot["id"], shot["duration_s"]
        src = audio_for(sid) if shot["narration"].strip() else None
        if src is None:
            why = "silent shot" if not shot["narration"].strip() else "no audio yet"
            print(f"{sid:<6}{'-':>9}{old:>7}s{old:>7}s  unchanged ({why})")
            continue
        seconds = narration.ffprobe_duration(src)
        target = fitted(seconds, args.padding)
        new = max(float(old), target) if args.at_least else target
        print(f"{sid:<6}{seconds:>8.2f}s{old:>7}s{new:>7}s  {src.name}")

        # Replace only this shot's duration_s, inside its own block.
        start = text.index(f'"id": "{sid}"')
        nxt = text.find('"id": "', start + 1)
        end = len(text) if nxt < 0 else nxt
        block, n = re.subn(r'"duration_s": [0-9.]+', f'"duration_s": {new:g}', text[start:end], count=1)
        if n != 1:
            sys.exit(f"error: could not find duration_s for {sid}")
        text = text[:start] + block + text[end:]

    if args.dry_run:
        print("\n(dry run: storyboard not changed)")
    else:
        path.write_text(text, encoding="utf-8")
        print(f"\nUpdated {path.name}. Now run: python pipeline/validate.py")


if __name__ == "__main__":
    main()
