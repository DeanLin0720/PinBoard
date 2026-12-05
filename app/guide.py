"""使用說明：第一次啟動時放在佈告欄上的一組便利貼（之後可從空白處右鍵「使用說明」再叫出來）。"""
from __future__ import annotations

GUIDE_KIND = "guide"
GUIDE_NAME = "使用說明"
NOTE_W = 300.0
GAP = 16.0
PAD = 20.0
HEADER = 24.0

# (顏色, 標題, 內文)：依欄排列，每欄由上到下
GUIDE_COLUMNS = [
    [
        ("yellow", "👋 歡迎使用 PinBoard",
         "把文字、網址、圖片、檔案貼在一整片佈告欄上，隨意拖曳整理。\n\n"
         "- **雙擊**便利貼：編輯\n"
         "- **右鍵**便利貼或空白處：所有功能都在這裡\n"
         "- 看完可以刪掉這個群組（群組標題右鍵 →「刪除群組與其中的便利貼」）\n"
         "- 之後想再看：空白處右鍵 →「使用說明」"),
        ("green", "➕ 新增便利貼",
         "- `Ctrl+N` 新增文字便利貼\n"
         "- `Ctrl+V` 貼上文字、網址、截圖或檔案\n"
         "- 從檔案總管或瀏覽器**直接拖進來**\n"
         "- 空白處右鍵 →「從範本新增」：待辦、會議紀錄…\n"
         "- `Ctrl+Shift+V` 剪貼簿歷史：最近複製過的內容"),
    ],
    [
        ("blue", "🗂 整理",
         "- 把一張便利貼**拖到另一張上面**放開 → 建立群組\n"
         "- 群組裡可以隨意擺放，框會自動長大；右鍵「整理與排序 → 自動整理」排整齊；`Ctrl+G` 新增空群組\n"
         "- 空白處拖曳**框選**多張；`Ctrl+D` 建立副本；`Ctrl+E` 匯出，空白處右鍵「匯入資料…」\n"
         "- 拖曳便利貼**右緣**調整寬度\n"
         "- 拖曳時會**吸附格點**；按住 `Alt` 自由移動\n"
         "- 多選後右鍵「對齊與分佈」\n"
         "- 右鍵「連線」畫箭頭，拖曳線段調整路線；「釘選」固定位置\n"
         "- 中鍵拖動畫面；`Ctrl+滾輪` 縮放"),
        ("pink", "✅ 清單與提醒",
         "- [ ] 用 `- [ ]` 開頭寫勾選清單\n"
         "- [x] 勾選完成的項目會劃掉\n\n"
         "點方框勾選；按住項目左側拖曳可排序。\n\n"
         "支援 `# 標題`、`**粗體**`、`==螢光==`、`- 項目`、`1. 編號`、`> 引用`、[連結](https://doc.qt.io)\n\n"
         "編輯框勾「提醒」設定時間（可每天／每週重複），時間到會跳出 Windows 通知。"),
    ],
    [
        ("purple", "🔎 找東西",
         "- `Ctrl+F` 搜尋：內文、網址、標籤，連**圖片裡的文字**都找得到\n"
         "- 搜尋列可依類型或 #標籤 篩選\n"
         "- 多個佈告欄：空白處右鍵「佈告欄」，`Ctrl+Tab` 切換\n"
         "- 左下角有小地圖，點擊可快速移動畫面"),
        ("orange", "🛟 不怕弄丟",
         "- `Ctrl+Z` 復原刪除、移動與整理\n"
         "- 刪除的便利貼在「垃圾桶」保留 7 天\n"
         "- 「封存」收起不常用的便利貼或整個群組\n"
         "- 右鍵「修改歷史」還原舊內容\n"
         "- 每天自動備份到程式旁的 backups 資料夾，也可以在「備份」裡開啟同時備份到 OneDrive\n\n"
         "空白處右鍵「外觀」可切換淺色主題、字體大小。"),
    ],
]


def add_guide(storage, x: float, y: float) -> tuple[int, list[int]]:
    """在目前佈告欄 (x, y) 建立「使用說明」群組與便利貼，回傳 (群組 id, [便利貼 id])。
    群組大小與便利貼高度之後由佈告欄的自動排列決定。"""
    cols = len(GUIDE_COLUMNS)
    width = PAD * 2 + cols * NOTE_W + (cols - 1) * GAP
    group = storage.add_group(name=GUIDE_NAME, color="yellow", x=x, y=y, width=width, height=600.0,
                              kind=GUIDE_KIND)
    z = storage.max_z()
    ids = []
    for c, column in enumerate(GUIDE_COLUMNS):
        nx = x + PAD + c * (NOTE_W + GAP)
        for r, (color, title, body) in enumerate(column):
            z += 1
            # 先用寬鬆的間距放好上下順序，載入時會依實際高度重新排列
            note = storage.add_note(type="text", title=title, body=body, color=color,
                                    x=nx, y=y + HEADER + PAD / 2 + r * 60.0, width=NOTE_W, z=z)
            ids.append(note.id)
    return group.id, ids
