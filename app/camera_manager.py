"""Менеджер ffmpeg-процессов: HLS + JPEG-превью на камеру.

На каждую камеру — два независимых процесса:
  * HLS     — RTSP -> сегменты в tmpfs (copy для H.264, libx264 для остального);
  * preview — RTSP -> JPEG раз в PREVIEW_INTERVAL секунд (перезапись файла).

Оба живут в цикле «запуск -> ожидание -> backoff -> запуск», stderr читается
отдельной таской в кольцевой буфер. Watchdog снимает зависшие процессы, если
выходные файлы перестали обновляться.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import db
from .config import Settings
from .ffprobe import probe_stream
from .models import Camera

log = logging.getLogger(__name__)

COPY_CODECS = {"h264"}
HLS_SEGMENT_GLOB = "seg_*.ts"
HEALTHY_UPTIME = 60.0


def _out_dir(camera: Camera, settings: Settings) -> Path:
    return settings.hls_root / str(camera.id)


def hls_args(camera: Camera, codec: str | None, settings: Settings) -> list[str]:
    """Команда ffmpeg для HLS: H.264 копируем, остальное транскодируем."""
    out_dir = _out_dir(camera, settings)
    args = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostdin",
        "-rtsp_transport",
        "tcp",
        "-i",
        camera.rtsp_url,
    ]
    if (codec or "").lower() in COPY_CODECS:
        args += ["-c:v", "copy"]
    else:
        args += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-tune",
            "zerolatency",
            "-pix_fmt",
            "yuv420p",
            "-force_key_frames",
            f"expr:gte(t,n_forced*{settings.hls_time})",
        ]
    args += [
        "-an",
        "-f",
        "hls",
        "-hls_time",
        str(settings.hls_time),
        "-hls_list_size",
        str(settings.hls_list_size),
        "-hls_flags",
        "delete_segments+omit_endlist+independent_segments",
        "-hls_segment_filename",
        str(out_dir / "seg_%05d.ts"),
        str(out_dir / "index.m3u8"),
    ]
    return args


def preview_args(camera: Camera, settings: Settings) -> list[str]:
    """Команда ffmpeg для превью: один кадр раз в PREVIEW_INTERVAL секунд.

    -skip_frame nokey -threads 1 — декодируем только ключевые кадры в один поток.
    Без этого ffmpeg декодирует весь поток 1080p ради одного кадра в минуту:
    замер на живой камере 6.3 Мбит/с — 20% ядра и 280 МБ ОЗУ против 3.5% и 48 МБ.

    Ширина и качество JPEG настраиваются (PREVIEW_WIDTH / PREVIEW_QUALITY):
    на стене FHD/4K плитка крупная, 320 px выглядит мылом.
    """
    target = _out_dir(camera, settings) / "preview.jpg"
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostdin",
        "-skip_frame",
        "nokey",
        "-threads",
        "1",
        "-rtsp_transport",
        "tcp",
        "-i",
        camera.rtsp_url,
        "-an",
        "-vf",
        f"scale={settings.preview_width}:-2",
        "-r",
        f"1/{settings.preview_interval}",
        "-q:v",
        str(settings.preview_quality),
        "-update",
        "1",
        "-y",
        str(target),
    ]


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


@dataclass
class CameraState:
    camera: Camera
    hls_task: asyncio.Task[None] | None = None
    preview_task: asyncio.Task[None] | None = None
    hls_proc: asyncio.subprocess.Process | None = None
    preview_proc: asyncio.subprocess.Process | None = None
    hls_log: deque[str] = field(default_factory=lambda: deque(maxlen=200))
    preview_log: deque[str] = field(default_factory=lambda: deque(maxlen=200))
    restart_count: int = 0
    hls_backoff: int = 0
    preview_backoff: int = 0
    hls_started_at: float = 0.0
    preview_started_at: float = 0.0
    need_probe: bool = True
    last_error: str = ""
    cpu_percent: float = 0.0
    preview_cpu_percent: float = 0.0
    _cpu_sample: tuple[float, int, int] | None = None
    _cpu_logged_at: float = 0.0


class CameraManager:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._states: dict[int, CameraState] = {}
        self._start_sem = asyncio.Semaphore(settings.start_concurrency)
        self._transcode_sem = asyncio.Semaphore(settings.transcode_max)
        self._stopping = asyncio.Event()
        self._watchdog_task: asyncio.Task[None] | None = None
        self._storage_logged_at = 0.0
        settings.hls_root.mkdir(parents=True, exist_ok=True)

    # --- жизненный цикл ----------------------------------------------------

    async def start(self) -> None:
        self._stopping.clear()
        for camera in db.list_cameras(self._settings.db_path, enabled_only=True):
            self.add(camera)
        self._watchdog_task = asyncio.create_task(self._watchdog(), name="watchdog")
        log.info("менеджер камер запущен: %s активных", len(self._states))

    async def stop(self) -> None:
        self._stopping.set()
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watchdog_task
            self._watchdog_task = None
        for state in list(self._states.values()):
            await self._stop_state(state)
        self._states.clear()
        log.info("менеджер камер остановлен")

    def add(self, camera: Camera) -> None:
        if not camera.is_enabled:
            return
        state = self._states.get(camera.id)
        if state is not None:
            state.camera = camera
            return
        self._ensure_dir(camera.id)
        state = CameraState(
            camera=camera,
            hls_log=deque(maxlen=self._settings.log_lines),
            preview_log=deque(maxlen=self._settings.log_lines),
        )
        self._states[camera.id] = state
        self._spawn_tasks(state)

    async def remove(self, camera_id: int) -> None:
        state = self._states.pop(camera_id, None)
        if state is not None:
            await self._stop_state(state)
        shutil.rmtree(self.hls_dir(camera_id), ignore_errors=True)

    async def restart(self, camera_id: int) -> bool:
        state = self._states.get(camera_id)
        if state is None:
            return False
        await self._stop_state(state)
        state.need_probe = True
        state.hls_backoff = 0
        state.preview_backoff = 0
        state.last_error = ""
        state.restart_count += 1
        state.hls_log.append("--- принудительный перезапуск ---")
        state.preview_log.append("--- принудительный перезапуск ---")
        self._spawn_tasks(state)
        return True

    def _spawn_tasks(self, state: CameraState) -> None:
        state.hls_task = asyncio.create_task(self._hls_loop(state), name=f"hls-{state.camera.id}")
        state.preview_task = asyncio.create_task(
            self._preview_loop(state), name=f"preview-{state.camera.id}"
        )

    async def _stop_state(self, state: CameraState) -> None:
        for task in (state.hls_task, state.preview_task):
            if task is not None:
                task.cancel()
        for process in (state.hls_proc, state.preview_proc):
            if process is not None and process.returncode is None:
                await self._terminate(process)
        for task in (state.hls_task, state.preview_task):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        state.hls_task = None
        state.preview_task = None
        state.hls_proc = None
        state.preview_proc = None


    # --- пути --------------------------------------------------------------

    def hls_dir(self, camera_id: int) -> Path:
        return self._settings.hls_root / str(camera_id)

    def playlist_path(self, camera_id: int) -> Path:
        return self.hls_dir(camera_id) / "index.m3u8"

    def preview_path(self, camera_id: int) -> Path:
        return self.hls_dir(camera_id) / "preview.jpg"

    def _ensure_dir(self, camera_id: int) -> None:
        self.hls_dir(camera_id).mkdir(parents=True, exist_ok=True)

    # --- статусы -----------------------------------------------------------

    def _latest_segment_mtime(self, camera_id: int) -> float | None:
        latest: float | None = None
        try:
            for entry in self.hls_dir(camera_id).glob(HLS_SEGMENT_GLOB):
                mtime = _mtime(entry)
                if mtime and (latest is None or mtime > latest):
                    latest = mtime
        except OSError:
            return latest
        return latest

    def _evaluate(self, state: CameraState) -> tuple[str, float | None]:
        now = time.time()
        segment = self._latest_segment_mtime(state.camera.id)
        preview = _mtime(self.preview_path(state.camera.id))
        hls_ok = (
            state.hls_proc is not None
            and state.hls_proc.returncode is None
            and segment is not None
            and now - segment <= self._settings.hls_stale
        )
        preview_ok = (
            preview is not None and now - preview <= self._settings.preview_stale
        )
        return ("online" if hls_ok and preview_ok else "offline"), preview

    def public_status(self, camera: Camera) -> dict[str, Any]:
        state = self._states.get(camera.id)
        if state is None:
            return {
                "id": camera.id,
                "name": camera.name,
                "status": "offline",
                "preview_updated_at": None,
            }
        status, preview = self._evaluate(state)
        return {
            "id": camera.id,
            "name": camera.name,
            "status": status,
            "preview_updated_at": _iso(preview),
        }

    def status_detail(self, camera_id: int) -> dict[str, Any]:
        state = self._states.get(camera_id)
        if state is None:
            return {
                "status": "offline",
                "last_frame_at": None,
                "restart_count": 0,
                "codec": None,
                "last_error": "камера не запущена (выключена или удаляется)",
            }
        status, preview = self._evaluate(state)
        return {
            "status": status,
            "last_frame_at": _iso(preview),
            "restart_count": state.restart_count,
            "codec": state.camera.codec,
            "last_error": state.last_error or None,
        }

    def admin_row(self, camera: Camera) -> dict[str, Any]:
        state = self._states.get(camera.id)
        status, preview = ("offline", None) if state is None else self._evaluate(state)
        return {
            "id": camera.id,
            "name": camera.name,
            "rtsp_url": camera.rtsp_url,
            "codec": camera.codec,
            "enabled": camera.is_enabled,
            "status": status,
            "restart_count": state.restart_count if state else 0,
            "last_error": (state.last_error or None) if state else None,
            "preview_updated_at": _iso(preview),
        }

    def logs(self, camera_id: int) -> tuple[str, str]:
        state = self._states.get(camera_id)
        if state is None:
            return "", ""
        return "\n".join(state.hls_log), "\n".join(state.preview_log)


    # --- циклы процессов --------------------------------------------------

    async def _hls_loop(self, state: CameraState) -> None:
        settings = self._settings
        while not self._stopping.is_set():
            camera = state.camera
            codec = camera.codec

            if state.need_probe:
                async with self._start_sem:
                    probe = await probe_stream(camera.rtsp_url, settings.ffprobe_timeout)
                if not probe.ok:
                    state.last_error = probe.error or "поток недоступен"
                    state.hls_log.append(f"ffprobe: {state.last_error}")
                    await self._backoff(state, "hls")
                    continue
                state.need_probe = False
                codec = probe.codec
                state.hls_log.append(f"ffprobe: ok, кодек {codec}")
                if codec and codec != camera.codec:
                    updated = db.update_camera(
                        settings.db_path, camera.id, codec=codec, update_codec=True
                    )
                    if updated is not None:
                        state.camera = updated
                        camera = updated

            acquired = False
            if (codec or "").lower() not in COPY_CODECS:
                try:
                    await asyncio.wait_for(self._transcode_sem.acquire(), timeout=2.0)
                    acquired = True
                except TimeoutError:
                    state.last_error = (
                        "нет свободного слота транскодинга "
                        f"(TRANSCODE_MAX={settings.transcode_max})"
                    )
                    state.hls_log.append(state.last_error)
                    await self._backoff(state, "hls")
                    continue

            try:
                args = hls_args(camera, codec, settings)
                state.hls_log.append("$ " + " ".join(args))
                async with self._start_sem:
                    process = await asyncio.create_subprocess_exec(
                        *args,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE,
                    )
                state.hls_proc = process
                state.hls_started_at = time.monotonic()
                state.last_error = ""
                reader = asyncio.create_task(self._drain(process, state.hls_log))
                code = await process.wait()
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader
                uptime = time.monotonic() - state.hls_started_at
                state.hls_proc = None
                if self._stopping.is_set():
                    return
                state.restart_count += 1
                state.hls_log.append(f"HLS-процесс завершён (код {code}) через {uptime:.0f} с")
                if uptime >= HEALTHY_UPTIME:
                    state.hls_backoff = 0
                    await self._sleep(1.0)
                else:
                    state.last_error = f"HLS-процесс упал через {uptime:.0f} с (код {code})"
                    await self._backoff(state, "hls")
            finally:
                if acquired:
                    self._transcode_sem.release()

    async def _preview_loop(self, state: CameraState) -> None:
        settings = self._settings
        while not self._stopping.is_set():
            args = preview_args(state.camera, settings)
            state.preview_log.append("$ " + " ".join(args))
            try:
                async with self._start_sem:
                    process = await asyncio.create_subprocess_exec(
                        *args,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE,
                    )
            except FileNotFoundError:
                state.preview_log.append("ffmpeg не найден в контейнере")
                await self._backoff(state, "preview")
                continue

            state.preview_proc = process
            state.preview_started_at = time.monotonic()
            reader = asyncio.create_task(self._drain(process, state.preview_log))
            code = await process.wait()
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            uptime = time.monotonic() - state.preview_started_at
            state.preview_proc = None
            if self._stopping.is_set():
                return
            state.preview_log.append(
                f"preview-процесс завершён (код {code}) через {uptime:.0f} с"
            )
            if uptime >= HEALTHY_UPTIME:
                state.preview_backoff = 0
                await self._sleep(1.0)
            else:
                await self._backoff(state, "preview")


    # --- служебное ---------------------------------------------------------

    async def _backoff(self, state: CameraState, which: str) -> None:
        delays = self._settings.backoff
        if which == "hls":
            index = min(state.hls_backoff, len(delays) - 1)
            state.hls_backoff = min(state.hls_backoff + 1, len(delays) - 1)
            target = state.hls_log
        else:
            index = min(state.preview_backoff, len(delays) - 1)
            state.preview_backoff = min(state.preview_backoff + 1, len(delays) - 1)
            target = state.preview_log
        delay = delays[index]
        target.append(f"повтор через {delay} с")
        await self._sleep(float(delay))

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stopping.wait(), timeout=seconds)

    async def _drain(self, process: asyncio.subprocess.Process, buffer: deque[str]) -> None:
        stream = process.stderr
        if stream is None:
            return
        while True:
            line = await stream.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                buffer.append(text)

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5.0)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(Exception):
                await process.wait()

    # --- watchdog ----------------------------------------------------------

    async def _watchdog(self) -> None:
        while not self._stopping.is_set():
            await self._sleep(self._settings.watchdog_interval)
            if self._stopping.is_set():
                return
            for state in list(self._states.values()):
                try:
                    await self._check_state(state)
                except Exception:
                    log.exception("watchdog: ошибка проверки камеры %s", state.camera.id)
            self._check_storage()

    def _check_storage(self) -> None:
        """tmpfs конечен: заранее предупреждаем, что сегменты перестанут влезать."""
        now = time.monotonic()
        if now - self._storage_logged_at < 300:
            return
        self._storage_logged_at = now
        try:
            usage = shutil.disk_usage(self._settings.hls_root)
        except OSError:
            return
        if not usage.total:
            return
        percent = usage.used / usage.total * 100
        if percent >= 85:
            log.warning(
                "tmpfs %s заполнен на %.0f%% (%.0f из %.0f МБ): уменьшите HLS_TIME/"
                "HLS_LIST_SIZE или увеличьте size в docker-compose.yml",
                self._settings.hls_root,
                percent,
                usage.used / 1048576,
                usage.total / 1048576,
            )

    async def _check_state(self, state: CameraState) -> None:
        settings = self._settings
        now = time.time()
        monotonic_now = time.monotonic()

        hls = state.hls_proc
        if hls is not None and hls.returncode is None:
            uptime = monotonic_now - state.hls_started_at
            segment = self._latest_segment_mtime(state.camera.id)
            if uptime > settings.hls_start_grace and (
                segment is None or now - segment > settings.hls_stale
            ):
                state.hls_log.append("watchdog: нет новых HLS-сегментов — перезапуск")
                log.warning("камера %s: HLS завис — перезапускаю", state.camera.id)
                await self._terminate(hls)

        preview = state.preview_proc
        if preview is not None and preview.returncode is None:
            uptime = monotonic_now - state.preview_started_at
            mtime = _mtime(self.preview_path(state.camera.id))
            if uptime > settings.preview_start_grace and (
                mtime is None or now - mtime > settings.preview_stale
            ):
                state.preview_log.append("watchdog: превью не обновляется — перезапуск")
                log.warning("камера %s: превью зависло — перезапускаю", state.camera.id)
                with contextlib.suppress(OSError):
                    self.preview_path(state.camera.id).unlink()
                await self._terminate(preview)

        self._sample_cpu(state, monotonic_now)

    def _sample_cpu(self, state: CameraState, now: float) -> None:
        hls = state.hls_proc
        preview = state.preview_proc
        hls_ticks = _read_cpu_ticks(hls.pid) if hls and hls.returncode is None else None
        preview_ticks = (
            _read_cpu_ticks(preview.pid) if preview and preview.returncode is None else None
        )
        previous = state._cpu_sample
        if previous is not None and hls_ticks is not None and preview_ticks is not None:
            prev_time, prev_hls, prev_preview = previous
            delta_time = now - prev_time
            if delta_time > 0:
                hz = os.sysconf("SC_CLK_TCK") or 100
                if hls_ticks >= prev_hls:
                    state.cpu_percent = 100.0 * (hls_ticks - prev_hls) / hz / delta_time
                if preview_ticks >= prev_preview:
                    state.preview_cpu_percent = (
                        100.0 * (preview_ticks - prev_preview) / hz / delta_time
                    )
        state._cpu_sample = (now, hls_ticks or 0, preview_ticks or 0)
        if now - state._cpu_logged_at >= self._settings.cpu_log_interval:
            state._cpu_logged_at = now
            log.info(
                "камера %s: CPU hls %.1f%%, preview %.1f%%, рестартов %s",
                state.camera.id,
                state.cpu_percent,
                state.preview_cpu_percent,
                state.restart_count,
            )
            total = state.cpu_percent + state.preview_cpu_percent
            if total > 90.0:
                log.warning(
                    "камера %s: CPU %.1f%% — потолок одного ядра, проверьте TRANSCODE_MAX",
                    state.camera.id,
                    total,
                )


def _read_cpu_ticks(pid: int) -> int | None:
    """utime+stime процесса из /proc/<pid>/stat (в тиках)."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    cut = raw.rfind(")")
    if cut < 0:
        return None
    fields = raw[cut + 2 :].split()
    if len(fields) < 13:
        return None
    try:
        return int(fields[11]) + int(fields[12])
    except ValueError:
        return None

