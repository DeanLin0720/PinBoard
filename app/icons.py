"""內嵌 SVG 線條圖示（stroke 風格，線寬 2），以 QSvgRenderer 轉成 QIcon / QPixmap。"""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import resource_path

_SHAPES: dict[str, str] = {
    "pin": (
        '<path d="M12 17v5"/>'
        '<path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12'
        'a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1'
        ' 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'
    ),
    "text": '<path d="M4 6h16"/><path d="M4 12h16"/><path d="M4 18h10"/>',
    "image": (
        '<rect x="3" y="3" width="18" height="18" rx="3"/>'
        '<circle cx="9" cy="9" r="2"/>'
        '<path d="m21 15-3.09-3.09a2 2 0 0 0-2.82 0L6 21"/>'
    ),
    "link": (
        '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>'
        '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>'
    ),
    "file": (
        '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>'
        '<path d="M14 2v6h6"/>'
    ),
    "folder": (
        '<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2'
        'A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z"/>'
    ),
    "search": '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "edit": '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    "copy": (
        '<rect x="9" y="9" width="13" height="13" rx="2"/>'
        '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>'
    ),
    "palette": (
        '<circle cx="12" cy="12" r="9"/><circle cx="8" cy="10" r="1"/>'
        '<circle cx="12" cy="7.5" r="1"/><circle cx="16" cy="10" r="1"/>'
    ),
    "trash": (
        '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>'
        '<path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'
    ),
    "chevron-down": '<path d="m6 9 6 6 6-6"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',
    "group": (
        '<path d="M4 8V6a2 2 0 0 1 2-2h2"/><path d="M16 4h2a2 2 0 0 1 2 2v2"/>'
        '<path d="M20 16v2a2 2 0 0 1-2 2h-2"/><path d="M8 20H6a2 2 0 0 1-2-2v-2"/>'
        '<path d="M8 9h8"/><path d="M8 13h5"/>'
    ),
    "layout": (
        '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/>'
        '<rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>'
    ),
    "tag": (
        '<path d="M12.6 2.6A2 2 0 0 0 11.2 2H4a2 2 0 0 0-2 2v7.2a2 2 0 0 0 .6 1.4l8.7 8.7a2.4 2.4 0 0 0 3.4 0'
        'l6.6-6.6a2.4 2.4 0 0 0 0-3.4Z"/><circle cx="7.5" cy="7.5" r=".5"/>'
    ),
    "bell": (
        '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>'
    ),
    "pin-note": (
        '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12'
        'a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8'
        'a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'
    ),
    "trash-list": (
        '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>'
        '<path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="m9 11 6 6"/><path d="m15 11-6 6"/>'
    ),
    "archive": (
        '<rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/>'
        '<path d="M10 12h4"/>'
    ),
    "backup": (
        '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>'
    ),
    "duplicate": (
        '<rect width="14" height="14" x="8" y="8" rx="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
        '<path d="M15 12v6"/><path d="M12 15h6"/>'
    ),
    "export": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/><path d="M12 3v12"/>'
    ),
    "import": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>'
    ),
    "link-arrow": (
        '<circle cx="5" cy="6" r="3"/><path d="M8 6h5a3 3 0 0 1 3 3v7"/><path d="m13 13 3 3 3-3"/>'
    ),
    "sort": (
        '<path d="m3 16 4 4 4-4"/><path d="M7 20V4"/><path d="M11 4h10"/><path d="M11 8h7"/><path d="M11 12h4"/>'
    ),
    "template": (
        '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M3 9h18"/><path d="M9 21V9"/>'
    ),
    "history": (
        '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>'
    ),
    "align": (
        '<path d="M4 2v20"/><rect width="10" height="5" x="7" y="5" rx="1"/><rect width="14" height="5" x="7" y="14" rx="1"/>'
    ),
    "help": (
        '<circle cx="12" cy="12" r="10"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3"/>'
        '<path d="M12 17h.01"/>'
    ),
    "map": (
        '<path d="M14.1 4.5 9.9 2.4a2 2 0 0 0-1.8 0L3.6 4.6A1 1 0 0 0 3 5.5v14.3a1 1 0 0 0 1.4.9l3.7-1.9'
        'a2 2 0 0 1 1.8 0l4.2 2.1a2 2 0 0 0 1.8 0l4.5-2.2a1 1 0 0 0 .6-.9V3.5a1 1 0 0 0-1.4-.9l-3.7 1.9'
        'a2 2 0 0 1-1.8 0Z"/><path d="M15 5.8v15"/><path d="M9 3.2v15"/>'
    ),
    "eye": (
        '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>'
    ),
    "eye-off": (
        '<path d="M9.9 4.24A9 9 0 0 1 12 4c6.5 0 10 8 10 8a17 17 0 0 1-2.2 3.2"/>'
        '<path d="M6.6 6.6C3.9 8.4 2 12 2 12s3.5 8 10 8a9.7 9.7 0 0 0 5.4-1.6"/>'
        '<path d="M14.1 14.1a3 3 0 0 1-4.2-4.2"/><path d="m2 2 20 20"/>'
    ),
    "more": '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
    "plus": '<path d="M12 5v14"/><path d="M5 12h14"/>',
    # 編輯器格式工具列
    "fmt-check": '<rect x="3.5" y="3.5" width="17" height="17" rx="3"/><path d="m8 12 3 3 5-6"/>',
    "fmt-bullet": (
        '<path d="M9 6h11"/><path d="M9 12h11"/><path d="M9 18h11"/>'
        '<circle cx="4.5" cy="6" r="1"/><circle cx="4.5" cy="12" r="1"/><circle cx="4.5" cy="18" r="1"/>'
    ),
    "fmt-number": (
        '<path d="M10 6h10"/><path d="M10 12h10"/><path d="M10 18h10"/>'
        '<path d="M4 4.5 5.5 4v5"/><path d="M4 14.2a1.5 1.5 0 0 1 2.6 1.1L4 19h3"/>'
    ),
    "fmt-quote": (
        '<path d="M4 5v14"/><path d="M9 7h11"/><path d="M9 12h11"/><path d="M9 17h7"/>'
    ),
    "fmt-code": '<path d="m8 7-5 5 5 5"/><path d="m16 7 5 5-5 5"/>',
    "fmt-mark": (
        '<path d="m9 11-5 5v3h3l5-5"/><path d="m9 11 6.5-6.5a2.12 2.12 0 0 1 3 3L12 14z"/>'
        '<path d="M14 20h7"/>'
    ),
    "external": (
        '<path d="M15 3h6v6"/><path d="M10 14 21 3"/>'
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'
    ),
}

_renderers: dict[tuple[str, str, float], QSvgRenderer] = {}


def svg_source(name: str, color: str, stroke: float = 2.0) -> str:
    body = _SHAPES[name]
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" '
        f'stroke-linejoin="round">{body}</svg>'
    )


def renderer(name: str, color: str | QColor, stroke: float = 2.0) -> QSvgRenderer:
    if isinstance(color, QColor):
        color = color.name()
    key = (name, color, stroke)
    r = _renderers.get(key)
    if r is None:
        r = QSvgRenderer(QByteArray(svg_source(name, color, stroke).encode("utf-8")))
        _renderers[key] = r
    return r


_paint_cache: dict[tuple, QPixmap] = {}


def paint(painter: QPainter, rect: QRectF, name: str, color: str | QColor, stroke: float = 2.0) -> None:
    """直接在 painter 上畫圖示（便利貼卡片內使用）。
    SVG 每次重畫都解析很慢：依實際像素大小快取成點陣圖。"""
    if isinstance(color, QColor):
        color = color.name()           # 與原本 renderer() 相同（SVG 不支援 #AARRGGBB）
    dev = painter.device()
    dpr = dev.devicePixelRatioF() if dev is not None else 1.0
    t = painter.worldTransform()
    scale = max(abs(t.m11()), abs(t.m12()), 1e-3) * dpr
    pw, ph = max(1, round(rect.width() * scale)), max(1, round(rect.height() * scale))
    key = (name, color, stroke, pw, ph)
    pm = _paint_cache.get(key)
    if pm is None:
        if len(_paint_cache) > 600:
            _paint_cache.clear()
        pm = QPixmap(pw, ph)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer(name, color, stroke).render(p, QRectF(0, 0, pw, ph))
        p.end()
        _paint_cache[key] = pm
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(rect, pm, QRectF(0, 0, pw, ph))
    painter.restore()


def pixmap(name: str, color: str | QColor, size: int = 16, dpr: float = 2.0,
           stroke: float = 2.0) -> QPixmap:
    px = max(1, round(size * dpr))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer(name, color, stroke).render(p, QRectF(0, 0, px, px))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, color: str | QColor, size: int = 16) -> QIcon:
    ic = QIcon()
    for dpr in (1.0, 1.5, 2.0):
        ic.addPixmap(pixmap(name, color, size, dpr))
    return ic


def color_dot_icon(color: str, size: int = 14) -> QIcon:
    ic = QIcon()
    for dpr in (1.0, 2.0):
        px = round(size * dpr)
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        m = 2 * dpr
        p.drawEllipse(QRectF(m, m, px - 2 * m, px - 2 * m))
        p.end()
        pm.setDevicePixelRatio(dpr)
        ic.addPixmap(pm)
    return ic


def logo_pixmap(size: int, dpr: float = 1.0) -> QPixmap:
    """App 圖示：#E8C547 圓角方塊 + 深色圖釘。"""
    px = max(1, round(size * dpr))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#E8C547"))
    p.drawRoundedRect(QRectF(0, 0, px, px), px * 0.24, px * 0.24)
    inset = px * 0.2
    renderer("pin", "#1E1B12", 2.2).render(p, QRectF(inset, inset, px - 2 * inset, px - 2 * inset))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def app_icon() -> QIcon:
    ico = resource_path("assets/app.ico")
    if ico.exists():
        ic = QIcon(str(ico))
        if not ic.isNull():
            return ic
    ic = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(logo_pixmap(s))
    return ic


__all__ = ["icon", "pixmap", "paint", "app_icon", "logo_pixmap", "color_dot_icon", "QSize"]
