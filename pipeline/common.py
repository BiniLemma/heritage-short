"""Shared helpers for every pipeline stage: run logging, output caching, retries, secrets.

Typical use inside a stage:

    key = cache_key("keyframe", prompt=prompt, seed=shot["seed"], model=MODEL, settings=settings)
    hit = find_cached("keyframe", key)
    if hit:
        log_call("keyframe", shot["id"], MODEL, settings, shot["seed"], 0, status="cached")
        return hit

    start = time.perf_counter()
    try:
        data = retry(lambda: call_model(prompt, ...), what=f"keyframe {shot['id']}")
    except Exception as e:
        log_call("keyframe", shot["id"], MODEL, settings, shot["seed"],
                 time.perf_counter() - start, status="error", error=e)
        raise
    path = write_output("keyframe", shot["id"], key, ".png", data)
    log_call("keyframe", shot["id"], MODEL, settings, shot["seed"], time.perf_counter() - start)
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

from dotenv import dotenv_values, load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / ".env"
OUTPUTS_DIR = REPO_ROOT / "outputs"
RUNS_LOG = REPO_ROOT / "runs.jsonl"

load_dotenv(ENV_FILE, override=False)

T = TypeVar("T")

# --------------------------------------------------------------------------- secrets

_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)", re.IGNORECASE)
_MIN_SECRET_LEN = 6  # shorter values would redact ordinary words


def get_secret(name: str) -> str:
    """Return a secret from the environment / .env. The error names the variable, never a value."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing secret {name}. Add it to {ENV_FILE.name} (which is gitignored).")
    return value


def _secret_values() -> set[str]:
    """Every value that must never appear in output: all of .env, plus secret-looking env vars."""
    values = {v for v in dotenv_values(ENV_FILE).values() if v} if ENV_FILE.exists() else set()
    values |= {v for k, v in os.environ.items() if _SECRET_NAME.search(k) and v}
    return {v for v in values if len(v) >= _MIN_SECRET_LEN}


def redact(value: Any) -> Any:
    """Recursively replace secret values (and secret-named dict fields) with '***'."""
    secrets = _secret_values()

    def scrub(v: Any) -> Any:
        if isinstance(v, str):
            for s in sorted(secrets, key=len, reverse=True):
                v = v.replace(s, "***")
            return v
        if isinstance(v, dict):
            return {k: "***" if isinstance(k, str) and _SECRET_NAME.search(k) else scrub(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [scrub(x) for x in v]
        return v

    return scrub(value)


def _describe_error(error: BaseException | str | None) -> str | None:
    if error is None:
        return None
    text = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
    return redact(text)


# --------------------------------------------------------------------------- run log

def log_call(
    stage: str,
    shot_id: str | None,
    model: str,
    parameters: dict | None,
    seed: int | None,
    latency_s: float,
    cost_usd: float = 0.0,
    status: str = "ok",
    error: BaseException | str | None = None,
) -> dict:
    """Append one JSON line describing a model call to runs.jsonl and return the record.

    status: "ok", "error" or "cached" (skipped because the output already existed).
    cost_usd: 0 for free tiers. Parameters and errors are redacted before writing.
    """
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "stage": stage,
        "shot_id": shot_id,
        "model": model,
        "parameters": redact(parameters or {}),
        "seed": seed,
        "latency_s": round(float(latency_s), 3),
        "cost_usd": float(cost_usd),
        "status": status,
        "error": _describe_error(error),
    }
    RUNS_LOG.parent.mkdir(parents=True, exist_ok=True)
    with RUNS_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return record


# --------------------------------------------------------------------------- cache

def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cache_key(
    stage: str,
    *,
    prompt: str,
    seed: int | None,
    model: str,
    settings: dict | None = None,
    input_files: Iterable[str | Path] = (),
) -> str:
    """Hash everything that determines a stage's output.

    input_files are hashed by content (e.g. the keyframe fed to image-to-video), so a
    regenerated upstream file invalidates downstream outputs. The shot id is not part of
    the key: identical inputs give identical outputs whatever the shot is called.
    """
    payload = {
        "stage": stage,
        "prompt": prompt,
        "seed": seed,
        "model": model,
        "settings": settings or {},
        "input_files": [_file_digest(Path(p)) for p in input_files],
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _stage_dir(stage: str) -> Path:
    return OUTPUTS_DIR / stage


def find_cached(stage: str, key: str) -> Path | None:
    """Return the existing output for this key in outputs/<stage>/, or None."""
    for path in sorted(_stage_dir(stage).glob(f"*_{key}.*")):
        if path.is_file() and not path.name.endswith(".tmp") and path.stat().st_size > 0:
            return path
    return None


def output_path(stage: str, shot_id: str, key: str, ext: str) -> Path:
    """outputs/<stage>/<shot_id>_<key><ext>"""
    ext = ext if ext.startswith(".") else f".{ext}"
    return _stage_dir(stage) / f"{shot_id}_{key}{ext}"


def write_output(stage: str, shot_id: str, key: str, ext: str, data: bytes) -> Path:
    """Write atomically, so an interrupted run never leaves a half-written file that looks cached."""
    path = output_path(stage, shot_id, key, ext)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path


# --------------------------------------------------------------------------- retry

def retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay_s: float = 2.0,
    max_delay_s: float = 30.0,
    should_retry: Callable[[Exception], bool] = lambda e: True,
    on_error: Callable[[int, Exception], None] | None = None,
    what: str = "call",
) -> T:
    """Call fn() up to `attempts` times with exponential backoff and jitter (2s, 4s, ...).

    should_retry: return False for errors that will not fix themselves (bad request,
    invalid key) to fail immediately. on_error(attempt, exc) runs after every failure,
    e.g. to log the failed attempt with log_call. The last exception is re-raised.
    """
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:
            if on_error:
                on_error(attempt, e)
            if attempt == attempts or not should_retry(e):
                raise
            delay = min(max_delay_s, base_delay_s * 2 ** (attempt - 1)) * random.uniform(0.8, 1.2)
            print(
                f"[retry] {what} failed (attempt {attempt}/{attempts}): {_describe_error(e)}; "
                f"retrying in {delay:.1f}s",
                file=sys.stderr,
            )
            time.sleep(delay)
    raise AssertionError("unreachable")
