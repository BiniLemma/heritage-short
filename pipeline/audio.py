"""WAV helpers for Gemini TTS audio: keep the C2PA provenance manifest out of the sound.

Gemini TTS returns raw 16-bit PCM followed by a RIFF-style chunk: b"C2PA", a little-endian
size, then a JUMBF/CBOR C2PA manifest ("Applied imperceptible SynthID watermark",
digitalSourceType trainedAlgorithmicMedia). Writing all of it into a WAV's data chunk
makes the manifest play as ~160 ms of full-scale noise at the end of every line
(FAILURES.md). These helpers put the PCM in the data chunk and the manifest in its own
C2PA chunk after it, where players ignore it and the provenance is kept (ETHICS.md).
"""

from __future__ import annotations

import math
import os
import struct
import wave
from pathlib import Path

C2PA_ID = b"C2PA"
TAIL_CHECK_S = 0.3
TAIL_LIMIT_DBFS = -1.0


def split_c2pa(data: bytes) -> tuple[bytes, bytes | None]:
    """Split audio bytes into (pcm, c2pa_chunk). c2pa_chunk is the whole chunk, header included.

    Only a C2PA chunk whose size field reaches exactly to the end of the bytes (allowing
    one RIFF pad byte) is taken, so speech that happens to contain the letters "C2PA"
    is never cut.
    """
    pos = data.rfind(C2PA_ID)
    while pos >= 0:
        if pos % 2 == 0 and pos + 8 <= len(data):
            size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            end = pos + 8 + size
            if end == len(data) or (size % 2 == 1 and end + 1 == len(data)):
                return data[:pos], data[pos:]
        pos = data.rfind(C2PA_ID, 0, pos)
    return data, None


def _chunk(chunk_id: bytes, payload: bytes) -> bytes:
    return chunk_id + struct.pack("<I", len(payload)) + payload + (b"\x00" if len(payload) % 2 else b"")


def build_wav(pcm: bytes, sample_rate: int, c2pa: bytes | None = None,
              channels: int = 1, sample_width: int = 2, fmt: bytes | None = None,
              extra: list[bytes] = ()) -> bytes:
    """A RIFF/WAVE file: fmt, any extra chunks, data (PCM only), then the C2PA chunk if any."""
    if fmt is None:
        block = channels * sample_width
        fmt = struct.pack("<HHIIHH", 1, channels, sample_rate, sample_rate * block, block, sample_width * 8)
    body = b"WAVE" + _chunk(b"fmt ", fmt) + b"".join(extra) + _chunk(b"data", pcm)
    if c2pa:
        body += c2pa + (b"\x00" if len(c2pa) % 2 else b"")
    return b"RIFF" + struct.pack("<I", len(body)) + body


def tts_to_wav(data: bytes, sample_rate: int) -> bytes:
    """Gemini TTS inline audio (PCM + C2PA chunk) -> a correct WAV that keeps the manifest."""
    pcm, c2pa = split_c2pa(data)
    if len(pcm) % 2:
        pcm = pcm[:-1]
    return build_wav(pcm, sample_rate, c2pa)


def _chunks(raw: bytes) -> list[tuple[bytes, bytes]]:
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError("not a RIFF/WAVE file")
    out, pos = [], 12
    while pos + 8 <= len(raw):
        cid = raw[pos:pos + 4]
        size = struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        out.append((cid, raw[pos + 8:pos + 8 + size]))
        pos += 8 + size + (size & 1)
    return out


def repair_wav(path: Path) -> int:
    """If the file's data chunk ends with a C2PA chunk, move it out of the audio.

    Rewrites the file in place (atomically) and returns the number of bytes moved out of
    the audio, or 0 if the file was already clean. Works on files written by narration.py
    and on copies trimmed with FFmpeg, which carry the same bytes as samples.
    """
    raw = path.read_bytes()
    chunks = _chunks(raw)
    fmt = next((p for c, p in chunks if c == b"fmt "), None)
    data = next((p for c, p in chunks if c == b"data"), None)
    if fmt is None or data is None:
        raise ValueError(f"{path.name}: no fmt or data chunk")
    pcm, c2pa = split_c2pa(data)
    if c2pa is None:
        return 0
    existing = next((c for c, _ in chunks if c == C2PA_ID), None)
    extra = [_chunk(c, p) for c, p in chunks if c not in (b"fmt ", b"data", C2PA_ID)]
    keep = None if existing else c2pa  # never store two manifests
    sample_rate = struct.unpack("<I", fmt[4:8])[0]
    fixed = build_wav(pcm, sample_rate, keep, fmt=fmt, extra=extra)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(fixed)
    os.replace(tmp, path)
    return len(c2pa)


SILENCE_DBFS = -45.0
TRAIL_KEEP_S = 0.10
_WINDOW_S = 0.01


def trim_trailing_silence(path: Path, keep_s: float = TRAIL_KEEP_S, threshold_dbfs: float = SILENCE_DBFS) -> float:
    """Cut silence after the last sound down to `keep_s`. Returns seconds removed (0 if none).

    Speech is never touched: only 10 ms windows after the last window louder than
    `threshold_dbfs` count as silence. Other chunks (C2PA manifest, LIST) are kept.
    """
    raw = path.read_bytes()
    chunks = _chunks(raw)
    fmt = next(p for c, p in chunks if c == b"fmt ")
    pcm = next(p for c, p in chunks if c == b"data")
    channels, sample_rate = struct.unpack("<HI", fmt[2:8])
    block = channels * 2
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2])
    threshold = 32768 * 10 ** (threshold_dbfs / 20)
    win = max(1, int(sample_rate * _WINDOW_S)) * channels

    last_loud = None
    for start in range(0, len(samples), win):
        if max(map(abs, samples[start:start + win]), default=0) > threshold:
            last_loud = start
    if last_loud is None:
        return 0.0  # all silence: leave it for a human to look at
    keep_until = min(len(samples), last_loud + win + int(keep_s * sample_rate) * channels)
    removed = (len(samples) - keep_until) // channels / sample_rate
    if removed < _WINDOW_S:
        return 0.0
    new_pcm = pcm[: keep_until * 2 // block * block]
    c2pa = next((_chunk(c, p) for c, p in chunks if c == C2PA_ID), None)
    extra = [_chunk(c, p) for c, p in chunks if c not in (b"fmt ", b"data", C2PA_ID)]
    fixed = build_wav(new_pcm, sample_rate, c2pa, fmt=fmt, extra=extra)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(fixed)
    os.replace(tmp, path)
    return removed


def has_c2pa_chunk(path: Path) -> bool:
    return any(c == C2PA_ID for c, _ in _chunks(path.read_bytes()))


def tail_peak_dbfs(path: Path, seconds: float = TAIL_CHECK_S) -> float:
    """Peak level of the last `seconds` of a 16-bit PCM WAV, in dBFS (-inf for silence)."""
    with wave.open(str(path)) as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path.name}: expected 16-bit PCM")
        n = w.getnframes()
        frames = int(w.getframerate() * seconds)
        w.setpos(max(0, n - frames))
        raw = w.readframes(frames)
    samples = struct.unpack(f"<{len(raw) // 2}h", raw[: len(raw) // 2 * 2])
    peak = max((abs(s) for s in samples), default=0)
    return -math.inf if peak == 0 else 20 * math.log10(peak / 32768)


def tail_problems(paths: list[Path]) -> list[str]:
    """Files whose last 0.3 s peaks above -1 dBFS: the signature of non-audio bytes at the end."""
    problems = []
    for p in paths:
        peak = tail_peak_dbfs(p)
        if peak > TAIL_LIMIT_DBFS:
            problems.append(f"{p.name}: last {TAIL_CHECK_S:g}s peaks at {peak:.1f} dBFS (limit {TAIL_LIMIT_DBFS:g})")
    return problems
