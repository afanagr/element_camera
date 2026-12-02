"""Фикстуры: временные пути, фейковый менеджер, TestClient."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


class FakeManager:
    """Замена CameraManager: без ffmpeg, только наблюдаемое состояние."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.active: set[int] = set()
        self.added: list[int] = []
        self.removed: list[int] = []
        self.restarted: list[int] = []
        self.started = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    def add(self, camera) -> None:
        self.active.add(camera.id)
        self.added.append(camera.id)

    async def remove(self, camera_id: int) -> None:
        self.active.discard(camera_id)
        self.removed.append(camera_id)

    async def restart(self, camera_id: int) -> bool:
        self.restarted.append(camera_id)
        return camera_id in self.active

    def public_status(self, camera) -> dict:
        return {
            "id": camera.id,
            "name": camera.name,
            "status": "online",
            "preview_updated_at": None,
        }

    def status_detail(self, camera_id: int) -> dict:
        return {
            "status": "online",
            "last_frame_at": None,
            "restart_count": 2,
            "codec": "h264",
            "last_error": None,
        }

    def admin_row(self, camera) -> dict:
        return {
            "id": camera.id,
            "name": camera.name,
            "rtsp_url": camera.rtsp_url,
            "codec": camera.codec,
            "enabled": camera.is_enabled,
            "status": "online",
            "restart_count": 2,
            "last_error": None,
            "preview_updated_at": None,
        }

    def logs(self, camera_id: int) -> tuple[str, str]:
        return "hls: log line", "preview: log line"

    def hls_dir(self, camera_id: int) -> Path:
        path = self.root / str(camera_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def preview_path(self, camera_id: int) -> Path:
        return self.hls_dir(camera_id) / "preview.jpg"


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        admin_password="secret",
        db_path=tmp_path / "db" / "cameras.db",
        hls_root=tmp_path / "hls",
    )


@pytest.fixture
def manager(settings: Settings) -> FakeManager:
    return FakeManager(settings.hls_root)


@pytest.fixture
def app(settings: Settings, manager: FakeManager, monkeypatch):
    import app.main as main_module
    from app.ffprobe import ProbeResult

    async def fake_probe(url: str, timeout: float = 10.0) -> ProbeResult:
        if "bad" in url:
            return ProbeResult(ok=False, error="ffprobe: connection refused")
        return ProbeResult(ok=True, codec="h264", width=1280, height=720)

    monkeypatch.setattr(main_module, "probe_stream", fake_probe)
    return create_app(settings, manager)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth() -> tuple[str, str]:
    return ("admin", "secret")
