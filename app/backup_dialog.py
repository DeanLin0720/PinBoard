"""備份清單（立即備份、還原、開啟資料夾）與圖片文字辨識結果視窗。"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)

from . import icons, theme


def _backup_label(path) -> str:
    stem = path.stem.replace("pinboard-", "")
    tag = ""
    if stem.endswith("-before-restore"):
        stem, tag = stem[: -len("-before-restore")], "（還原前自動保存）"
    try:
        dt = datetime.strptime(stem, "%Y%m%d-%H%M%S")
        when = f"{dt:%Y/%m/%d %H:%M}"
    except ValueError:
        when = path.name
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        n = c.execute("SELECT COUNT(*) FROM notes WHERE deleted = 0").fetchone()[0]
        c.close()
        count = f"{n} 張便利貼"
    except sqlite3.Error:
        count = "無法讀取"
    size = path.stat().st_size / 1024
    return f"{when}{tag}\n{count} · {size:,.0f} KB"


class BackupDialog(QDialog):
    def __init__(self, board):
        super().__init__(board.window())
        self.board = board
        self.storage = board.storage
        self.setWindowTitle("備份")
        self.setModal(True)
        self.setMinimumSize(520, 440)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(10)
        title = QLabel("備份")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel(f"每天第一次開啟程式時自動備份到程式旁的 backups 資料夾，保留最新 {board.backup_keep()} 份。"
                      "還原前會先把目前的資料另存一份。")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.list = QListWidget()
        self.list.setObjectName("trashList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda *_: self._restore())
        root.addWidget(self.list, 1)
        self.empty_label = QLabel("還沒有備份")
        self.empty_label.setObjectName("dialogHint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty_label)
        row = QHBoxLayout()
        now_btn = QPushButton("立即備份")
        now_btn.clicked.connect(self._backup_now)
        folder_btn = QPushButton("開啟資料夾")
        folder_btn.clicked.connect(self._open_folder)
        row.addWidget(now_btn)
        row.addWidget(folder_btn)
        row.addStretch(1)
        self.restore_btn = QPushButton("還原這份備份")
        self.restore_btn.setObjectName("primary")
        self.restore_btn.clicked.connect(self._restore)
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        row.addWidget(self.restore_btn)
        row.addWidget(close)
        root.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        self.list.clear()
        for path in self.storage.list_backups():
            item = QListWidgetItem(_backup_label(path))
            item.setIcon(icons.icon("copy", theme.TEXT_DIM, 18))
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
            self.list.addItem(item)
        has = self.list.count() > 0
        self.list.setVisible(has)
        self.empty_label.setVisible(not has)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.restore_btn.setEnabled(bool(self.list.selectedItems()))

    def _backup_now(self) -> None:
        if self.board.backup_now() is not None:
            self._reload()
            self.list.setCurrentRow(0)

    def _open_folder(self) -> None:
        d = self.storage.backups_dir
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _restore(self) -> None:
        items = self.list.selectedItems()
        if not items:
            return
        path = items[0].data(Qt.ItemDataRole.UserRole)
        box = QMessageBox(QMessageBox.Icon.Warning, "還原備份",
                          f"用這份備份取代目前所有佈告欄的資料？\n\n{items[0].text().splitlines()[0]}\n\n"
                          "目前的資料會先另存一份，之後還可以再還原回來。",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        box.button(QMessageBox.StandardButton.Yes).setText("還原")
        box.button(QMessageBox.StandardButton.Cancel).setText("取消")
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        try:
            self.storage.restore_backup(path)
        except Exception as ex:  # noqa: BLE001
            QMessageBox.warning(self, "還原失敗", f"無法還原這份備份：{ex}")
            return
        self.board.reload_all()
        self.board.message.emit("已還原備份")
        self.accept()


class OcrDialog(QDialog):
    """顯示辨識出來的文字：可修改、複製或建立成文字便利貼。"""

    def __init__(self, board, w, text: str):
        super().__init__(board.window())
        self.board = board
        self.w = w
        self.setWindowTitle("圖片文字")
        self.setModal(True)
        self.setMinimumSize(480, 380)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(10)
        title = QLabel("辨識出來的文字")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("文字已存在這張圖片便利貼裡，搜尋時找得到。")
        hint.setObjectName("dialogHint")
        root.addWidget(hint)
        self.edit = QPlainTextEdit(text)
        root.addWidget(self.edit, 1)
        row = QHBoxLayout()
        copy_btn = QPushButton("複製")
        copy_btn.clicked.connect(self._copy)
        note_btn = QPushButton("建立文字便利貼")
        note_btn.clicked.connect(self._make_note)
        close = QPushButton("關閉")
        close.setObjectName("primary")
        close.clicked.connect(self.accept)
        row.addWidget(copy_btn)
        row.addWidget(note_btn)
        row.addStretch(1)
        row.addWidget(close)
        root.addLayout(row)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.edit.toPlainText())
        self.board.message.emit("已複製辨識出來的文字")

    def _make_note(self) -> None:
        text = self.edit.toPlainText().strip()
        if text and self.w.note.id in self.board.notes:
            self.board.text_note_from(self.w, text)
        self.accept()
