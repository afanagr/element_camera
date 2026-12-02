"""HTTP API: доступ, CRUD, превью, HLS, логи."""

from __future__ import annotations

import os
import time

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200


def _create(client, auth, name="Камера 1", url="rtsp://user:pass@10.0.0.1/live"):
    response = client.post(
        "/api/cameras", json={"name": name, "rtsp_url": url}, auth=auth
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_healthz(client) -> None:
    payload = client.get("/healthz").json()
    assert payload["status"] == "ok"
    assert payload["cameras"] == 0


def test_wall_is_public_and_empty(client) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "Камеры не добавлены" in response.text


def test_public_api_without_auth(client) -> None:
    assert client.get("/api/cameras/public").status_code == 200


def test_admin_api_requires_basic_auth(client) -> None:
    response = client.get("/api/cameras")
    assert response.status_code == 401
    assert "basic" in response.headers["www-authenticate"].lower()
    assert client.get("/admin").status_code == 401


def test_admin_pages_with_auth(client, auth) -> None:
    assert client.get("/admin", auth=auth).status_code == 200
    assert client.get("/api/cameras", auth=auth).status_code == 200


def test_create_camera(client, auth, manager) -> None:
    camera = _create(client, auth)
    assert camera["name"] == "Камера 1"
    assert camera["codec"] == "h264"
    # по требованию заказчика ссылка видна полностью: сервис внутренний
    assert camera["rtsp_url"] == "rtsp://user:pass@10.0.0.1/live"
    assert camera["hls_url"].endswith(f"/hls/{camera['id']}/index.m3u8")
    assert camera["hls_url"].startswith("http://testserver/")
    assert camera["preview_url"].endswith(f"/api/cameras/{camera['id']}/preview.jpg")
    assert manager.added == [camera["id"]]

    wall = client.get("/")
    assert "Камера 1" in wall.text
    assert "grid-2" in wall.text
    # на публичную страницу RTSP-ссылка не попадает
    assert "rtsp://user:pass" not in wall.text


def test_create_camera_without_stream(client, auth) -> None:
    response = client.post(
        "/api/cameras",
        json={"name": "bad", "rtsp_url": "rtsp://bad/cam"},
        auth=auth,
    )
    assert response.status_code == 400
    assert "недоступна" in response.json()["detail"]


def test_create_camera_validates_url(client, auth) -> None:
    response = client.post(
        "/api/cameras", json={"name": "x", "rtsp_url": "http://nope"}, auth=auth
    )
    assert response.status_code == 422


def test_rename_does_not_restart(client, auth, manager) -> None:
    camera = _create(client, auth)
    response = client.patch(
        f"/api/cameras/{camera['id']}", json={"name": "Новое имя"}, auth=auth
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Новое имя"
    assert manager.removed == []


def test_change_url_restarts_processes(client, auth, manager) -> None:
    camera = _create(client, auth)
    response = client.patch(
        f"/api/cameras/{camera['id']}",
        json={"rtsp_url": "rtsp://user:pass@10.0.0.2/live"},
        auth=auth,
    )
    assert response.status_code == 200
    assert camera["id"] in manager.removed
    assert camera["id"] in manager.active


def test_change_url_rejects_dead_stream(client, auth) -> None:
    camera = _create(client, auth)
    response = client.patch(
        f"/api/cameras/{camera['id']}", json={"rtsp_url": "rtsp://bad/cam"}, auth=auth
    )
    assert response.status_code == 400


def test_disable_stops_processes(client, auth, manager) -> None:
    camera = _create(client, auth)
    response = client.patch(
        f"/api/cameras/{camera['id']}", json={"enabled": False}, auth=auth
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert camera["id"] not in manager.active


def test_restart_endpoint(client, auth, manager) -> None:
    camera = _create(client, auth)
    assert client.post(f"/api/cameras/{camera['id']}/restart", auth=auth).status_code == 200
    assert manager.restarted == [camera["id"]]
    assert client.post("/api/cameras/999/restart", auth=auth).status_code == 404


def test_logs_endpoint(client, auth) -> None:
    camera = _create(client, auth)
    payload = client.get(f"/api/cameras/{camera['id']}/logs", auth=auth).json()
    assert payload["hls"].startswith("hls:")
    assert payload["preview"].startswith("preview:")
    assert client.get("/api/cameras/999/logs", auth=auth).status_code == 404


def test_delete_camera(client, auth, manager) -> None:
    camera = _create(client, auth)
    response = client.delete(f"/api/cameras/{camera['id']}", auth=auth)
    assert response.status_code == 200
    assert camera["id"] in manager.removed
    assert client.delete(f"/api/cameras/{camera['id']}", auth=auth).status_code == 404
    assert client.get("/api/cameras", auth=auth).json() == []

def test_preview_404_until_frame(client, auth, manager) -> None:
    camera = _create(client, auth)
    response = client.get(f"/api/cameras/{camera['id']}/preview.jpg")
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"


def test_preview_returns_fresh_jpeg(client, auth, manager) -> None:
    camera = _create(client, auth)
    path = manager.preview_path(camera["id"])
    path.write_bytes(JPEG)

    response = client.get(f"/api/cameras/{camera['id']}/preview.jpg")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    assert response.content == JPEG


def test_preview_expires(client, auth, manager, settings) -> None:
    camera = _create(client, auth)
    path = manager.preview_path(camera["id"])
    path.write_bytes(JPEG)
    old = time.time() - settings.preview_max_age - 60
    os.utime(path, (old, old))

    response = client.get(f"/api/cameras/{camera['id']}/preview.jpg")
    assert response.status_code == 404
    assert "устарело" in response.json()["detail"]


def test_hls_serves_playlist_and_segments(client, auth, manager) -> None:
    camera = _create(client, auth)
    directory = manager.hls_dir(camera["id"])
    (directory / "index.m3u8").write_text("#EXTM3U\n", encoding="utf-8")
    (directory / "seg_00001.ts").write_bytes(b"\x47" * 188)

    playlist = client.get(f"/hls/{camera['id']}/index.m3u8")
    assert playlist.status_code == 200
    assert playlist.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    assert playlist.headers["cache-control"] == "no-store"

    segment = client.get(f"/hls/{camera['id']}/seg_00001.ts")
    assert segment.status_code == 200
    assert segment.headers["content-type"] == "video/mp2t"


def test_hls_rejects_other_files(client, auth, manager) -> None:
    camera = _create(client, auth)
    manager.hls_dir(camera["id"])
    assert client.get(f"/hls/{camera['id']}/evil.sh").status_code == 404
    assert client.get(f"/hls/{camera['id']}/seg_1.ts").status_code == 404
    assert client.get("/hls/999/index.m3u8").status_code == 404


def test_public_status_and_status_endpoint(client, auth) -> None:
    camera = _create(client, auth)
    public = client.get("/api/cameras/public").json()
    assert public == [
        {
            "id": camera["id"],
            "name": "Камера 1",
            "status": "online",
            "preview_updated_at": None,
        }
    ]
    detail = client.get(f"/api/cameras/{camera['id']}/status").json()
    assert detail["status"] == "online"
    assert detail["restart_count"] == 2
    assert client.get("/api/cameras/999/status").status_code == 404

