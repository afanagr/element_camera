"""CameraManager: команды ffmpeg, backoff, статусы, чтение CPU."""

from __future__ import annotations

import asyncio
import os

from app.camera_manager import (
    CameraManager,
    CameraState,
    _read_cpu_ticks,
    hls_args,
    preview_args,
)
from app.models import Camera


def _camera(codec: str | None = "h264") -> Camera:
    return Camera(
        id=7,
        name="cam",
        rtsp_url="rtsp://user:pass@10.0.0.1/live",
        codec=codec,
        enabled=1,
        created_at="2026-01-01T00:00:00Z",
    )


def test_hls_args_copy_for_h264(settings) -> None:
    args = hls_args(_camera(), "h264", settings)
    assert args[0] == "ffmpeg"
    assert args[args.index("-rtsp_transport") + 1] == "tcp"
    assert args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-hls_time") + 1] == "30"
    assert args[args.index("-hls_list_size") + 1] == "6"
    assert "delete_segments+omit_endlist+independent_segments" in args
    assert args[-1] == str(settings.hls_root / "7" / "index.m3u8")
    assert "libx264" not in args


def test_hls_args_transcode_for_hevc(settings) -> None:
    args = hls_args(_camera("hevc"), "hevc", settings)
    assert args[args.index("-c:v") + 1] == "libx264"
    assert args[args.index("-preset") + 1] == "veryfast"
    assert args[args.index("-tune") + 1] == "zerolatency"
    assert any(str(item).startswith("expr:gte(t,n_forced*") for item in args)
    assert "copy" not in args


def test_preview_args(settings) -> None:
    args = preview_args(_camera(), settings)
    assert args[args.index("-vf") + 1] == "scale=640:-2"
    assert args[args.index("-r") + 1] == "1/60"
    assert args[args.index("-update") + 1] == "1"
    assert args[args.index("-q:v") + 1] == "3"
    assert args[args.index("-skip_frame") + 1] == "nokey"
    assert args[-1].endswith("preview.jpg")
    assert "rtsp://user:pass@10.0.0.1/live" in args


def test_backoff_grows_and_caps(settings) -> None:
    async def scenario():
        manager = CameraManager(settings)
        state = CameraState(camera=_camera())
        delays: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            delays.append(seconds)

        manager._sleep = fake_sleep  # type: ignore[method-assign]
        for _ in range(5):
            await manager._backoff(state, "hls")
        return delays, state.hls_backoff, state.hls_log

    delays, index, log = asyncio.run(scenario())
    assert delays == [5, 15, 60, 300, 300]
    assert index == 3
    assert any("повтор через" in line for line in log)


def test_status_offline_without_process(settings) -> None:
    manager = CameraManager(settings)
    state = CameraState(camera=_camera())
    status, preview = manager._evaluate(state)
    assert status == "offline"
    assert preview is None


def test_status_online_with_fresh_files(settings) -> None:
    async def scenario() -> str:
        manager = CameraManager(settings)
        camera = _camera()
        state = CameraState(camera=camera)
        state.hls_proc = await asyncio.create_subprocess_exec("sleep", "30")
        try:
            manager.hls_dir(camera.id).mkdir(parents=True, exist_ok=True)
            (manager.hls_dir(camera.id) / "seg_00001.ts").write_bytes(b"\x47" * 188)
            manager.preview_path(camera.id).write_bytes(b"\xff\xd8\xff")
            return manager._evaluate(state)[0]
        finally:
            state.hls_proc.kill()
            await state.hls_proc.wait()

    assert asyncio.run(scenario()) == "online"


def test_read_cpu_ticks() -> None:
    ticks = _read_cpu_ticks(os.getpid())
    assert ticks is not None
    assert ticks >= 0
    assert _read_cpu_ticks(999_999_999) is None
