"""同步資料格式（sync_schema.py）的測試：..\\..\\Scripts\\python.exe -m unittest discover -s tests"""
from __future__ import annotations

import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import storage as st          # noqa: E402
from app import sync_schema            # noqa: E402

VER_RE = re.compile(r"^\d{13}-\d{6}-[0-9a-f]{16}$")
UID_RE = re.compile(r"^[0-9a-f]{32}$")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        for s in getattr(self, "_open", []):
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
        self.tmp.cleanup()

    def open(self) -> st.Storage:
        s = st.Storage(self.dir)
        self._open = getattr(self, "_open", []) + [s]
        return s

    @staticmethod
    def row(s, table, i):
        return s.conn.execute(f"SELECT uid, ver FROM {table} WHERE id = ?", (i,)).fetchone()


class NewDatabase(Base):
    def test_insert_gets_uid_and_ver(self):
        s = self.open()
        n = s.add_note("text", title="a")
        self.assertRegex(n.uid, UID_RE)
        self.assertRegex(n.ver, VER_RE)
        g = s.add_group("g", "yellow", 0, 0, 100, 100) if hasattr(s, "add_group") else None
        b = s.add_board("b2")
        self.assertRegex(b.uid, UID_RE)
        n2 = s.add_note("text", title="b")
        lid = s.add_link(n.id, n2.id)
        uid, ver = self.row(s, "links", lid)
        self.assertRegex(uid, UID_RE)
        self.assertRegex(ver, VER_RE)
        uids = [r[0] for t in ("notes", "groups", "boards", "links") for r in s.conn.execute(f"SELECT uid FROM {t}")]
        self.assertEqual(len(uids), len(set(uids)))
        del g

    def test_update_changes_ver_only_on_real_change(self):
        s = self.open()
        n = s.add_note("text", title="a")
        v0 = n.ver
        s.update_note(n.id, title="b")
        v1 = s.get_note(n.id).ver
        self.assertGreater(v1, v0)
        s.update_note(n.id, title="b")                       # 內容沒變（只有 updated_at）
        self.assertEqual(s.get_note(n.id).ver, v1)
        s.set_z(n.id, 99)                                   # 不經過 updated_at 的修改也算
        self.assertGreater(s.get_note(n.id).ver, v1)

    def test_explicit_ver_is_kept(self):
        """同步合併時寫入別台的 ver，觸發器不能蓋掉。"""
        s = self.open()
        n = s.add_note("text", title="a")
        remote = "0000000000001-000000-ffffffffffffffff"
        s.conn.execute("UPDATE notes SET title = 'x', ver = ? WHERE id = ?", (remote, n.id))
        self.assertEqual(s.get_note(n.id).ver, remote)
        s.conn.execute("INSERT INTO notes (type, created_at, updated_at, uid, ver) VALUES ('text', 't', 't', ?, ?)",
                       ("a" * 32, remote))
        self.assertEqual(s.conn.execute("SELECT ver FROM notes WHERE uid = ?", ("a" * 32,)).fetchone()[0], remote)

    def test_bulk_update_gives_increasing_vers(self):
        s = self.open()
        ids = [s.add_note("text", title=str(i)).id for i in range(50)]
        s.update_positions([(i, 10.0 + k, 20.0) for k, i in enumerate(ids)])
        vers = [s.get_note(i).ver for i in ids]
        self.assertEqual(len(set(vers)), len(vers))
        self.assertEqual(vers, sorted(vers))

    def test_clock_never_goes_back(self):
        s = self.open()
        n = s.add_note("text", title="a")
        future = 9_000_000_000_000                         # 很遠的未來（模擬時鐘曾經超前）
        s.conn.execute("UPDATE sync_clock SET ms = ?, c = 5", (future,))
        s.update_note(n.id, title="b")
        v = s.get_note(n.id).ver
        self.assertTrue(v.startswith(f"{future:013d}-000006-"), v)

    def test_deletes_leave_tombstones(self):
        s = self.open()
        a, b = s.add_note("text", title="a"), s.add_note("text", title="b")
        lid = s.add_link(a.id, b.id)
        link_uid = self.row(s, "links", lid)[0]
        s.remove_link(lid)
        s.soft_delete([a.id])
        s.delete_forever([a.id])
        b2 = s.add_board("x")
        s.delete_board(b2.id)
        kinds = dict(s.conn.execute("SELECT uid, kind FROM tombstones"))
        self.assertEqual(kinds.get(link_uid), "link")
        self.assertEqual(kinds.get(a.uid), "note")
        self.assertEqual(kinds.get(b2.uid), "board")
        for ver in (r[0] for r in s.conn.execute("SELECT ver FROM tombstones")):
            self.assertRegex(ver, VER_RE)

    def test_reopen_keeps_node_and_ver(self):
        s = self.open()
        n = s.add_note("text", title="a")
        node = sync_schema.node(s.conn)
        s.close()
        s2 = self.open()
        self.assertEqual(sync_schema.node(s2.conn), node)
        self.assertEqual(s2.get_note(n.id).ver, n.ver)
        self.assertEqual(s2.get_note(n.id).uid, n.uid)

    def test_other_machine_gets_new_node(self):
        s = self.open()
        node = sync_schema.node(s.conn)
        s.close()
        with mock.patch.object(st.platform, "node", return_value="another-pc"):
            s2 = self.open()
        self.assertNotEqual(sync_schema.node(s2.conn), node)
        n = s2.add_note("text", title="x")
        self.assertTrue(n.ver.endswith(sync_schema.node(s2.conn)))


OLD_ROWS = """
INSERT INTO boards (id, name, sort, created_at) VALUES (1, '佈告欄', 0, '2026-11-01T09:00:00');
INSERT INTO notes (id, type, title, x, y, width, z, created_at, updated_at)
    VALUES (1, 'text', 'a', 0, 0, 240, 1, '2026-11-01T09:00:00', '2026-11-02T10:30:15');
INSERT INTO notes (id, type, title, x, y, width, z, created_at, updated_at)
    VALUES (2, 'text', 'b', 0, 0, 240, 2, '2026-11-01T09:00:00', '2026-11-03T08:00:00');
INSERT INTO groups (id, name, x, y, created_at, updated_at) VALUES (1, 'g', 0, 0, '2026-11-01T09:00:00', '2026-11-04T09:00:00');
INSERT INTO links (id, src, dst, created_at) VALUES (1, 1, 2, '2026-11-05T09:00:00');
"""


class OldDatabase(Base):
    def make_old(self):
        conn = sqlite3.connect(self.dir / "pinboard.db")
        conn.executescript(st.SCHEMA + OLD_ROWS)
        conn.commit()
        conn.close()

    def test_migration(self):
        self.make_old()
        s = self.open()
        n = s.get_note(1)
        self.assertRegex(n.uid, UID_RE)
        self.assertRegex(n.ver, VER_RE)
        # ver 的毫秒是 updated_at（本機時間）換成 UTC
        expect = int(datetime.fromisoformat("2026-11-02T10:30:15").astimezone(timezone.utc).timestamp() * 1000)
        self.assertEqual(int(n.ver[:13]), expect)
        self.assertLess(s.get_note(1).ver, s.get_note(2).ver)
        for t in ("notes", "groups", "boards", "links"):
            for uid, ver in s.conn.execute(f"SELECT uid, ver FROM {t}"):
                self.assertRegex(uid, UID_RE)
                self.assertRegex(ver, VER_RE)
        # 升級前有備份
        self.assertTrue(any("before-upgrade" in p.name for p in s.list_backups()))
        # 舊資料轉換後，新的修改比所有舊的 ver 都新
        s.update_note(1, title="new")
        newest = max(r[0] for r in s.conn.execute("SELECT ver FROM notes WHERE id != 1"))
        self.assertGreater(s.get_note(1).ver, newest)

    def test_migration_is_idempotent(self):
        self.make_old()
        s = self.open()
        before = list(s.conn.execute("SELECT id, uid, ver FROM notes ORDER BY id"))
        s.close()
        s2 = self.open()
        self.assertEqual(list(s2.conn.execute("SELECT id, uid, ver FROM notes ORDER BY id")), before)
        self.assertEqual(s2.conn.execute("SELECT COUNT(*) FROM tombstones").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
