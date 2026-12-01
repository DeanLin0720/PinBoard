"""多個佈告欄的分頁列（有兩個以上佈告欄時才顯示）。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QPushButton

from . import theme


class BoardTab(QPushButton):
    double_clicked = Signal()

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        self.double_clicked.emit()
        e.accept()


class BoardTabs(QFrame):
    switch_requested = Signal(int)
    add_requested = Signal()
    rename_requested = Signal(int)
    delete_requested = Signal(int)
    move_requested = Signal(int, int)     # (佈告欄 id, 位移 -1 / +1)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("boardTabs")
        self.setFixedHeight(40)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(14, 6, 14, 4)
        self._lay.setSpacing(4)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._tabs: list[BoardTab] = []
        self.add_btn = QPushButton("＋")
        self.add_btn.setObjectName("boardTabAdd")
        self.add_btn.setToolTip("新增佈告欄")
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_btn.clicked.connect(self.add_requested)
        self._lay.addWidget(self.add_btn)
        self._lay.addStretch(1)

    def set_boards(self, boards, current: int, counts: dict[int, int]) -> None:
        for t in self._tabs:
            self._group.removeButton(t)
            t.deleteLater()
        self._tabs = []
        for i, b in enumerate(boards):
            t = BoardTab(b.name)
            t.setObjectName("boardTab")
            t.setCheckable(True)
            t.setChecked(b.id == current)
            t.setCursor(Qt.CursorShape.PointingHandCursor)
            t.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            t.setToolTip("雙擊重新命名；右鍵更多選項" + (f"（Ctrl+{i + 1}）" if i < 9 else ""))
            t.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            t.clicked.connect(lambda _=False, bid=b.id: self.switch_requested.emit(bid))
            t.double_clicked.connect(lambda bid=b.id: self.rename_requested.emit(bid))
            t.customContextMenuRequested.connect(
                lambda pos, bid=b.id, tab=t, idx=i, n=len(boards): self._menu(bid, tab, pos, idx, n))
            self._group.addButton(t)
            self._lay.insertWidget(i, t)
            self._tabs.append(t)

    def _menu(self, bid: int, tab, pos, idx: int, n: int) -> None:
        menu = theme.dark_menu(self)
        a_rename = menu.addAction("重新命名…")
        a_left = menu.addAction("往左移")
        a_left.setEnabled(idx > 0)
        a_right = menu.addAction("往右移")
        a_right.setEnabled(idx < n - 1)
        menu.addSeparator()
        a_delete = menu.addAction("刪除佈告欄…")
        a_delete.setEnabled(n > 1)
        chosen = menu.exec(tab.mapToGlobal(pos))
        if chosen is a_rename:
            self.rename_requested.emit(bid)
        elif chosen is a_left:
            self.move_requested.emit(bid, -1)
        elif chosen is a_right:
            self.move_requested.emit(bid, 1)
        elif chosen is a_delete:
            self.delete_requested.emit(bid)
