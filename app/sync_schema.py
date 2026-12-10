"""同步用的資料格式（OneDrive 兩邊同步的第一階段）。Android 版的 SyncSchema.kt 是同一套 SQL，兩邊要一起改。

- notes、groups、boards、links 都有 `uid`（全域唯一 id，32 個十六進位字元）與 `ver`（混合邏輯時鐘）。
  本機仍用數字 id；同步時用 uid。
- `ver` 的格式是「毫秒(13 位)-計數(6 位)-裝置」，直接比字串大小就是先後順序。
  電腦時鐘倒退時毫秒不會變小，只增加計數，所以不會被較早的修改蓋掉。
- 這些都由 SQLite 觸發器維護，既有的新增、修改、刪除程式不用改：
  - 新增時 uid 或 ver 是空的就自動補上。
  - 修改時只要有欄位真的改變（不含 updated_at）且沒有自己指定 ver，就換新的 ver；
    同步合併時寫入別台的 ver，觸發器不會蓋掉。
  - 刪除時把 uid 記到 `tombstones`，別台才知道要刪。
- `sync_clock` 只有一列：時鐘狀態、這台裝置的代號 node，以及 host（哪一台機器）。
  資料庫被複製到別的機器（還原手機匯出的資料庫等）時 host 不同，就換一個新的 node。
"""
from __future__ import annotations

import secrets
import sqlite3

# (資料表, 刪除紀錄的種類, 舊資料轉換時用來推算 ver 的時間欄位)
TABLES = (("notes", "note", "updated_at"),
          ("groups", "group", "updated_at"),
          ("boards", "board", "created_at"),
          ("links", "link", "created_at"))

# 修改這些欄位不算內容變更
IGNORED = {"id", "uid", "ver", "updated_at", "created_at"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_clock (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    ms    INTEGER NOT NULL DEFAULT 0,      -- 最後發出的時間（毫秒，UTC）
    c     INTEGER NOT NULL DEFAULT 0,      -- 同一毫秒內的計數
    node  TEXT NOT NULL DEFAULT '',        -- 這台裝置的代號
    host  TEXT NOT NULL DEFAULT ''         -- node 屬於哪一台機器
);
CREATE TABLE IF NOT EXISTS tombstones (
    uid   TEXT PRIMARY KEY,
    kind  TEXT NOT NULL,                   -- note / group / board / link
    ver   TEXT NOT NULL
);
"""

NOW_MS = "CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER)"
TICK = f"UPDATE sync_clock SET c = CASE WHEN {NOW_MS} > ms THEN 0 ELSE c + 1 END, ms = MAX(ms, {NOW_MS});"
VER = "(SELECT printf('%013d-%06d-%s', ms, c, node) FROM sync_clock)"
NEW_UID = "lower(hex(randomblob(16)))"


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def trigger_sql(table: str, kind: str, columns: list[str]) -> list[str]:
    """這張表的三個觸發器（每次開啟都重建，欄位有增減時會跟著更新）。"""
    changed = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in columns if c not in IGNORED) or "0"
    return [
        f"CREATE TRIGGER sync_{table}_ins AFTER INSERT ON {table} WHEN NEW.uid = '' OR NEW.ver = '' BEGIN"
        f" {TICK}"
        f" UPDATE {table} SET uid = CASE WHEN uid = '' THEN {NEW_UID} ELSE uid END,"
        f" ver = CASE WHEN ver = '' THEN {VER} ELSE ver END WHERE id = NEW.id;"
        " END",
        f"CREATE TRIGGER sync_{table}_upd AFTER UPDATE ON {table} WHEN NEW.ver IS OLD.ver AND ({changed}) BEGIN"
        f" {TICK}"
        f" UPDATE {table} SET ver = {VER} WHERE id = NEW.id;"
        " END",
        f"CREATE TRIGGER sync_{table}_del AFTER DELETE ON {table} WHEN OLD.uid != '' BEGIN"
        f" {TICK}"
        f" INSERT OR REPLACE INTO tombstones (uid, kind, ver) VALUES (OLD.uid, '{kind}', {VER});"
        " END",
    ]


def upgrade(conn: sqlite3.Connection, host: str) -> bool:
    """補上同步用的欄位、資料表與觸發器。回傳這次是否第一次加上 uid（呼叫端可先備份）。
    在呼叫端的其他欄位轉換之後執行；不會 commit。"""
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT node, host FROM sync_clock WHERE id = 1").fetchone()
    if row is None:
        conn.execute("INSERT INTO sync_clock (id, ms, c, node, host) VALUES (1, 0, 0, ?, ?)",
                     (secrets.token_hex(8), host))
    elif row[1] != host or not row[0]:
        conn.execute("UPDATE sync_clock SET node = ?, host = ? WHERE id = 1", (secrets.token_hex(8), host))

    added = False
    for table, kind, ts_col in TABLES:
        for t in ("ins", "upd", "del"):
            conn.execute(f"DROP TRIGGER IF EXISTS sync_{table}_{t}")
        cols = _columns(conn, table)
        for name in ("uid", "ver"):
            if name not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
                added = True
        # 舊資料：補 uid；ver 用原本的修改時間（本機時間換成 UTC），計數 0
        conn.execute(f"UPDATE {table} SET uid = {NEW_UID} WHERE uid = ''")
        conn.execute(
            f"UPDATE {table} SET ver = printf('%013d-%06d-%s',"
            f" COALESCE(CAST(ROUND((julianday({ts_col}, 'utc') - 2440587.5) * 86400000) AS INTEGER), 0), 0,"
            f" (SELECT node FROM sync_clock)) WHERE ver = ''")
        conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_uid ON {table}(uid)")
        # 時鐘不能比資料裡最新的 ver 還早
        conn.execute(f"UPDATE sync_clock SET ms = MAX(ms, COALESCE((SELECT MAX(CAST(substr(ver, 1, 13) AS INTEGER))"
                     f" FROM {table}), 0))")
        for sql in trigger_sql(table, kind, _columns(conn, table)):
            conn.execute(sql)
    return added


def node(conn: sqlite3.Connection) -> str:
    return conn.execute("SELECT node FROM sync_clock WHERE id = 1").fetchone()[0]
