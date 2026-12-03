"""垃圾桶（最近 7 天刪除的便利貼，可還原或永久刪除）與封存清單（便利貼與群組，可取回或移到垃圾桶）。"""
from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout)

from . import icons, theme
from .storage import Group

KEEP_DAYS = 7
GROUP_ROLE = Qt.ItemDataRole.UserRole + 1      # 這一列是封存的群組


def _deleted_text(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    today = datetime.now().date()
    when = (f"今天 {dt:%H:%M}" if dt.date() == today else
            f"昨天 {dt:%H:%M}" if dt.date() == today - timedelta(days=1) else f"{dt.month}/{dt.day} {dt:%H:%M}")
    left = (dt + timedelta(days=KEEP_DAYS) - datetime.now()).days
    return f"刪除於 {when} · 還會保留 {max(0, left)} 天"


def _archived_text(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    return f"封存於 {dt.year}/{dt.month}/{dt.day} {dt:%H:%M}"


class TrashDialog(QDialog):
    def __init__(self, board, mode: str = "trash"):
        super().__init__(board.window())
        self.board = board
        self.storage = board.storage
        self.archive = mode == "archive"
        self.setWindowTitle("封存" if self.archive else "垃圾桶")
        self.setModal(True)
        self.setMinimumSize(520, 440)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(10)
        title = QLabel("封存" if self.archive else "垃圾桶")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("封存的便利貼與群組不會顯示在佈告欄上，也不會被自動清除；取回時放回原位置。可按住 Ctrl／Shift 多選。"
                      if self.archive else
                      f"刪除的便利貼會保留 {KEEP_DAYS} 天，之後在程式啟動時自動清除。可按住 Ctrl／Shift 多選。")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.list = QListWidget()
        self.list.setObjectName("trashList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda *_: self._restore())
        root.addWidget(self.list, 1)
        self.empty_label = QLabel("沒有封存的便利貼或群組" if self.archive else "垃圾桶是空的")
        self.empty_label.setObjectName("dialogHint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty_label)

        row = QHBoxLayout()
        self.empty_btn = QPushButton("清空垃圾桶")
        self.empty_btn.setObjectName("dangerButton")
        self.empty_btn.clicked.connect(self._empty)
        row.addWidget(self.empty_btn)
        row.addStretch(1)
        self.empty_btn.setVisible(not self.archive)
        self.delete_btn = QPushButton("移到垃圾桶" if self.archive else "永久刪除")
        self.delete_btn.setObjectName("dangerButton")
        self.delete_btn.clicked.connect(self._delete)
        self.restore_btn = QPushButton("取回" if self.archive else "還原")
        self.restore_btn.setObjectName("primary")
        self.restore_btn.clicked.connect(self._restore)
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        for b in (self.delete_btn, self.restore_btn, close):
            row.addWidget(b)
        root.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        self.list.clear()
        notes = self.storage.archived_notes() if self.archive else self.storage.deleted_notes()
        if self.archive:
            notes = sorted(notes + self.storage.archived_groups(), key=lambda o: o.updated_at, reverse=True)
        for n in notes:
            if isinstance(n, Group):
                count = len(self.storage.archived_members(n))
                item = QListWidgetItem(f"{n.name or '未命名群組'}\n群組（{count} 張便利貼） · {_archived_text(n.updated_at)}")
                item.setIcon(icons.icon("group", theme.note_colors(n.color)["ac"], 18))
                item.setData(Qt.ItemDataRole.UserRole, n.id)
                item.setData(GROUP_ROLE, True)
                self.list.addItem(item)
                continue
            name = n.title or (n.body.split("\n")[0] if n.body else "") or "（未命名）"
            label = theme.TYPE_LABELS.get(n.type, "")
            when = _archived_text(n.updated_at) if self.archive else _deleted_text(n.updated_at)
            item = QListWidgetItem(f"{name}\n{label} · {when}")
            item.setIcon(icons.icon({"img": "image"}.get(n.type, n.type),
                                    theme.note_colors(n.color)["ac"], 18))
            item.setData(Qt.ItemDataRole.UserRole, n.id)
            item.setToolTip(n.body[:300] if n.type != "img" else name)
            self.list.addItem(item)
        has = self.list.count() > 0
        self.list.setVisible(has)
        self.empty_label.setVisible(not has)
        self.empty_btn.setEnabled(has)
        self._update_buttons()

    def _selected_ids(self) -> list[int]:
        return [it.data(Qt.ItemDataRole.UserRole) for it in self.list.selectedItems() if not it.data(GROUP_ROLE)]

    def _selected_groups(self) -> list[int]:
        return [it.data(Qt.ItemDataRole.UserRole) for it in self.list.selectedItems() if it.data(GROUP_ROLE)]

    def _update_buttons(self) -> None:
        sel = bool(self.list.selectedItems())
        self.restore_btn.setEnabled(sel)
        self.delete_btn.setEnabled(sel)

    def _confirm(self, text: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Warning, "永久刪除", text,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        box.button(QMessageBox.StandardButton.Yes).setText("永久刪除")
        box.button(QMessageBox.StandardButton.Cancel).setText("取消")
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _restore(self) -> None:
        ids, gids = self._selected_ids(), self._selected_groups()
        for gid in gids:                # 先取回群組，原本在裡面的便利貼才會回到群組裡
            self.board.unarchive_group(gid)
        if ids:
            if self.archive:
                self.board.unarchive(ids)
            else:
                self.board.restore_from_trash(ids)
        if ids or gids:
            self._reload()

    def _delete(self) -> None:
        ids, gids = self._selected_ids(), self._selected_groups()
        if self.archive:
            if ids or gids:
                self.storage.set_archived(ids, False)
                self.storage.soft_delete(ids)
                n = len(ids) + sum(self.board.trash_archived_group(gid) for gid in gids)
                extra = f"，並刪除 {len(gids)} 個群組" if gids else ""
                self.board.message.emit(f"已將 {n} 張封存的便利貼移到垃圾桶{extra}")
                self._reload()
            return
        if ids and self._confirm(f"永久刪除 {len(ids)} 張便利貼？此動作無法復原。"):
            self.storage.delete_forever(ids)
            self._reload()

    def _empty(self) -> None:
        ids = [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]
        if ids and self._confirm(f"清空垃圾桶（{len(ids)} 張便利貼）？此動作無法復原。"):
            self.storage.delete_forever(ids)
            self._reload()
