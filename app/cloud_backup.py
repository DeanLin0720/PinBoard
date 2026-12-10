"""備份到 OneDrive：把最新的本機備份複製到電腦上的 OneDrive 資料夾，由 OneDrive 程式上傳。

資料夾結構（每台電腦一個子資料夾，互不清理對方的備份）：
    OneDrive\\應用程式\\PinBoard\\<電腦名稱>\\
        pinboard-日期時間.db      資料庫備份（與本機 backups\\ 同名）
        images\\                   images\\ 裡的圖片（檔名不會重複，只增不改）
        external\\                 只記路徑的圖片副本（原檔改了才重新複製）
        external.json             原檔路徑 → 副本檔名、大小、修改時間

複製在背景執行緒進行，不碰主程式的資料庫連線；先複製圖片、最後才放資料庫，
所以 OneDrive 上看得到的每份資料庫都找得到它用到的圖片。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
from pathlib import Path

FOLDER_NAME = "PinBoard"
MANIFEST = "external.json"


# ---------------------------------------------------------------- 位置
def detect_onedrive() -> Path | None:
    """這台電腦的 OneDrive 資料夾（個人版優先），找不到回傳 None。"""
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        v = os.environ.get(var)
        if v and Path(v).is_dir():
            return Path(v)
    try:
        import winreg
    except ImportError:
        return None
    for sub in (r"Software\Microsoft\OneDrive\Accounts\Personal", r"Software\Microsoft\OneDrive"):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                v, _ = winreg.QueryValueEx(k, "UserFolder")
        except OSError:
            continue
        if v and Path(v).is_dir():
            return Path(v)
    return None


def device_name() -> str:
    name = os.environ.get("COMPUTERNAME") or socket.gethostname() or "PC"
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip() or "PC"


APPS_FOLDERS = ("應用程式", "Apps")    # OneDrive 的「應用程式」資料夾（英文介面叫 Apps）


def apps_dir(root: Path) -> Path:
    """OneDrive 底下的「應用程式」資料夾：用已經存在的那個，都沒有就建「應用程式」。"""
    for name in APPS_FOLDERS:
        if (root / name).is_dir():
            return root / name
    return root / APPS_FOLDERS[0]


def default_dir() -> Path | None:
    """預設位置：OneDrive\\應用程式\\PinBoard\\電腦名稱。"""
    root = detect_onedrive()
    return apps_dir(root) / FOLDER_NAME / device_name() if root else None


def target_dir(storage) -> Path | None:
    """備份要放的資料夾：使用者自選的，否則 OneDrive\\應用程式\\PinBoard\\電腦名稱。"""
    custom = storage.get_setting("cloud_backup_dir")
    return Path(custom) if custom else default_dir()


def default_sync_dir() -> Path | None:
    """同步（手機、其他電腦）的預設位置：OneDrive\\應用程式\\PinBoard\\sync。
    Android 透過 Graph 的應用程式專屬資料夾（approot）寫到同一個地方。"""
    root = detect_onedrive()
    return apps_dir(root) / FOLDER_NAME / "sync" if root else None


def sync_dir(storage) -> Path | None:
    """同步資料夾：自選的 → OneDrive 的 → 沒有 OneDrive 時用程式旁的 sync（只和手機區網直連時也能用）。"""
    custom = storage.get_setting("sync_dir")
    if custom:
        return Path(custom)
    return default_sync_dir() or Path(storage.db_path).parent / "sync"


def browse_root(storage) -> Path | None:
    """「從 OneDrive 還原」開啟的資料夾：所有電腦的備份都在這層底下。"""
    d = target_dir(storage)
    if d is None:
        return None
    if not storage.get_setting("cloud_backup_dir") and d.parent.is_dir():
        return d.parent
    return d


# ---------------------------------------------------------------- 複製
def _copy_atomic(src: Path, dst: Path) -> None:
    """先寫成 .part 再改名，OneDrive 不會上傳到一半的檔案。"""
    tmp = dst.with_name(dst.name + ".part")
    shutil.copyfile(src, tmp)
    try:
        shutil.copystat(src, tmp)
    except OSError:
        pass
    os.replace(tmp, dst)


def _image_names(db: Path) -> list[str]:
    # immutable：不建立 -shm／-wal 檔，OneDrive 資料夾裡只留資料庫本身
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro&immutable=1", uri=True)
    try:
        return [r[0] for r in c.execute("SELECT DISTINCT image_path FROM notes WHERE image_path IS NOT NULL")]
    finally:
        c.close()


def external_copy_name(path: str) -> str:
    """只記路徑的圖片在 external\\ 裡的檔名（依原檔路徑，原檔更新時覆蓋同一個副本）。"""
    h = hashlib.sha1(path.lower().encode("utf-8")).hexdigest()[:20]
    return h + (Path(path).suffix.lower() or ".img")


def load_manifest(folder: Path) -> dict:
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def copy_backup(db_path: Path, images_dir: Path, dest: Path, keep: int) -> dict:
    """把一份本機備份（資料庫＋用到的圖片）複製到 dest，保留最新 keep 份。在背景執行緒呼叫。"""
    db_path = Path(db_path)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "images").mkdir(exist_ok=True)
    (dest / "external").mkdir(exist_ok=True)
    stats = {"images": 0, "external": 0, "bytes": 0, "missing": 0}

    names = _image_names(db_path)
    manifest = load_manifest(dest)
    for n in names:
        if Path(n).is_absolute():
            src = Path(n)
            try:
                st = src.stat()
            except OSError:
                stats["missing"] += 1       # 原檔不見：保留之前的副本
                continue
            entry = manifest.get(n)
            fname = external_copy_name(n)
            if (entry and entry.get("size") == st.st_size and entry.get("mtime") == int(st.st_mtime)
                    and (dest / "external" / entry.get("file", fname)).is_file()):
                continue
            _copy_atomic(src, dest / "external" / fname)
            manifest[n] = {"file": fname, "size": st.st_size, "mtime": int(st.st_mtime)}
            stats["external"] += 1
            stats["bytes"] += st.st_size
        else:
            src = images_dir / n
            dst = dest / "images" / n
            if dst.exists() or not src.is_file():
                continue
            _copy_atomic(src, dst)
            stats["images"] += 1
            stats["bytes"] += src.stat().st_size
    _write_manifest(dest, manifest)

    out = dest / db_path.name
    _copy_atomic(db_path, out)
    stats["bytes"] += out.stat().st_size
    stats["db"] = out
    prune(dest, keep)
    return stats


def _write_manifest(dest: Path, manifest: dict) -> None:
    tmp = dest / (MANIFEST + ".part")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, dest / MANIFEST)


def list_backups(folder: Path) -> list[Path]:
    return sorted(folder.glob("pinboard-*.db"), reverse=True) if folder.is_dir() else []


def prune(dest: Path, keep: int) -> None:
    """只留最新 keep 份資料庫，並刪掉留下來的備份都用不到的圖片與副本。"""
    backups = list_backups(dest)
    for old in backups[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    for extra in list(dest.glob("pinboard-*.db-shm")) + list(dest.glob("pinboard-*.db-wal")):
        try:
            extra.unlink()                  # 之前開啟備份留下的暫存檔
        except OSError:
            pass
    used: set[str] = set()
    for b in backups[:keep]:
        try:
            used.update(_image_names(b))
        except sqlite3.Error:
            return                          # 讀不到某份備份時不清圖片，以免誤刪
    for f in (dest / "images").iterdir() if (dest / "images").is_dir() else ():
        if f.name not in used and not f.name.endswith(".part"):
            try:
                f.unlink()
            except OSError:
                pass
    manifest = load_manifest(dest)
    kept = {p: e for p, e in manifest.items() if p in used}
    if len(kept) != len(manifest):
        _write_manifest(dest, kept)
    files = {e.get("file") for e in kept.values()}
    for f in (dest / "external").iterdir() if (dest / "external").is_dir() else ():
        if f.name not in files:
            try:
                f.unlink()
            except OSError:
                pass
