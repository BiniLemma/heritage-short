"""Validate a storyboard JSON file against schema/storyboard.schema.json.

Usage:
    python pipeline/validate.py [path/to/storyboard.json]

Defaults to storyboard.json in the repository root. Checks the schema, ids,
narration/subtitle pairs, and that the film (shots + 3 s end card) is 60-90 s.
Prints every problem found and exits with status 1 if the storyboard is invalid, 0 if it is valid.
"""

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "schema" / "storyboard.schema.json"
DEFAULT_STORYBOARD = REPO_ROOT / "storyboard.json"

END_CARD_S = 3.0  # "Made with AI" card added by assembly after the last shot (ETHICS.md)
MIN_FILM_S = 60.0
MAX_FILM_S = 90.0


def load_json(path: Path) -> object:
    try:
        with path.open(encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        sys.exit(f"error: file not found: {path}")
    except json.JSONDecodeError as e:
        sys.exit(f"error: {path} is not valid JSON: {e}")


def format_path(parts) -> str:
    out = "$"
    for p in parts:
        out += f"[{p}]" if isinstance(p, int) else f".{p}"
    return out


def schema_errors(storyboard: object, schema: dict) -> list[str]:
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(storyboard), key=lambda e: list(e.absolute_path))
    return [f"{format_path(e.absolute_path)}: {describe(e)}" for e in errors]


def describe(error) -> str:
    # The default messages for these repeat the whole array, which is unreadable.
    if error.validator == "minItems":
        return f"has {len(error.instance)} items, needs at least {error.validator_value}"
    if error.validator == "maxItems":
        return f"has {len(error.instance)} items, allows at most {error.validator_value}"
    return error.message


def extra_checks(storyboard: dict) -> list[str]:
    """Rules JSON Schema cannot express. Only run once the schema passes."""
    problems = []

    character_ids = {}
    for i, character in enumerate(storyboard["characters"]):
        cid = character["id"]
        if cid in character_ids:
            problems.append(
                f"$.characters[{i}].id: duplicate id {cid!r} (first used at $.characters[{character_ids[cid]}])"
            )
        else:
            character_ids[cid] = i

    seen = {}
    for i, shot in enumerate(storyboard["shots"]):
        sid = shot["id"]
        if sid in seen:
            problems.append(f"$.shots[{i}].id: duplicate id {sid!r} (first used at $.shots[{seen[sid]}])")
        else:
            seen[sid] = i

        for j, cid in enumerate(shot.get("characters_in_shot", [])):
            if cid not in character_ids:
                known = ", ".join(sorted(character_ids))
                problems.append(
                    f"$.shots[{i}].characters_in_shot[{j}]: unknown character id {cid!r} (known: {known})"
                )

        has_narration = bool(shot["narration"].strip())
        has_english = bool(shot["narration_en"].strip())
        if has_narration != has_english:
            problems.append(
                f"$.shots[{i}]: narration and narration_en must both be filled or both be empty"
            )
        if "narration_trim_start_s" in shot and not has_narration:
            problems.append(f"$.shots[{i}]: narration_trim_start_s is set but the shot has no narration")
    return problems


def film_length_s(storyboard: dict) -> float:
    """Total film length: every shot plus the end card."""
    return round(sum(s["duration_s"] for s in storyboard["shots"]) + END_CARD_S, 3)


def length_checks(storyboard: dict) -> list[str]:
    """Film length rule. Kept apart from extra_checks so the scripts that fix durations
    (narration.py, fit_durations.py) still run on a storyboard that is too long or short."""
    total = film_length_s(storyboard)
    if MIN_FILM_S <= total <= MAX_FILM_S:
        return []
    shots = total - END_CARD_S
    if total > MAX_FILM_S:
        fix = f"cut {total - MAX_FILM_S:.1f}s"
    else:
        fix = f"add {MIN_FILM_S - total:.1f}s"
    return [f"$.shots: film is {total:g}s ({shots:g}s of shots + {END_CARD_S:g}s end card), "
            f"must be {MIN_FILM_S:g}-{MAX_FILM_S:g}s; {fix}"]


def main() -> None:
    storyboard_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_STORYBOARD
    schema = load_json(SCHEMA_PATH)
    Draft202012Validator.check_schema(schema)
    storyboard = load_json(storyboard_path)

    problems = schema_errors(storyboard, schema)
    if not problems:
        problems = extra_checks(storyboard) + length_checks(storyboard)

    if problems:
        print(f"INVALID: {storyboard_path} ({len(problems)} problem(s))", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        sys.exit(1)

    shots = storyboard["shots"]
    total = film_length_s(storyboard)
    print(f"OK: {storyboard_path} - {len(shots)} shots, {total - END_CARD_S:g}s + {END_CARD_S:g}s end card "
          f"= {total:g}s film")


if __name__ == "__main__":
    main()
