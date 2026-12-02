"""Проверка RTSP-потока через ffprobe."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(slots=True)
class ProbeResult:
    ok: bool
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    error: str | None = None


def _args(url: str) -> list[str]:
    return [
        "ffprobe",
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height",
        "-read_intervals",
        "%+2",
        "-timeout",
        "5000000",
        "-of",
        "json",
        url,
    ]


async def probe_stream(url: str, timeout: float = 10.0) -> ProbeResult:
    try:
        process = await asyncio.create_subprocess_exec(
            *_args(url),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        return ProbeResult(ok=False, error="ffprobe не найден в контейнере")

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        return ProbeResult(ok=False, error=f"ffprobe: таймаут {timeout:.0f} с")

    if process.returncode != 0:
        lines = stderr.decode("utf-8", "replace").strip().splitlines()
        reason = lines[-1][:300] if lines else f"код возврата {process.returncode}"
        return ProbeResult(ok=False, error=f"ffprobe: {reason}")

    try:
        payload = json.loads(stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return ProbeResult(ok=False, error="ffprobe: некорректный ответ")

    streams = payload.get("streams") or []
    if not streams:
        return ProbeResult(ok=False, error="ffprobe: в потоке нет видеодорожки")

    stream = streams[0]
    return ProbeResult(
        ok=True,
        codec=(stream.get("codec_name") or "").lower() or None,
        width=stream.get("width"),
        height=stream.get("height"),
    )
