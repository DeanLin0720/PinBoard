"""網址預覽：抓取網頁的 og:image / twitter:image 與 og:title，下載縮圖存進 images/。

只使用 PySide6 的 QtNetwork（非同步，不會卡住介面）與標準庫的 html.parser。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

from PySide6.QtCore import QObject, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .clipboard import to_qurl

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36 PinBoard/1.0")
MAX_HTML = 1_500_000
MAX_IMAGE = 12_000_000
THUMB_MAX_W = 640
TIMEOUT_MS = 20_000
IMAGE_RETRIES = 3          # 預覽圖可能是伺服器即時產生（如 GitHub），第一次常失敗
RETRY_DELAY_MS = 1500

_IMAGE_KEYS = ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src")
_CHARSET_RE = re.compile(rb"charset=[\"']?([A-Za-z0-9_\-]+)", re.IGNORECASE)


@dataclass
class PreviewResult:
    image_name: str | None
    title: str


class _MetaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.image_src = ""
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").strip().lower()
            if key and "content" in a and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "link" and "image_src" in a.get("rel", "").lower() and not self.image_src:
            self.image_src = a.get("href", "").strip()
        elif tag == "title" and not self.title:
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _decode(data: bytes, content_type: str) -> str:
    m = _CHARSET_RE.search(content_type.encode("ascii", "ignore")) or _CHARSET_RE.search(data[:4096])
    for enc in ([m.group(1).decode("ascii", "ignore")] if m else []) + ["utf-8", "big5", "cp950"]:
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def parse_preview(html: str, base_url: str) -> tuple[str, str]:
    """回傳 (圖片網址, 標題)；找不到時為空字串。"""
    parser = _MetaParser()
    try:
        parser.feed(html)
    except Exception:
        pass
    image = next((parser.meta[k] for k in _IMAGE_KEYS if parser.meta.get(k)), "") or parser.image_src
    title = parser.meta.get("og:title") or parser.meta.get("twitter:title") or parser.title
    title = " ".join(title.split())
    return (urljoin(base_url, image) if image else ""), title


class PreviewFetcher(QObject):
    """finished(key, PreviewResult | None)：key 由呼叫端決定（例如便利貼 id）。"""

    finished = Signal(object, object)

    def __init__(self, storage, parent=None):
        super().__init__(parent)
        self.storage = storage
        self.nam = QNetworkAccessManager(self)
        self.nam.setRedirectPolicy(QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        self.nam.setTransferTimeout(TIMEOUT_MS)
        self._pending: set = set()

    def is_pending(self, key) -> bool:
        return key in self._pending

    def _request(self, url: QUrl, referer: str = "") -> QNetworkReply:
        req = QNetworkRequest(url)
        req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, USER_AGENT)
        req.setRawHeader(b"Accept-Language", b"zh-TW,zh;q=0.9,en;q=0.8")
        if referer:
            req.setRawHeader(b"Referer", referer.encode("utf-8", "ignore"))
        return self.nam.get(req)

    @staticmethod
    def _limit(reply: QNetworkReply, limit: int) -> None:
        reply.downloadProgress.connect(lambda got, _total: got > limit and reply.abort())

    # ------------------------------------------------------------ 網頁
    def fetch(self, key, url: str) -> None:
        """抓取網頁預覽。若網址本身就是圖片，直接下載它。"""
        if key in self._pending:
            return
        qurl = to_qurl(url)
        if not qurl.isValid() or qurl.scheme() not in ("http", "https"):
            self.finished.emit(key, None)
            return
        self._pending.add(key)
        reply = self._request(qurl)
        self._limit(reply, MAX_HTML)
        reply.finished.connect(lambda: self._on_page(key, reply))

    def _on_page(self, key, reply: QNetworkReply) -> None:
        reply.deleteLater()
        data = bytes(reply.readAll())
        ctype = str(reply.header(QNetworkRequest.KnownHeaders.ContentTypeHeader) or "").lower()
        final_url = reply.url().toString()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if (reply.error() != QNetworkReply.NetworkError.NoError and not data) or \
                (isinstance(status, int) and status >= 400):
            self._done(key, None)   # 例如 403：網站拒絕自動抓取
            return
        if ctype.startswith("image/"):
            if not (reply.error() == QNetworkReply.NetworkError.NoError and self._save_image(key, data, "")):
                self._done(key, None)
            return
        image_url, title = parse_preview(_decode(data, ctype), final_url)
        if not image_url:
            self._done(key, PreviewResult(None, title) if title else None)
            return
        self.fetch_image(key, image_url, referer=final_url, title=title, _chained=True)

    # ------------------------------------------------------------ 圖片
    def fetch_image(self, key, url: str, referer: str = "", title: str = "", _chained: bool = False,
                    _attempt: int = 0) -> None:
        if not _chained:
            if key in self._pending:
                return
            self._pending.add(key)
        reply = self._request(QUrl(url), referer)
        self._limit(reply, MAX_IMAGE)
        reply.finished.connect(lambda: self._on_image(key, reply, url, referer, title, _attempt))

    def _on_image(self, key, reply: QNetworkReply, url: str, referer: str, title: str, attempt: int) -> None:
        reply.deleteLater()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        data = bytes(reply.readAll())
        ok = reply.error() == QNetworkReply.NetworkError.NoError and             not (isinstance(status, int) and status >= 300)
        if ok and self._save_image(key, data, title):
            return
        if attempt + 1 < IMAGE_RETRIES:
            # 失敗時稍等再試（伺服器可能還在產生預覽圖）
            QTimer.singleShot(RETRY_DELAY_MS * (attempt + 1),
                              lambda: self.fetch_image(key, url, referer, title, True, attempt + 1))
            return
        self._done(key, PreviewResult(None, title) if title else None)

    def _save_image(self, key, data: bytes, title: str) -> bool:
        img = QImage.fromData(data)
        if img.isNull():
            return False
        if img.width() > THUMB_MAX_W:
            img = img.scaledToWidth(THUMB_MAX_W, Qt.TransformationMode.SmoothTransformation)
        ext = ".png" if img.hasAlphaChannel() else ".jpg"
        name = self.storage.new_image_name(ext)
        path = str(self.storage.image_file(name))
        ok = img.save(path, "PNG") if ext == ".png" else img.save(path, "JPG", 85)
        self._done(key, PreviewResult(name if ok else None, title))
        return True

    def _done(self, key, result) -> None:
        self._pending.discard(key)
        self.finished.emit(key, result)
