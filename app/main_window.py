"""主視窗：搜尋列（Ctrl+F 才顯示）、佈告欄、快捷鍵與設定保存。"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPlainTextEdit, QSizePolicy, QSystemTrayIcon,
                               QTextEdit, QVBoxLayout, QWidget)

from . import icons, theme
from .board import BoardView
from .board_tabs import BoardTabs
from .storage import Storage


class MainWindow(QMainWindow):
    def __init__(self, storage: Storage):
        super().__init__()
        self.storage = storage
        self.setWindowTitle("PinBoard")
        self.setWindowIcon(icons.app_icon())
        self.resize(1280, 800)
        self.setMinimumSize(960, 600)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.toolbar = self._build_toolbar()
        self.toolbar.hide()          # 平常隱藏，Ctrl+F 才顯示
        lay.addWidget(self.toolbar)
        self.tabs = BoardTabs()      # 兩個以上佈告欄才顯示
        self.tabs.hide()
        lay.addWidget(self.tabs)
        self.view = BoardView(storage)
        self.board = self.view.board
        fb = self.view.filter_bar
        fb.setParent(self.toolbar)
        self._filter_slot.insertWidget(self._filter_slot.count() - 1, fb)
        fb.show()
        self.tabs.switch_requested.connect(self.board_switch)
        self.tabs.add_requested.connect(self.add_board)
        self.tabs.rename_requested.connect(self.rename_board)
        self.tabs.delete_requested.connect(self.delete_board)
        self.tabs.move_requested.connect(self.move_board)
        self.tabs.reorder_requested.connect(self.reorder_boards)
        self.board.board_switched.connect(lambda _: self.refresh_tabs())
        self.board.boards_changed.connect(self.refresh_tabs)
        self.board.filter_changed.connect(lambda _: self._sync_toolbar())
        self.board.theme_changed.connect(self._on_theme_changed)
        self.board.tag_filter_changed.connect(lambda _: self._sync_toolbar())
        lay.addWidget(self.view, 1)
        self.setCentralWidget(central)

        self._setup_shortcuts()
        self.board.load_notes()
        self._restore_settings()
        self.refresh_tabs()

        # 提醒：每 20 秒檢查一次，時間到跳出 Windows 通知
        self._tray = QSystemTrayIcon(icons.app_icon(), self)
        self._tray.setToolTip("PinBoard")
        self._tray.messageClicked.connect(self._open_reminded)
        self._tray_hide = QTimer(self)
        self._tray_hide.setSingleShot(True)
        self._tray_hide.timeout.connect(self._tray.hide)
        self._reminded_note = None
        self._remind_timer = QTimer(self)
        self._remind_timer.setInterval(20_000)
        self._remind_timer.timeout.connect(self.check_reminders)
        self._remind_timer.start()
        QTimer.singleShot(1500, self.check_reminders)

        # 自動備份：啟動後與每分鐘檢查一次（每天第一次開啟，或每天指定的時間）
        self._backup_timer = QTimer(self)
        self._backup_timer.setInterval(60 * 1000)
        self._backup_timer.timeout.connect(self.auto_backup)
        self._backup_timer.start()
        QTimer.singleShot(4000, self.auto_backup)
        # 同步（手機、其他電腦）：啟動後、每 5 分鐘、切回視窗時（距上次超過 1 分鐘）
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(5 * 60 * 1000)
        self._sync_timer.timeout.connect(self.auto_sync)
        self._sync_timer.start()
        QTimer.singleShot(2500, self.auto_sync)
        QTimer.singleShot(1500, self.board.start_lan)      # 手機區網直連（有開才會啟動）
        # 主題選「跟隨 Windows」時，Windows 切換深淺色就跟著換
        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(4000)
        self._theme_timer.timeout.connect(self._follow_system_theme)
        self._theme_timer.start()

    # ================================================================== 工具列
    def _build_toolbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("toolbar")
        bar.setFixedHeight(60)
        h = QHBoxLayout(bar)
        h.setContentsMargins(18, 0, 18, 0)
        h.setSpacing(0)

        # 搜尋框
        box = QFrame()
        box.setObjectName("searchBox")
        box.setFixedHeight(36)
        box.setMaximumWidth(360)
        box.setMinimumWidth(220)
        box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sh = QHBoxLayout(box)
        sh.setContentsMargins(11, 0, 8, 0)
        sh.setSpacing(8)
        search_icon = QLabel()
        search_icon.setPixmap(icons.pixmap("search", theme.TEXT_DIM, 15))
        sh.addWidget(search_icon)
        self.search = QLineEdit()
        self.search.setObjectName("searchEdit")
        self.search.setPlaceholderText("搜尋便利貼內容、網址…")
        self.search.textChanged.connect(self.board_set_search)
        self.search.installEventFilter(self)
        sh.addWidget(self.search, 1)
        kbd = QLabel("Esc 關閉")
        kbd.setObjectName("kbdHint")
        sh.addWidget(kbd)
        self.search_box = box
        self._search_icon = search_icon
        h.addWidget(box, 1)
        h.addSpacing(14)
        self._filter_slot = h       # 佈告欄建立後把類型／標籤篩選列放進來
        h.addStretch(1)
        return bar

    def board_set_search(self, text: str) -> None:
        self.board.set_search(text)

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.search and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.search_box.setProperty("focused", event.type() == QEvent.Type.FocusIn)
            self.search_box.style().unpolish(self.search_box)
            self.search_box.style().polish(self.search_box)
            # 搜尋框是空的又失去焦點時，自動收起
            if event.type() == QEvent.Type.FocusOut and not self.search.text():
                QTimer.singleShot(0, self._hide_search_if_idle)
        return super().eventFilter(obj, event)

    def _filters_active(self) -> bool:
        return self.board.filter_type != "all" or self.board.tag_filter is not None

    def _hide_search_if_idle(self) -> None:
        if not self.search.text() and not self.search.hasFocus() and not self._filters_active():
            self.toolbar.hide()

    def _sync_toolbar(self) -> None:
        """有篩選時保持搜尋列顯示，讓人知道目前只顯示部分便利貼。"""
        if self._filters_active():
            self.toolbar.show()
        else:
            QTimer.singleShot(0, self._hide_search_if_idle)

    # ================================================================== 快捷鍵
    def _setup_shortcuts(self) -> None:
        def sc(seq, slot):
            s = QShortcut(QKeySequence(seq), self)
            s.setContext(Qt.ShortcutContext.WindowShortcut)
            s.activated.connect(slot)
            return s

        sc("Ctrl+F", self.focus_search)
        sc("Ctrl+K", self.focus_search)
        sc("Ctrl+N", lambda: self.board.new_text_note())
        sc("Ctrl+G", lambda: self.board.new_group())
        sc("Ctrl+D", self._guard(self.board.duplicate_selected))
        sc("Ctrl+E", self._guard(self.board.export_selected))
        sc("Ctrl+Shift+V", self.board.open_clip_history)
        sc("Ctrl+Shift+C", self._guard(self._copy_markdown))
        sc(QKeySequence.StandardKey.Paste, self._guard(self.board.paste_from_clipboard))
        sc(QKeySequence.StandardKey.Delete, self._guard(self.board.delete_selected))
        sc(QKeySequence.StandardKey.Undo, self._guard(self.board.undo))
        sc(QKeySequence.StandardKey.SelectAll, self._guard(self.board.select_all))
        sc("Ctrl+0", lambda: self.view.set_zoom(1.0))
        sc("Ctrl+=", lambda: self.view.zoom_step(1))
        sc("Ctrl++", lambda: self.view.zoom_step(1))
        sc("Ctrl+-", lambda: self.view.zoom_step(-1))
        sc("Esc", self.escape)
        sc("Ctrl+Tab", lambda: self._cycle_board(1))
        sc("Ctrl+Shift+Tab", lambda: self._cycle_board(-1))
        for i in range(1, 10):
            sc(f"Ctrl+{i}", lambda i=i: self._goto_board(i - 1))

    def _typing(self) -> bool:
        return isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit, QTextEdit))

    def _guard(self, fn):
        """焦點在輸入框時不攔截（讓輸入框自己處理貼上、刪除等）。"""
        def run():
            if not self._typing():
                fn()
        return run

    def focus_search(self) -> None:
        self.toolbar.show()
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def _copy_markdown(self) -> None:
        ws = [self.board.notes[i] for i in self.board.selection if i in self.board.notes]
        if ws:
            self.board.copy_markdown(ws)
        elif self.board.selected_group in self.board.groups:
            self.board.copy_group_markdown(self.board.groups[self.board.selected_group])
        else:
            self.board.copy_board_markdown()

    def escape(self) -> None:
        if self.board.cancel_link():
            self.board.message.emit("已取消連線")
            return
        self.board.clear_selection()
        if self.search.text():
            self.search.clear()
        self.board.set_filter("all")
        self.board.set_tag_filter(None)
        self.toolbar.hide()
        self.board.setFocus()

    # ================================================================== 多個佈告欄
    def refresh_tabs(self) -> None:
        boards = self.storage.all_boards()
        counts = {b.id: self.storage.board_note_count(b.id) for b in boards}
        self.tabs.set_boards(boards, self.storage.board_id, counts)
        self.tabs.setVisible(len(boards) > 1)
        cur = next((b.name for b in boards if b.id == self.storage.board_id), "")
        self.setWindowTitle(f"PinBoard — {cur}" if len(boards) > 1 else "PinBoard")

    def board_switch(self, board_id: int) -> None:
        if board_id != self.storage.board_id:
            self.board.switch_board(board_id)
        self.refresh_tabs()

    def _cycle_board(self, step: int) -> None:
        ids = [b.id for b in self.storage.all_boards()]
        if len(ids) > 1:
            i = ids.index(self.storage.board_id) if self.storage.board_id in ids else 0
            self.board_switch(ids[(i + step) % len(ids)])

    def _goto_board(self, index: int) -> None:
        ids = [b.id for b in self.storage.all_boards()]
        if 0 <= index < len(ids):
            self.board_switch(ids[index])

    def add_board(self) -> None:
        n = len(self.storage.all_boards()) + 1
        name, ok = theme.ask_text(self, "新增佈告欄", "名稱：", text=f"佈告欄 {n}")
        if not ok or not name.strip():
            return
        b = self.storage.add_board(name.strip()[:40])
        self.board.switch_board(b.id)
        self.refresh_tabs()
        self.view.toast.show_message(f"已新增佈告欄「{b.name}」", msec=2500)

    def rename_board(self, board_id: int) -> None:
        cur = next((b for b in self.storage.all_boards() if b.id == board_id), None)
        if cur is None:
            return
        name, ok = theme.ask_text(self, "重新命名佈告欄", "名稱：", text=cur.name)
        if ok and name.strip():
            self.storage.rename_board(board_id, name.strip()[:40])
            self.refresh_tabs()

    def move_board(self, board_id: int, step: int) -> None:
        ids = [b.id for b in self.storage.all_boards()]
        i = ids.index(board_id)
        j = i + step
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
            self.storage.reorder_boards(ids)
            self.refresh_tabs()

    def reorder_boards(self, ids: list[int]) -> None:
        if ids != [b.id for b in self.storage.all_boards()]:
            self.storage.reorder_boards(ids)
        self.refresh_tabs()

    def delete_board(self, board_id: int) -> None:
        boards = self.storage.all_boards()
        cur = next((b for b in boards if b.id == board_id), None)
        if cur is None or len(boards) <= 1:
            return
        n = self.storage.board_note_count(board_id)
        box = QMessageBox(QMessageBox.Icon.Warning, "刪除佈告欄",
                          f"刪除佈告欄「{cur.name}」？\n其中的 {n} 張便利貼與所有群組會一起永久刪除，無法復原。",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        box.button(QMessageBox.StandardButton.Yes).setText("刪除")
        box.button(QMessageBox.StandardButton.Cancel).setText("取消")
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        if board_id == self.storage.board_id:
            other = next(b.id for b in boards if b.id != board_id)
            self.board.switch_board(other)
        self.storage.delete_board(board_id)
        self.refresh_tabs()
        self.view.toast.show_message(f"已刪除佈告欄「{cur.name}」", msec=2500)

    # ================================================================== 提醒
    def check_reminders(self) -> None:
        for w in self.board.notes.values():      # 讓「即將到期／已逾期」的顏色跟著時間更新
            if w.note.due_at:
                w.update()
        due = self.board.check_reminders()
        if not due:
            return
        first = due[0]
        names = [n.title or (n.body.split("\n")[0] if n.body else "") or "便利貼" for n in due]
        text = "、".join(names[:3]) + (f" 等 {len(names)} 張" if len(names) > 3 else "")
        self._reminded_note = (first.id, first.board_id)
        self.view.toast.show_message(f"⏰ 提醒：{text}", msec=10000)
        QApplication.alert(self, 0)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()
            body = "\n".join(names[:5])
            self._tray.showMessage("⏰ PinBoard 提醒", body, icons.app_icon(), 15000)
            self._tray_hide.start(90_000)
        if not self.isActiveWindow():
            self._focus_note(first.id, first.board_id)

    def _open_reminded(self) -> None:
        self.showNormal() if self.isMinimized() else self.show()
        self.raise_()
        self.activateWindow()
        if self._reminded_note:
            self._focus_note(*self._reminded_note)

    def _focus_note(self, note_id: int, board_id: int) -> None:
        switch = getattr(self.board, "switch_board", None)
        if board_id != self.storage.board_id and switch is not None:
            switch(board_id)
        w = self.board.notes.get(note_id)
        if w is not None:
            self.board.reveal_note(w)

    # ================================================================== 備份與主題
    def auto_backup(self) -> None:
        try:
            if self.board.backup_schedule()[0] == "off":
                return
            due = self.board.auto_backup_due()
        except sqlite3.Error:       # 資料庫已關閉（程式結束中）
            return
        if due:
            self.board.backup_now(quiet=True)
        elif self.board.cloud_backup_enabled() and self.board.cloud_backup_due(24):
            self.board.start_cloud_backup(quiet=True)      # 剛開啟或上次沒成功：用最新的本機備份

    def auto_sync(self, min_gap: float = 0) -> None:
        try:
            if not self.board.sync_enabled():
                return
            last = self.storage.get_setting("last_sync")
        except sqlite3.Error:       # 資料庫已關閉（程式結束中）
            return
        if min_gap and last:
            try:
                if (datetime.now() - datetime.fromisoformat(last)).total_seconds() < min_gap:
                    return
            except ValueError:
                pass
        self.board.start_sync(quiet=True)

    def changeEvent(self, e):  # noqa: N802
        if e.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            QTimer.singleShot(0, lambda: self.auto_sync(min_gap=60))
        super().changeEvent(e)

    def _follow_system_theme(self) -> None:
        try:
            if self.storage.get_setting("theme", "dark") != "system":
                return
        except sqlite3.Error:
            return
        mode = theme.resolve_mode("system")
        if mode != theme.STYLE:
            self.board.apply_theme_mode(mode)

    def _on_theme_changed(self, _mode: str) -> None:
        self._search_icon.setPixmap(icons.pixmap("search", theme.TEXT_DIM, 15))
        self.view.toast.show_message(f"已切換為{theme.STYLE_LABELS.get(theme.STYLE, '深色')}主題", msec=2000)

    # ================================================================== 設定
    def _restore_settings(self) -> None:
        s = self.storage
        geo = s.get_setting("window_geometry")
        if isinstance(geo, str) and geo:
            self.restoreGeometry(QByteArray.fromBase64(geo.encode("ascii")))
        zoom = s.get_setting("zoom", 1.0)
        try:
            self.board.set_zoom(float(zoom))
        except (TypeError, ValueError):
            pass
        self.view.hint_bar.set_zoom(self.board.zoom)
        self.board.set_filter("all")   # 分類篩選列已隱藏，一律顯示全部
        scroll = s.get_setting("scroll")
        if isinstance(scroll, list) and len(scroll) == 2:
            # 等視窗顯示、畫布尺寸確定後再捲動
            QTimer.singleShot(0, lambda: self.view.set_scroll_pos(*scroll))
        QTimer.singleShot(0, self.board.setFocus)

    def save_settings(self) -> None:
        s = self.storage
        s.set_setting("window_geometry", bytes(self.saveGeometry().toBase64()).decode("ascii"))
        s.set_setting("zoom", self.board.zoom)
        s.set_setting("scroll", list(self.view.scroll_pos()))
        s.set_setting("filter", self.board.filter_type)

    def closeEvent(self, e):  # noqa: N802
        for t in (self._remind_timer, self._backup_timer, self._theme_timer, self._sync_timer):
            t.stop()
        try:
            self.save_settings()
            self.board.stop_lan()
            self.board.sync_on_close()
        finally:
            super().closeEvent(e)
