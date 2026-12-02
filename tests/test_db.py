"""SQLite CRUD и маскирование URL."""

from __future__ import annotations

from app import db


def test_camera_crud(settings) -> None:
    db.init_db(settings.db_path)
    assert db.list_cameras(settings.db_path) == []

    camera = db.create_camera(settings.db_path, "A", "rtsp://u:p@10.0.0.1/live", "h264")
    assert camera.id == 1
    assert camera.codec == "h264"
    assert camera.is_enabled

    assert [item.id for item in db.list_cameras(settings.db_path)] == [1]

    updated = db.update_camera(settings.db_path, camera.id, name="B", enabled=False)
    assert updated is not None
    assert updated.name == "B"
    assert not updated.is_enabled
    assert db.list_cameras(settings.db_path, enabled_only=True) == []

    updated = db.update_camera(settings.db_path, camera.id, codec="hevc", update_codec=True)
    assert updated is not None and updated.codec == "hevc"

    removed = db.delete_camera(settings.db_path, camera.id)
    assert removed is not None and removed.name == "B"
    assert db.get_camera(settings.db_path, camera.id) is None
    assert db.delete_camera(settings.db_path, 999) is None
