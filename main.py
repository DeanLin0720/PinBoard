"""PinBoard 進入點。"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from app import APP_NAME, icons, theme
from app.main_window import MainWindow
from app.storage import Storage, default_data_dir, seed_samples


def _set_windows_app_id() -> None:
    """讓 Windows 工作列使用 PinBoard 自己的圖示（而不是 python.exe）。"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PinBoard.App")
        except Exception:
            pass


def app_dir() -> Path:
    """程式所在資料夾：打包後為 PinBoard.exe 所在處，開發時為 main.py 所在處。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resolve_data_dir() -> Path:
    """資料（pinboard.db 與 images\\）直接放在程式旁邊。
    第一次使用時搬入先前版本的資料：data\\ 子資料夾（搬移）或 %APPDATA%\\PinBoard（複製，舊的保留）。
    程式資料夾無法寫入時（例如放在 Program Files）退回 %APPDATA%\\PinBoard。"""
    here = app_dir()
    try:
        probe = here / ".pinboard_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        return default_data_dir()
    if not (here / "pinboard.db").exists():
        sub = here / "data"
        old = default_data_dir()
        try:
            if (sub / "pinboard.db").is_file():
                for item in list(sub.iterdir()):
                    dest = here / item.name
                    if item.is_dir() and dest.is_dir():
                        shutil.copytree(item, dest, dirs_exist_ok=True)
                        shutil.rmtree(item)
                    elif not dest.exists():
                        shutil.move(str(item), str(dest))
                if not any(sub.iterdir()):
                    sub.rmdir()
            elif (old / "pinboard.db").is_file():
                shutil.copytree(old, here, dirs_exist_ok=True)
        except OSError:
            pass
    return here


def main() -> int:
    _set_windows_app_id()
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("")          # 舊資料位置：%APPDATA%/PinBoard/
    app.setWindowIcon(icons.app_icon())
    theme.apply_theme(app)

    storage = Storage(resolve_data_dir())
    try:
        theme.FONT_SCALE = float(storage.get_setting("font_scale", 1.0))
    except (TypeError, ValueError):
        pass
    pref = storage.get_setting("theme", "dark")
    if theme.resolve_mode(pref) != theme.STYLE:
        theme.apply_theme(app, theme.resolve_mode(pref))
    storage.purge_deleted(days=7)
    seed_samples(storage)

    window = MainWindow(storage)
    window.show()
    code = app.exec()
    storage.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
