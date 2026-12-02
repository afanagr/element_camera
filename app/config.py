"""Настройки сервиса из переменных окружения."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _backoff(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        values = tuple(int(part) for part in raw.replace(" ", "").split(",") if part)
    except ValueError:
        return default
    return values or default


@dataclass(frozen=True)
class Settings:
    admin_password: str
    db_path: Path = Path("data/cameras.db")
    hls_root: Path = Path("/var/hls")
    preview_interval: int = 60
    preview_max_age: int = 120
    preview_width: int = 640
    preview_quality: int = 3
    hls_time: int = 30
    hls_list_size: int = 6
    backoff: tuple[int, ...] = (5, 15, 60, 300)
    log_lines: int = 200
    start_concurrency: int = 3
    watchdog_interval: float = 10.0
    hls_stale: int = 60
    hls_start_grace: int = 90
    preview_stale: int = 120
    preview_start_grace: int = 180
    transcode_max: int = 4
    cpu_log_interval: int = 60
    ffprobe_timeout: float = 10.0
    extra: dict[str, str] = field(default_factory=dict)


def load_settings() -> Settings:
    password = (os.environ.get("ADMIN_PASSWORD") or "").strip()
    if not password:
        raise RuntimeError("Не задан ADMIN_PASSWORD (пароль админки, Basic Auth)")

    return Settings(
        admin_password=password,
        db_path=Path(os.environ.get("DB_PATH", "data/cameras.db")),
        hls_root=Path(os.environ.get("HLS_ROOT", "/var/hls")),
        preview_interval=_int("PREVIEW_INTERVAL", 60, 5),
        preview_max_age=_int("PREVIEW_MAX_AGE", 120, 10),
        preview_width=_int("PREVIEW_WIDTH", 640, 160),
        preview_quality=_int("PREVIEW_QUALITY", 3, 2),
        hls_time=_int("HLS_TIME", 30, 1),
        hls_list_size=_int("HLS_LIST_SIZE", 6, 2),
        backoff=_backoff("BACKOFF", (5, 15, 60, 300)),
        log_lines=_int("LOG_LINES", 200, 20),
        start_concurrency=_int("START_CONCURRENCY", 3, 1),
        watchdog_interval=float(_int("WATCHDOG_INTERVAL", 10, 2)),
        hls_stale=_int("HLS_STALE", 60, 10),
        hls_start_grace=_int("HLS_START_GRACE", 90, 10),
        preview_stale=_int("PREVIEW_STALE", 120, 10),
        preview_start_grace=_int("PREVIEW_START_GRACE", 180, 10),
        transcode_max=_int("TRANSCODE_MAX", 4, 1),
        cpu_log_interval=_int("CPU_LOG_INTERVAL", 60, 10),
        ffprobe_timeout=float(_int("FFPROBE_TIMEOUT", 10, 2)),
    )
