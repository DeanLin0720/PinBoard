"""同步引擎（sync.py）測試：兩、三個資料夾（模擬不同裝置）透過同一個同步根目錄互相同步。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import storage as st          # noqa: E402
from app import sync                   # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4"
       b"\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x35\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82")


class Device:
    def __init__(self, base: Path, name: str, root: Path, seed: bool = False):
        self.storage = st.Storage(base / name)
        if seed:
            st.seed_samples(self.storage)
        self.root = root

    def sync(self) -> sync.SyncResult:
        return sync.SyncEngine(self.storage.conn, self.storage.images_dir, self.root, device_name="t").sync()

    def by_uid(self, table, uid):
        return self.storage.conn.execute(f"SELECT * FROM {table} WHERE uid = ?", (uid,)).fetchone()

    def note(self, uid):
        r = self.by_uid("notes", uid)
        return self.storage.get_note(r["id"]) if r else None

    def count(self, table, where="1"):
        return self.storage.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "OneDrive" / "sync"
        self.devices = []

    def tearDown(self):
        for d in self.devices:
            try:
                d.storage.close()
            except Exception:  # noqa: BLE001
                pass
        self.tmp.cleanup()

    def device(self, name, seed=False) -> Device:
        d = Device(self.base, name, self.root, seed)
        self.devices.append(d)
        return d

    def both(self, a, b, rounds=1):
        for _ in range(rounds):
            a.sync()
            b.sync()
            a.sync()


class Basic(Base):
    def test_add_and_edit_both_ways(self):
        a, b = self.device("A"), self.device("B")
        n = a.storage.add_note("text", title="買牛奶", body="兩瓶 😀", x=10, y=20)
        self.both(a, b)
        nb = b.note(n.uid)
        self.assertIsNotNone(nb)
        self.assertEqual((nb.title, nb.body, nb.x, nb.y), ("買牛奶", "兩瓶 😀", 10, 20))
        self.assertEqual(nb.ver, n.ver)
        b.storage.update_note(nb.id, title="買豆漿")
        self.both(b, a)
        self.assertEqual(a.note(n.uid).title, "買豆漿")
        self.assertEqual(a.note(n.uid).ver, b.note(n.uid).ver)

    def test_no_echo(self):
        a, b = self.device("A"), self.device("B")
        a.storage.add_note("text", title="x")
        a.sync()
        r = b.sync()
        self.assertEqual(r.applied, 1 + 1)          # 便利貼與預設佈告欄
        self.assertEqual(b.sync().exported, 0)       # 收到的不會再寫出去
        self.assertEqual(a.sync().applied, 0)

    def test_boards_groups_links_and_refs(self):
        a, b = self.device("A"), self.device("B")
        b2 = a.storage.add_board("工作")
        a.storage.set_current_board(b2.id)
        parent = a.storage.add_group(name="上層", x=0, y=0)
        child = a.storage.add_group(name="子群組", x=10, y=40)
        n1 = a.storage.add_note("text", title="一", x=20, y=60)
        n2 = a.storage.add_note("text", title="二", x=300, y=60)
        a.storage.update_group(child.id, parent_id=parent.id, hidden_ids=f"{n1.id},{n2.id}")
        a.storage.add_link(n1.id, n2.id)
        a.storage.add_link(n1.id, ("g", parent.id))
        self.both(a, b)
        gb = b.by_uid("groups", child.uid)
        pb = b.by_uid("groups", parent.uid)
        self.assertEqual(gb["parent_id"], pb["id"])
        ids = {b.by_uid("notes", n1.uid)["id"], b.by_uid("notes", n2.uid)["id"]}
        self.assertEqual({int(i) for i in gb["hidden_ids"].split(",")}, ids)
        self.assertEqual(b.by_uid("notes", n1.uid)["board_id"], b.by_uid("boards", b2.uid)["id"])
        self.assertEqual(b.count("links"), 2)
        kinds = {(r["src_kind"], r["dst_kind"]) for r in b.storage.conn.execute("SELECT * FROM links")}
        self.assertEqual(kinds, {("n", "n"), ("n", "g")})


class Conflicts(Base):
    def test_later_edit_wins_and_loser_kept_in_history(self):
        a, b = self.device("A"), self.device("B")
        n = a.storage.add_note("text", title="原本", body="")
        self.both(a, b)
        b.storage.update_note(b.note(n.uid).id, body="B 的修改")
        time.sleep(0.01)
        a.storage.update_note(n.id, body="A 的修改（較晚）")
        self.both(a, b)
        self.assertEqual(a.note(n.uid).body, "A 的修改（較晚）")
        self.assertEqual(b.note(n.uid).body, "A 的修改（較晚）")
        hist = b.storage.history(b.note(n.uid).id)
        self.assertIn("B 的修改", [h["body"] for h in hist])

    def test_delete_propagates(self):
        a, b = self.device("A"), self.device("B")
        n1 = a.storage.add_note("text", title="一")
        n2 = a.storage.add_note("text", title="二")
        lid = a.storage.add_link(n1.id, n2.id)
        self.both(a, b)
        self.assertEqual(b.count("links"), 1)
        a.storage.remove_link(lid)
        a.storage.soft_delete([n2.id])
        self.both(a, b)
        self.assertEqual(b.count("links"), 0)
        self.assertEqual(b.note(n2.uid).deleted, 1)
        a.storage.delete_forever([n2.id])
        self.both(a, b)
        self.assertIsNone(b.note(n2.uid))
        self.assertEqual(b.storage.conn.execute("SELECT kind FROM tombstones WHERE uid = ?", (n2.uid,)).fetchone()[0],
                         "note")

    def test_modify_after_delete_keeps_modification(self):
        a, b = self.device("A"), self.device("B")
        n = a.storage.add_note("text", title="x")
        self.both(a, b)
        a.storage.soft_delete([n.id])
        a.storage.delete_forever([n.id])
        time.sleep(0.01)
        b.storage.update_note(b.note(n.uid).id, title="之後改的")
        self.both(a, b)
        self.assertEqual(a.note(n.uid).title, "之後改的")
        self.assertEqual(b.note(n.uid).title, "之後改的")
        self.assertIsNone(a.storage.conn.execute("SELECT 1 FROM tombstones WHERE uid = ?", (n.uid,)).fetchone())

    def test_delete_after_modify_deletes(self):
        a, b = self.device("A"), self.device("B")
        n = a.storage.add_note("text", title="x")
        self.both(a, b)
        b.storage.update_note(b.note(n.uid).id, title="先改")
        time.sleep(0.01)
        a.storage.soft_delete([n.id])
        a.storage.delete_forever([n.id])
        self.both(a, b)
        self.assertIsNone(a.note(n.uid))
        self.assertIsNone(b.note(n.uid))

    def test_clock_follows_remote(self):
        a, b = self.device("A"), self.device("B")
        n = a.storage.add_note("text", title="x")
        a.storage.conn.execute("UPDATE sync_clock SET ms = ms + 3600000")   # A 的時鐘快一小時
        a.storage.update_note(n.id, title="A 改")
        self.both(a, b)
        b.storage.update_note(b.note(n.uid).id, title="B 之後改")              # B 的實際時間較早，但仍要贏
        self.both(a, b)
        self.assertEqual(a.note(n.uid).title, "B 之後改")


class Images(Base):
    def test_image_in_images_dir(self):
        a, b = self.device("A"), self.device("B")
        name = a.storage.new_image_name(".png")
        (a.storage.images_dir / name).write_bytes(PNG)
        n = a.storage.add_note("img", image_path=name)
        self.both(a, b)
        nb = b.note(n.uid)
        self.assertRegex(nb.image_path, sync.HASH_NAME)
        self.assertEqual((b.storage.images_dir / nb.image_path).read_bytes(), PNG)
        # B 改文字再傳回 A：A 仍用原本的圖片檔名
        b.storage.update_note(nb.id, title="有標題")
        self.both(b, a)
        self.assertEqual(a.note(n.uid).image_path, name)

    def test_external_image_same_path_exists(self):
        a, b = self.device("A"), self.device("B")
        ext = self.base / "照片.png"
        ext.write_bytes(PNG)
        n = a.storage.add_note("img", image_path=str(ext))
        self.both(a, b)
        self.assertEqual(b.note(n.uid).image_path, str(ext))      # 原檔在這台也存在且內容相同：照用原檔

    def test_external_image_keeps_path_on_origin(self):
        a, b = self.device("A"), self.device("B")
        ext = self.base / "外部" / "照片.png"
        ext.parent.mkdir()
        ext.write_bytes(PNG)
        n = a.storage.add_note("img", image_path=str(ext))
        a.sync()
        away = ext.with_name("暫時移走.png")
        ext.rename(away)                     # 模擬 B 是另一台電腦：沒有這個原檔
        b.sync()
        self.assertRegex(b.note(n.uid).image_path, sync.HASH_NAME)
        self.assertEqual((b.storage.images_dir / b.note(n.uid).image_path).read_bytes(), PNG)
        away.rename(ext)
        b.storage.update_note(b.note(n.uid).id, title="改")
        self.both(b, a)
        self.assertEqual(a.note(n.uid).image_path, str(ext))

    def test_late_image_fetched_later(self):
        a, b = self.device("A"), self.device("B")
        name = a.storage.new_image_name(".png")
        (a.storage.images_dir / name).write_bytes(PNG)
        n = a.storage.add_note("img", image_path=name)
        a.sync()
        img_dir = self.root / a.storage.conn.execute("SELECT node FROM sync_clock").fetchone()[0] / "images"
        hidden = img_dir.with_name("images_hidden")
        img_dir.rename(hidden)                     # OneDrive 還沒把圖片傳到
        r = b.sync()
        self.assertEqual(r.missing_images, 1)
        self.assertIsNotNone(b.note(n.uid))
        hidden.rename(img_dir)
        self.assertEqual(b.sync().missing_images, 0)
        self.assertEqual((b.storage.images_dir / b.note(n.uid).image_path).read_bytes(), PNG)


class Delivery(Base):
    def node(self, d):
        return d.storage.conn.execute("SELECT node FROM sync_clock").fetchone()[0]

    def test_out_of_order_waits_for_gap(self):
        a, b = self.device("A"), self.device("B")
        n1 = a.storage.add_note("text", title="一")
        a.sync()
        b.sync()
        log = self.root / self.node(a) / "log"
        a.storage.update_note(n1.id, title="一改")
        a.sync()
        n2 = a.storage.add_note("text", title="二")
        a.sync()
        f2 = log / "00000002.jsonl"
        f2.rename(log / "x.tmp")                   # 第 2 個檔還沒到、第 3 個先到
        b.sync()
        self.assertEqual(b.note(n1.uid).title, "一")
        self.assertIsNone(b.note(n2.uid))
        (log / "x.tmp").rename(f2)
        b.sync()
        self.assertEqual(b.note(n1.uid).title, "一改")
        self.assertIsNotNone(b.note(n2.uid))

    def test_new_device_uses_snapshot_after_logs_pruned(self):
        a, b = self.device("A"), self.device("B")
        n = a.storage.add_note("text", title="舊資料")
        a.sync()
        for i in range(3):
            a.storage.update_note(n.id, title=f"改 {i}")
            a.sync()
        # 舊紀錄檔已被清掉，只剩快照與最新的檔案
        mine = self.root / self.node(a)
        engine = sync.SyncEngine(a.storage.conn, a.storage.images_dir, self.root)
        old = time.time() - 30 * 86400
        for p in (mine / "log").iterdir():
            os.utime(p, (old, old))
        engine.write_snapshot(int(a.storage.get_setting("sync_seq")))
        a.storage.conn.commit()
        self.assertEqual(list((mine / "log").iterdir()), [])
        a.storage.update_note(n.id, title="最新")
        a.sync()
        b.sync()
        self.assertEqual(b.note(n.uid).title, "最新")

    def test_pending_reference(self):
        """連線先到、端點便利貼晚到：先放著，之後再套用。"""
        b = self.device("B")
        peer = self.root / "cccccccccccccccc"
        board_uid = b.storage.conn.execute("SELECT uid FROM boards").fetchone()[0]
        v = "1999999999999-000000-cccccccccccccccc"
        note = {"k": "note", "u": "n" * 32, "v": v, "d": {
            "type": "text", "color": "yellow", "title": "晚到", "body": "", "x": 0, "y": 0, "width": 240, "z": 1,
            "created_at": "2026-12-10T10:00:00", "updated_at": "2026-12-10T10:00:00", "board": board_uid, "img": None}}
        other = dict(note, u="m" * 32)
        link = {"k": "link", "u": "l" * 32, "v": v, "d": {"src_kind": "n", "dst_kind": "n", "src": "n" * 32,
                                                          "dst": "m" * 32, "created_at": "x", "route": ""}}
        (peer / "log").mkdir(parents=True)
        (peer / "log" / "00000001.jsonl").write_text(json.dumps(link) + "\n" + json.dumps(other) + "\n", "utf-8")
        r = b.sync()
        self.assertEqual(r.pending, 1)
        self.assertEqual(b.count("links"), 0)
        (peer / "log" / "00000002.jsonl").write_text(json.dumps(note) + "\n", "utf-8")
        r = b.sync()
        self.assertEqual(r.pending, 0)
        self.assertEqual(b.count("links"), 1)


class FirstSync(Base):
    def test_new_device_drops_guide_and_empty_default_board(self):
        a = self.device("A", seed=True)
        a.storage.add_note("text", title="A 的資料")
        a.sync()
        b = self.device("B", seed=True)                 # 新裝置：有預設佈告欄與使用說明
        guide_b = set(b.storage.get_setting("guide_uids"))
        self.assertTrue(guide_b)
        self.both(b, a)
        self.assertEqual(b.count("boards"), 1)
        self.assertEqual(a.count("boards"), 1)
        uids_a = {r[0] for r in a.storage.conn.execute("SELECT uid FROM notes UNION SELECT uid FROM groups")}
        self.assertFalse(uids_a & guide_b)               # B 的使用說明沒有傳到 A
        self.assertEqual(a.count("notes"), b.count("notes"))

    def test_edited_guide_is_kept(self):
        a = self.device("A")
        a.storage.add_note("text", title="A 的資料")
        a.sync()
        b = self.device("B", seed=True)
        guide = b.storage.get_setting("guide_uids")
        uid = next(u for u in guide if b.by_uid("notes", u) is not None)
        b.storage.update_note(b.by_uid("notes", uid)["id"], body="我改過了")
        self.both(b, a)
        self.assertIsNotNone(b.note(uid))
        self.assertIsNotNone(a.note(uid))

    def test_first_device_keeps_everything(self):
        a = self.device("A", seed=True)
        a.storage.add_board("空白的")
        a.sync()
        self.assertEqual(a.count("boards"), 2)
        self.assertGreater(a.count("notes"), 0)


if __name__ == "__main__":
    unittest.main()
