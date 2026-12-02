"""SQLite: схема и CRUD камер (без ORM)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .models import Camera

MIGRATIONS: list[str] = [
    """
    CREATE TABLE cameras (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT    NOT NULL,
        rtsp_url   TEXT    NOT NULL,
        codec      TEXT,
        enabled    INTEGER NOT NULL DEFAULT 1,
        created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
    );
    """,
]


def connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | str) -> None:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        for number, script in enumerate(MIGRATIONS[version:], start=version):
            conn.executescript(script)
            conn.execute(f"PRAGMA user_version = {number + 1}")
        conn.commit()
    finally:
        conn.close()


def list_cameras(db_path: Path | str, *, enabled_only: bool = False) -> list[Camera]:
    conn = connect(db_path)
    try:
        query = "SELECT * FROM cameras"
        if enabled_only:
            query += " WHERE enabled = 1"
        query += " ORDER BY id"
        return [Camera.from_row(row) for row in conn.execute(query)]
    finally:
        conn.close()


def get_camera(db_path: Path | str, camera_id: int) -> Camera | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
        return Camera.from_row(row) if row else None
    finally:
        conn.close()


def create_camera(db_path: Path | str, name: str, rtsp_url: str, codec: str | None) -> Camera:
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "INSERT INTO cameras (name, rtsp_url, codec) VALUES (?, ?, ?)",
            (name.strip(), rtsp_url.strip(), codec),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM cameras WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return Camera.from_row(row)
    finally:
        conn.close()


def update_camera(
    db_path: Path | str,
    camera_id: int,
    *,
    name: str | None = None,
    rtsp_url: str | None = None,
    enabled: bool | None = None,
    codec: str | None = None,
    update_codec: bool = False,
) -> Camera | None:
    sets: list[str] = []
    params: list[object] = []
    if name is not None:
        sets.append("name = ?")
        params.append(name.strip())
    if rtsp_url is not None:
        sets.append("rtsp_url = ?")
        params.append(rtsp_url.strip())
    if enabled is not None:
        sets.append("enabled = ?")
        params.append(1 if enabled else 0)
    if update_codec:
        sets.append("codec = ?")
        params.append(codec)
    if sets:
        params.append(camera_id)
        conn = connect(db_path)
        try:
            conn.execute(f"UPDATE cameras SET {', '.join(sets)} WHERE id = ?", params)
            conn.commit()
        finally:
            conn.close()
    return get_camera(db_path, camera_id)


def delete_camera(db_path: Path | str, camera_id: int) -> Camera | None:
    camera = get_camera(db_path, camera_id)
    if camera is None:
        return None
    conn = connect(db_path)
    try:
        conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
        conn.commit()
    finally:
        conn.close()
    return camera
