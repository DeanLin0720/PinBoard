"""匯出／匯入：把選取的便利貼（或群組連同子群組、裡面的便利貼與彼此的連線）存成 .pinboard 檔，
再匯入到任何佈告欄。檔案是 zip：pinboard.json（資料）＋ images/（用到的圖片，含只記路徑的原圖）。"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

FORMAT = "pinboard-export"
VERSION = 1
EXT = ".pinboard"
FILTER = f"PinBoard 匯出檔 (*{EXT})"

NOTE_FIELDS = ("type", "color", "title", "body", "x", "y", "width", "z", "hide_preview", "tags", "pinned",
               "due_at", "repeat", "ocr_text", "unfold")
GROUP_FIELDS = ("name", "color", "x", "y", "width", "height", "z", "collapsed")


class ImportError_(Exception):
    """檔案不是 PinBoard 匯出檔或已損毀。"""


def write_package(path: str | Path, storage, notes: list, groups: list, links: list) -> dict:
    """notes：Note 物件；groups：Group 物件（collapsed 群組的 hidden_ids 會換成匯出檔內的編號）；
    links：(起點, 終點)，端點是便利貼 id 或 ("g", 群組 id)，兩端都要在匯出範圍內。回傳 {notes, groups, links, images} 筆數。"""
    path = Path(path)
    nid = {n.id: k for k, n in enumerate(notes)}
    gid = {g.id: k for k, g in enumerate(groups)}
    images: dict[str, str] = {}          # 原本的 image_path → 匯出檔裡的名稱
    files: list[tuple[Path, str]] = []
    out_notes = []
    for n in notes:
        d = {f: getattr(n, f) for f in NOTE_FIELDS}
        d["id"] = nid[n.id]
        if n.image_path:
            name = images.get(n.image_path)
            if name is None:
                src = storage.image_file(n.image_path)
                if src is not None and src.is_file():
                    name = f"images/{len(images)}{src.suffix.lower() or '.png'}"
                    files.append((src, name))
                else:
                    name = ""
                images[n.image_path] = name
            d["image"] = name
        out_notes.append(d)
    out_groups = []
    for g in groups:
        d = {f: getattr(g, f) for f in GROUP_FIELDS}
        d["id"] = gid[g.id]
        d["parent"] = gid.get(g.parent_id) if g.parent_id is not None else None
        if g.collapsed:
            d["hidden"] = [nid[int(x)] for x in (g.hidden_ids or "").split(",")
                           if x.strip().isdigit() and int(x) in nid]
        out_groups.append(d)

    def end(key):
        return ["g", gid[key[1]]] if isinstance(key, tuple) else ["n", nid[key]]

    out_links = [[end(a), end(b)] for a, b in links]
    data = {"format": FORMAT, "version": VERSION, "notes": out_notes, "groups": out_groups, "links": out_links}
    tmp = path.with_name(path.name + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("pinboard.json", json.dumps(data, ensure_ascii=False, indent=1))
        for src, name in files:
            z.write(src, name, compress_type=zipfile.ZIP_STORED)   # 圖片本來就壓縮過
    tmp.replace(path)
    return {"notes": len(out_notes), "groups": len(out_groups), "links": len(out_links), "images": len(files)}


def read_package(path: str | Path) -> tuple[dict, zipfile.ZipFile]:
    """讀出資料；回傳 (資料, 開著的 zip)，呼叫端用完要關閉 zip。"""
    try:
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as e:
        raise ImportError_("不是 PinBoard 匯出檔") from e
    try:
        data = json.loads(z.read("pinboard.json").decode("utf-8"))
        if data.get("format") != FORMAT:
            raise ValueError
        if int(data.get("version", 0)) > VERSION:
            raise ImportError_("這個匯出檔是較新版本的 PinBoard 建立的，請先更新程式")
        for key in ("notes", "groups", "links"):
            if not isinstance(data.get(key, []), list):
                raise ValueError
    except ImportError_:
        z.close()
        raise
    except (KeyError, ValueError, TypeError, UnicodeDecodeError) as e:
        z.close()
        raise ImportError_("不是 PinBoard 匯出檔或檔案已損毀") from e
    return data, z


def extract_image(z: zipfile.ZipFile, name: str, storage) -> str | None:
    """把匯出檔裡的圖片複製進 images/，回傳新檔名。"""
    if not name or not name.startswith("images/"):
        return None
    try:
        raw = z.read(name)
    except KeyError:
        return None
    new = storage.new_image_name(Path(name).suffix or ".png")
    (storage.images_dir / new).write_bytes(raw)
    return new
