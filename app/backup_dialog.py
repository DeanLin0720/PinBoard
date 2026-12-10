"""備份清單（立即備份、還原、開啟資料夾）與圖片文字辨識結果視窗。"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog,
                               QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QVBoxLayout)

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
        self.hint = QLabel()
        self.hint.setObjectName("dialogHint")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        root.addLayout(self._build_schedule_row())
        self._update_hint()
        root.addWidget(self._build_cloud_box())
        root.addWidget(self._build_sync_box())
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
        board.cloud_backup_state.connect(self._update_cloud)
        self._update_cloud()
        board.sync_state.connect(self._update_sync)
        self._update_sync()

    # ---------------------------------------------------------------- 自動備份時間
    SCHEDULES = (("startup", "每天第一次開啟程式時"), ("time", "每天固定時間"), ("off", "關閉自動備份"))

    def _build_schedule_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("自動備份："))
        mode, at = self.board.backup_schedule()
        self.schedule_combo = QComboBox()
        for key, label in self.SCHEDULES:
            self.schedule_combo.addItem(label, key)
        self.schedule_combo.setCurrentIndex(next(i for i, (k, _) in enumerate(self.SCHEDULES) if k == mode))
        self.time_edit = QComboBox()
        slots = [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]
        if at not in slots:
            slots = sorted(slots + [at])
        self.time_edit.addItems(slots)
        self.time_edit.setMaxVisibleItems(12)
        self.time_edit.setCurrentText(at)
        self.time_edit.setToolTip("到了這個時間自動備份；電腦當時沒開的話，下次開啟程式時補做")
        row.addWidget(self.schedule_combo)
        row.addWidget(self.time_edit)
        row.addStretch(1)
        self.time_edit.setVisible(mode == "time")
        self.schedule_combo.currentIndexChanged.connect(self._schedule_changed)
        self.time_edit.currentIndexChanged.connect(self._schedule_changed)
        return row

    def _schedule_changed(self, *_) -> None:
        mode = self.schedule_combo.currentData()
        self.time_edit.setVisible(mode == "time")
        self.storage.set_setting("auto_backup", mode)
        self.storage.set_setting("auto_backup_time", self.time_edit.currentText())
        self._update_hint()

    def _update_hint(self) -> None:
        mode, at = self.board.backup_schedule()
        when = {"startup": "每天第一次開啟程式時自動備份",
                "time": f"每天 {at} 自動備份",
                "off": "已關閉自動備份，只在按「立即備份」時備份"}[mode]
        extra = "電腦當時沒開的話，下次開啟程式時補做。" if mode == "time" else ""
        self.hint.setText(f"{when}到程式旁的 backups 資料夾（開啟 OneDrive 時也複製一份過去），"
                          f"各保留最新 {self.board.backup_keep()} 份。{extra}還原前會先把目前的資料另存一份。")

    # ---------------------------------------------------------------- OneDrive
    def _build_cloud_box(self) -> QFrame:
        box = QFrame()
        box.setObjectName("cloudBox")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        self.cloud_check = QCheckBox("同時備份到 OneDrive")
        self.cloud_check.setToolTip("每次備份後把資料庫與圖片複製到電腦上的 OneDrive 資料夾，由 OneDrive 自動上傳")
        self.cloud_check.setChecked(self.board.cloud_backup_enabled())
        self.cloud_check.toggled.connect(self._toggle_cloud)
        lay.addWidget(self.cloud_check)
        self.cloud_path = QLabel()
        self.cloud_path.setObjectName("dialogHint")
        self.cloud_path.setWordWrap(True)
        self.cloud_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.cloud_path)
        self.cloud_status = QLabel()
        self.cloud_status.setObjectName("dialogHint")
        self.cloud_status.setWordWrap(True)
        lay.addWidget(self.cloud_status)
        row = QHBoxLayout()
        row.setSpacing(6)
        change = QPushButton("變更資料夾…")
        change.clicked.connect(self._choose_cloud_dir)
        self.cloud_open_btn = QPushButton("開啟")
        self.cloud_open_btn.clicked.connect(self._open_cloud_dir)
        self.cloud_restore_btn = QPushButton("從 OneDrive 還原…")
        self.cloud_restore_btn.clicked.connect(self._restore_from_cloud)
        for b in (change, self.cloud_open_btn, self.cloud_restore_btn):
            b.setObjectName("chipButton")
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        return box

    # ---------------------------------------------------------------- 同步
    def _build_sync_box(self) -> QFrame:
        box = QFrame()
        box.setObjectName("cloudBox")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        self.sync_check = QCheckBox("和手機、其他電腦同步")
        self.sync_check.setToolTip("透過同步資料夾（通常在 OneDrive 裡）和其他裝置同步同一份佈告欄：每 5 分鐘、啟動、切回視窗與關閉時同步")
        self.sync_check.setChecked(self.board.sync_enabled())
        self.sync_check.toggled.connect(self._toggle_sync)
        lay.addWidget(self.sync_check)
        self.sync_path = QLabel()
        self.sync_path.setObjectName("dialogHint")
        self.sync_path.setWordWrap(True)
        self.sync_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.sync_path)
        self.sync_status = QLabel()
        self.sync_status.setObjectName("dialogHint")
        self.sync_status.setWordWrap(True)
        lay.addWidget(self.sync_status)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.sync_now_btn = QPushButton("立即同步")
        self.sync_now_btn.clicked.connect(lambda: self.board.start_sync(quiet=False))
        change = QPushButton("變更資料夾…")
        change.clicked.connect(self._choose_sync_dir)
        self.sync_open_btn = QPushButton("開啟")
        self.sync_open_btn.clicked.connect(self._open_sync_dir)
        for b in (self.sync_now_btn, change, self.sync_open_btn):
            b.setObjectName("chipButton")
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        # 手機區網直連（lan_sync.py）
        self.lan_check = QCheckBox("手機在同一個 Wi-Fi 時直接連到這台電腦同步（手機不用另外安裝 App）")
        self.lan_check.setToolTip("手機版 PinBoard 在「資料與設定 → 和電腦同步」選「直接連電腦」，輸入下面的配對碼")
        self.lan_check.setChecked(self.board.lan_enabled())
        self.lan_check.toggled.connect(self._toggle_lan)
        lay.addSpacing(4)
        lay.addWidget(self.lan_check)
        self.lan_info = QLabel()
        self.lan_info.setWordWrap(True)
        self.lan_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.lan_info)
        self.lan_status = QLabel()
        self.lan_status.setObjectName("dialogHint")
        self.lan_status.setWordWrap(True)
        lay.addWidget(self.lan_status)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.lan_code_btn = QPushButton("重新產生配對碼")
        self.lan_code_btn.setObjectName("chipButton")
        self.lan_code_btn.setToolTip("已配對的手機要重新輸入新的配對碼")
        self.lan_code_btn.clicked.connect(self._new_lan_code)
        row.addWidget(self.lan_code_btn)
        row.addStretch(1)
        lay.addLayout(row)
        return box

    def _toggle_lan(self, on: bool) -> None:
        self.storage.set_setting("lan_sync", on)
        if on and not self.board.sync_enabled():
            self.storage.set_setting("sync", True)          # 手機送來的修改要靠同步讀進來
            self.sync_check.blockSignals(True)
            self.sync_check.setChecked(True)
            self.sync_check.blockSignals(False)
            self.board.start_sync(quiet=True)
        if not self.board.start_lan():
            srv = self.board.lan_server()
            self.board.message.emit(srv.last_error if srv else "無法開啟區網同步")
        self._update_sync()

    def _new_lan_code(self) -> None:
        self.board.lan_new_code()
        self._update_sync()

    def _update_lan(self) -> None:
        from . import lan_sync
        on = self.board.lan_enabled()
        srv = self.board.lan_server()
        self.lan_info.setVisible(on)
        self.lan_code_btn.setVisible(on)
        if not on:
            self.lan_status.setText("手機也可以用同步 App（例如 FolderSync）同步上面的資料夾")
            return
        ips = lan_sync.local_addresses()
        port = srv.port if srv else lan_sync.DEFAULT_PORT
        addr = "、".join(ips) if ips else "（找不到這台電腦的區網位址）"
        self.lan_info.setText(
            f"這台電腦：{addr}　連接埠 {port}<br>配對碼：<span style='font-size:15pt; font-weight:600; "
            f"letter-spacing:1px'>{lan_sync.format_code(self.board.lan_code())}</span>")
        last = self.storage.get_setting("lan_last") or {}
        if srv is None or not srv.running:
            status = f"無法開啟：{srv.last_error}" if srv and srv.last_error else "尚未開啟"
        elif last.get("time"):
            try:
                when = f"{datetime.fromisoformat(last['time']):%Y/%m/%d %H:%M}"
            except ValueError:
                when = last["time"]
            status = f"手機上次同步：{when}" + (f"（{last['device']}）" if last.get("device") else "")
        else:
            status = "等待手機連線。第一次開啟時 Windows 防火牆會詢問，請允許「私人網路」。"
        self.lan_status.setText(status)

    def _update_sync(self) -> None:
        from . import cloud_backup
        st = self.storage
        root = cloud_backup.sync_dir(st)
        on = self.board.sync_enabled()
        if root is None:
            self.sync_path.setText("找不到這台電腦的 OneDrive 資料夾：請安裝並登入 OneDrive，或按「變更資料夾…」自己選擇")
        else:
            self.sync_path.setText(f"位置：{root}（每台裝置在裡面各有一個資料夾）")
        self.sync_open_btn.setEnabled(root is not None and root.is_dir())
        self.sync_now_btn.setEnabled(on and root is not None and not self.board.sync_busy())
        if self.board.sync_busy():
            status = "正在同步…"
        elif not on:
            status = "未開啟"
        elif st.get_setting("last_sync_error"):
            status = f"上次有問題：{st.get_setting('last_sync_error')}"
        elif (last := st.get_setting("last_sync")):
            try:
                status = f"上次同步：{datetime.fromisoformat(last):%Y/%m/%d %H:%M}"
            except ValueError:
                status = "已開啟"
        else:
            status = "已開啟，還沒有同步"
        self.sync_status.setText(status)
        self._update_lan()

    def _toggle_sync(self, on: bool) -> None:
        from . import cloud_backup
        if on and cloud_backup.sync_dir(self.storage) is None and not self._choose_sync_dir(start=False):
            self.sync_check.blockSignals(True)
            self.sync_check.setChecked(False)
            self.sync_check.blockSignals(False)
            return
        self.storage.set_setting("sync", on)
        if not on and self.board.lan_enabled():           # 不同步就讀不進手機的修改：區網直連一起關
            self.storage.set_setting("lan_sync", False)
            self.lan_check.blockSignals(True)
            self.lan_check.setChecked(False)
            self.lan_check.blockSignals(False)
            self.board.start_lan()
        if on:
            self.board.start_sync(quiet=False)             # 開啟時馬上同步一次
        self._update_sync()

    def _choose_sync_dir(self, start: bool = True) -> bool:
        from . import cloud_backup
        cur = cloud_backup.sync_dir(self.storage) or cloud_backup.detect_onedrive()
        d = QFileDialog.getExistingDirectory(self, "選擇同步資料夾（每台裝置都要選同一個）", str(cur) if cur else "")
        if not d:
            return False
        default = cloud_backup.default_sync_dir()
        same = default is not None and Path(d).resolve() == default.resolve()
        self.storage.set_setting("sync_dir", None if same else d)
        self.storage.set_setting("last_sync_error", None)
        if self.board.lan_server() is not None:
            self.board.lan_refresh()
        if start and self.board.sync_enabled():
            self.board.start_sync(quiet=False)
        self._update_sync()
        return True

    def _open_sync_dir(self) -> None:
        from . import cloud_backup
        d = cloud_backup.sync_dir(self.storage)
        if d is not None and d.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _update_cloud(self) -> None:
        from . import cloud_backup
        st = self.storage
        dest = cloud_backup.target_dir(st)
        on = self.board.cloud_backup_enabled()
        if dest is None:
            self.cloud_path.setText("找不到這台電腦的 OneDrive 資料夾：請安裝並登入 OneDrive，或按「變更資料夾…」自己選擇")
        else:
            self.cloud_path.setText(f"位置：{dest}")
        self.cloud_open_btn.setEnabled(dest is not None and dest.is_dir())
        root = cloud_backup.browse_root(st)
        self.cloud_restore_btn.setEnabled(root is not None and root.is_dir())
        if self.board.cloud_backup_busy():
            status = "正在複製到 OneDrive…"
        elif not on:
            status = "未開啟：只備份在這台電腦的 backups 資料夾"
        elif st.get_setting("last_cloud_error"):
            status = f"上次失敗：{st.get_setting('last_cloud_error')}"
        elif (last := st.get_setting("last_cloud_backup")):
            try:
                status = f"上次備份到 OneDrive：{datetime.fromisoformat(last):%Y/%m/%d %H:%M}"
            except ValueError:
                status = "已開啟"
        else:
            status = "已開啟，還沒有備份到 OneDrive"
        self.cloud_status.setText(status)

    def _toggle_cloud(self, on: bool) -> None:
        from . import cloud_backup
        if on and cloud_backup.target_dir(self.storage) is None and not self._choose_cloud_dir(start=False):
            self.cloud_check.blockSignals(True)
            self.cloud_check.setChecked(False)
            self.cloud_check.blockSignals(False)
            return
        self.storage.set_setting("cloud_backup", on)
        if on:
            self.board.start_cloud_backup(quiet=False)     # 開啟時馬上備份一次
        self._update_cloud()

    def _choose_cloud_dir(self, start: bool = True) -> bool:
        from . import cloud_backup
        cur = cloud_backup.target_dir(self.storage) or cloud_backup.detect_onedrive()
        d = QFileDialog.getExistingDirectory(self, "選擇 OneDrive 備份資料夾", str(cur) if cur else "")
        if not d:
            return False
        default = cloud_backup.default_dir()
        same = default is not None and Path(d).resolve() == default.resolve()
        self.storage.set_setting("cloud_backup_dir", None if same else d)
        self.storage.set_setting("last_cloud_backup", None)
        self.storage.set_setting("last_cloud_error", None)
        if start and self.board.cloud_backup_enabled():
            self.board.start_cloud_backup(quiet=False)
        self._update_cloud()
        return True

    def _open_cloud_dir(self) -> None:
        from . import cloud_backup
        d = cloud_backup.target_dir(self.storage)
        if d is not None and d.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _restore_from_cloud(self) -> None:
        from . import cloud_backup
        root = cloud_backup.browse_root(self.storage)
        path, _ = QFileDialog.getOpenFileName(self, "選擇要還原的 OneDrive 備份", str(root) if root else "",
                                              "PinBoard 備份 (pinboard-*.db);;所有檔案 (*)")
        if path:
            self._confirm_restore(path, _backup_label(Path(path)).splitlines()[0] + "（OneDrive）")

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
        self._confirm_restore(items[0].data(Qt.ItemDataRole.UserRole), items[0].text().splitlines()[0])

    def _confirm_restore(self, path, label: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, "還原備份",
                          f"用這份備份取代目前所有佈告欄的資料？\n\n{label}\n\n"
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
