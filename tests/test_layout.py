"""Выбор сетки стены под число камер."""

from __future__ import annotations

from app.main import wall_layout


def test_layout_thresholds() -> None:
    assert wall_layout(0) == "grid-2"
    assert wall_layout(1) == "grid-2"
    assert wall_layout(4) == "grid-2"
    assert wall_layout(5) == "grid-3"
    assert wall_layout(9) == "grid-3"
    assert wall_layout(10) == "grid-4"
    assert wall_layout(12) == "grid-4"
    assert wall_layout(13) == "grid-auto"
    assert wall_layout(64) == "grid-auto"
