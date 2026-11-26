"""Keyframes with Cloudflare Workers AI (model from CF_IMAGE_MODEL).

Usage:
    python pipeline/keyframes.py
        both stages below (reference candidates, then keyframes); cached images are reused
    python pipeline/keyframes.py --only s09     same as `shots --only s09`
    python pipeline/keyframes.py reference [--character jack] [--force]
        4 candidate reference images of a character -> outputs/reference/character_cand1..4.png
    python pipeline/keyframes.py pick N
        copy candidate N to outputs/reference/character.png (the chosen reference)
    python pipeline/keyframes.py shots [--only s01,s05] [--force]
        one 1280x720 keyframe per shot -> outputs/keyframes/<shot_id>.png

Prompts:
    reference: style_block + character description
    keyframe:  style_block + descriptions of the shot's characters_in_shot + image_prompt

What gets sent depends on what the model accepts. The script reads the model's input
schema from Cloudflare and only sends a field the model declares:
    seed            the storyboard seed (reference_seed + n for candidates, shot seed for keyframes)
    width/height    1280x720; otherwise the model's own size is centre-cropped to 16:9 and resized
    reference image the chosen character.png, if the model has an image input field

@cf/black-forest-labs/flux-1-schnell (checked 26 Nov 2026) accepts only `prompt` and `steps`:
  - no seed: storyboard seeds are recorded but not sent, so a regenerated image will differ
    (FAILURES.md #3). The cache is what keeps a keyframe stable once made.
  - no size: it returns 1024x1024; keyframes are centre-cropped to 1024x576 and resized.
  - no reference image input: the chosen character.png cannot be passed to it, so character
    consistency between shots relies on repeating the same character description in every
    prompt. The reference is still useful to check the look before making keyframes.

Every call is logged to runs.jsonl ("cached" when skipped). An image is only regenerated if its
inputs changed (prompt, model, seed, size, steps, reference) or with --force / --only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

import requests
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import narration  # noqa: E402  (load_storyboard, parse_only)

REF_DIR = common.OUTPUTS_DIR / "reference"
KF_DIR = common.OUTPUTS_DIR / "keyframes"
WIDTH, HEIGHT = 1280, 720
N_CANDIDATES = 4
# Field names an image model might use for an input/reference image.
REFERENCE_FIELDS = ("image", "image_b64", "input_image", "reference_image", "init_image")


@dataclass
class ModelInfo:
    name: str
    fields: set[str]
    max_prompt: int
    max_steps: int | None
    multipart: bool

    @property
    def reference_field(self) -> str | None:
        return next((f for f in REFERENCE_FIELDS if f in self.fields), None)


def _api(path: str) -> str:
    return f"https://api.cloudflare.com/client/v4/accounts/{common.get_secret('CF_ACCOUNT_ID')}/ai/{path}"


def _headers() -> dict:
    return {"Authorization": f"Bearer {common.get_secret('CF_API_TOKEN')}"}


def model_info(model: str) -> ModelInfo:
    """Read the model's input schema from Cloudflare to see which fields it accepts."""
    resp = requests.get(_api("models/schema"), params={"model": model}, headers=_headers(), timeout=60)
    if resp.status_code != 200:
        raise common.HTTPStatusError(resp.status_code, resp.text)
    schema = resp.json()["result"]["input"]
    props = schema.get("properties", {})
    if set(props) == {"multipart"}:
        # FLUX.2 models take multipart form data and do not publish their fields. They were seen
        # to accept prompt/width/height/seed (seed ignored, FAILURES.md #3); a reference image
        # field is not verified, so none is sent.
        return ModelInfo(model, {"prompt", "width", "height", "seed"}, 2048, None, multipart=True)
    prompt = props.get("prompt", {})
    steps = props.get("steps", props.get("num_steps", {}))
    return ModelInfo(model, set(props), prompt.get("maxLength", 2048), steps.get("maximum"), multipart=False)


def describe(info: ModelInfo) -> str:
    can = lambda f: "yes" if f in info.fields else "no"
    return (f"{info.name}: seed {can('seed')}, width/height {can('width')}, "
            f"reference image {'yes (' + info.reference_field + ')' if info.reference_field else 'no'}, "
            f"steps max {info.max_steps}")


def build_request(info: ModelInfo, prompt: str, seed: int | None, size: tuple[int, int] | None,
                  reference: Path | None) -> dict:
    if len(prompt) > info.max_prompt:
        raise ValueError(f"prompt is {len(prompt)} characters; {info.name} allows {info.max_prompt}")
    req: dict = {"prompt": prompt}
    if info.max_steps:
        req["steps" if "steps" in info.fields else "num_steps"] = info.max_steps  # best quality allowed
    if seed is not None and "seed" in info.fields:
        req["seed"] = seed
    if size and "width" in info.fields and "height" in info.fields:
        req["width"], req["height"] = size
    if reference is not None and info.reference_field:
        req[info.reference_field] = base64.b64encode(reference.read_bytes()).decode("ascii")
    return req


def call_model(info: ModelInfo, req: dict) -> bytes:
    url = _api(f"run/{info.name}")
    if info.multipart:
        resp = requests.post(url, headers=_headers(), files={k: (None, str(v)) for k, v in req.items()}, timeout=180)
    else:
        resp = requests.post(url, headers=_headers(), json=req, timeout=180)
    if resp.status_code != 200:
        raise common.HTTPStatusError(resp.status_code, resp.text)
    image_b64 = (resp.json().get("result") or {}).get("image")
    if not image_b64:
        raise RuntimeError(f"no image in response: {resp.text[:300]}")
    return base64.b64decode(image_b64)


def to_png(data: bytes, size: tuple[int, int] | None) -> tuple[bytes, str]:
    """Decode the model's image; if `size` is given and differs, centre-crop to its aspect and resize."""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    note = f"{img.width}x{img.height} as returned"
    if size and img.size != size:
        w, h = size
        target = w / h
        if img.width / img.height > target:
            cw, ch = round(img.height * target), img.height
        else:
            cw, ch = img.width, round(img.width / target)
        left, top = (img.width - cw) // 2, (img.height - ch) // 2
        img = img.crop((left, top, left + cw, top + ch)).resize(size, Image.LANCZOS)
        note = f"centre-cropped {cw}x{ch} from {note.split()[0]}, resized to {w}x{h}"
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), note


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def make_image(stage: str, item_id: str, out: Path, prompt: str, seed: int | None, info: ModelInfo,
               size: tuple[int, int] | None, reference: Path | None, force: bool) -> str:
    """Generate (or reuse) one image. Returns 'cached', 'generated' or 'error'."""
    req = build_request(info, prompt, seed, size, reference)
    sent = {k: v for k, v in req.items() if k != info.reference_field}
    settings = {k: v for k, v in sent.items() if k != "prompt"}
    settings.update({"output_size": size, "reference": _digest(reference) if info.reference_field and reference else None})
    key = common.cache_key(stage, prompt=prompt, seed=seed, model=info.name, settings=settings)
    meta_path = out.with_suffix(".json")
    params = {"prompt": prompt, **{k: v for k, v in settings.items() if k != "seed"},
              "storyboard_seed": seed, "seed_sent": "seed" in req,
              "reference_sent": str(reference.relative_to(common.REPO_ROOT)) if "reference" in settings and settings["reference"] else None}

    if not force and out.is_file():
        try:
            if json.loads(meta_path.read_text(encoding="utf-8")).get("cache_key") == key:
                common.log_call(stage, item_id, info.name, params, req.get("seed"), 0, status="cached")
                print(f"  {item_id}: cached")
                return "cached"
        except (OSError, ValueError):
            pass

    try:
        raw = common.logged_call(stage, item_id, info.name, params, req.get("seed"), lambda: call_model(info, req))
    except Exception as e:
        print(f"  {item_id}: FAILED  {common.describe_error(e)}")
        return "error"
    png, note = to_png(raw, size)
    narration.atomic_write(out, png)
    narration.atomic_write(meta_path, json.dumps({"cache_key": key, "model": info.name, **params, "image": note},
                                                 ensure_ascii=False, indent=2).encode("utf-8"))
    print(f"  {item_id}: generated -> {out.relative_to(common.REPO_ROOT)} ({note})")
    return "generated"


def join_prompt(*parts: str) -> str:
    return " ".join(p.strip().rstrip(".") + "." for p in parts if p and p.strip())


def find_character(storyboard: dict, char_id: str | None) -> dict:
    chars = storyboard["characters"]
    if char_id is None:
        return chars[0]
    for c in chars:
        if c["id"] == char_id:
            return c
    sys.exit(f"error: unknown character {char_id!r} (known: {', '.join(c['id'] for c in chars)})")


def cmd_reference(storyboard: dict, info: ModelInfo, char_id: str | None, force: bool) -> bool:
    char = find_character(storyboard, char_id)
    prompt = join_prompt(storyboard["style_block"], char["description"])
    print(f"Reference candidates for {char['name']} ({char['id']}):")
    results = []
    for n in range(1, N_CANDIDATES + 1):
        seed = char["reference_seed"] + n - 1
        out = REF_DIR / f"character_cand{n}.png"
        results.append(make_image("reference", f"{char['id']}_cand{n}", out, prompt, seed, info, None, None, force))
    print(f"\nLook at outputs/reference/character_cand1..{N_CANDIDATES}.png, then: python pipeline/keyframes.py pick N")
    return "error" not in results


def cmd_pick(n: int) -> None:
    src = REF_DIR / f"character_cand{n}.png"
    if not src.is_file():
        sys.exit(f"error: {src.relative_to(common.REPO_ROOT)} does not exist; run `keyframes.py reference` first")
    meta = json.loads(src.with_suffix(".json").read_text(encoding="utf-8"))
    shutil.copyfile(src, REF_DIR / "character.png")
    record = {"picked_candidate": n, "source": src.name, **{k: meta[k] for k in ("model", "prompt", "storyboard_seed")}}
    (REF_DIR / "character.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"outputs/reference/character.png = candidate {n}")


def cmd_shots(storyboard: dict, info: ModelInfo, only: set[str] | None, force: bool) -> bool:
    reference = REF_DIR / "character.png"
    if info.reference_field:
        if not reference.is_file():
            sys.exit("error: this model takes a reference image; pick one first (keyframes.py reference, then pick N)")
        print(f"Passing reference {reference.relative_to(common.REPO_ROOT)} as '{info.reference_field}'.")
    else:
        # The model has no image input, so the chosen reference cannot be passed; consistency
        # comes from repeating each character's description in every prompt.
        print("Note: this model has no reference-image input; character.png is not sent.")
        reference = None

    chars = {c["id"]: c for c in storyboard["characters"]}
    results = []
    for shot in storyboard["shots"]:
        if only is not None and shot["id"] not in only:
            continue
        descriptions = [chars[c]["description"] for c in shot.get("characters_in_shot", [])]
        prompt = join_prompt(storyboard["style_block"], *descriptions, shot["image_prompt"])
        results.append(make_image("keyframe", shot["id"], KF_DIR / f"{shot['id']}.png", prompt, shot["seed"],
                                  info, (WIDTH, HEIGHT), reference, force or only is not None))
    return "error" not in results


def main() -> None:
    parser = argparse.ArgumentParser(description="Character reference and keyframes with Cloudflare Workers AI.")
    parser.add_argument("--storyboard", default=str(narration.validate.DEFAULT_STORYBOARD))
    parser.add_argument("--only", dest="top_only", metavar="IDS", help="shortcut for `shots --only IDS`")
    parser.add_argument("--force", dest="top_force", action="store_true", help="with --only: shortcut for `shots --force`")
    sub = parser.add_subparsers(dest="command")
    ref = sub.add_parser("reference", help=f"make {N_CANDIDATES} candidate reference images")
    ref.add_argument("--character", help="character id (default: the first in the storyboard)")
    ref.add_argument("--force", action="store_true", help="regenerate even if cached")
    pick = sub.add_parser("pick", help="choose a candidate as outputs/reference/character.png")
    pick.add_argument("n", type=int, choices=range(1, N_CANDIDATES + 1))
    shots = sub.add_parser("shots", help="make one 1280x720 keyframe per shot")
    shots.add_argument("--only", metavar="IDS", help="comma-separated shot ids to (re)generate, ignoring their cache")
    shots.add_argument("--force", action="store_true", help="regenerate every keyframe")
    args = parser.parse_args()
    if args.top_only or args.top_force:
        if args.command not in (None, "shots"):
            parser.error("--only/--force before the command apply to keyframes only")
        args.command = "shots"
        args.only = getattr(args, "only", None) or args.top_only
        args.force = getattr(args, "force", False) or args.top_force

    if args.command == "pick":
        cmd_pick(args.n)
        return

    storyboard = narration.load_storyboard(Path(args.storyboard))
    info = model_info(common.get_secret("CF_IMAGE_MODEL"))
    print(describe(info))
    if args.command is None:  # no command: both stages, using the cache
        ok = cmd_reference(storyboard, info, None, False)
        print()
        ok = cmd_shots(storyboard, info, None, False) and ok
    elif args.command == "reference":
        ok = cmd_reference(storyboard, info, args.character, args.force)
    else:
        only = None
        if args.only:
            ids = {s.strip() for s in args.only.split(",") if s.strip()}
            unknown = ids - {s["id"] for s in storyboard["shots"]}
            if unknown or not ids:
                sys.exit(f"error: --only: unknown or empty shot ids: {', '.join(sorted(unknown)) or '(none)'}")
            only = ids
        ok = cmd_shots(storyboard, info, only, args.force)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
