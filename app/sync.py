"""OneDrive 兩邊同步引擎（格式與規則見 docs/sync-format.md，Android 照同一份文件實做）。

用法：SyncEngine(conn, images_dir, root).sync()。conn 是 PinBoard 的資料庫連線（已經過 sync_schema.upgrade），
root 是同步根目錄（電腦版預設 OneDrive\\應用程式\\PinBoard\\sync）。整個同步可以在背景執行緒用另一條連線執行；
套用了別台的變更時（SyncResult.applied > 0）主執行緒要重新載入畫面。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import sync_schema

# 同一台電腦同一時間只跑一個同步（背景同步、關閉時寫出、手機透過區網同步都會寫自己的資料夾）
LOCK = threading.Lock()

FORMAT = 1
KINDS = ("board", "note", "group", "link")      # 套用順序：便利貼不參照群組，群組的收合清單參照便利貼
TABLE = {"board": "boards", "group": "groups", "note": "notes", "link": "links"}
ORDER = {k: i for i, k in enumerate(KINDS)}
SNAPSHOT_EVERY = 50          # 寫了這麼多個紀錄檔就重寫快照
SNAPSHOT_HOURS = 24
KEEP_LOG_DAYS = 7            # 已包含在快照裡的紀錄檔保留天數
HASH_NAME = re.compile(r"^[0-9a-f]{64}\.[A-Za-z0-9]+$")

LOCAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_pending (       -- 參照還沒收到的紀錄，每次同步再試
    uid   TEXT PRIMARY KEY,
    kind  TEXT NOT NULL,
    ver   TEXT NOT NULL,
    rec   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_files (         -- 圖片內容雜湊的快取
    path  TEXT PRIMARY KEY,
    size  INTEGER NOT NULL,
    mtime REAL NOT NULL,
    hash  TEXT NOT NULL
);
"""

# 匯出時要另外轉換、不照抄的欄位
_SKIP = {"id", "uid", "ver"}
_GROUP_REFS = {"board_id", "parent_id", "archived", "hidden_ids", "archived_ids"}
_NOTE_REFS = {"board_id", "image_path"}
_LINK_REFS = {"src", "dst"}

_CLEAN_LINKS = ("DELETE FROM links WHERE (src_kind = 'n' AND src NOT IN (SELECT id FROM notes))"
                " OR (dst_kind = 'n' AND dst NOT IN (SELECT id FROM notes))"
                " OR (src_kind = 'g' AND src NOT IN (SELECT id FROM groups))"
                " OR (dst_kind = 'g' AND dst NOT IN (SELECT id FROM groups))")


class _Pending(Exception):
    """參照的資料還沒收到。"""


class _Drop(Exception):
    """參照的資料已被刪除，這筆紀錄作廢。"""


@dataclass
class SyncResult:
    exported: int = 0                 # 寫出的紀錄筆數
    applied: int = 0                  # 套用別台的紀錄筆數（> 0 時要重新載入畫面）
    pending: int = 0                  # 參照還沒收到、等下次再試的筆數
    missing_images: int = 0           # 還沒傳到的圖片
    peers: int = 0                    # 看到的其他裝置數
    errors: list[str] = field(default_factory=list)
    changed: dict[str, set[int]] = field(default_factory=dict)   # 種類 → 變動（含刪除）的本機 id，畫面只更新這些

    def touch(self, kind: str, local_id: int) -> None:
        self.changed.setdefault(kind, set()).add(local_id)


def fingerprint(title: str, body: str) -> str:
    """使用說明的內容指紋（判斷新裝置的使用說明是否被改過）。"""
    return hashlib.sha256(f"{title}\n{body}".encode("utf-8")).hexdigest()[:16]


def ver_node(ver: str) -> str:
    return ver[21:]


def _atomic_write(path: Path, data: bytes) -> None:
    """先寫 .part 再改名，OneDrive 與別台都不會看到寫一半的檔案。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class SyncEngine:
    def __init__(self, conn: sqlite3.Connection, images_dir: Path | str, root: Path | str,
                 device_name: str | None = None, platform_name: str = "windows"):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.images_dir = Path(images_dir)
        self.root = Path(root)
        self.device_name = device_name or platform.node()
        self.platform_name = platform_name
        conn.executescript(LOCAL_SCHEMA)
        self.node = sync_schema.node(conn)
        self.mine = self.root / self.node
        self._ids: dict[tuple[str, str], int | None] = {}
        self._uids: dict[tuple[str, int], str | None] = {}

    # ------------------------------------------------------------ 設定（和 Storage 一樣存 JSON）
    def _get(self, key: str, default=None):
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None or row[0] is None:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return default

    def _set(self, key: str, value) -> None:
        self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)"
                          " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                          (key, json.dumps(value, ensure_ascii=False)))

    # ------------------------------------------------------------ 同步
    def sync(self) -> SyncResult:
        """先讀入別台的變更，再寫出自己的（第一次同步時才能先清掉預設的空白佈告欄與使用說明）。"""
        res = SyncResult()
        self.mine.mkdir(parents=True, exist_ok=True)
        try:
            self.import_changes(res)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        try:
            self.export_changes(res)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return res

    # ------------------------------------------------------------ id ↔ uid
    def _uid(self, table: str, local_id) -> str | None:
        if local_id is None or local_id == "" or local_id == 0:
            return None
        key = (table, int(local_id))
        if key not in self._uids:
            row = self.conn.execute(f"SELECT uid FROM {table} WHERE id = ?", (int(local_id),)).fetchone()
            self._uids[key] = row[0] if row else None
        return self._uids[key]

    def _id(self, table: str, uid: str) -> int | None:
        row = self.conn.execute(f"SELECT id FROM {table} WHERE uid = ?", (uid,)).fetchone()
        return row[0] if row else None

    def _ref(self, table: str, uid: str | None, required: bool = True) -> int | None:
        """uid → 本機 id。找不到時：對方已刪除就作廢，還沒收到就延後。"""
        if not uid:
            return None
        i = self._id(table, uid)
        if i is not None:
            return i
        if self.conn.execute("SELECT 1 FROM tombstones WHERE uid = ?", (uid,)).fetchone():
            raise _Drop()
        if required:
            raise _Pending()
        return None

    def _id_list(self, table: str, uids) -> str:
        ids = [self._id(table, u) for u in (uids or [])]
        return ",".join(str(i) for i in ids if i is not None)

    def _uid_list(self, table: str, text: str) -> list[str]:
        out = []
        for part in (text or "").split(","):
            part = part.strip()
            if part.isdigit():
                u = self._uid(table, int(part))
                if u:
                    out.append(u)
        return out

    # ------------------------------------------------------------ 圖片
    def _hash(self, path: Path) -> str | None:
        if HASH_NAME.match(path.name) and path.parent == self.images_dir:
            return path.stem if path.is_file() else None
        try:
            st = path.stat()
        except OSError:
            return None
        key = str(path)
        row = self.conn.execute("SELECT size, mtime, hash FROM sync_files WHERE path = ?", (key,)).fetchone()
        if row and row[0] == st.st_size and row[1] == st.st_mtime:
            return row[2]
        try:
            h = _sha256(path)
        except OSError:
            return None
        self.conn.execute("INSERT OR REPLACE INTO sync_files (path, size, mtime, hash) VALUES (?, ?, ?, ?)",
                          (key, st.st_size, st.st_mtime, h))
        return h

    @staticmethod
    def _is_external(name: str) -> bool:
        return Path(name).is_absolute()

    def _image_path(self, name: str) -> Path:
        return Path(name) if self._is_external(name) else self.images_dir / name

    def _img_out(self, name: str | None):
        if not name:
            return None
        path = self._image_path(name)
        h = self._hash(path) if path.is_file() else None
        if h is None:
            return {"n": name}
        ext = path.suffix.lower() or ".png"
        dst = self.mine / "images" / (h + ext)
        if not dst.exists():
            _atomic_copy(path, dst)
        return {"h": h, "e": ext, "p": name if self._is_external(name) else None}

    def _img_in(self, img, current: str | None) -> str | None:
        if not img:
            return None
        if "h" not in img:
            return img.get("n")
        h, ext, p = img["h"], img.get("e") or ".png", img.get("p")
        if current:
            cur = self._image_path(current)
            if cur.is_file() and self._hash(cur) == h:
                return current
        if p and self._is_external(p) and Path(p).is_file() and self._hash(Path(p)) == h:
            return p
        name = h + ext
        if not (self.images_dir / name).is_file():
            self._fetch_image(name)
        return name

    def _fetch_image(self, name: str) -> bool:
        try:
            dirs = [d for d in self.root.iterdir() if d.is_dir()]
        except OSError:
            return False
        for d in dirs:
            src = d / "images" / name
            try:
                if src.is_file():
                    _atomic_copy(src, self.images_dir / name)
                    return True
            except OSError:
                continue
        return False

    def _remove_image_if_unused(self, name: str | None) -> None:
        if not name or self._is_external(name):
            return
        used = self.conn.execute("SELECT COUNT(*) FROM notes WHERE image_path = ?", (name,)).fetchone()[0]
        used += self.conn.execute("SELECT COUNT(*) FROM clip_history WHERE image_name = ?", (name,)).fetchone()[0]
        if not used:
            try:
                (self.images_dir / name).unlink(missing_ok=True)
            except OSError:
                pass

    def fetch_missing_images(self) -> int:
        """別台的圖片晚到：補抓本機還沒有的。回傳仍缺的張數。"""
        missing = 0
        names = {r[0] for r in self.conn.execute("SELECT DISTINCT image_path FROM notes WHERE image_path IS NOT NULL")}
        for name in names:
            if HASH_NAME.match(name) and not (self.images_dir / name).is_file():
                if not self._fetch_image(name):
                    missing += 1
        return missing

    # ------------------------------------------------------------ 資料列 → 紀錄
    def record(self, kind: str, row: sqlite3.Row) -> dict | None:
        cols = row.keys()
        if kind == "board":
            d = {c: row[c] for c in cols if c not in _SKIP}
        elif kind == "group":
            d = {c: row[c] for c in cols if c not in _SKIP and c not in _GROUP_REFS}
            d["board"] = self._uid("boards", row["board_id"])
            d["parent"] = self._uid("groups", row["parent_id"])
            d["archived"] = self._uid("groups", row["archived"])
            d["hidden"] = self._uid_list("notes", row["hidden_ids"])
            d["archived_notes"] = self._uid_list("notes", row["archived_ids"])
        elif kind == "note":
            d = {c: row[c] for c in cols if c not in _SKIP and c not in _NOTE_REFS}
            d["board"] = self._uid("boards", row["board_id"])
            d["img"] = self._img_out(row["image_path"])
        else:
            d = {c: row[c] for c in cols if c not in _SKIP and c not in _LINK_REFS}
            d["src"] = self._uid("groups" if row["src_kind"] == "g" else "notes", row["src"])
            d["dst"] = self._uid("groups" if row["dst_kind"] == "g" else "notes", row["dst"])
            if not d["src"] or not d["dst"]:
                return None                 # 端點已不存在的殘留連線
        return {"k": kind, "u": row["uid"], "v": row["ver"], "d": d}

    # ------------------------------------------------------------ 寫出
    def _log_dir(self, base: Path) -> Path:
        return base / "log"

    def _log_files(self, base: Path) -> dict[int, Path]:
        out = {}
        try:
            for p in self._log_dir(base).iterdir():
                if p.suffix == ".jsonl" and p.stem.isdigit():
                    out[int(p.stem)] = p
        except OSError:
            pass
        return out

    def export_changes(self, res: SyncResult) -> None:
        self._uids.clear()
        last = self._get("sync_export_ver", "") or ""
        recs = []
        for kind in KINDS:
            for row in self.conn.execute(f"SELECT * FROM {TABLE[kind]} WHERE ver > ? AND substr(ver, 22) = ?"
                                         " ORDER BY ver", (last, self.node)).fetchall():
                r = self.record(kind, row)
                if r:
                    recs.append(r)
        for uid, kind, ver in self.conn.execute("SELECT uid, kind, ver FROM tombstones WHERE ver > ?"
                                                " AND substr(ver, 22) = ? ORDER BY ver", (last, self.node)):
            recs.append({"k": kind, "u": uid, "v": ver, "x": 1})
        seq = int(self._get("sync_seq", 0) or 0)
        if recs:
            seq = max(seq, max(self._log_files(self.mine), default=0)) + 1
            data = "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in recs)
            _atomic_write(self._log_dir(self.mine) / f"{seq:08d}.jsonl", data.encode("utf-8"))
            self._set("sync_seq", seq)
            self._set("sync_export_ver", max(r["v"] for r in recs))
            res.exported = len(recs)
        self._write_device()
        if self._snapshot_due(seq):
            self.write_snapshot(seq)

    def _write_device(self) -> None:
        info = {"node": self.node, "name": self.device_name, "platform": self.platform_name, "format": FORMAT,
                "updated": datetime.now().isoformat(timespec="seconds")}
        _atomic_write(self.mine / "device.json", json.dumps(info, ensure_ascii=False).encode("utf-8"))

    def _snapshot_due(self, seq: int) -> bool:
        if not (self.mine / "snapshot.json").is_file():
            return True
        snap_seq = int(self._get("sync_snapshot_seq", 0) or 0)
        if seq - snap_seq >= SNAPSHOT_EVERY:
            return True
        at = self._get("sync_snapshot_at")
        try:
            return seq > snap_seq and datetime.now() - datetime.fromisoformat(at) >= timedelta(hours=SNAPSHOT_HOURS)
        except (TypeError, ValueError):
            return True

    def write_snapshot(self, seq: int) -> None:
        recs = []
        for kind in KINDS:
            for row in self.conn.execute(f"SELECT * FROM {TABLE[kind]} ORDER BY id").fetchall():
                r = self.record(kind, row)
                if r:
                    recs.append(r)
        recs += [{"k": k, "u": u, "v": v, "x": 1}
                 for u, k, v in self.conn.execute("SELECT uid, kind, ver FROM tombstones")]
        data = {"format": FORMAT, "node": self.node, "seq": seq, "records": recs}
        _atomic_write(self.mine / "snapshot.json",
                      json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self._set("sync_snapshot_seq", seq)
        self._set("sync_snapshot_at", datetime.now().isoformat(timespec="seconds"))
        # 已包含在快照裡、夠舊的紀錄檔可以刪掉（落後太多的裝置改讀快照）
        cutoff = time.time() - KEEP_LOG_DAYS * 86400
        for n, p in self._log_files(self.mine).items():
            try:
                if n <= seq and p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------ 讀入
    def peer_dirs(self) -> list[Path]:
        try:
            return sorted(d for d in self.root.iterdir()
                          if d.is_dir() and d.name != self.node and ((d / "log").is_dir() or (d / "snapshot.json").is_file()))
        except OSError:
            return []

    def _read_peer(self, d: Path, cursor: int, res: SyncResult) -> tuple[list[dict], int]:
        """讀一台裝置從游標之後的紀錄，回傳 (紀錄, 新游標)。"""
        files = self._log_files(d)
        recs: list[dict] = []
        snap = d / "snapshot.json"
        if (cursor == 0 and snap.is_file()) or (files and min(files) > cursor + 1):
            try:
                data = json.loads(snap.read_text(encoding="utf-8"))
                recs.extend(data.get("records", []))
                cursor = max(cursor, int(data.get("seq", 0)))
            except (OSError, ValueError) as ex:
                if files and min(files) > cursor + 1:
                    res.errors.append(f"{d.name}：讀不到快照（{ex}）")
                    return [], cursor
        seq = cursor + 1
        while seq in files:
            try:
                text = files[seq].read_text(encoding="utf-8")
                recs.extend(json.loads(line) for line in text.splitlines() if line.strip())
            except (OSError, ValueError) as ex:
                res.errors.append(f"{d.name}：{files[seq].name}（{ex}）")
                break
            seq += 1
        return recs, seq - 1

    def import_changes(self, res: SyncResult) -> None:
        peers = dict(self._get("sync_peers", {}) or {})
        first = not self._get("sync_first_done", False)
        recs: list[dict] = []
        for d in self.peer_dirs():
            res.peers += 1
            got, cursor = self._read_peer(d, int(peers.get(d.name, 0) or 0), res)
            recs.extend(got)
            peers[d.name] = cursor
        for uid, kind, ver, text in self.conn.execute("SELECT uid, kind, ver, rec FROM sync_pending").fetchall():
            try:
                recs.append(json.loads(text))
            except ValueError:
                pass
        # 同一個 uid 只取最新的；依種類、時間順序套用
        best: dict[str, dict] = {}
        for r in recs:
            if not isinstance(r, dict) or r.get("k") not in TABLE or not r.get("u") or not r.get("v"):
                continue
            cur = best.get(r["u"])
            if cur is None or r["v"] > cur["v"]:
                best[r["u"]] = r
        todo = sorted(best.values(), key=lambda r: (ORDER[r["k"]], r["v"]))
        self.conn.execute("DELETE FROM sync_pending")
        applied_remote = 0
        # 參照在同一批後面才出現（例如子群組比上層群組早）：重複套用到沒有進展為止
        while todo:
            left = []
            for r in todo:
                try:
                    if self._apply(r, res):
                        applied_remote += 1
                except _Pending:
                    left.append(r)
                except _Drop:
                    pass
            if len(left) == len(todo):
                break
            todo = left
        for r in todo:
            self.conn.execute("INSERT OR REPLACE INTO sync_pending (uid, kind, ver, rec) VALUES (?, ?, ?, ?)",
                              (r["u"], r["k"], r["v"], json.dumps(r, ensure_ascii=False)))
        res.pending = len(todo)
        res.applied = applied_remote
        if best:
            self._receive_clock(max(r["v"] for r in best.values()))
        if first:
            if applied_remote:
                self._first_sync_cleanup(best, res)
            self._set("sync_first_done", True)
        res.missing_images = self.fetch_missing_images()
        self._set("sync_peers", peers)

    def _receive_clock(self, ver: str) -> None:
        try:
            ms, c = int(ver[:13]), int(ver[14:20])
        except ValueError:
            return
        self.conn.execute("UPDATE sync_clock SET c = CASE WHEN ? > ms THEN ? WHEN ? = ms THEN MAX(c, ?) ELSE c END,"
                          " ms = MAX(ms, ?) WHERE id = 1", (ms, c, ms, c, ms))

    # ------------------------------------------------------------ 套用一筆
    def _apply(self, r: dict, res: SyncResult) -> bool:
        kind, uid, ver = r["k"], r["u"], r["v"]
        table = TABLE[kind]
        row = self.conn.execute(f"SELECT * FROM {table} WHERE uid = ?", (uid,)).fetchone()
        if row is not None and row["ver"] >= ver:
            return False
        tomb = self.conn.execute("SELECT ver FROM tombstones WHERE uid = ?", (uid,)).fetchone()
        if tomb is not None and tomb[0] >= ver:
            return False
        if r.get("x"):
            if row is not None:
                self._delete(kind, row, res)
            self.conn.execute("INSERT OR REPLACE INTO tombstones (uid, kind, ver) VALUES (?, ?, ?)", (uid, kind, ver))
            return row is not None
        d = r.get("d") or {}
        values = self._values(kind, d, row)
        cols = {c[1] for c in self.conn.execute(f"PRAGMA table_info({table})")}
        values = {k: v for k, v in values.items() if k in cols and k not in _SKIP}
        if row is not None:
            if kind == "note":
                self._keep_overwritten(row, values)
            sets = ", ".join(f"{c} = ?" for c in values)
            self.conn.execute(f"UPDATE {table} SET {sets}, ver = ? WHERE id = ?",
                              [*values.values(), ver, row["id"]])
            if kind == "note" and row["image_path"] != values.get("image_path", row["image_path"]):
                self._remove_image_if_unused(row["image_path"])
            res.touch(kind, row["id"])
        else:
            names = [*values, "uid", "ver"]
            cur = self.conn.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                                    [*values.values(), uid, ver])
            res.touch(kind, cur.lastrowid)
        if tomb is not None:
            self.conn.execute("DELETE FROM tombstones WHERE uid = ?", (uid,))
        return True

    def _values(self, kind: str, d: dict, row) -> dict:
        skip = {"board", "parent", "archived", "hidden", "archived_notes", "img", "src", "dst"}
        v = {k: val for k, val in d.items() if k not in skip}
        if kind == "group":
            v["board_id"] = self._ref("boards", d.get("board"))
            v["parent_id"] = self._ref("groups", d.get("parent"))
            v["archived"] = self._ref("groups", d.get("archived")) or 0
            v["hidden_ids"] = self._id_list("notes", d.get("hidden"))
            v["archived_ids"] = self._id_list("notes", d.get("archived_notes"))
        elif kind == "note":
            v["board_id"] = self._ref("boards", d.get("board"))
            v["image_path"] = self._img_in(d.get("img"), row["image_path"] if row is not None else None)
        elif kind == "link":
            v["src"] = self._ref("groups" if d.get("src_kind") == "g" else "notes", d.get("src"))
            v["dst"] = self._ref("groups" if d.get("dst_kind") == "g" else "notes", d.get("dst"))
            if v["src"] is None or v["dst"] is None:
                raise _Drop()
        if kind in ("group", "note") and v.get("board_id") is None:
            raise _Drop()
        return v

    def _keep_overwritten(self, row, values: dict) -> None:
        """被別台覆蓋的本機修改：標題或內文不同就先存進修改歷史。"""
        if ver_node(row["ver"]) != self.node:
            return
        if (values.get("title", row["title"]), values.get("body", row["body"])) == (row["title"], row["body"]):
            return
        self.conn.execute("INSERT INTO note_history (note_id, title, body, color, tags, saved_at) VALUES (?,?,?,?,?,?)",
                          (row["id"], row["title"], row["body"], row["color"], row["tags"],
                           datetime.now().isoformat(timespec="seconds")))

    def _delete(self, kind: str, row, res: SyncResult | None = None) -> None:
        table = TABLE[kind]
        images = []
        if res is not None:
            res.touch(kind, row["id"])
            if kind != "link":
                res.touch("link", 0)        # 連到它的連線可能一起被清掉
        if kind == "board":
            images = [r[0] for r in self.conn.execute("SELECT image_path FROM notes WHERE board_id = ?", (row["id"],))]
            self.conn.execute("DELETE FROM notes WHERE board_id = ?", (row["id"],))
            self.conn.execute("DELETE FROM groups WHERE board_id = ?", (row["id"],))
        elif kind == "note":
            images = [row["image_path"]]
        self.conn.execute(f"DELETE FROM {table} WHERE id = ?", (row["id"],))
        if kind != "link":
            self.conn.execute(_CLEAN_LINKS)
            self.conn.execute("DELETE FROM note_history WHERE note_id NOT IN (SELECT id FROM notes)")
        for name in images:
            self._remove_image_if_unused(name)
        self._uids.clear()

    # ------------------------------------------------------------ 第一次同步
    def _first_sync_cleanup(self, remote: dict[str, dict], res: SyncResult) -> None:
        """新裝置第一次同步：刪掉沒改過的使用說明，以及空白的預設佈告欄（別台已帶來佈告欄時）。"""
        guide = self._get("guide_uids", {}) or {}
        for uid, fp in (guide.items() if isinstance(guide, dict) else []):
            for table, kind in (("notes", "note"), ("groups", "group")):
                row = self.conn.execute(f"SELECT * FROM {table} WHERE uid = ?", (uid,)).fetchone()
                if row is None or ver_node(row["ver"]) != self.node:
                    continue
                text = (row["title"], row["body"]) if kind == "note" else (row["name"], "")
                if fingerprint(*text) == fp and not (kind == "note" and row["deleted"]):
                    self._delete(kind, row, res)
        remote_boards = {u for u, r in remote.items() if r["k"] == "board" and not r.get("x")}
        if not remote_boards:
            return
        for b in self.conn.execute("SELECT * FROM boards").fetchall():
            if b["uid"] in remote_boards or ver_node(b["ver"]) != self.node:
                continue
            used = self.conn.execute("SELECT (SELECT COUNT(*) FROM notes WHERE board_id = ?)"
                                     " + (SELECT COUNT(*) FROM groups WHERE board_id = ?)", (b["id"], b["id"])).fetchone()[0]
            if not used:
                self._delete("board", b, res)
