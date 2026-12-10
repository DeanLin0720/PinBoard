"""手機區網直連（app/lan_sync.py）：加密、驗證、服務的讀寫權限。"""
import http.client
import json
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import lan_sync, storage as st, sync  # noqa: E402

CODE = "ABCD-EFGH-JKMN-PQRS"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CipherTest(unittest.TestCase):
    def test_roundtrip_and_tamper(self):
        c = lan_sync.Cipher(CODE)
        for data in (b"", b"x", "便利貼 😀".encode() * 1000, bytes(range(256)) * 300):
            blob, nonce = c.seal(data)
            plain, n2 = c.open(blob)
            self.assertEqual(plain, data)
            self.assertEqual(nonce, n2)
        blob, _ = c.seal(b"hello world")
        bad = bytearray(blob)
        bad[20] ^= 1
        with self.assertRaises(ValueError):
            c.open(bytes(bad))
        with self.assertRaises(ValueError):
            lan_sync.Cipher("ZZZZ-EFGH-JKMN-PQRS").open(blob)

    def test_code_format(self):
        code = lan_sync.new_code()
        self.assertEqual(len(code), 16)
        self.assertTrue(all(ch in lan_sync.CODE_ALPHABET for ch in code))
        self.assertEqual(lan_sync.Cipher(code.lower()).enc, lan_sync.Cipher(lan_sync.format_code(code)).enc)

    def test_known_vector(self):
        """固定值：手機版 LanSyncTest 用同一組數字確認兩邊算出一樣的結果。"""
        c = lan_sync.Cipher(CODE)
        nonce = bytes(range(16))
        ct = c._xor(b"PinBoard", nonce)
        tag = __import__("hmac").digest(c.mac, nonce + ct, "sha256")
        self.assertEqual(ct.hex(), "829668bef32bc087")
        self.assertEqual(tag.hex()[:16], "8192b671283f47db")

    def test_speed(self):
        c = lan_sync.Cipher(CODE)
        data = bytes(5 * 1024 * 1024)
        t = time.perf_counter()
        c.open(c.seal(data)[0])
        self.assertLess(time.perf_counter() - t, 3.0)        # 5 MB 圖片來回加解密


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pinboard-lan-"))
        self.root = self.tmp / "sync"
        self.pc = st.Storage(self.tmp / "pc")
        self.pc.add_note("text", title="電腦的便利貼")
        conn = sqlite3.connect(self.pc.db_path)
        from app import sync_schema
        self.node = sync_schema.node(conn)
        conn.close()
        self.done = []
        self.exports = 0
        self.port = free_port()

        def export(root):
            self.exports += 1
            with sync.LOCK:
                conn = sqlite3.connect(self.pc.db_path, timeout=15)
                try:
                    sync.SyncEngine(conn, self.pc.images_dir, root).export_changes(sync.SyncResult())
                    conn.commit()
                finally:
                    conn.close()

        self.srv = lan_sync.LanServer(lambda: CODE, lambda: self.root, lambda: self.node, export,
                                      self.done.append, name="測試電腦", port=self.port)
        self.assertTrue(self.srv.start())
        self.client = lan_sync.LanClient("127.0.0.1", self.port, CODE)

    def tearDown(self):
        self.srv.stop()
        self.pc.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_phone_session(self):
        out, _ = self.client.call("hello")
        self.assertEqual(out["name"], "測試電腦")
        out, _ = self.client.call("begin")
        self.assertEqual(self.exports, 1)
        self.assertIn(f"{self.node}/device.json", out["tree"])
        self.assertIn(f"{self.node}/log/00000001.jsonl", out["tree"])
        _, data = self.client.call("read", path=f"{self.node}/log/00000001.jsonl")
        self.assertIn("電腦的便利貼", data.decode("utf-8"))
        out, _ = self.client.call("read", path=f"{self.node}/nothing.json")
        self.assertTrue(out.get("missing"))
        # 手機寫自己的資料夾
        out, _ = self.client.call("write", "圖片 😀".encode(), path="phone1/log/00000001.jsonl")
        self.assertEqual((self.root / "phone1/log/00000001.jsonl").read_text(encoding="utf-8"), "圖片 😀")
        self.assertFalse(any(p.name.endswith(".part") for p in self.root.rglob("*")))
        self.client.call("delete", path="phone1/log/00000001.jsonl")
        self.assertFalse((self.root / "phone1/log/00000001.jsonl").exists())
        self.client.call("end", device="Pixel")
        self.assertEqual(self.done, ["Pixel"])

    def test_refuses_bad_paths(self):
        for path in (f"{self.node}/device.json", "../evil.txt", "phone1/../../evil.txt", "C:/x", "evil.txt"):
            with self.assertRaises(RuntimeError, msg=path):
                self.client.call("write", b"x", path=path)
        self.assertFalse((self.tmp / "evil.txt").exists())

    def test_wrong_code_and_replay(self):
        with self.assertRaises(PermissionError):
            lan_sync.LanClient("127.0.0.1", self.port, "ZZZZ-ZZZZ-ZZZZ-ZZZZ").call("hello")
        # 同一個請求送兩次：第二次被拒絕
        c = lan_sync.Cipher(CODE)
        body, _ = c.seal(lan_sync.pack({"op": "hello", "t": int(time.time() * 1000)}))
        status = []
        for _ in range(2):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("POST", "/pb", body)
            status.append(conn.getresponse().status)
            conn.close()
        self.assertEqual(status, [200, 403])
        # 太舊的請求
        body, _ = c.seal(lan_sync.pack({"op": "hello", "t": int(time.time() * 1000) - 3600_000}))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/pb", body)
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()

    def test_discovery(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(3)
            s.sendto(lan_sync.DISCOVER_MSG, ("127.0.0.1", lan_sync.DISCOVERY_PORT))
            try:
                data, _ = s.recvfrom(512)
            except socket.timeout:
                self.skipTest("這台電腦的 8766 連接埠被占用")
        info = json.loads(data.decode("utf-8"))
        self.assertEqual(info, {"pinboard": 1, "name": "測試電腦", "port": self.port})


if __name__ == "__main__":
    unittest.main()
