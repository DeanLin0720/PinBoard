"""SQLite 存取：便利貼 CRUD、軟刪除與復原、設定值、圖片檔管理。"""
from __future__ import annotations

import json
import platform
import shutil
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from . import sync_schema

NOTE_TYPES = ("text", "img", "link", "file", "section")

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    type        TEXT NOT NULL CHECK(type IN ('text','img','link','file','section')),
    color       TEXT NOT NULL DEFAULT 'yellow',
    title       TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    image_path  TEXT,
    x           REAL NOT NULL DEFAULT 0,
    y           REAL NOT NULL DEFAULT 0,
    width       REAL NOT NULL DEFAULT 240,
    z           INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    deleted     INTEGER NOT NULL DEFAULT 0,
    hide_preview INTEGER NOT NULL DEFAULT 0,  -- 預覽（圖片／網址／檔案／完成的清單）是否收起
    tags        TEXT NOT NULL DEFAULT '',      -- 標籤，以逗號分隔
    pinned      INTEGER NOT NULL DEFAULT 0,    -- 釘選：固定位置、不被自動排列移動
    due_at      TEXT,                          -- 提醒時間（ISO），NULL 表示沒有
    reminded    INTEGER NOT NULL DEFAULT 0,    -- 是否已提醒過
    board_id    INTEGER NOT NULL DEFAULT 1,    -- 所屬佈告欄
    archived    INTEGER NOT NULL DEFAULT 0,    -- 封存（不顯示在面板，也不會被自動清除）
    repeat      TEXT NOT NULL DEFAULT '',      -- 重複提醒：'' / daily / weekdays / weekly / monthly
    ocr_text    TEXT NOT NULL DEFAULT '',      -- 圖片文字辨識結果（供搜尋）
    unfold      INTEGER NOT NULL DEFAULT 0     -- 長文字：1 = 展開全文（預設只顯示前面一段）
);

CREATE TABLE IF NOT EXISTS groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL DEFAULT 'custom',  -- 目前只使用 custom（保留欄位供日後擴充）
    name        TEXT NOT NULL DEFAULT '',
    color       TEXT NOT NULL DEFAULT 'yellow',
    x           REAL NOT NULL DEFAULT 0,
    y           REAL NOT NULL DEFAULT 0,
    width       REAL NOT NULL DEFAULT 520,
    height      REAL NOT NULL DEFAULT 360,
    z           INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    deleted     INTEGER NOT NULL DEFAULT 0,
    collapsed   INTEGER NOT NULL DEFAULT 0,  -- 群組是否收合
    board_id    INTEGER NOT NULL DEFAULT 1,  -- 所屬佈告欄
    parent_id   INTEGER,                     -- 子群組：所屬的上層群組（只有一層）
    hidden_ids  TEXT NOT NULL DEFAULT '',    -- 收合時藏起來的便利貼 id（逗號分隔）
    archived    INTEGER NOT NULL DEFAULT 0,  -- 封存：一起封存的最上層群組 id（0 = 沒有封存）
    archived_ids TEXT NOT NULL DEFAULT ''    -- 跟著這個群組一起封存的便利貼 id（逗號分隔）
);

CREATE TABLE IF NOT EXISTS boards (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL DEFAULT '',
    sort        INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    src         INTEGER NOT NULL,
    dst         INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    src_kind    TEXT NOT NULL DEFAULT 'n',   -- n = 便利貼、g = 群組
    dst_kind    TEXT NOT NULL DEFAULT 'n',
    route       TEXT NOT NULL DEFAULT ''     -- 使用者拖曳調整過的路線（JSON）；空的 = 自動繞行
);

CREATE TABLE IF NOT EXISTS note_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id     INTEGER NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    color       TEXT NOT NULL DEFAULT '',
    tags        TEXT NOT NULL DEFAULT '',
    saved_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clip_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,              -- text / link / img / files
    text        TEXT NOT NULL DEFAULT '',
    image_name  TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

_UPDATABLE = {"type", "color", "title", "body", "image_path", "x", "y", "width", "z", "hide_preview",
              "tags", "pinned", "due_at", "reminded", "board_id", "archived", "repeat", "ocr_text",
              "unfold"}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class Note:
    id: int
    type: str
    color: str
    title: str
    body: str
    image_path: str | None
    x: float
    y: float
    width: float
    z: int
    created_at: str
    updated_at: str
    deleted: int = 0
    hide_preview: int = 0
    tags: str = ""
    pinned: int = 0
    due_at: str | None = None
    reminded: int = 0
    board_id: int = 1
    archived: int = 0
    repeat: str = ""
    ocr_text: str = ""
    unfold: int = 0
    uid: str = ""       # 全域 id（同步用）
    ver: str = ""       # 混合邏輯時鐘（同步用）

    def tag_list(self) -> list[str]:
        return [t for t in (s.strip() for s in self.tags.split(",")) if t]


@dataclass
class Group:
    id: int
    kind: str
    name: str
    color: str
    x: float
    y: float
    width: float
    height: float
    z: int
    created_at: str
    updated_at: str
    deleted: int = 0
    collapsed: int = 0
    board_id: int = 1
    parent_id: int | None = None
    hidden_ids: str = ""
    archived: int = 0
    archived_ids: str = ""
    uid: str = ""
    ver: str = ""


@dataclass
class BoardInfo:
    id: int
    name: str
    sort: int
    created_at: str
    uid: str = ""
    ver: str = ""


_GROUP_UPDATABLE = {"kind", "name", "color", "x", "y", "width", "height", "z", "collapsed", "board_id", "parent_id", "hidden_ids"}


def parse_tags(text: str) -> str:
    """「工作, #急件 ,個人」→「工作,急件,個人」（去掉 #、空白與重複）。"""
    seen = []
    for raw in text.replace("，", ",").replace("#", ",").split(","):
        t = raw.strip()
        if t and t not in seen:
            seen.append(t)
    return ",".join(seen)


def default_data_dir() -> Path:
    from PySide6.QtCore import QStandardPaths
    loc = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    return Path(loc) if loc else Path.home() / ".pinboard"


class Storage:
    def __init__(self, data_dir: Path | str | None = None):
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.images_dir = self.data_dir / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "pinboard.db"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        # WAL：每次存檔不必整個寫回磁碟（拖曳、放開時快很多）；停電最多少掉最後幾筆，不會損壞資料檔。
        # 正常關閉時會併回 pinboard.db；不支援 WAL 的磁碟（例如部分網路磁碟）維持原本的模式。
        try:
            if self.conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() == "wal":
                self.conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.DatabaseError:
            pass
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()
        if not self.all_boards():
            self.conn.execute("INSERT INTO boards (id, name, sort, created_at) VALUES (1, '佈告欄', 0, ?)",
                              (now_iso(),))
            self.conn.commit()
        cur = self.get_setting("current_board", 1)
        ids = [b.id for b in self.all_boards()]
        self.board_id = cur if cur in ids else ids[0]

    def _migrate(self) -> None:
        """舊版資料庫補上新欄位。"""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(groups)")}
        if "collapsed" not in cols:
            self.conn.execute("ALTER TABLE groups ADD COLUMN collapsed INTEGER NOT NULL DEFAULT 0")
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(notes)")}
        for name, decl in (("hide_preview", "INTEGER NOT NULL DEFAULT 0"),
                           ("tags", "TEXT NOT NULL DEFAULT ''"),
                           ("pinned", "INTEGER NOT NULL DEFAULT 0"),
                           ("due_at", "TEXT"),
                           ("reminded", "INTEGER NOT NULL DEFAULT 0"),
                           ("board_id", "INTEGER NOT NULL DEFAULT 1"),
                           ("archived", "INTEGER NOT NULL DEFAULT 0"),
                           ("repeat", "TEXT NOT NULL DEFAULT ''"),
                           ("ocr_text", "TEXT NOT NULL DEFAULT ''"),
                           ("unfold", "INTEGER NOT NULL DEFAULT 0")):
            if name not in cols:
                self.conn.execute(f"ALTER TABLE notes ADD COLUMN {name} {decl}")
        # 舊版 notes 表的 CHECK 不含新的便利貼類型（'file'、'section'）：重建資料表。
        # 先補齊欄位再重建，並複製「所有」欄位，保留 id 與全部資料；重建前先自動備份一份。
        backed_up = False

        def backup_once():
            nonlocal backed_up
            if backed_up:
                return
            backed_up = True
            self.conn.commit()
            try:
                self.backup(tag="-before-upgrade")
            except Exception:  # noqa: BLE001 - 備份失敗不阻擋升級（資料表重建本身在交易內）
                pass

        row = self.conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='notes'").fetchone()
        if row and "'section'" not in row[0]:
            backup_once()
            create = SCHEMA.split("CREATE TABLE IF NOT EXISTS groups")[0]
            names = ", ".join(r[1] for r in self.conn.execute("PRAGMA table_info(notes)"))
            self.conn.executescript(
                "BEGIN;"
                "ALTER TABLE notes RENAME TO notes_old;"
                + create +
                f"INSERT INTO notes ({names}) SELECT {names} FROM notes_old;"
                "DROP TABLE notes_old;"
                "COMMIT;")
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(groups)")}
        if "board_id" not in cols:
            self.conn.execute("ALTER TABLE groups ADD COLUMN board_id INTEGER NOT NULL DEFAULT 1")
        if "parent_id" not in cols:
            # v1.1.0 以前：載入時會把分區標題轉成子群組，先留一份升級前的備份
            backup_once()
            self.conn.execute("ALTER TABLE groups ADD COLUMN parent_id INTEGER")
        if "hidden_ids" not in cols:
            self.conn.execute("ALTER TABLE groups ADD COLUMN hidden_ids TEXT NOT NULL DEFAULT ''")
        if "archived" not in cols:
            self.conn.execute("ALTER TABLE groups ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        if "archived_ids" not in cols:
            self.conn.execute("ALTER TABLE groups ADD COLUMN archived_ids TEXT NOT NULL DEFAULT ''")
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(links)")}
        for name in ("src_kind", "dst_kind"):
            if name not in cols:
                self.conn.execute(f"ALTER TABLE links ADD COLUMN {name} TEXT NOT NULL DEFAULT 'n'")
        if "route" not in cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN route TEXT NOT NULL DEFAULT ''")
        # 同步用的全域 id、混合邏輯時鐘與刪除紀錄（見 sync_schema.py）；第一次加上時先備份
        if "uid" not in {r[1] for r in self.conn.execute("PRAGMA table_info(notes)")}:
            backup_once()
        sync_schema.upgrade(self.conn, "win:" + platform.node())

    def close(self) -> None:
        try:
            self.conn.commit()
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # 全部併回 pinboard.db，資料夾可直接複製
        except sqlite3.Error:
            pass
        self.conn.close()

    # ------------------------------------------------------------ notes
    @staticmethod
    def _to_note(row: sqlite3.Row) -> Note:
        return Note(**dict(row))

    def all_notes(self) -> list[Note]:
        rows = self.conn.execute(
            "SELECT * FROM notes WHERE deleted = 0 AND archived = 0 AND board_id = ? ORDER BY z, id",
            (self.board_id,)).fetchall()
        return [self._to_note(r) for r in rows]

    def archived_notes(self) -> list[Note]:
        """目前佈告欄單獨封存的便利貼（最近封存的在前；跟著群組封存的不算）。"""
        rows = self.conn.execute(
            "SELECT * FROM notes WHERE deleted = 0 AND archived = 1 AND board_id = ?"
            " ORDER BY updated_at DESC, id DESC", (self.board_id,)).fetchall()
        grouped = {i for g in self.archived_groups() for i in self.archived_members(g)}
        return [self._to_note(r) for r in rows if r["id"] not in grouped]

    def set_archived(self, ids: Iterable[int], archived: bool) -> None:
        ts = now_iso()
        self.conn.executemany("UPDATE notes SET archived = ?, updated_at = ? WHERE id = ?",
                              [(1 if archived else 0, ts, i) for i in ids])
        self.conn.commit()

    def deleted_notes(self) -> list[Note]:
        """目前佈告欄的垃圾桶（最近刪除的在前）。"""
        rows = self.conn.execute(
            "SELECT * FROM notes WHERE deleted = 1 AND board_id = ? ORDER BY updated_at DESC, id DESC",
            (self.board_id,)).fetchall()
        return [self._to_note(r) for r in rows]

    def delete_forever(self, ids: Iterable[int]) -> None:
        """永久刪除（垃圾桶內），連同不再被使用的圖片檔。"""
        ids = list(ids)
        rows = self.conn.execute(
            f"SELECT image_path FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall() if ids else []
        self.conn.executemany("DELETE FROM notes WHERE id = ? AND deleted = 1", [(i,) for i in ids])
        self.conn.execute("DELETE FROM note_history WHERE note_id NOT IN (SELECT id FROM notes)")
        self.conn.commit()
        for r in rows:
            if r["image_path"]:
                self.remove_image_if_unused(r["image_path"])

    def due_notes(self, until_iso: str) -> list[Note]:
        """所有佈告欄中提醒時間已到、還沒提醒過的便利貼。"""
        rows = self.conn.execute(
            "SELECT * FROM notes WHERE deleted = 0 AND archived = 0 AND reminded = 0"
            " AND due_at IS NOT NULL AND due_at <= ?",
            (until_iso,)).fetchall()
        return [self._to_note(r) for r in rows]

    def get_note(self, note_id: int) -> Note | None:
        row = self.conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return self._to_note(row) if row else None

    def count_all(self, include_deleted: bool = True) -> int:
        sql = "SELECT COUNT(*) FROM notes" + ("" if include_deleted else " WHERE deleted = 0")
        return self.conn.execute(sql).fetchone()[0]

    def max_z(self) -> int:
        v = self.conn.execute("SELECT MAX(z) FROM notes WHERE deleted = 0 AND board_id = ?",
                              (self.board_id,)).fetchone()[0]
        return int(v) if v is not None else 0

    def add_note(self, type: str, title: str = "", body: str = "", color: str = "yellow",
                 image_path: str | None = None, x: float = 0.0, y: float = 0.0,
                 width: float = 240.0, z: int | None = None, commit: bool = True) -> Note:
        if type not in NOTE_TYPES:
            raise ValueError(f"未知的便利貼類型：{type}")
        if z is None:
            z = self.max_z() + 1
        ts = now_iso()
        cur = self.conn.execute(
            "INSERT INTO notes (type, color, title, body, image_path, x, y, width, z, created_at, updated_at,"
            " board_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (type, color, title, body, image_path, max(0.0, x), max(0.0, y), width, z, ts, ts, self.board_id),
        )
        if commit:
            self.conn.commit()
        return self.get_note(cur.lastrowid)  # type: ignore[return-value]

    def update_note(self, note_id: int, commit: bool = True, **fields: Any) -> None:
        cols = [k for k in fields if k in _UPDATABLE]
        if not cols:
            return
        sets = ", ".join(f"{c} = ?" for c in cols) + ", updated_at = ?"
        values = [fields[c] for c in cols] + [now_iso(), note_id]
        self.conn.execute(f"UPDATE notes SET {sets} WHERE id = ?", values)
        if commit:
            self.conn.commit()

    def update_positions(self, items: Iterable[tuple[int, float, float]]) -> None:
        ts = now_iso()
        self.conn.executemany(
            "UPDATE notes SET x = ?, y = ?, updated_at = ? WHERE id = ?",
            [(max(0.0, x), max(0.0, y), ts, nid) for nid, x, y in items],
        )
        self.conn.commit()

    def set_z(self, note_id: int, z: int) -> None:
        self.conn.execute("UPDATE notes SET z = ? WHERE id = ?", (z, note_id))
        self.conn.commit()

    def soft_delete(self, ids: Iterable[int]) -> None:
        ts = now_iso()
        self.conn.executemany("UPDATE notes SET deleted = 1, updated_at = ? WHERE id = ?",
                              [(ts, i) for i in ids])
        self.conn.commit()

    def restore(self, ids: Iterable[int]) -> None:
        ts = now_iso()
        self.conn.executemany("UPDATE notes SET deleted = 0, updated_at = ? WHERE id = ?",
                              [(ts, i) for i in ids])
        self.conn.commit()

    def purge_deleted(self, days: int = 7) -> int:
        """清除 deleted = 1 且超過 days 天的資料，連同不再被使用的圖片檔。"""
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        self.conn.execute("DELETE FROM groups WHERE deleted = 1 AND updated_at < ?", (cutoff,))
        self._clean_links()
        self.conn.commit()
        rows = self.conn.execute(
            "SELECT id, image_path FROM notes WHERE deleted = 1 AND updated_at < ?", (cutoff,)
        ).fetchall()
        if not rows:
            return 0
        self.conn.executemany("DELETE FROM notes WHERE id = ?", [(r["id"],) for r in rows])
        self._clean_links()
        self.conn.execute("DELETE FROM note_history WHERE note_id NOT IN (SELECT id FROM notes)")
        self.conn.commit()
        for r in rows:
            if r["image_path"]:
                self.remove_image_if_unused(r["image_path"])
        return len(rows)

    def drop_hidden_sections(self) -> None:
        """v1.1.0 的分區標題已改成子群組：垃圾桶與封存裡的舊分區標題直接清掉。"""
        self.conn.execute("DELETE FROM notes WHERE type = 'section' AND (deleted = 1 OR archived = 1)")
        self.conn.commit()

    def drop_note(self, note_id: int) -> None:
        """直接刪除一筆便利貼（轉換舊分區標題用，不進垃圾桶）。"""
        self.conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        self.conn.execute("DELETE FROM links WHERE (src_kind = 'n' AND src = ?) OR (dst_kind = 'n' AND dst = ?)",
                          (note_id, note_id))
        self.conn.execute("DELETE FROM note_history WHERE note_id = ?", (note_id,))
        self.conn.commit()

    # ------------------------------------------------------------ groups
    def all_groups(self) -> list[Group]:
        rows = self.conn.execute("SELECT * FROM groups WHERE deleted = 0 AND archived = 0 AND board_id = ?"
                                 " ORDER BY z, id", (self.board_id,)).fetchall()
        return [Group(**dict(r)) for r in rows]

    def archived_groups(self) -> list[Group]:
        """目前佈告欄封存的群組（最近封存的在前；一起封存的子群組不另外列出）。"""
        rows = self.conn.execute("SELECT * FROM groups WHERE deleted = 0 AND archived = id AND board_id = ?"
                                 " ORDER BY updated_at DESC, id DESC", (self.board_id,)).fetchall()
        return [Group(**dict(r)) for r in rows]

    @staticmethod
    def archived_members(g: Group) -> list[int]:
        return [int(x) for x in g.archived_ids.split(",") if x]

    def archive_group(self, root: int, group_ids: Iterable[int], note_ids: Iterable[int]) -> None:
        """封存群組：子群組與裡面的便利貼一起封存，取回時一起回來。"""
        ts = now_iso()
        note_ids = sorted(note_ids)
        self.conn.executemany("UPDATE groups SET archived = ?, updated_at = ? WHERE id = ?",
                              [(root, ts, g) for g in group_ids])
        self.conn.execute("UPDATE groups SET archived_ids = ? WHERE id = ?",
                          (",".join(map(str, note_ids)), root))
        self.conn.executemany("UPDATE notes SET archived = 1, updated_at = ? WHERE id = ?",
                              [(ts, i) for i in note_ids])
        self.conn.commit()

    def unarchive_group(self, root: int) -> tuple[list[int], list[int]]:
        """取消封存，回傳 (群組 id, 便利貼 id)；已經不在封存裡就回傳空的。"""
        g = self.get_group(root)
        if g is None or g.deleted or g.archived != root:
            return [], []
        gids = [r[0] for r in self.conn.execute("SELECT id FROM groups WHERE archived = ? AND deleted = 0", (root,))]
        ids = self.archived_members(g)
        ts = now_iso()
        self.conn.execute("UPDATE groups SET archived = 0, archived_ids = '', updated_at = ? WHERE archived = ?",
                          (ts, root))
        self.conn.executemany("UPDATE notes SET archived = 0, updated_at = ? WHERE id = ?", [(ts, i) for i in ids])
        self.conn.commit()
        return gids, ids

    def get_group(self, group_id: int) -> Group | None:
        row = self.conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        return Group(**dict(row)) if row else None

    def add_group(self, name: str, color: str = "yellow", x: float = 0.0, y: float = 0.0,
                  width: float = 520.0, height: float = 360.0, kind: str = "custom",
                  z: int | None = None, parent_id: int | None = None) -> Group:
        if z is None:
            v = self.conn.execute("SELECT MAX(z) FROM groups WHERE deleted = 0").fetchone()[0]
            z = (int(v) if v is not None else 0) + 1
        ts = now_iso()
        cur = self.conn.execute(
            "INSERT INTO groups (kind, name, color, x, y, width, height, z, created_at, updated_at, board_id,"
            " parent_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (kind, name, color, max(0.0, x), max(0.0, y), width, height, z, ts, ts, self.board_id, parent_id),
        )
        self.conn.commit()
        return self.get_group(cur.lastrowid)  # type: ignore[return-value]

    def update_group(self, group_id: int, **fields: Any) -> None:
        cols = [k for k in fields if k in _GROUP_UPDATABLE]
        if not cols:
            return
        sets = ", ".join(f"{c} = ?" for c in cols) + ", updated_at = ?"
        values = [fields[c] for c in cols] + [now_iso(), group_id]
        self.conn.execute(f"UPDATE groups SET {sets} WHERE id = ?", values)
        self.conn.commit()

    def set_group_deleted(self, group_ids: Iterable[int], deleted: bool) -> None:
        ts = now_iso()
        self.conn.executemany("UPDATE groups SET deleted = ?, updated_at = ? WHERE id = ?",
                              [(1 if deleted else 0, ts, g) for g in group_ids])
        self.conn.commit()

    # ------------------------------------------------------------ 修改歷史
    def add_history(self, note: "Note", keep: int = 30) -> None:
        """把便利貼目前的內容存成一個歷史版本（與最新一筆相同就不存）。"""
        last = self.conn.execute("SELECT title, body, color, tags FROM note_history WHERE note_id = ?"
                                 " ORDER BY id DESC LIMIT 1", (note.id,)).fetchone()
        if last and tuple(last) == (note.title, note.body, note.color, note.tags):
            return
        self.conn.execute("INSERT INTO note_history (note_id, title, body, color, tags, saved_at)"
                          " VALUES (?,?,?,?,?,?)", (note.id, note.title, note.body, note.color, note.tags, now_iso()))
        self.conn.execute("DELETE FROM note_history WHERE note_id = ? AND id NOT IN"
                          " (SELECT id FROM note_history WHERE note_id = ? ORDER BY id DESC LIMIT ?)",
                          (note.id, note.id, keep))
        self.conn.commit()

    def history(self, note_id: int) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM note_history WHERE note_id = ? ORDER BY id DESC",
                                 (note_id,)).fetchall()
        return [dict(r) for r in rows]

    def history_count(self, note_id: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM note_history WHERE note_id = ?", (note_id,)).fetchone()[0]

    # ------------------------------------------------------------ 剪貼簿歷史
    def clip_items(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM clip_history ORDER BY id DESC").fetchall()]

    def add_clip(self, kind: str, text: str = "", image_name: str | None = None, keep: int = 50) -> bool:
        last = self.conn.execute("SELECT kind, text, image_name FROM clip_history ORDER BY id DESC LIMIT 1").fetchone()
        if last and last["kind"] == kind and last["text"] == text and kind != "img":
            return False
        # 同樣的文字出現過：移到最前面
        if kind != "img":
            self.conn.execute("DELETE FROM clip_history WHERE kind = ? AND text = ?", (kind, text))
        self.conn.execute("INSERT INTO clip_history (kind, text, image_name, created_at) VALUES (?,?,?,?)",
                          (kind, text, image_name, now_iso()))
        old = self.conn.execute("SELECT id, image_name FROM clip_history ORDER BY id DESC LIMIT -1 OFFSET ?",
                                (keep,)).fetchall()
        self.conn.executemany("DELETE FROM clip_history WHERE id = ?", [(r["id"],) for r in old])
        self.conn.commit()
        for r in old:
            if r["image_name"]:
                self.remove_image_if_unused(r["image_name"])
        return True

    def remove_clips(self, ids: Iterable[int] | None = None) -> None:
        """刪除剪貼簿歷史（ids 為 None 表示全部清除）。"""
        if ids is None:
            rows = self.conn.execute("SELECT image_name FROM clip_history").fetchall()
            self.conn.execute("DELETE FROM clip_history")
        else:
            ids = list(ids)
            q = ",".join("?" * len(ids)) or "NULL"
            rows = self.conn.execute(f"SELECT image_name FROM clip_history WHERE id IN ({q})", ids).fetchall()
            self.conn.execute(f"DELETE FROM clip_history WHERE id IN ({q})", ids)
        self.conn.commit()
        for r in rows:
            if r["image_name"]:
                self.remove_image_if_unused(r["image_name"])

    # ------------------------------------------------------------ links（便利貼、群組之間的連線）
    # 端點：便利貼是 id（int），群組是 ("g", id)。
    @staticmethod
    def _end(kind: str, i: int):
        return ("g", i) if kind == "g" else i

    @staticmethod
    def _kind(end) -> tuple[str, int]:
        return ("g", end[1]) if isinstance(end, tuple) else ("n", end)

    def _clean_links(self) -> None:
        """刪掉端點已經不存在（便利貼或群組被永久刪除）的連線。"""
        self.conn.execute(
            "DELETE FROM links WHERE (src_kind = 'n' AND src NOT IN (SELECT id FROM notes))"
            " OR (dst_kind = 'n' AND dst NOT IN (SELECT id FROM notes))"
            " OR (src_kind = 'g' AND src NOT IN (SELECT id FROM groups))"
            " OR (dst_kind = 'g' AND dst NOT IN (SELECT id FROM groups))")

    def all_links(self) -> list[tuple[int, object, object]]:
        """目前佈告欄的連線 (id, 起點, 終點)；兩端都要在這個佈告欄上（群組要還沒刪除）。"""
        rows = self.conn.execute(
            "SELECT l.id, l.src_kind, l.src, l.dst_kind, l.dst FROM links l"
            " LEFT JOIN notes na ON l.src_kind = 'n' AND na.id = l.src"
            " LEFT JOIN groups ga ON l.src_kind = 'g' AND ga.id = l.src AND ga.deleted = 0"
            " LEFT JOIN notes nb ON l.dst_kind = 'n' AND nb.id = l.dst"
            " LEFT JOIN groups gb ON l.dst_kind = 'g' AND gb.id = l.dst AND gb.deleted = 0"
            " WHERE COALESCE(na.board_id, ga.board_id) = ? AND COALESCE(nb.board_id, gb.board_id) = ?"
            " ORDER BY l.id", (self.board_id, self.board_id)).fetchall()
        return [(r[0], self._end(r[1], r[2]), self._end(r[3], r[4])) for r in rows]

    def add_link(self, src, dst) -> int | None:
        if src == dst:
            return None
        (sk, si), (dk, di) = self._kind(src), self._kind(dst)
        row = self.conn.execute(
            "SELECT id FROM links WHERE (src_kind = ? AND src = ? AND dst_kind = ? AND dst = ?)"
            " OR (src_kind = ? AND src = ? AND dst_kind = ? AND dst = ?)",
            (sk, si, dk, di, dk, di, sk, si)).fetchone()
        if row:
            return None
        cur = self.conn.execute("INSERT INTO links (src_kind, src, dst_kind, dst, created_at) VALUES (?, ?, ?, ?, ?)",
                                (sk, si, dk, di, now_iso()))
        self.conn.commit()
        return cur.lastrowid

    def link_routes(self) -> dict[int, dict]:
        """使用者調整過路線的連線：{連線 id: {"sa": 起點邊, "sb": 終點邊, "c": [中間各段的位置],
        "pa"／"pb": 使用者指定的起點／終點在邊上的位置（相對邊的中點，沒指定就沒有這個鍵）}}。"""
        out = {}
        for lid, text in self.conn.execute("SELECT id, route FROM links WHERE route != ''"):
            try:
                r = json.loads(text)
                m = {"sa": int(r["sa"]), "sb": int(r["sb"]), "c": [float(v) for v in r["c"]]}
                for k in ("pa", "pb"):
                    if r.get(k) is not None:
                        m[k] = float(r[k])
                out[lid] = m
            except (ValueError, KeyError, TypeError):
                continue
        return out

    def set_link_route(self, link_id: int, route: dict | None) -> None:
        text = ""
        if route:
            data = {"sa": route["sa"], "sb": route["sb"], "c": [round(v, 1) for v in route["c"]]}
            for k in ("pa", "pb"):
                if route.get(k) is not None:
                    data[k] = round(route[k], 1)
            text = json.dumps(data)
        self.conn.execute("UPDATE links SET route = ? WHERE id = ?", (text, link_id))
        self.conn.commit()

    def remove_link(self, link_id: int) -> None:
        self.conn.execute("DELETE FROM links WHERE id = ?", (link_id,))
        self.conn.commit()

    # ------------------------------------------------------------ backups
    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    def list_backups(self) -> list[Path]:
        d = self.backups_dir
        return sorted(d.glob("pinboard-*.db"), reverse=True) if d.is_dir() else []

    def backup(self, keep: int = 14, tag: str = "") -> Path:
        """把資料庫備份到 backups/pinboard-日期時間.db；圖片另存到 backups/images（只增不改），保留最新 keep 份。"""
        d = self.backups_dir
        (d / "images").mkdir(parents=True, exist_ok=True)
        name = f"pinboard-{datetime.now().strftime('%Y%m%d-%H%M%S')}{tag}.db"
        dest = d / name
        out = sqlite3.connect(dest)
        try:
            self.conn.commit()
            self.conn.backup(out)
            # 備份檔不用 WAL：之後開啟它（列出、還原、複製到 OneDrive）不會留下 -shm／-wal
            out.execute("PRAGMA journal_mode=DELETE")
        finally:
            out.close()
        for r in self.conn.execute("SELECT DISTINCT image_path FROM notes WHERE image_path IS NOT NULL"):
            if self.is_external_image(r[0]):
                continue                # 只記位置的原檔不在 images/ 裡，不備份
            src = self.images_dir / r[0]
            if src.is_file() and not (d / "images" / r[0]).exists():
                try:
                    shutil.copy2(src, d / "images" / r[0])
                except OSError:
                    pass
        self.set_setting("last_backup", now_iso())
        self.prune_backups(keep)
        return dest

    def prune_backups(self, keep: int) -> None:
        backups = self.list_backups()
        for old in backups[keep:]:
            try:
                old.unlink()
            except OSError:
                pass
        # 不再被任何備份或目前資料使用的備份圖片
        used = {r[0] for r in self.conn.execute("SELECT DISTINCT image_path FROM notes WHERE image_path IS NOT NULL")}
        for b in backups[:keep]:
            try:
                c = sqlite3.connect(b)
                used |= {r[0] for r in c.execute("SELECT DISTINCT image_path FROM notes WHERE image_path IS NOT NULL")}
                c.close()
            except sqlite3.Error:
                return              # 讀不到某份備份時不清圖片，以免誤刪
        img_dir = self.backups_dir / "images"
        if img_dir.is_dir():
            for f in img_dir.iterdir():
                if f.name not in used:
                    try:
                        f.unlink()
                    except OSError:
                        pass

    def backup_due(self, hours: float = 24.0, at: str | None = None, now: datetime | None = None) -> bool:
        """at（"HH:MM"）：最近一次到了這個時間之後還沒備份過就要備份（錯過時間時下次開啟補做）；
        否則距離上次備份滿 hours 小時。"""
        last = self.get_setting("last_backup")
        if not last:
            return True
        now = now or datetime.now()
        try:
            last_dt = datetime.fromisoformat(last)
            if at:
                hh, mm = (int(x) for x in at.split(":"))
                slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                if now < slot:
                    slot -= timedelta(days=1)
                return last_dt < slot
            return now - last_dt >= timedelta(hours=hours)
        except (TypeError, ValueError):
            return True

    def restore_backup(self, path: Path | str) -> None:
        """用備份取代目前資料（先另存一份目前資料），並補回備份用到的圖片。"""
        path = Path(path)
        check = sqlite3.connect(path)
        try:
            check.execute("SELECT COUNT(*) FROM notes").fetchone()
            names = [r[0] for r in check.execute("SELECT DISTINCT image_path FROM notes WHERE image_path IS NOT NULL")]
        finally:
            check.close()
        self.backup(keep=10_000, tag="-before-restore")
        src = sqlite3.connect(path)
        try:
            src.backup(self.conn)
        finally:
            src.close()
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()
        # 圖片從這份備份旁邊的 images\ 補回（本機 backups\ 或 OneDrive 備份資料夾）
        from .cloud_backup import load_manifest
        manifest = load_manifest(path.parent)
        changed = False
        for n in names:
            if self.is_external_image(n):
                # 只記路徑的原檔不見了：改用 OneDrive 備份裡的副本（複製進 images\）
                entry = manifest.get(n)
                copy = path.parent / "external" / entry.get("file", "") if entry else None
                if not Path(n).is_file() and copy is not None and copy.is_file():
                    try:
                        new_name = self.import_image_file(copy)
                    except OSError:
                        continue
                    self.conn.execute("UPDATE notes SET image_path = ? WHERE image_path = ?", (new_name, n))
                    changed = True
                continue
            dst = self.images_dir / n
            bak = path.parent / "images" / n
            if not dst.exists() and not bak.is_file():
                bak = self.backups_dir / "images" / n
            if not dst.exists() and bak.is_file():
                try:
                    shutil.copy2(bak, dst)
                except OSError:
                    pass
        if changed:
            self.conn.commit()
        ids = [b.id for b in self.all_boards()]
        if not ids:
            self.conn.execute("INSERT INTO boards (id, name, sort, created_at) VALUES (1, '佈告欄', 0, ?)",
                              (now_iso(),))
            self.conn.commit()
            ids = [1]
        cur = self.get_setting("current_board", 1)
        self.board_id = cur if cur in ids else ids[0]

    # ------------------------------------------------------------ boards
    def all_boards(self) -> list[BoardInfo]:
        rows = self.conn.execute("SELECT * FROM boards ORDER BY sort, id").fetchall()
        return [BoardInfo(**dict(r)) for r in rows]

    def add_board(self, name: str) -> BoardInfo:
        v = self.conn.execute("SELECT MAX(sort) FROM boards").fetchone()[0]
        cur = self.conn.execute("INSERT INTO boards (name, sort, created_at) VALUES (?, ?, ?)",
                                (name, (int(v) if v is not None else 0) + 1, now_iso()))
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM boards WHERE id = ?", (cur.lastrowid,)).fetchone()
        return BoardInfo(**dict(row))

    def rename_board(self, board_id: int, name: str) -> None:
        self.conn.execute("UPDATE boards SET name = ? WHERE id = ?", (name, board_id))
        self.conn.commit()

    def reorder_boards(self, ids: list[int]) -> None:
        self.conn.executemany("UPDATE boards SET sort = ? WHERE id = ?", [(i, b) for i, b in enumerate(ids)])
        self.conn.commit()

    def delete_board(self, board_id: int) -> None:
        """刪除佈告欄：其中的便利貼移到垃圾桶不再適用，直接永久刪除（呼叫前請先確認）。"""
        rows = self.conn.execute("SELECT image_path FROM notes WHERE board_id = ?", (board_id,)).fetchall()
        self.conn.execute("DELETE FROM notes WHERE board_id = ?", (board_id,))
        self.conn.execute("DELETE FROM groups WHERE board_id = ?", (board_id,))
        self.conn.execute("DELETE FROM boards WHERE id = ?", (board_id,))
        self._clean_links()
        self.conn.execute("DELETE FROM note_history WHERE note_id NOT IN (SELECT id FROM notes)")
        self.conn.commit()
        for r in rows:
            if r["image_path"]:
                self.remove_image_if_unused(r["image_path"])

    def set_current_board(self, board_id: int) -> None:
        self.board_id = board_id
        self.set_setting("current_board", board_id)

    def board_note_count(self, board_id: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM notes WHERE deleted = 0 AND archived = 0 AND board_id = ?",
                                 (board_id,)).fetchone()[0]

    def move_notes_to_board(self, ids: Iterable[int], board_id: int) -> None:
        self.conn.executemany("UPDATE notes SET board_id = ?, updated_at = ? WHERE id = ?",
                              [(board_id, now_iso(), i) for i in ids])
        self.conn.commit()

    # ------------------------------------------------------------ images
    @staticmethod
    def is_external_image(name: str | None) -> bool:
        """圖片記的是原檔位置（從硬碟拖進來或選擇的圖片檔），不是 images/ 裡的檔名。"""
        return bool(name) and Path(name).is_absolute()

    def image_file(self, name: str | None) -> Path | None:
        if not name:
            return None
        if self.is_external_image(name):
            return Path(name)
        return self.images_dir / name

    @staticmethod
    def _is_temp_path(p: Path) -> bool:
        try:
            tmp = Path(tempfile.gettempdir()).resolve()
            return p.resolve().is_relative_to(tmp)
        except (OSError, ValueError):
            return False

    def image_ref(self, src: str | Path) -> str:
        """硬碟上的圖片檔：只記錄位置（和檔案便利貼一樣，不複製）。
        暫存資料夾裡的檔案（瀏覽器、聊天軟體拖出來的）之後會被清掉，才複製一份進 images/。"""
        p = Path(src)
        if self._is_temp_path(p):
            return self.import_image_file(p)
        try:
            return str(p.resolve())
        except OSError:
            return str(p.absolute())

    def new_image_name(self, ext: str) -> str:
        ext = ext.lower() if ext else ".png"
        if not ext.startswith("."):
            ext = "." + ext
        return uuid.uuid4().hex + ext

    def import_image_file(self, src: str | Path) -> str:
        """複製一份圖片進 images/，回傳新檔名。"""
        src = Path(src)
        name = self.new_image_name(src.suffix or ".png")
        shutil.copy2(src, self.images_dir / name)
        return name

    def remove_image_if_unused(self, name: str) -> None:
        if not name or self.is_external_image(name):
            return                      # 只記位置的原檔：絕不刪除使用者的檔案
        used = self.conn.execute("SELECT COUNT(*) FROM notes WHERE image_path = ?", (name,)).fetchone()[0]
        used += self.conn.execute("SELECT COUNT(*) FROM clip_history WHERE image_name = ?", (name,)).fetchone()[0]
        if used:
            return
        path = self.images_dir / name
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass

    # ------------------------------------------------------------ settings
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None or row[0] is None:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return default

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.conn.commit()


SAMPLE_NOTES = [
    dict(type="text", color="yellow", x=40, y=80, title="本週待辦",
         body="• 回覆客戶報價\n• 更新 ADB GUI 截圖\n• 週五前預約會議室"),
    dict(type="link", color="blue", x=320, y=70, title="Qt for Python 文件",
         body="https://doc.qt.io/qtforpython-6"),
    dict(type="text", color="pink", x=330, y=230, title="靈感",
         body="便利貼可以釘選在最上層，雙擊即可編輯內容。"),
    dict(type="text", color="yellow", x=60, y=330, title="下午 3:00",
         body="打電話給供應商確認出貨日"),
]


def seed_samples(storage: Storage) -> bool:
    """第一次啟動（資料庫是空的）時放上「使用說明」便利貼。回傳是否有新增。"""
    if storage.count_all() > 0 or storage.get_setting("seeded", False):
        return False
    from .guide import add_guide
    gid, note_ids = add_guide(storage, 40.0, 40.0)
    # 記下使用說明的 uid 與內容指紋：新裝置第一次同步時，內容沒改過的使用說明會被刪掉，不會在每台都多一份
    from .sync import fingerprint
    guide = {}
    for i in note_ids:
        n = storage.get_note(i)
        if n is not None:
            guide[n.uid] = fingerprint(n.title, n.body)
    g = storage.get_group(gid)
    if g is not None:
        guide[g.uid] = fingerprint(g.name, "")
    storage.set_setting("guide_uids", guide)
    storage.set_setting("seeded", True)
    return True
