"""手機在同一個 Wi-Fi 時直接連到這台電腦同步（不需 OneDrive App 或其他同步 App）。

電腦在區網開一個小服務，把同步資料夾（sync_dir）提供給手機讀寫；同步規則、檔案格式和 sync.py 完全相同，
手機只是改用網路讀寫同一個資料夾。協定見 docs/sync-format.md 的「區網直連」。

安全：用配對碼（16 碼）推導金鑰，每個請求與回應都加密並驗證（HMAC-SHA256 計數器模式＋HMAC 驗證碼，
只用 Python 內建模組）；請求帶時間與亂數，重送的請求會被拒絕。手機只能寫入電腦以外的裝置資料夾。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

DEFAULT_PORT = 8765
DISCOVERY_PORT = 8766
DISCOVER_MSG = b"PINBOARD-DISCOVER 1"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"     # 去掉容易看錯的 0 O 1 I L
CODE_LEN = 16
MAX_BODY = 200 * 1024 * 1024
CLOCK_SKEW_MS = 10 * 60 * 1000


# ---------------------------------------------------------------- 配對碼與加密（手機版 LanSync.kt 相同）
def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def format_code(code: str) -> str:
    c = normalize_code(code)
    return "-".join(c[i:i + 4] for i in range(0, len(c), 4))


class Cipher:
    """加密＋驗證：金鑰 K = SHA256("PinBoard LAN v1|" + 配對碼)；
    密文 = nonce(16) + (明文 XOR HMAC(encK, nonce + 區塊序號) 串成的金鑰流) + HMAC(macK, nonce + 密文)(32)。"""

    def __init__(self, code: str):
        k = hashlib.sha256(("PinBoard LAN v1|" + normalize_code(code)).encode()).digest()
        self.enc = hmac.digest(k, b"enc", "sha256")
        self.mac = hmac.digest(k, b"mac", "sha256")

    def _stream(self, nonce: bytes, n: int) -> bytes:
        blocks = (n + 31) // 32
        return b"".join(hmac.digest(self.enc, nonce + struct.pack(">Q", i), "sha256") for i in range(blocks))[:n]

    def _xor(self, data: bytes, nonce: bytes) -> bytes:
        if not data:
            return b""
        ks = self._stream(nonce, len(data))
        return (int.from_bytes(data, "big") ^ int.from_bytes(ks, "big")).to_bytes(len(data), "big")

    def seal(self, plain: bytes) -> tuple[bytes, bytes]:
        nonce = os.urandom(16)
        ct = self._xor(plain, nonce)
        return nonce + ct + hmac.digest(self.mac, nonce + ct, "sha256"), nonce

    def open(self, blob: bytes) -> tuple[bytes, bytes]:
        """傳回 (明文, nonce)；驗證失敗丟出 ValueError。"""
        if len(blob) < 48:
            raise ValueError("資料太短")
        nonce, ct, tag = blob[:16], blob[16:-32], blob[-32:]
        if not hmac.compare_digest(tag, hmac.digest(self.mac, nonce + ct, "sha256")):
            raise ValueError("驗證失敗")
        return self._xor(ct, nonce), nonce


def pack(header: dict, data: bytes = b"") -> bytes:
    h = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return struct.pack(">I", len(h)) + h + data


def unpack(plain: bytes) -> tuple[dict, bytes]:
    n = struct.unpack(">I", plain[:4])[0]
    return json.loads(plain[4:4 + n].decode("utf-8")), plain[4 + n:]


# ---------------------------------------------------------------- 本機位址
def local_addresses() -> list[str]:
    """這台電腦在區網的 IPv4 位址（主要的排第一）。"""
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))           # 不會真的送出封包，只是讓系統選出對外的網卡
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in found and not ip.startswith("127.") and not ip.startswith("169.254."):
                found.append(ip)
    except OSError:
        pass
    return [ip for ip in found if not ip.startswith("127.")]


# ---------------------------------------------------------------- 服務
class LanServer:
    """區網同步服務。get_code / get_root 每次請求都重新讀（換配對碼、換資料夾不用重開）。

    begin(): 手機開始同步前呼叫，讓電腦先把自己的修改寫出（export(root)）；
    end(): 手機同步完，通知電腦讀入手機的修改（on_phone_done()）。
    """

    def __init__(self, get_code: Callable[[], str | None], get_root: Callable[[], Path | None],
                 my_node: Callable[[], str], export: Callable[[Path], None],
                 on_phone_done: Callable[[str], None], name: str | None = None, port: int = DEFAULT_PORT):
        self.get_code = get_code
        self.get_root = get_root
        self.my_node = my_node
        self.export = export
        self.on_phone_done = on_phone_done
        self.name = name or socket.gethostname()
        self.port = port
        self._httpd: ThreadingHTTPServer | None = None
        self._udp: socket.socket | None = None
        self._seen: dict[bytes, float] = {}
        self._seen_lock = threading.Lock()
        self.last_error = ""

    # ------------------------------------------------------------ 啟動、停止
    def start(self) -> bool:
        if self._httpd is not None:
            return True
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):  # noqa: N802
                server._handle(self)

            def log_message(self, *args):
                pass

        try:
            self._httpd = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
            self._httpd.daemon_threads = True
        except OSError as ex:
            self.last_error = f"無法使用連接埠 {self.port}：{ex}"
            self._httpd = None
            return False
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="lan-sync").start()
        try:
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            u.bind(("0.0.0.0", DISCOVERY_PORT))
            self._udp = u
            threading.Thread(target=self._discovery, daemon=True, name="lan-discovery").start()
        except OSError:
            self._udp = None                            # 找不到也可以手動輸入位址
        self.last_error = ""
        return True

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._udp is not None:
            try:
                self._udp.close()
            except OSError:
                pass
            self._udp = None

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def _discovery(self) -> None:
        u = self._udp
        while u is not None and self._udp is u:
            try:
                data, addr = u.recvfrom(256)
            except OSError:
                return
            if data.strip() == DISCOVER_MSG and self.get_code():
                reply = json.dumps({"pinboard": 1, "name": self.name, "port": self.port}, ensure_ascii=False)
                try:
                    u.sendto(reply.encode("utf-8"), addr)
                except OSError:
                    pass

    # ------------------------------------------------------------ 請求
    def _reply(self, h: BaseHTTPRequestHandler, status: int, body: bytes) -> None:
        h.send_response(status)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    def _fresh(self, nonce: bytes, t: int) -> bool:
        now = time.time()
        if abs(now * 1000 - t) > CLOCK_SKEW_MS:
            return False
        with self._seen_lock:
            for k in [k for k, v in self._seen.items() if now - v > CLOCK_SKEW_MS / 1000 * 2]:
                del self._seen[k]
            if nonce in self._seen:
                return False
            self._seen[nonce] = now
        return True

    def _handle(self, h: BaseHTTPRequestHandler) -> None:
        code = self.get_code()
        if h.path != "/pb" or not code:
            return self._reply(h, 404, b"")
        try:
            n = int(h.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            return self._reply(h, 413, b"")
        blob = h.rfile.read(n)
        cipher = Cipher(code)
        try:
            plain, nonce = cipher.open(blob)
            hdr, data = unpack(plain)
        except (ValueError, struct.error, json.JSONDecodeError):
            return self._reply(h, 403, b"")                 # 配對碼不對（或資料被改過）
        if not self._fresh(nonce, int(hdr.get("t", 0))):
            return self._reply(h, 403, b"")
        try:
            out, payload = self._op(hdr, data)
            out["ok"] = True
        except Exception as ex:  # noqa: BLE001 - 錯誤訊息加密後傳回手機
            out, payload = {"ok": False, "error": str(ex) or type(ex).__name__}, b""
        out["re"] = nonce.hex()                             # 綁定這個請求，舊的回應不能拿來重送
        body, _ = cipher.seal(pack(out, payload))
        self._reply(h, 200, body)

    def _path(self, root: Path, rel: str, write: bool = False) -> Path:
        parts = [p for p in str(rel).replace("\\", "/").split("/") if p]
        if not parts or any(p in (".", "..") or ":" in p for p in parts):
            raise ValueError("路徑不正確")
        if write and (parts[0] == self.my_node() or len(parts) < 2):
            raise ValueError("只能寫入手機自己的資料夾")
        return root.joinpath(*parts)

    def _tree(self, root: Path) -> dict:
        out: dict[str, list] = {}
        if not root.is_dir():
            return out
        for dirpath, dirnames, filenames in os.walk(root):
            base = Path(dirpath)
            for d in dirnames:
                out[(base / d).relative_to(root).as_posix()] = [1, 0, 0]
            for f in filenames:
                if f.endswith(".part"):
                    continue
                p = base / f
                try:
                    st = p.stat()
                except OSError:
                    continue
                out[p.relative_to(root).as_posix()] = [0, st.st_size, int(st.st_mtime * 1000)]
        return out

    def _op(self, hdr: dict, data: bytes) -> tuple[dict, bytes]:
        op = hdr.get("op")
        if op == "hello":
            return {"name": self.name, "node": self.my_node()}, b""
        root = self.get_root()
        if root is None:
            raise RuntimeError("電腦上還沒有設定同步資料夾")
        if op == "begin":
            root.mkdir(parents=True, exist_ok=True)
            self.export(root)                               # 先把電腦的修改寫出，手機才讀得到最新的
            return {"name": self.name, "tree": self._tree(root)}, b""
        if op == "tree":
            return {"tree": self._tree(root)}, b""
        if op == "read":
            p = self._path(root, hdr.get("path", ""))
            if not p.is_file():
                return {"missing": True}, b""
            return {}, p.read_bytes()
        if op == "write":
            p = self._path(root, hdr.get("path", ""), write=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".part")
            tmp.write_bytes(data)
            os.replace(tmp, p)
            st = p.stat()
            return {"size": st.st_size, "mtime": int(st.st_mtime * 1000)}, b""
        if op == "delete":
            p = self._path(root, hdr.get("path", ""), write=True)
            if p.is_file():
                p.unlink()
            return {}, b""
        if op == "end":
            self.on_phone_done(str(hdr.get("device", "")))
            return {}, b""
        raise ValueError(f"不認得的操作：{op}")


# ---------------------------------------------------------------- 用戶端（測試與手機協定的參考實做）
class LanClient:
    def __init__(self, host: str, port: int, code: str, timeout: float = 30):
        self.url = (host, port)
        self.cipher = Cipher(code)
        self.timeout = timeout

    def call(self, op: str, data: bytes = b"", **fields) -> tuple[dict, bytes]:
        import http.client
        hdr = {"op": op, "t": int(time.time() * 1000), **fields}
        body, nonce = self.cipher.seal(pack(hdr, data))
        conn = http.client.HTTPConnection(*self.url, timeout=self.timeout)
        try:
            conn.request("POST", "/pb", body, {"Content-Type": "application/octet-stream"})
            r = conn.getresponse()
            raw = r.read()
        finally:
            conn.close()
        if r.status == 403:
            raise PermissionError("配對碼不對")
        if r.status != 200:
            raise ConnectionError(f"HTTP {r.status}")
        plain, _ = self.cipher.open(raw)
        out, payload = unpack(plain)
        if out.get("re") != nonce.hex():
            raise ValueError("回應不符")
        if not out.get("ok"):
            raise RuntimeError(out.get("error", "失敗"))
        return out, payload
