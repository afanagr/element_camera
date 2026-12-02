"""FastAPI: стена превью, popup-плеер, админка и API."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from email.utils import formatdate
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db
from .camera_manager import CameraManager
from .config import Settings, load_settings
from .ffprobe import probe_stream
from .models import (
    CameraAdmin,
    CameraCreate,
    CameraPatch,
    LogsOut,
    MessageOut,
    StatusOut,
)

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
HLS_FILE_RE = re.compile(r"^(index\.m3u8|seg_\d{5}\.ts)$")
SSE_INTERVAL = 5.0


def wall_layout(count: int) -> str:
    """Класс сетки под число камер (см. style.css)."""
    if count <= 4:
        return "grid-2"
    if count <= 9:
        return "grid-3"
    if count <= 12:
        return "grid-4"
    return "grid-auto"


def configure_logging() -> None:
    """Логи приложения в stdout (uvicorn пишет своими логгерами, без дублей)."""
    root = logging.getLogger()
    if getattr(root, "_camera_wall_logging", False):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    root.addHandler(handler)
    root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    root._camera_wall_logging = True  # type: ignore[attr-defined]


def create_app(settings: Settings | None = None, manager: CameraManager | None = None) -> FastAPI:
    configure_logging()
    settings = settings or load_settings()
    db.init_db(settings.db_path)
    cameras = manager or CameraManager(settings)
    templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    basic = HTTPBasic(auto_error=False)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await cameras.start()
        try:
            yield
        finally:
            await cameras.stop()

    app = FastAPI(
        title="Камеры — стена превью",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.manager = cameras
    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    def require_admin(
        credentials: HTTPBasicCredentials | None = Depends(basic),
    ) -> str:
        if credentials is None or not secrets.compare_digest(
            credentials.password, settings.admin_password
        ):
            raise HTTPException(
                status_code=401,
                detail="Требуется Basic Auth",
                headers={"WWW-Authenticate": 'Basic realm="cameras-admin"'},
            )
        return credentials.username

    # --- страницы ----------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def wall(request: Request) -> HTMLResponse:
        items = db.list_cameras(settings.db_path, enabled_only=True)
        states = [cameras.public_status(camera) for camera in items]
        return templates.TemplateResponse(
            request,
            "wall.html",
            {
                "cameras": states,
                "layout": wall_layout(len(items)),
                "preview_interval": settings.preview_interval,
                "empty": not items,
            },
        )

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    async def admin_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "admin.html",
            {
                "preview_interval": settings.preview_interval,
                "hls_time": settings.hls_time,
                "hls_list_size": settings.hls_list_size,
            },
        )

    # --- публичное API -----------------------------------------------------

    @app.get("/api/cameras/public")
    async def public_cameras() -> list[dict[str, Any]]:
        return [
            cameras.public_status(camera)
            for camera in db.list_cameras(settings.db_path, enabled_only=True)
        ]

    @app.get("/api/cameras/stream-status")
    async def stream_status() -> StreamingResponse:
        async def events():
            while True:
                payload = json.dumps(
                    [
                        cameras.public_status(camera)
                        for camera in db.list_cameras(settings.db_path, enabled_only=True)
                    ],
                    ensure_ascii=False,
                )
                yield f"data: {payload}\n\n"
                await asyncio.sleep(SSE_INTERVAL)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/cameras/{camera_id}/status", response_model=StatusOut)
    async def camera_status(camera_id: int) -> StatusOut:
        if db.get_camera(settings.db_path, camera_id) is None:
            raise HTTPException(status_code=404, detail="камера не найдена")
        return StatusOut(**cameras.status_detail(camera_id))

    @app.get("/api/cameras/{camera_id}/preview.jpg")
    async def camera_preview(camera_id: int) -> FileResponse:
        camera = db.get_camera(settings.db_path, camera_id)
        if camera is None:
            raise HTTPException(
                status_code=404,
                detail="камера не найдена",
                headers={"Cache-Control": "no-store"},
            )
        path = cameras.preview_path(camera_id)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            raise HTTPException(
                status_code=404,
                detail="превью ещё не готово",
                headers={"Cache-Control": "no-store"},
            ) from None
        if time.time() - mtime > settings.preview_max_age:
            raise HTTPException(
                status_code=404,
                detail="превью устарело",
                headers={"Cache-Control": "no-store"},
            )
        return FileResponse(
            path,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "Last-Modified": formatdate(mtime, usegmt=True),
                "X-Preview-Age": str(int(time.time() - mtime)),
            },
        )

    # --- HLS ---------------------------------------------------------------

    @app.get("/hls/{camera_id}/{filename}")
    async def hls_file(camera_id: int, filename: str) -> FileResponse:
        if not HLS_FILE_RE.match(filename):
            raise HTTPException(status_code=404, detail="файл не найден")
        path = cameras.hls_dir(camera_id) / filename
        if not path.is_file():
            raise HTTPException(status_code=404, detail="файл не найден")
        if filename.endswith(".m3u8"):
            return FileResponse(
                path,
                media_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-store"},
            )
        return FileResponse(
            path, media_type="video/mp2t", headers={"Cache-Control": "public, max-age=30"}
        )

    # --- админка: API ------------------------------------------------------

    admin_deps = [Depends(require_admin)]

    def with_links(request: Request, row: dict[str, Any]) -> dict[str, Any]:
        """Абсолютные ссылки для админки: полный rtsp уже в row, добавляем HLS."""
        base = str(request.base_url).rstrip("/")
        row["hls_url"] = f"{base}/hls/{row['id']}/index.m3u8"
        row["preview_url"] = f"{base}/api/cameras/{row['id']}/preview.jpg"
        return row

    @app.get("/api/cameras", dependencies=admin_deps, response_model=list[CameraAdmin])
    async def admin_list(request: Request) -> list[dict[str, Any]]:
        return [
            with_links(request, cameras.admin_row(camera))
            for camera in db.list_cameras(settings.db_path)
        ]

    @app.post("/api/cameras", dependencies=admin_deps, response_model=CameraAdmin)
    async def admin_create(request: Request, payload: CameraCreate) -> dict[str, Any]:
        probe = await probe_stream(payload.rtsp_url, settings.ffprobe_timeout)
        if not probe.ok:
            raise HTTPException(
                status_code=400, detail=f"Камера недоступна: {probe.error or 'нет потока'}"
            )
        camera = db.create_camera(settings.db_path, payload.name, payload.rtsp_url, probe.codec)
        cameras.add(camera)
        log.info("камера %s добавлена (кодек %s)", camera.id, probe.codec)
        return with_links(request, cameras.admin_row(camera))

    @app.patch("/api/cameras/{camera_id}", dependencies=admin_deps, response_model=CameraAdmin)
    async def admin_patch(
        request: Request, camera_id: int, payload: CameraPatch
    ) -> dict[str, Any]:
        camera = db.get_camera(settings.db_path, camera_id)
        if camera is None:
            raise HTTPException(status_code=404, detail="камера не найдена")

        codec = camera.codec
        url_changed = payload.rtsp_url is not None and payload.rtsp_url != camera.rtsp_url
        if url_changed:
            probe = await probe_stream(payload.rtsp_url, settings.ffprobe_timeout)
            if not probe.ok:
                raise HTTPException(
                    status_code=400, detail=f"Камера недоступна: {probe.error or 'нет потока'}"
                )
            codec = probe.codec

        updated = db.update_camera(
            settings.db_path,
            camera_id,
            name=payload.name,
            rtsp_url=payload.rtsp_url,
            enabled=payload.enabled,
            codec=codec,
            update_codec=url_changed,
        )
        assert updated is not None

        if url_changed or payload.enabled is not None:
            await cameras.remove(camera_id)
            if updated.is_enabled:
                cameras.add(updated)
        else:
            cameras.add(updated)
        return with_links(request, cameras.admin_row(updated))

    @app.delete(
        "/api/cameras/{camera_id}", dependencies=admin_deps, response_model=MessageOut
    )
    async def admin_delete(camera_id: int) -> MessageOut:
        camera = db.delete_camera(settings.db_path, camera_id)
        if camera is None:
            raise HTTPException(status_code=404, detail="камера не найдена")
        await cameras.remove(camera_id)
        log.info("камера %s удалена", camera_id)
        return MessageOut(message=f"камера «{camera.name}» удалена")

    @app.post(
        "/api/cameras/{camera_id}/restart",
        dependencies=admin_deps,
        response_model=MessageOut,
    )
    async def admin_restart(camera_id: int) -> MessageOut:
        if db.get_camera(settings.db_path, camera_id) is None:
            raise HTTPException(status_code=404, detail="камера не найдена")
        if not await cameras.restart(camera_id):
            raise HTTPException(status_code=409, detail="камера выключена или не запущена")
        return MessageOut(message="процессы перезапущены")

    @app.get(
        "/api/cameras/{camera_id}/logs", dependencies=admin_deps, response_model=LogsOut
    )
    async def admin_logs(camera_id: int) -> LogsOut:
        if db.get_camera(settings.db_path, camera_id) is None:
            raise HTTPException(status_code=404, detail="камера не найдена")
        hls, preview = cameras.logs(camera_id)
        return LogsOut(hls=hls, preview=preview)

    # --- прочее ------------------------------------------------------------

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        items = db.list_cameras(settings.db_path, enabled_only=True)
        online = sum(
            1 for camera in items if cameras.public_status(camera)["status"] == "online"
        )
        return {"status": "ok", "cameras": len(items), "online": online}

    return app

