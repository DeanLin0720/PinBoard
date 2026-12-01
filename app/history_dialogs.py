"""修改歷史（便利貼的舊版本）與剪貼簿歷史。"""
from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
                               QVBoxLayout)

from . import icons, theme


def _when(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    today = datetime.now().date()
    if dt.date() == today:
        return f"今天 {dt:%H:%M}"
    if dt.date() == today - timedelta(days=1):
        return f"昨天 {dt:%H:%M}"
    return f"{dt.year}/{dt.month}/{dt.day} {dt:%H:%M}"


def _base_dialog(dlg: QDialog, parent, title: str, hint: str, min_size=(560, 460)) -> QVBoxLayout:
    QDialog.__init__(dlg, parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setMinimumSize(*min_size)
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    root = QVBoxLayout(dlg)
    root.setContentsMargins(22, 20, 22, 18)
    root.setSpacing(10)
    t = QLabel(title)
    t.setObjectName("dialogTitle")
    root.addWidget(t)
    h = QLabel(hint)
    h.setObjectName("dialogHint")
    h.setWordWrap(True)
    root.addWidget(h)
    return root


class HistoryDialog(QDialog):
    """一張便利貼的修改歷史：左邊版本清單，右邊預覽，可還原。"""

    def __init__(self, board, w):
        self.board = board
        self.w = w
        root = _base_dialog(self, board.window(), "修改歷史",
                            "每次編輯前都會保存原本的內容（每張最多 30 個版本）。選一個版本預覽，按「還原」回到那個版本。")
        split = QSplitter(Qt.Orientation.Horizontal)
        self.list = QListWidget()
        self.list.setObjectName("trashList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.currentRowChanged.connect(self._show)
        self.list.itemDoubleClicked.connect(lambda *_: self._restore())
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        split.addWidget(self.list)
        split.addWidget(self.preview)
        split.setSizes([200, 360])
        root.addWidget(split, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.restore_btn = QPushButton("還原這個版本")
        self.restore_btn.setObjectName("primary")
        self.restore_btn.clicked.connect(self._restore)
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        row.addWidget(self.restore_btn)
        row.addWidget(close)
        root.addLayout(row)
        self.versions = board.storage.history(w.note.id)
        for v in self.versions:
            first = v["title"] or (v["body"].split("\n")[0] if v["body"] else "") or "（空白）"
            item = QListWidgetItem(f"{_when(v['saved_at'])}\n{first[:40]}")
            item.setIcon(icons.color_dot_icon(theme.note_colors(v["color"])["ac"].name()))
            self.list.addItem(item)
        if self.versions:
            self.list.setCurrentRow(0)
        self.restore_btn.setEnabled(bool(self.versions))

    def _show(self, row: int) -> None:
        if 0 <= row < len(self.versions):
            v = self.versions[row]
            parts = [v["title"]] if v["title"] else []
            if v["body"]:
                parts.append(v["body"])
            if v["tags"]:
                parts.append(" ".join("#" + t for t in v["tags"].split(",") if t))
            self.preview.setPlainText("\n\n".join(parts))

    def _restore(self) -> None:
        row = self.list.currentRow()
        if 0 <= row < len(self.versions):
            self.board.restore_version(self.w, self.versions[row])
            self.accept()


_KIND_ICON = {"text": "text", "link": "link", "img": "image", "files": "file"}
_KIND_LABEL = {"text": "文字", "link": "網址", "img": "圖片", "files": "檔案"}


class ClipHistoryDialog(QDialog):
    """最近複製過的內容：建立成便利貼、再複製一次或刪除。"""

    def __init__(self, board):
        self.board = board
        self.storage = board.storage
        root = _base_dialog(self, board.window(), "剪貼簿歷史",
                            "PinBoard 開著時，複製過的文字、網址、圖片與檔案會記在這裡（最多 50 筆）。"
                            "密碼管理器標記為不記錄的內容會自動略過。雙擊建立便利貼。")
        self.list = QListWidget()
        self.list.setObjectName("trashList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setIconSize(QSize(48, 36))
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda *_: self._make_note())
        root.addWidget(self.list, 1)
        self.empty_label = QLabel("還沒有記錄（複製一些東西試試）")
        self.empty_label.setObjectName("dialogHint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty_label)
        row = QHBoxLayout()
        self.enable = QCheckBox("記錄剪貼簿")
        self.enable.setChecked(board.clip_enabled())
        self.enable.toggled.connect(board.set_clip_enabled)
        row.addWidget(self.enable)
        self.clear_btn = QPushButton("全部清除")
        self.clear_btn.setObjectName("dangerButton")
        self.clear_btn.clicked.connect(self._clear)
        row.addWidget(self.clear_btn)
        row.addStretch(1)
        self.delete_btn = QPushButton("刪除")
        self.delete_btn.clicked.connect(self._delete)
        self.copy_btn = QPushButton("複製")
        self.copy_btn.clicked.connect(self._copy)
        self.note_btn = QPushButton("建立便利貼")
        self.note_btn.setObjectName("primary")
        self.note_btn.clicked.connect(self._make_note)
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        for b in (self.delete_btn, self.copy_btn, self.note_btn, close):
            row.addWidget(b)
        root.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        self.list.clear()
        self.items = self.storage.clip_items()
        for it in self.items:
            kind = it["kind"]
            if kind == "img":
                text = f"圖片 {it['text']}"
                path = self.storage.image_file(it["image_name"])
                pm = QPixmap(str(path)) if path else QPixmap()
                icon = QIcon(pm.scaled(96, 72, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)) if not pm.isNull() \
                    else icons.icon("image", theme.TEXT_DIM, 18)
            else:
                lines = [ln for ln in it["text"].split("\n") if ln.strip()]
                text = (lines[0] if lines else "")[:80] + (f"  （共 {len(lines)} 行）" if len(lines) > 1 else "")
                icon = icons.icon(_KIND_ICON.get(kind, "text"), theme.TEXT_DIM, 18)
            item = QListWidgetItem(icon, f"{text}\n{_KIND_LABEL.get(kind, '')} · {_when(it['created_at'])}")
            item.setToolTip(it["text"][:500] if kind != "img" else "")
            self.list.addItem(item)
        has = bool(self.items)
        self.list.setVisible(has)
        self.empty_label.setVisible(not has)
        self.clear_btn.setEnabled(has)
        self._update_buttons()

    def _selected(self) -> list[dict]:
        rows = sorted(self.list.row(i) for i in self.list.selectedItems())
        return [self.items[r] for r in rows]

    def _update_buttons(self) -> None:
        n = len(self.list.selectedItems())
        self.delete_btn.setEnabled(n > 0)
        self.note_btn.setEnabled(n > 0)
        self.copy_btn.setEnabled(n == 1)

    def _make_note(self) -> None:
        sel = self._selected()
        for it in reversed(sel):
            self.board.note_from_clip(it)
        if sel:
            self.accept()

    def _copy(self) -> None:
        sel = self._selected()
        if len(sel) == 1:
            self.board.copy_clip(sel[0])
            self._reload()

    def _delete(self) -> None:
        sel = self._selected()
        if sel:
            self.storage.remove_clips([it["id"] for it in sel])
            self._reload()

    def _clear(self) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, "清除剪貼簿歷史", "清除全部剪貼簿歷史？",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        box.button(QMessageBox.StandardButton.Yes).setText("清除")
        box.button(QMessageBox.StandardButton.Cancel).setText("取消")
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.storage.remove_clips(None)
            self._reload()
