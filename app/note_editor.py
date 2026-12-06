"""便利貼編輯對話框（深色樣式）。Ctrl+Enter 儲存、Esc 取消。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from datetime import datetime, timedelta

from PySide6.QtCore import QDateTime, QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QColor, QImageReader, QKeySequence, QPainter, QPen, QPixmap, QShortcut,
                           QTextCursor)
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QCompleter,
                               QDateTimeEdit,
                               QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from .md_editor import MarkdownEdit
from . import theme
from .clipboard import IMAGE_FILTER, is_image_file, is_url


CHECK_PREFIX = "- [ ] "


@dataclass
class EditorResult:
    title: str
    body: str
    color: str
    new_image: str | None = None
    tags: str = ""
    due_at: str | None = None
    repeat: str = ""


def default_due() -> datetime:
    """預設提醒時間：一小時後，取整到下一個半點。"""
    t = datetime.now() + timedelta(hours=1)
    t = t.replace(second=0, microsecond=0)
    return t + timedelta(minutes=(30 - t.minute % 30) % 30)


def pick_custom_color(parent, initial: str | None = None) -> str | None:
    """開啟顏色選擇器，回傳 #RRGGBB（取消則 None）。"""
    start = QColor(initial) if theme.is_custom_color(initial) else QColor("#4FB6C9")
    c = QColorDialog.getColor(start, parent, "自訂顏色")
    return c.name().upper() if c.isValid() else None


def add_custom_color_picker(dlg, layout, group, current: str) -> None:
    """在色票後面加上「自訂顏色」：目前是自訂色時多一個色點，另有＋按鈕開啟選色器。"""
    holder = {"dot": None}

    def ensure_dot(hexcode: str):
        dot = holder["dot"]
        if dot is None:
            dot = ColorDot(hexcode, dlg)
            group.addButton(dot)
            layout.insertWidget(layout.indexOf(plus), dot)
            holder["dot"] = dot
        dot.color_name = hexcode
        dot.setToolTip(theme.color_label(hexcode))
        dot.setChecked(True)
        dot.update()

    plus = QPushButton("＋", dlg)
    plus.setObjectName("chipButton")
    plus.setToolTip("自訂顏色…")
    plus.setFixedSize(28, 28)
    plus.setCursor(Qt.CursorShape.PointingHandCursor)
    layout.addWidget(plus)

    def choose():
        hexcode = pick_custom_color(dlg, holder["dot"].color_name if holder["dot"] else current)
        if hexcode:
            ensure_dot(hexcode)

    plus.clicked.connect(choose)
    if theme.is_custom_color(current):
        ensure_dot(current)


class ColorDot(QAbstractButton):
    def __init__(self, color_name: str, parent=None):
        super().__init__(parent)
        self.color_name = color_name
        self.setCheckable(True)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(theme.color_label(color_name))
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._hover = False

    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        self.update()

    def sizeHint(self):  # noqa: N802
        return QSize(28, 28)

    def paintEvent(self, e):  # noqa: N802
        c = theme.note_colors(self.color_name)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() / 2, self.height() / 2)
        if self.isChecked():
            p.setPen(QPen(QColor(theme.hx("#F1F2F5")), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(center, 12, 12)
        elif self._hover or self.hasFocus():
            p.setPen(QPen(QColor(theme.hx("#5C616B")), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(center, 12, 12)
        p.setPen(QPen(c["bd"], 1))
        p.setBrush(c["ac"])
        p.drawEllipse(center, 8, 8)


class NoteEditor(QDialog):
    def __init__(self, parent: QWidget | None, storage, note_type: str, note=None,
                 known_tags: list[str] | None = None):
        super().__init__(parent)
        self.storage = storage
        self.note_type = note_type
        self.note = note
        self._new_image: str | None = None
        self._result: EditorResult | None = None
        label = theme.TYPE_LABELS.get(note_type, "")
        heading = f"編輯{label}便利貼" if note else f"新增{label}便利貼"
        self.setWindowTitle(heading)
        self.setModal(True)
        self.setMinimumWidth(460)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(8)

        # 標題列
        head = QHBoxLayout()
        head.setSpacing(10)
        self.accent_dot = QLabel()
        self.accent_dot.setFixedSize(10, 10)
        head.addWidget(self.accent_dot)
        title_lbl = QLabel(heading)
        title_lbl.setObjectName("dialogTitle")
        head.addWidget(title_lbl)
        head.addStretch(1)
        root.addLayout(head)
        root.addSpacing(8)

        # 標題
        root.addWidget(self._field_label("標題"))
        self.title_edit = QLineEdit(note.title if note else "")
        root.addWidget(self.title_edit)

        self.body_edit: MarkdownEdit | None = None
        self.url_edit: QLineEdit | None = None
        if note_type == "text":
            root.addSpacing(4)
            root.addWidget(self._field_label("內文"))
            self.body_edit = MarkdownEdit(note.body if note else "", note.color if note else "yellow")
            self.body_edit.setMinimumHeight(170)
            self.body_edit.setTabChangesFocus(True)
            self.body_edit.installEventFilter(self)
            self.title_edit.setPlaceholderText("便利貼標題")
            self.body_edit.setPlaceholderText(
                "輸入內容…\n用上方按鈕或快捷鍵設定格式，也可以直接輸入 **粗體**、- [ ] 勾選項目、1. 編號等記號")
            root.addWidget(self._build_format_bar(storage, note))
            root.addWidget(self.body_edit)
            self.body_edit.cursorPositionChanged.connect(self._update_format_state)
            self.body_edit.selectionChanged.connect(self._update_format_state)
            self._update_format_state()
            sc = QShortcut(QKeySequence("Ctrl+L"), self)
            sc.activated.connect(self._toggle_check_lines)
            self._template_body = ""
            self._template_title = ""
        elif note_type == "link":
            self.title_edit.setPlaceholderText("留空則使用網域名稱")
            root.addSpacing(4)
            root.addWidget(self._field_label("網址"))
            self.url_edit = QLineEdit(note.body if note else "")
            self.url_edit.setPlaceholderText("https://")
            self.url_edit.textChanged.connect(lambda: self._set_error(""))
            root.addWidget(self.url_edit)
        elif note_type == "file":
            self.title_edit.setPlaceholderText("留空則使用檔名")
            root.addSpacing(4)
            root.addWidget(self._field_label("檔案位置（只記錄位置，不複製檔案）"))
            row = QHBoxLayout()
            row.setSpacing(8)
            self.url_edit = QLineEdit(note.body if note else "")
            self.url_edit.setPlaceholderText("C:\\資料夾\\檔案.pdf")
            self.url_edit.textChanged.connect(lambda: self._set_error(""))
            row.addWidget(self.url_edit, 1)
            pick = QPushButton("選擇…")
            pick.clicked.connect(self._choose_file)
            row.addWidget(pick)
            root.addLayout(row)
        elif note_type == "img":
            root.addSpacing(4)
            root.addWidget(self._field_label("圖片"))
            row = QHBoxLayout()
            row.setSpacing(12)
            self.preview = QLabel()
            self.preview.setObjectName("imagePreview")
            self.preview.setFixedSize(96, 64)
            self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(self.preview)
            self.image_name = QLabel()
            self.image_name.setObjectName("imageName")
            self.image_name.setWordWrap(True)
            row.addWidget(self.image_name, 1)
            change_btn = QPushButton("更換圖片…")
            change_btn.clicked.connect(self._choose_image)
            row.addWidget(change_btn)
            root.addLayout(row)
            path = storage.image_file(note.image_path) if note else None
            self._show_image(path, note.body if note else "")

        # 標籤
        root.addSpacing(6)
        root.addWidget(self._field_label("標籤"))
        self.tags_edit = QLineEdit(", ".join(note.tag_list()) if note else "")
        self.tags_edit.setPlaceholderText("以逗號分隔，例如：工作, 急件")
        if known_tags:
            comp = QCompleter(known_tags, self)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            self.tags_edit.setCompleter(comp)
        root.addWidget(self.tags_edit)

        # 提醒
        root.addSpacing(6)
        due_row = QHBoxLayout()
        due_row.setSpacing(10)
        self.due_check = QCheckBox("提醒")
        self.due_check.setObjectName("dueCheck")
        self.due_edit = QDateTimeEdit()
        self.due_edit.setCalendarPopup(True)
        self.due_edit.setDisplayFormat("yyyy/MM/dd  HH:mm")
        due = None
        if note is not None and getattr(note, "due_at", None):
            try:
                due = datetime.fromisoformat(note.due_at)
            except ValueError:
                due = None
        self.due_check.setChecked(due is not None)
        self.due_edit.setDateTime(QDateTime(due or default_due()))
        self.due_edit.setEnabled(due is not None)
        self.due_check.toggled.connect(self.due_edit.setEnabled)
        from .board_features import REPEAT_LABELS
        self.repeat_combo = QComboBox()
        for key, label in REPEAT_LABELS.items():
            self.repeat_combo.addItem(label, key)
        cur_rep = getattr(note, "repeat", "") if note is not None else ""
        self.repeat_combo.setCurrentIndex(max(0, self.repeat_combo.findData(cur_rep or "")))
        self.repeat_combo.setEnabled(due is not None)
        self.repeat_combo.setToolTip("時間到提醒後，自動排定下一次提醒")
        self.due_check.toggled.connect(self.repeat_combo.setEnabled)
        due_row.addWidget(self.due_check)
        due_row.addWidget(self.due_edit, 1)
        due_row.addWidget(self.repeat_combo)
        due_row.addStretch(1)
        root.addLayout(due_row)

        # 顏色
        root.addSpacing(6)
        root.addWidget(self._field_label("顏色"))
        colors = QHBoxLayout()
        colors.setSpacing(4)
        self.color_group = QButtonGroup(self)
        self.color_group.setExclusive(True)
        current = note.color if note else theme.DEFAULT_COLOR.get(note_type, "yellow")
        for name in theme.COLOR_ORDER:
            dot = ColorDot(name, self)
            dot.setChecked(name == current)
            self.color_group.addButton(dot)
            colors.addWidget(dot)
        add_custom_color_picker(self, colors, self.color_group, current)
        colors.addStretch(1)
        root.addLayout(colors)
        self.color_group.buttonToggled.connect(lambda *_: self._update_accent())

        self.error_label = QLabel()
        self.error_label.setObjectName("errorLabel")
        self.error_label.hide()
        root.addWidget(self.error_label)

        # 按鈕列
        root.addSpacing(10)
        buttons = QHBoxLayout()
        hint = QLabel("Ctrl+Enter 儲存　·　Esc 取消")
        hint.setObjectName("dialogHint")
        buttons.addWidget(hint)
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("儲存")
        save.setObjectName("primary")
        save.setDefault(note_type != "text")
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        root.addLayout(buttons)

        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(self._save)

        self._update_accent()
        focus = self.url_edit if (note_type in ("link", "file") and not note) else self.title_edit
        if note_type == "text" and note and note.title:
            focus = self.body_edit
        focus.setFocus()

    # ---------------------------------------------------------------- 輔助
    @staticmethod
    def _field_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("fieldLabel")
        return lbl

    def selected_color(self) -> str:
        btn = self.color_group.checkedButton()
        return btn.color_name if isinstance(btn, ColorDot) else "yellow"

    def _update_accent(self) -> None:
        ac = theme.note_colors(self.selected_color())["ac"].name()
        self.accent_dot.setStyleSheet(f"background:{ac}; border-radius:5px;")
        if self.body_edit is not None:
            self.body_edit.set_note_color(self.selected_color())

    def _set_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))
        if self.url_edit is not None:
            self.url_edit.setProperty("error", bool(text))
            self.url_edit.style().unpolish(self.url_edit)
            self.url_edit.style().polish(self.url_edit)

    def _show_image(self, path: Path | None, display_name: str) -> None:
        pm = QPixmap()
        if path and Path(path).is_file():
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            size = reader.size()
            dpr = self.devicePixelRatioF()
            box = QSize(round(94 * dpr), round(62 * dpr))
            if size.isValid():
                reader.setScaledSize(size.scaled(box, Qt.AspectRatioMode.KeepAspectRatio))
            img = reader.read()
            if not img.isNull():
                pm = QPixmap.fromImage(img)
                pm.setDevicePixelRatio(dpr)
        if pm.isNull():
            self.preview.setText("無圖片")
        else:
            self.preview.setPixmap(pm)
        self.image_name.setText(display_name or (Path(path).name if path else ""))

    def _choose_file(self) -> None:
        start = self.url_edit.text().strip()
        start_dir = str(Path(start).parent) if start else str(Path.home())
        file, _ = QFileDialog.getOpenFileName(self, "選擇檔案", start_dir, "所有檔案 (*)",
                                              options=QFileDialog.Option.DontUseNativeDialog)
        if file:
            self.url_edit.setText(str(Path(file)))

    def _choose_image(self) -> None:
        file, _ = QFileDialog.getOpenFileName(
            self, "選擇圖片", str(Path.home()), IMAGE_FILTER,
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        if file and is_image_file(file):
            self._new_image = file
            self._show_image(Path(file), Path(file).name)
            if not self.title_edit.text().strip():
                self.title_edit.setText(Path(file).stem)

    def _apply_template(self, t: dict) -> None:
        from .board_features import fill_template, template_values
        vals = template_values()
        title, body = fill_template(t.get("title", ""), vals), fill_template(t.get("body", ""), vals)
        cur = self.body_edit.toPlainText()
        if cur.strip() and cur != self._template_body:
            # 已經有自己輸入的內容：範本加在後面
            body = cur.rstrip("\n") + "\n\n" + body
        if not self.title_edit.text().strip() or self.title_edit.text() == self._template_title:
            self.title_edit.setText(title)
            self._template_title = title
        self.body_edit.setPlainText(body)
        self._template_body = body
        if t.get("tags") and not self.tags_edit.text().strip():
            self.tags_edit.setText(", ".join(x for x in t["tags"].split(",") if x))
        if t.get("color"):
            for btn in self.color_group.buttons():
                if isinstance(btn, ColorDot) and btn.color_name == t["color"]:
                    btn.setChecked(True)
        # 游標放到第一個空的勾選項目或第一個「：」後面
        doc = self.body_edit.document()
        target = len(body)
        for i, line in enumerate(body.split("\n")):
            if line == CHECK_PREFIX or line.endswith("："):
                target = doc.findBlockByNumber(i).position() + len(line)
                break
        cursor = self.body_edit.textCursor()
        cursor.setPosition(target)
        self.body_edit.setTextCursor(cursor)
        self.body_edit.setFocus()

    # ---------------------------------------------------------------- 格式工具列
    # (鍵, 顯示文字, 說明, 字型樣式)
    _INLINE_BTNS = [
        ("bold", "B", "粗體（Ctrl+B）", "bold"),
        ("italic", "I", "斜體（Ctrl+I）", "italic"),
        ("strike", "S", "刪除線（Ctrl+Shift+X）", "strike"),
        ("mark", "@fmt-mark", "螢光標記（Ctrl+Shift+H）", ""),
        ("code", "@fmt-code", "程式碼（選取多行時變成程式碼區塊）", ""),
        ("link", "@link", "連結（Ctrl+K）", ""),
    ]
    _LINE_BTNS = [
        ("check", "@fmt-check", "勾選項目（Ctrl+L）"),
        ("bullet", "@fmt-bullet", "項目符號"),
        ("number", "@fmt-number", "編號清單"),
        ("heading", "T", "標題"),
        ("quote", "@fmt-quote", "引用"),
    ]
    _MARKS = {"bold": "**", "italic": "*", "strike": "~~", "mark": "==", "code": "`"}

    def _build_format_bar(self, storage, note) -> QWidget:
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QFrame, QToolButton
        bar = QWidget()
        bar.setObjectName("fmtBar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(4, 3, 4, 3)
        lay.setSpacing(2)
        self._fmt_buttons: dict[str, QToolButton] = {}

        def make(key: str, text: str, tip: str, style: str = "") -> QToolButton:
            b = QToolButton()
            b.setObjectName("fmtButton")
            if text.startswith("@"):
                from . import icons
                b.setIcon(icons.icon(text[1:], theme.hx("#C3C7CF"), 16))
                b.setIconSize(QSize(16, 16))
            else:
                b.setText(text)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            f = QFont(b.font())
            f.setPixelSize(13)
            if style == "bold":
                f.setBold(True)
            elif style == "italic":
                f.setItalic(True)
                f.setFamily("Georgia")
            elif style == "strike":
                f.setStrikeOut(True)
            elif style == "head":
                f.setBold(True)
                f.setPixelSize(14)
            b.setFont(f)
            b.clicked.connect(lambda _=False, k=key: self._format_action(k))
            self._fmt_buttons[key] = b
            lay.addWidget(b)
            return b

        def sep():
            line = QFrame()
            line.setObjectName("fmtSep")
            line.setFixedSize(1, 18)
            lay.addSpacing(4)
            lay.addWidget(line)
            lay.addSpacing(4)

        for key, text, tip, style in self._INLINE_BTNS:
            make(key, text, tip, style)
        sep()
        for key, text, tip in self._LINE_BTNS:
            make(key, text, tip, "head" if key == "heading" else "")
        lay.addStretch(1)
        if not note:
            # 範本與右鍵「從範本新增」是同一份清單（右鍵便利貼「存成範本…」新增的也會出現）
            from .board_features import load_templates
            tpls = [t for t in load_templates(storage) if t.get("type", "text") == "text"]
            if tpls:
                tb = QPushButton("範本")
                tb.setObjectName("chipButton")
                tb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                tm = theme.dark_menu(tb)
                for t in tpls:
                    tm.addAction(t.get("name", "範本")).triggered.connect(
                        lambda _=False, t=t: self._apply_template(t))
                tb.setMenu(tm)
                lay.addWidget(tb)
        return bar

    def _format_action(self, key: str) -> None:
        if key in self._MARKS:
            c = self.body_edit.textCursor()
            if key == "code" and c.hasSelection() and "\u2029" in c.selectedText():
                self._toggle_code_block()
            else:
                self._wrap_selection(self._MARKS[key])
        elif key == "link":
            self._insert_link()
        elif key == "check":
            self._toggle_check_lines()
        else:
            self._toggle_line_kind(key)
        self.body_edit.setFocus()
        self._update_format_state()

    def _inline_kinds_at(self) -> set[str]:
        """游標（或選取範圍）所在的行內格式。"""
        from .note_widget import INLINE_RE
        c = self.body_edit.textCursor()
        block = c.block()
        base = block.position()
        a = c.selectionStart() - base
        b = c.selectionEnd() - base
        if c.hasSelection() and self.body_edit.document().findBlock(c.selectionEnd()) != block:
            return set()
        kinds: set[str] = set()
        names = {1: "code", 2: "bold", 3: "strike", 4: "link", 5: "italic", 7: "mark"}
        for m in INLINE_RE.finditer(block.text()):
            if m.start() <= a and b <= m.end() and (m.start() < a or c.hasSelection()) \
                    and (b < m.end() or c.hasSelection()):
                for g, name in names.items():
                    if m.group(g):
                        kinds.add(name)
        return kinds

    def _line_kind(self, text: str) -> str | None:
        from .note_widget import BULLET_RE, CHECK_RE, HEADING_RE, NUM_RE, QUOTE_RE
        if CHECK_RE.match(text):
            return "check"
        if NUM_RE.match(text):
            return "number"
        if BULLET_RE.match(text):
            return "bullet"
        if HEADING_RE.match(text):
            return "heading"
        if QUOTE_RE.match(text):
            return "quote"
        return None

    def _update_format_state(self) -> None:
        if self.body_edit is None or not hasattr(self, "_fmt_buttons"):
            return
        inline = self._inline_kinds_at()
        line = self._line_kind(self.body_edit.textCursor().block().text())
        for key, b in self._fmt_buttons.items():
            b.setChecked(key in inline or key == line)

    @staticmethod
    def _strip_line_marker(text: str) -> tuple[str, str]:
        """拆成 (縮排, 去掉清單／標題／引用記號後的內容)。"""
        from .note_widget import BULLET_RE, CHECK_RE, HEADING_RE, NUM_RE, QUOTE_RE
        if (m := CHECK_RE.match(text)):
            return m.group(1), m.group(3)
        if (m := NUM_RE.match(text)):
            return m.group(1), m.group(3)
        if (m := BULLET_RE.match(text)):
            return m.group(1), m.group(2)
        if (m := HEADING_RE.match(text)):
            return "", m.group(2)
        if (m := QUOTE_RE.match(text)):
            return "", m.group(1)
        lead = text[:len(text) - len(text.lstrip())]
        return lead, text.lstrip()

    def _selected_blocks(self):
        c = self.body_edit.textCursor()
        doc = self.body_edit.document()
        first = doc.findBlock(c.selectionStart())
        last = doc.findBlock(c.selectionEnd())
        if c.hasSelection() and last != first and c.selectionEnd() == last.position():
            last = last.previous()          # 選到下一行開頭不算那一行
        blocks = [first]
        while blocks[-1] != last and blocks[-1].next().isValid():
            blocks.append(blocks[-1].next())
        return blocks

    def _toggle_line_kind(self, kind: str) -> None:
        """把目前這行（或選取的多行）變成項目符號／編號／標題／引用；全部已是這種時取消。
        原本是其他清單種類的行直接換掉記號。"""
        ed = self.body_edit
        blocks = self._selected_blocks()
        multi = len(blocks) > 1
        targets = [b for b in blocks if b.text().strip() or not multi]
        if not targets:
            return
        remove = all(self._line_kind(b.text()) == kind for b in targets)
        num = 1
        c = ed.textCursor()
        c.beginEditBlock()
        for b in targets:
            text = b.text()
            lead, rest = self._strip_line_marker(text)
            if remove:
                new = lead + rest
            elif kind == "check" and self._line_kind(text) == "check":
                continue                    # 已經是勾選項目：保留勾選狀態
            elif kind == "check":
                new = f"{lead}{CHECK_PREFIX}{rest}"
            elif kind == "bullet":
                new = f"{lead}- {rest}"
            elif kind == "number":
                new = f"{lead}{num}. {rest}"
                num += 1
            elif kind == "heading":
                new = f"## {rest}"
            else:
                new = f"> {rest}"
            ec = QTextCursor(b)
            ec.setPosition(b.position() + len(text), QTextCursor.MoveMode.KeepAnchor)
            ec.insertText(new)
        c.endEditBlock()
        if multi:
            sel = QTextCursor(ed.document())
            sel.setPosition(blocks[0].position())
            sel.setPosition(blocks[-1].position() + len(blocks[-1].text()), QTextCursor.MoveMode.KeepAnchor)
            ed.setTextCursor(sel)
        else:
            c = ed.textCursor()
            c.setPosition(blocks[0].position() + len(blocks[0].text()))
            ed.setTextCursor(c)

    def _toggle_code_block(self) -> None:
        """選取多行時用 ``` 包成程式碼區塊；已經包住就拿掉。"""
        ed = self.body_edit
        blocks = self._selected_blocks()
        first, last = blocks[0], blocks[-1]
        prev, nxt = first.previous(), last.next()
        c = QTextCursor(ed.document())
        c.beginEditBlock()
        if prev.isValid() and nxt.isValid() and prev.text().strip().startswith("```") \
                and nxt.text().strip() == "```":
            c.setPosition(last.position() + len(last.text()))
            c.setPosition(nxt.position() + len(nxt.text()), QTextCursor.MoveMode.KeepAnchor)
            c.removeSelectedText()
            c.setPosition(prev.position())
            c.setPosition(first.position(), QTextCursor.MoveMode.KeepAnchor)
            c.removeSelectedText()
        else:
            c.setPosition(last.position() + len(last.text()))
            c.insertText("\n```")
            c.setPosition(first.position())
            c.insertText("```\n")
        c.endEditBlock()

    def _toggle_check_lines(self) -> None:
        if self.body_edit is None:
            return
        self._toggle_line_kind("check")
        self.body_edit.setFocus()
        self._update_format_state()

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.body_edit and event.type() == QEvent.Type.KeyPress:
            key, mods = event.key(), event.modifiers()
            ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if ctrl:
                    self._save()
                    return True
                if not shift:
                    if self._continue_list():
                        return True
            elif ctrl and not mods & Qt.KeyboardModifier.AltModifier:
                if key == Qt.Key.Key_B and not shift:
                    self._wrap_selection("**")
                    self._update_format_state()
                    return True
                if key == Qt.Key.Key_I and not shift:
                    self._wrap_selection("*")
                    self._update_format_state()
                    return True
                if key == Qt.Key.Key_H and shift:
                    self._wrap_selection("==")
                    self._update_format_state()
                    return True
                if key == Qt.Key.Key_X and shift:
                    self._wrap_selection("~~")
                    self._update_format_state()
                    return True
                if key == Qt.Key.Key_K and not shift:
                    self._insert_link()
                    return True
            elif key == Qt.Key.Key_Backtab or (key == Qt.Key.Key_Tab and shift):
                if self._indent_lines(-1):
                    return True
            elif key == Qt.Key.Key_Tab and not ctrl:
                if self._indent_lines(1):
                    return True
        return super().eventFilter(obj, event)

    # ---------------------------------------------------------------- 編輯快捷鍵
    def _wrap_selection(self, mark: str) -> None:
        """用 mark 包住選取文字；已經包住就拿掉。沒選取時插入一對 mark，游標放中間。"""
        ed = self.body_edit
        c = ed.textCursor()
        doc = ed.document()
        n = len(mark)
        if not c.hasSelection() and self._unwrap_at_cursor(mark):
            return
        c.beginEditBlock()
        if c.hasSelection():
            a, b = c.selectionStart(), c.selectionEnd()
            sel = c.selectedText()
            outer = QTextCursor(doc)
            outer.setPosition(max(0, a - n))
            outer.setPosition(min(doc.characterCount() - 1, b + n), QTextCursor.MoveMode.KeepAnchor)
            around = outer.selectedText()

            def wrapped(t: str) -> bool:
                # 斜體 * 不要誤判成粗體 ** 的一半
                if len(t) <= 2 * n or not (t.startswith(mark) and t.endswith(mark)):
                    return False
                return mark != "*" or not (t.startswith("**") or t.endswith("**"))

            if wrapped(sel):
                c.insertText(sel[n:-n])
                c.setPosition(a)
                c.setPosition(a + len(sel) - 2 * n, QTextCursor.MoveMode.KeepAnchor)
            elif a >= n and len(around) == len(sel) + 2 * n and wrapped(around):
                outer.insertText(sel)
                c.setPosition(a - n)
                c.setPosition(a - n + len(sel), QTextCursor.MoveMode.KeepAnchor)
            else:
                c.insertText(mark + sel + mark)
                c.setPosition(a + n)
                c.setPosition(a + n + len(sel), QTextCursor.MoveMode.KeepAnchor)
        else:
            c.insertText(mark + mark)
            c.setPosition(c.position() - n)
        c.endEditBlock()
        ed.setTextCursor(c)

    def _unwrap_at_cursor(self, mark: str) -> bool:
        """沒有選取、游標在這種格式的文字裡時（像 Word）拿掉這段的格式。"""
        from .note_widget import INLINE_RE
        group = {"`": 1, "**": 2, "~~": 3, "*": 5, "==": 7}.get(mark)
        if group is None:
            return False
        ed = self.body_edit
        c = ed.textCursor()
        block = c.block()
        col = c.position() - block.position()
        for m in INLINE_RE.finditer(block.text()):
            if m.start() < col < m.end() and m.group(group):
                n = 1 if group in (1, 5) else 2
                tok = m.group(0)
                base = block.position()
                ec = QTextCursor(ed.document())
                ec.beginEditBlock()
                ec.setPosition(base + m.start())
                ec.setPosition(base + m.end(), QTextCursor.MoveMode.KeepAnchor)
                ec.insertText(tok[n:-n])
                ec.endEditBlock()
                c.setPosition(base + max(m.start(), min(col - n, m.end() - 2 * n)))
                ed.setTextCursor(c)
                return True
        return False

    def _insert_link(self) -> None:
        """Ctrl+K：選取文字變成 [文字]()，選取網址變成 [](網址)，游標放在要填的地方。"""
        ed = self.body_edit
        c = ed.textCursor()
        sel = c.selectedText() if c.hasSelection() else ""
        c.beginEditBlock()
        start = c.selectionStart()
        if sel and is_url(sel.strip()):
            c.insertText(f"[]({sel.strip()})")
            c.setPosition(start + 1)
        elif sel:
            c.insertText(f"[{sel}]()")
            c.setPosition(start + len(sel) + 3)
        else:
            c.insertText("[]()")
            c.setPosition(start + 1)
        c.endEditBlock()
        ed.setTextCursor(c)

    def _indent_lines(self, direction: int) -> bool:
        """Tab／Shift+Tab：選取多行或游標在清單行時縮排／取消縮排（兩個空白）。
        其他情況交回預設（Tab 切換到下一個欄位）。"""
        from .note_widget import BULLET_RE, CHECK_RE, NUM_RE
        ed = self.body_edit
        c = ed.textCursor()
        doc = ed.document()
        first = doc.findBlock(c.selectionStart())
        last = doc.findBlock(c.selectionEnd())
        if c.hasSelection() and last != first and c.selectionEnd() == last.position():
            last = last.previous()          # 選到下一行開頭不算那一行
        multi = first != last
        if not multi:
            t = first.text()
            if not (CHECK_RE.match(t) or BULLET_RE.match(t) or NUM_RE.match(t)):
                return False
        c.beginEditBlock()
        b = first
        while b.isValid():
            t = b.text()
            ec = QTextCursor(b)
            if direction > 0:
                if t.strip() or not multi:
                    ec.insertText("  ")
            else:
                k = 0
                while k < min(2, len(t)) and t[k] == " ":
                    k += 1
                if k == 0 and t.startswith("\t"):
                    k = 1
                if k:
                    ec.setPosition(b.position() + k, QTextCursor.MoveMode.KeepAnchor)
                    ec.removeSelectedText()
            if b == last:
                break
            b = b.next()
        c.endEditBlock()
        if multi:
            sel = QTextCursor(doc)
            sel.setPosition(first.position())
            sel.setPosition(last.position() + len(last.text()), QTextCursor.MoveMode.KeepAnchor)
            ed.setTextCursor(sel)
        return True

    def _continue_list(self) -> bool:
        """在勾選項目、項目符號、編號行按 Enter：自動接著下一項（編號 +1）；空的項目按 Enter 則結束清單。"""
        from .note_widget import BULLET_RE, CHECK_RE, NUM_RE
        cursor = self.body_edit.textCursor()
        if cursor.hasSelection():
            return False
        block = cursor.block()
        text = block.text()
        if (m := CHECK_RE.match(text)):
            lead, rest, nxt = m.group(1), m.group(3), m.group(1) + CHECK_PREFIX
        elif (m := NUM_RE.match(text)):
            sep = text[m.end(2)]
            lead, rest = m.group(1), m.group(3)
            nxt = f"{lead}{int(m.group(2)) + 1}{sep} "
        elif (m := BULLET_RE.match(text)):
            lead, rest = m.group(1), m.group(2)
            marker = text[len(lead)]
            nxt = f"{lead}{marker} "
        else:
            return False
        if not rest.strip():
            c = self.body_edit.textCursor()
            c.setPosition(block.position())
            c.setPosition(block.position() + len(text), QTextCursor.MoveMode.KeepAnchor)
            c.insertText(lead)
            return True
        if cursor.position() - block.position() < len(text) - len(rest):
            return False                    # 游標在項目符號前面：照常換行
        cursor.insertText("\n" + nxt)
        self.body_edit.setTextCursor(cursor)
        return True

    # ---------------------------------------------------------------- 儲存
    def _save(self) -> None:
        title = self.title_edit.text().strip()
        body = ""
        if self.body_edit is not None:
            body = self.body_edit.toPlainText().rstrip()
        elif self.url_edit is not None and self.note_type == "file":
            body = self.url_edit.text().strip().strip('"')
            if not body:
                self._set_error("請輸入或選擇檔案")
                self.url_edit.setFocus()
                return
            body = str(Path(body))
            if not Path(body).exists():
                self._set_error("找不到這個檔案或資料夾")
                self.url_edit.setFocus()
                return
        elif self.url_edit is not None:
            body = self.url_edit.text().strip()
            if not body:
                self._set_error("請輸入網址")
                self.url_edit.setFocus()
                return
            if " " in body or "." not in body:
                self._set_error("網址格式不正確")
                self.url_edit.setFocus()
                return
            if not is_url(body) and "://" not in body:
                body = "https://" + body
        from .storage import parse_tags
        due_at = None
        if self.due_check.isChecked():
            due_at = self.due_edit.dateTime().toPython().replace(second=0, microsecond=0).isoformat(
                timespec="seconds")
        self._result = EditorResult(title, body, self.selected_color(), self._new_image,
                                    parse_tags(self.tags_edit.text()), due_at,
                                    (self.repeat_combo.currentData() or "") if due_at else "")
        self.accept()

    def result_values(self) -> EditorResult:
        assert self._result is not None
        return self._result


class GroupEditor(QDialog):
    """群組名稱與顏色。"""

    def __init__(self, parent: QWidget | None, name: str = "", color: str = "yellow", new: bool = True):
        super().__init__(parent)
        heading = "新增群組" if new else "編輯群組"
        self.setWindowTitle(heading)
        self.setModal(True)
        self.setMinimumWidth(400)
        self._result: tuple[str, str] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(8)
        title_lbl = QLabel(heading)
        title_lbl.setObjectName("dialogTitle")
        root.addWidget(title_lbl)
        root.addSpacing(8)

        lbl = QLabel("名稱")
        lbl.setObjectName("fieldLabel")
        root.addWidget(lbl)
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText("例如：專案資料、參考圖片…")
        root.addWidget(self.name_edit)

        root.addSpacing(6)
        lbl2 = QLabel("顏色")
        lbl2.setObjectName("fieldLabel")
        root.addWidget(lbl2)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.color_group = QButtonGroup(self)
        for cname in theme.COLOR_ORDER:
            dot = ColorDot(cname, self)
            dot.setChecked(cname == color)
            self.color_group.addButton(dot)
            row.addWidget(dot)
        add_custom_color_picker(self, row, self.color_group, color)
        row.addStretch(1)
        root.addLayout(row)

        root.addSpacing(10)
        buttons = QHBoxLayout()
        hint = QLabel("Enter 儲存　·　Esc 取消")
        hint.setObjectName("dialogHint")
        buttons.addWidget(hint)
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("儲存")
        save.setObjectName("primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        root.addLayout(buttons)
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _save(self) -> None:
        btn = self.color_group.checkedButton()
        color = btn.color_name if isinstance(btn, ColorDot) else "yellow"
        self._result = (self.name_edit.text().strip() or "未命名群組", color)
        self.accept()

    def result_values(self) -> tuple[str, str]:
        assert self._result is not None
        return self._result
