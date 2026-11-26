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
from contextvars import ContextVar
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

_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|ACCOUNT_ID)", re.IGNORECASE)
_MIN_SECRET_LEN = 6  # shorter values would redact ordinary words


def get_secret(name: str) -> str:
    """Return a secret from the environment / .env. The error names the variable, never a value."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing secret {name}. Add it to {ENV_FILE.name} (which is gitignored).")
    return value


def _secret_values() -> set[str]:
    """Values that must never appear in output: every secret-named variable in .env or the environment.

    Only names matching _SECRET_NAME count, so settings such as GEMINI_TEXT_MODEL are logged as-is.
    """
    env_file = dotenv_values(ENV_FILE) if ENV_FILE.exists() else {}
    values = {v for k, v in {**env_file, **os.environ}.items() if v and _SECRET_NAME.search(k)}
    return {v for v in values if len(v) >= _MIN_SECRET_LEN}


def _secret_field(key: Any, value: Any) -> bool:
    """A dict field to hide by its name. Token *counts* (e.g. output_tokens: 250) are usage, not secrets."""
    if not isinstance(key, str) or not _SECRET_NAME.search(key):
        return False
    is_count = isinstance(value, int) and not isinstance(value, bool) and key.lower().endswith("tokens")
    return not is_count


def redact(value: Any) -> Any:
    """Recursively replace secret values (and secret-named dict fields) with '***'."""
    secrets = _secret_values()

    def scrub(v: Any) -> Any:
        if isinstance(v, str):
            for s in sorted(secrets, key=len, reverse=True):
                v = v.replace(s, "***")
            return v
        if isinstance(v, dict):
            return {k: "***" if _secret_field(k, x) else scrub(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [scrub(x) for x in v]
        return v

    return scrub(value)


def _describe_error(error: BaseException | str | None) -> str | None:
    if error is None:
        return None
    if isinstance(error, Exception) and (quota := _short_quota_message(error)):
        return redact(quota)
    text = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
    return redact(text)


def describe_error(error: BaseException | str | None) -> str | None:
    """One redacted line for an error; quota errors are shortened to the useful part."""
    return _describe_error(error)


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

# Text files are hashed with line endings normalised to LF. Git on Windows (core.autocrlf)
# checks text out with CRLF and may leave files written by tools as LF, so the same code or
# storyboard would otherwise get a different cache key in each clone (FAILURES.md, clean-clone test).
TEXT_SUFFIXES = {".py", ".json", ".jsonl", ".md", ".txt", ".srt", ".ass", ".csv", ".yaml", ".yml"}


def _file_digest(path: Path) -> str:
    path = Path(path)
    h = hashlib.sha256()
    if path.suffix.lower() in TEXT_SUFFIXES:
        h.update(path.read_bytes().replace(b"\r\n", b"\n"))
        return h.hexdigest()
    with path.open("rb") as f:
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

MAX_RETRY_WAIT_S = 60.0  # a server asking us to wait longer than this is not worth waiting for


def retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay_s: float = 2.0,
    max_delay_s: float = MAX_RETRY_WAIT_S,
    should_retry: Callable[[Exception], bool] | None = None,
    on_error: Callable[[int, Exception], None] | None = None,
    what: str = "call",
) -> T:
    """Call fn() up to `attempts` times with exponential backoff and jitter (2s, 4s, ...).

    should_retry: defaults to is_transient (server errors, short rate limits, network);
    bad requests, bad keys and exhausted daily quotas fail immediately. When the server
    says how long to wait (429 retryDelay), that wait is used if it is longer than the
    backoff. on_error(attempt, exc) runs after every failure, e.g. to log the attempt.
    The last exception is re-raised.
    """
    should_retry = should_retry or is_transient
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:
            if on_error:
                on_error(attempt, e)
            if attempt == attempts or not should_retry(e):
                raise
            delay = base_delay_s * 2 ** (attempt - 1) * random.uniform(0.8, 1.2)
            delay = min(max_delay_s, max(delay, retry_after_s(e) or 0))
            print(
                f"[retry] {what} failed (attempt {attempt}/{attempts}): {_describe_error(e)}; "
                f"retrying in {delay:.1f}s",
                file=sys.stderr,
            )
            time.sleep(delay)
    raise AssertionError("unreachable")


# --------------------------------------------------------------------------- API errors and quotas

class HTTPStatusError(RuntimeError):
    """A non-200 response from a plain HTTP API (e.g. Cloudflare)."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status


def _status(e: Exception) -> int | None:
    code = getattr(e, "code", None) or getattr(e, "status", None)
    return code if isinstance(code, int) else None


def retry_after_s(e: Exception) -> float | None:
    """The wait the server asked for (Gemini's RetryInfo retryDelay), in seconds."""
    m = re.search(r"retryDelay['\"]?\s*:\s*['\"](\d+(?:\.\d+)?)s", str(e))
    return float(m.group(1)) if m else None


def is_daily_quota(e: Exception) -> bool:
    """A 429 for a per-day limit: retrying before the reset cannot work."""
    return _status(e) == 429 and "PerDay" in str(e)


def is_timeout(e: Exception) -> bool:
    return _status(e) == 504 or any("Timeout" in c.__name__ for c in type(e).__mro__)


def is_transient(e: Exception) -> bool:
    """Worth retrying: server errors, short rate limits, timeouts and network failures."""
    status = _status(e)
    if status == 429:
        wait = retry_after_s(e)
        return not is_daily_quota(e) and (wait is None or wait <= MAX_RETRY_WAIT_S)
    if status is not None:
        return status >= 500
    if is_timeout(e):
        return True
    import requests  # local: keep common importable without the HTTP stack loaded

    return isinstance(e, (requests.ConnectionError, requests.Timeout))


def _short_quota_message(e: Exception) -> str | None:
    if _status(e) != 429:
        return None
    text = str(e)
    limit = re.search(r"limit: (\d+)", text)
    model = re.search(r"model: ([\w.\-]+)", text)
    per = "day" if is_daily_quota(e) else ("minute" if "PerMinute" in text else "period")
    wait = retry_after_s(e)
    when = f"; retry in {wait / 3600:.1f}h" if wait and wait >= 3600 else (f"; retry in {wait:.0f}s" if wait else "")
    return (
        f"QuotaExceeded: free-tier limit of {limit.group(1) if limit else '?'} requests per {per}"
        f" reached for {model.group(1) if model else 'this model'}{when}"
    )


QUOTA_TZ = "America/Los_Angeles"  # Gemini daily quotas reset at midnight Pacific time


def quota_resets(now: datetime | None = None) -> tuple[datetime, datetime]:
    """(last reset, next reset): the midnights in QUOTA_TZ around `now`, as aware datetimes.

    Built from calendar dates rather than "+24 h" so the 23- and 25-hour days at
    daylight-saving changes come out right.
    """
    from datetime import time as dtime, timedelta
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(QUOTA_TZ)
    today = (now or datetime.now(timezone.utc)).astimezone(tz).date()
    last = datetime.combine(today, dtime.min, tzinfo=tz)
    nxt = datetime.combine(today + timedelta(days=1), dtime.min, tzinfo=tz)
    return last, nxt


def describe_next_reset(now: datetime | None = None) -> str:
    """e.g. '11:00 on Thu 26 Nov local time (UTC+03:00), in 8h36m'."""
    now = now or datetime.now(timezone.utc)
    nxt = quota_resets(now)[1]
    local = nxt.astimezone()  # this computer's time zone
    left = int((nxt - now).total_seconds() // 60)
    offset = local.strftime("%z")
    return (f"{local:%H:%M} on {local:%a} {local.day} {local:%b} local time "
            f"(UTC{offset[:3]}:{offset[3:]}), in {left // 60}h{left % 60:02d}m")


# Errors raised before any bytes reached the provider: the connection was never made.
_NOT_SENT = re.compile(
    r"^(ConnectError|ConnectionError|ConnectTimeout|NewConnectionError|NameResolutionError|"
    r"SSLError|ProxyError)\b|Failed to establish a new connection|getaddrinfo failed"
)


def reached_provider(record: dict) -> bool:
    """Did this runs.jsonl record's request actually reach the provider?

    ok -> yes. cached (or anything skipped) -> no. error -> yes if the provider answered
    (any HTTP error, including 429 refusals, 5xx and server-side timeouts, or a reply we
    could not use) or the request was sent and the wait timed out; no only if the
    connection itself failed.
    """
    status = record.get("status")
    if status == "ok":
        return True
    if status != "error":
        return False
    return not _NOT_SENT.search(record.get("error") or "")


def requests_since_reset(model: str, now: datetime | None = None) -> int:
    """Requests to `model` that reached the provider since the last midnight Pacific.

    Counts refused and failed requests too (they reached Google, and may count against
    its quota); skips cached lines and requests the script never sent. An estimate:
    requests made outside this repository (other scripts, AI Studio) are not seen, and
    Google's own count has been observed to differ by a few (FAILURES.md #9).
    """
    last_reset = quota_resets(now)[0]
    if not RUNS_LOG.exists():
        return 0
    count = 0
    with RUNS_LOG.open(encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                if (r.get("model") == model and reached_provider(r)
                        and datetime.fromisoformat(r["timestamp"]) >= last_reset):
                    count += 1
            except (ValueError, KeyError, TypeError):
                continue
    return count


# --------------------------------------------------------------------------- logged calls and fallback

# --------------------------------------------------------------------------- usage + TTS budget
_USAGE: ContextVar[dict | None] = ContextVar("usage", default=None)


def record_usage(resp: Any = None, **extra: Any) -> None:
    """Called inside a logged_call: keep the provider's own usage figures for the log line.

    From a Gemini response it takes usage_metadata (prompt / output / total tokens, with the
    output modality, e.g. AUDIO for TTS). `extra` adds measured values such as audio_s.
    Outside a logged_call it does nothing.
    """
    usage = _USAGE.get()
    if usage is None:
        return
    meta = getattr(resp, "usage_metadata", None)
    if meta is not None:
        for key, field in (("prompt_tokens", "prompt_token_count"), ("output_tokens", "candidates_token_count"),
                           ("thinking_tokens", "thoughts_token_count"), ("total_tokens", "total_token_count")):
            value = getattr(meta, field, None)
            if value is not None:
                usage[key] = value
        details = getattr(meta, "candidates_tokens_details", None) or []
        modalities = {str(getattr(d, "modality", "")).split(".")[-1]: getattr(d, "token_count", None) for d in details}
        if modalities:
            usage["output_by_modality"] = modalities
    usage.update(extra)


TTS_DOCUMENTED_DAILY_LIMIT = 10  # Gemini TTS free tier, requests per Pacific-time day
_warned_tts_limit = False


def tts_daily_limit() -> int:
    """The TTS budget every script shares (GEMINI_TTS_DAILY_LIMIT, default 10).

    Google has accepted more than 10 on some days (COSTS.md), but that is not documented and
    can stop at any time, so a higher setting is allowed only with a warning.
    """
    global _warned_tts_limit
    limit = int(os.environ.get("GEMINI_TTS_DAILY_LIMIT", str(TTS_DOCUMENTED_DAILY_LIMIT)))
    if limit > TTS_DOCUMENTED_DAILY_LIMIT and not _warned_tts_limit:
        print(f"warning: GEMINI_TTS_DAILY_LIMIT={limit} is above the documented free tier of "
              f"{TTS_DOCUMENTED_DAILY_LIMIT}/day; requests past {TTS_DOCUMENTED_DAILY_LIMIT} may be refused or billed",
              file=sys.stderr)
        _warned_tts_limit = True
    return limit


def tts_budget(model: str) -> tuple[int, int]:
    """(requests that reached Google since the last reset, daily limit). Use before every TTS call."""
    return requests_since_reset(model), tts_daily_limit()


def logged_call(
    stage: str,
    shot_id: str | None,
    model: str,
    params: dict,
    seed: int | None,
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    should_retry: Callable[[Exception], bool] | None = None,
    cost_usd: float = 0.0,
) -> T:
    """Run fn() with retries and write one runs.jsonl line per attempt (failed or successful)."""
    started = [time.perf_counter()]
    usage: dict = {}

    def attempt() -> T:
        started[0] = time.perf_counter()
        usage.clear()
        token = _USAGE.set(usage)
        try:
            return fn()
        finally:
            _USAGE.reset(token)

    def log_failure(n: int, e: Exception) -> None:
        log_call(stage, shot_id, model, {**params, "attempt": n}, seed,
                 time.perf_counter() - started[0], status="error", error=e)

    result = retry(attempt, attempts=attempts, should_retry=should_retry, on_error=log_failure,
                   what=f"{stage} {shot_id or ''} {model}".strip())
    log_call(stage, shot_id, model, {**params, **({"usage": dict(usage)} if usage else {})}, seed,
             time.perf_counter() - started[0], cost_usd=cost_usd)
    return result


def with_fallback(
    models: list[str],
    fn: Callable[[str], T],
    *,
    stage: str,
    shot_id: str | None,
    params: dict,
    seed: int | None = None,
) -> tuple[str, T]:
    """Try fn(model) for each model in order; move on when a model stays overloaded.

    Each model gets the normal retries, except that a timeout moves straight to the next
    model (waiting again rarely helps). A model that is overloaded, out of daily quota or
    not found (404, e.g. retired) is skipped. Other errors (bad request, bad key) stop
    immediately, since another model would fail the same way. Returns (model_used, result).
    """
    for i, model in enumerate(models):
        has_next = i < len(models) - 1
        retryable = (lambda e: is_transient(e) and not is_timeout(e)) if has_next else is_transient
        try:
            return model, logged_call(stage, shot_id, model, params, seed, lambda: fn(model), should_retry=retryable)
        except Exception as e:
            unavailable = is_transient(e) or is_daily_quota(e) or _status(e) == 404
            if not (has_next and unavailable):
                raise
            print(f"[fallback] {model} unavailable ({_describe_error(e)}); trying {models[i + 1]}", file=sys.stderr)
    raise AssertionError("unreachable")


def text_models() -> list[str]:
    """GEMINI_TEXT_MODEL first, then GEMINI_TEXT_FALLBACK_MODELS (comma-separated), no duplicates."""
    primary = get_secret("GEMINI_TEXT_MODEL")
    fallbacks = os.environ.get("GEMINI_TEXT_FALLBACK_MODELS", DEFAULT_TEXT_FALLBACKS)
    models = [primary] + [m.strip() for m in fallbacks.split(",") if m.strip()]
    return list(dict.fromkeys(models))


# Measured 2026-11-25 (see FAILURES.md): 3.8-flash returned 503s or took 87-134s; 3.7-flash
# timed out; 3.5-flash swung from 2s to 476s; 3.5-flash-lite answered in 4.9s. The 2.5 models
# are listed but return 404. Lite is the last resort: lower quality for writing.
DEFAULT_TEXT_FALLBACKS = "gemini-3.5-flash,gemini-3.5-flash-lite"
TEXT_TIMEOUT_S = 60  # enough for a full storyboard from a healthy model; overloaded 3.8-flash
                     # took 87-134s even for a one-word reply, so cut off and fall back


def gemini_client(api_version: str | None = None, timeout_s: float | None = None):
    """A Gemini client with the SDK's own silent retries off (5 by default), so every
    attempt goes through retry()/logged_call() and is logged. TTS needs api_version="v1beta"."""
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=get_secret("GEMINI_API_KEY"),
        http_options=types.HttpOptions(
            api_version=api_version,
            timeout=int(timeout_s * 1000) if timeout_s else None,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
