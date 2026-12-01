"""PinBoard 便利貼佈告欄。"""
from __future__ import annotations

import sys
from pathlib import Path

__all__ = ["resource_path", "APP_NAME"]

APP_NAME = "PinBoard"


def resource_path(relative: str) -> Path:
    """取得資源檔路徑；打包前（原始碼）與 PyInstaller 打包後都能使用。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / relative
    return Path(__file__).resolve().parent.parent / relative
