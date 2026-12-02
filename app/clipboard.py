"""判斷剪貼簿／拖放內容是圖片、網址還是文字，並轉成待新增的便利貼規格。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtGui import QImage, QPixmap

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
IMAGE_FILTER = "圖片檔 (*.png *.jpg *.jpeg *.gif *.webp *.bmp)"

URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
WWW_RE = re.compile(r"^www\.\S+$", re.IGNORECASE)
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.IGNORECASE)


@dataclass
class NoteSpec:
    type: str                 # 'text' | 'img' | 'link' | 'file' | 'img_url'（待下載的網路圖片）
    title: str = ""
    body: str = ""            # 文字內文／網址／圖片原始檔名／檔案完整路徑
    image_path: str | None = None


def is_url(text: str) -> bool:
    t = text.strip()
    return bool(URL_RE.match(t) or WWW_RE.match(t))


def to_qurl(url: str) -> QUrl:
    return QUrl.fromUserInput(url.strip())


def domain_of(url: str) -> str:
    u = url.strip()
    if not _SCHEME_RE.match(u):
        u = "http://" + u
    try:
        host = urlparse(u).hostname or ""
    except ValueError:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    return host or url.strip()


def is_image_file(path: str | Path) -> bool:
    p = Path(path)
    return p.suffix.lower() in IMAGE_EXTS and p.is_file()


def spec_from_text(text: str) -> NoteSpec | None:
    t = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not t:
        return None
    if is_url(t):
        return NoteSpec("link", domain_of(t), t)
    lines = t.split("\n")
    title = lines[0].strip()
    body = "\n".join(lines[1:]).strip("\n")
    return NoteSpec("text", title, body)


def spec_from_image_file(path: str | Path, storage) -> NoteSpec | None:
    p = Path(path)
    if not is_image_file(p):
        return None
    try:
        name = storage.image_ref(p)     # 只記錄位置，不複製（暫存檔除外）
    except OSError:
        return None
    return NoteSpec("img", p.stem, p.name, name)


def spec_from_file(path: str | Path) -> NoteSpec | None:
    """任何本機檔案或資料夾：只記錄位置，不複製。"""
    p = Path(path)
    if not p.exists():
        return None
    return NoteSpec("file", p.name or str(p), str(p))


def spec_from_qimage(image: QImage, storage) -> NoteSpec | None:
    if image is None or image.isNull():
        return None
    name = storage.new_image_name(".png")
    if not image.save(str(storage.image_file(name)), "PNG"):
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return NoteSpec("img", "貼上的圖片", f"image_{stamp}.png", name)


def _image_from_mime(mime: QMimeData) -> QImage | None:
    data = mime.imageData()
    if isinstance(data, QPixmap):
        data = data.toImage()
    if isinstance(data, QImage) and not data.isNull():
        return data
    return None


def specs_from_mime(mime: QMimeData | None, storage) -> list[NoteSpec]:
    """依規格順序判斷：影像 → 本機圖片檔 → 網址 → 一般文字。"""
    if mime is None:
        return []
    specs: list[NoteSpec] = []

    # 1. 剪貼簿影像
    if mime.hasImage():
        spec = spec_from_qimage(_image_from_mime(mime), storage)
        if spec:
            return [spec]

    if mime.hasUrls():
        urls = mime.urls()
        # 2. 本機檔案：圖片檔建立圖片便利貼，其他檔案／資料夾建立檔案便利貼（只記錄位置）
        for url in urls:
            if url.isLocalFile():
                local = url.toLocalFile()
                spec = spec_from_image_file(local, storage) or spec_from_file(local)
                if spec:
                    specs.append(spec)
        if specs:
            return specs
        # 從瀏覽器拖入：圖片網址（之後下載成圖片便利貼）或一般網址
        for url in urls:
            if not url.isLocalFile() and url.scheme().lower() in ("http", "https"):
                s = url.toString()
                if Path(url.path()).suffix.lower() in IMAGE_EXTS:
                    specs.append(NoteSpec("img_url", Path(url.path()).stem or "網路圖片", s))
                else:
                    specs.append(NoteSpec("link", domain_of(s), s))
        if specs:
            return specs

    # 3 / 4. 網址或文字
    if mime.hasText():
        spec = spec_from_text(mime.text())
        if spec:
            return [spec]
    return []


def can_accept(mime: QMimeData | None) -> bool:
    if mime is None:
        return False
    if mime.hasImage() or mime.hasText():
        return True
    if mime.hasUrls():
        for url in mime.urls():
            if url.isLocalFile():
                return True
            elif url.scheme().lower() in ("http", "https"):
                return True
    return False
