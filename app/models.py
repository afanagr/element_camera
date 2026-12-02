"""Доменная модель и Pydantic-схемы API."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Status = Literal["online", "offline"]


@dataclass(slots=True)
class Camera:
    id: int
    name: str
    rtsp_url: str
    codec: str | None
    enabled: int
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Camera:
        return cls(
            id=row["id"],
            name=row["name"],
            rtsp_url=row["rtsp_url"],
            codec=row["codec"],
            enabled=row["enabled"],
            created_at=row["created_at"],
        )

    @property
    def is_enabled(self) -> bool:
        return bool(self.enabled)


def _check_rtsp(url: str) -> str:
    value = url.strip()
    if not value.lower().startswith(("rtsp://", "rtsps://")):
        raise ValueError("URL должен начинаться с rtsp:// или rtsps://")
    return value


class CameraCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    rtsp_url: str = Field(min_length=8, max_length=2000)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Название не может быть пустым")
        return cleaned

    @field_validator("rtsp_url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _check_rtsp(value)


class CameraPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    rtsp_url: str | None = None
    enabled: bool | None = None

    @field_validator("rtsp_url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return None if value is None else _check_rtsp(value)


class PublicCamera(BaseModel):
    id: int
    name: str
    status: Status
    preview_updated_at: str | None = None


class CameraAdmin(BaseModel):
    id: int
    name: str
    # сознательно полный URL: сервис внутренний, админка под паролем
    rtsp_url: str
    hls_url: str
    preview_url: str
    codec: str | None
    enabled: bool
    status: Status
    restart_count: int
    last_error: str | None
    preview_updated_at: str | None = None


class StatusOut(BaseModel):
    status: Status
    last_frame_at: str | None = None
    restart_count: int = 0
    codec: str | None = None
    last_error: str | None = None


class LogsOut(BaseModel):
    hls: str
    preview: str


class MessageOut(BaseModel):
    ok: bool = True
    message: str | None = None
