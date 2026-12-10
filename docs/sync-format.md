# PinBoard 同步格式（Windows 與 Android 共用）

電腦版實做在 `app/sync.py`；手機版（另一個專案）照同一份規則實做，兩邊要一起改。資料庫裡的 `uid`、`ver`、`tombstones`、`sync_clock`
見 `app/sync_schema.py`（手機版用同一套 SQL）。

## 資料夾

```
<同步根目錄>/                       Windows：OneDrive\應用程式\PinBoard\sync（可自選）
                                    Android：同步 App（FolderSync 等）把上面那個資料夾雙向同步到手機上的資料夾，
                                    App 用系統「選擇資料夾」取得讀寫權限（選到上一層時自動用裡面的 sync）
  <node>/                           每台裝置一個資料夾，名稱是 sync_clock.node；只有那台裝置會寫
    device.json                     {"node", "name", "platform", "format": 1, "updated"}
    log/00000001.jsonl              變更紀錄，序號從 1 連續遞增；寫好就不再改
    snapshot.json                   完整快照（不一定有）
    images/<sha256><副檔名>          圖片，依內容命名，相同內容只放一份
```

- **只寫自己的資料夾**，所以 OneDrive 上不會有衝突副本。
- 每個檔案都先寫成 `<名稱>.part` 再改名，別台不會讀到寫一半的檔案（讀的時候忽略 `.part`）。
- 圖片先放、紀錄後放：看得到的紀錄，它用到的圖片一定已經在（OneDrive 仍可能晚到，見「圖片」）。

## 紀錄

變更紀錄檔每行一筆 JSON（UTF-8）：

| 鍵 | 說明 |
|---|---|
| `k` | 種類：`board`、`group`、`note`、`link` |
| `u` | uid |
| `v` | ver（混合邏輯時鐘 `毫秒13位-計數6位-node`，比字串大小即先後） |
| `x` | `1` 表示刪除（沒有 `d`） |
| `d` | 新增或修改：這筆的**完整內容**（不是只有改的欄位） |

`d` 的欄位就是資料表欄位（不含 `id`、`uid`、`ver`），但本機 id 換成 uid：

- board：`name`、`sort`、`created_at`
- group：資料表欄位，另外 `board_id`→`board`（uid）、`parent_id`→`parent`（uid 或 null）、
  `archived`（最上層群組 id，0 = 沒封存）→`archived`（uid 或 null）、`hidden_ids`→`hidden`（uid 陣列）、
  `archived_ids`→`archived_notes`（uid 陣列）
- note：資料表欄位，另外 `board_id`→`board`（uid），`image_path`→`img`：
  - `null`：沒有圖片
  - `{"h": sha256, "e": ".png", "p": 原檔路徑或 null}`：圖片內容已放在 `images/<h><e>`；
    `p` 是只記路徑的圖片在原本那台電腦的位置
  - `{"n": 名稱}`：本機找不到圖片檔（只傳名稱）
- link：`src_kind`、`dst_kind`（`n`／`g`）、`src`、`dst`（uid）、`created_at`、`route`

## 快照

`snapshot.json`：`{"format": 1, "node", "seq": 已包含到的序號, "records": [紀錄…]}`，
內容是寫出時這台資料庫的所有資料（含別台合併進來的）與所有 tombstones。
寫出快照後，序號 ≤ `seq` 且超過 7 天的變更紀錄檔可以刪掉。

## 寫出（每次同步）

1. 找出 `ver` 屬於自己的 node、而且大於上次寫出的 `ver` 的所有資料列與 tombstones，寫成下一個序號的變更紀錄檔。
   序號 = max(上次的序號, 資料夾裡最大的序號) + 1（資料庫還原成舊版時也不會蓋掉已有的檔案）。
2. 沒有變更就不寫。
3. 第一次同步、距離上次快照超過 1 天，或寫了 50 個紀錄檔以後，重寫快照並清掉舊紀錄檔。

## 讀入與合併

每台別的裝置記一個游標（已套用到的序號）。

1. 從游標 + 1 開始讀**連續**的序號；中間缺號（OneDrive 還沒傳到）就停在缺號前，下次再讀。
2. 沒有游標（第一次看到這台）或最小的檔案序號 > 游標 + 1（舊檔已被清掉）：先套用快照，再從快照的 `seq` + 1 開始讀。
3. 同一個 uid 只取 `v` 最大的那筆，依 `v` 由小到大套用；種類順序 board → note → group → link（群組的 `hidden`、`archived_notes` 參照便利貼）。
4. 規則（以記錄為單位，較晚的贏）：
   - 本機這筆的 `ver` ≥ 紀錄的 `v`，或本機 tombstone 的 `ver` ≥ `v`：略過。
   - 刪除：刪掉本機那筆，tombstone 的 `ver` 設成紀錄的 `v`（不要用本機時鐘，否則會被當成自己的變更再寫出去）。
     刪除佈告欄時連同裡面的群組與便利貼。
   - 新增或修改：寫入全部欄位，`ver` 直接設成 `v`（觸發器不會再改）；有較舊的 tombstone 就刪掉它
     （一邊刪除、另一邊之後修改：保留修改）。
   - 便利貼被別台覆蓋、而且本機版本是自己改的（`ver` 的 node 是自己）且標題或內文不同：先把本機版本存進 `note_history`。
   - 參照（board、parent、archived、link 兩端）在本機找不到：
     - 對方已被刪除（有 tombstone）：這筆紀錄作廢。
     - 還沒收到：放進 `sync_pending`，之後每次同步再試。
   - `hidden`、`archived_notes` 裡找不到的 uid 直接略過。
5. 套用後推進時鐘：`sync_clock` 的 `ms`、`c` 不小於收到的最大 `v`，之後本機的修改一定比較晚。
6. 第一次同步時：
   - 本機空白的佈告欄（沒有群組與便利貼），在對方帶來至少一個佈告欄時刪掉（新安裝的預設「佈告欄」不會多一個）。
   - 第一次啟動放的「使用說明」（設定 `guide_uids`）若沒改過、且對方有資料，就刪掉，不會在每台都多一份。

## 圖片

- 寫出時：`images/` 裡的檔案與只記路徑的原檔都算 sha256（依路徑、大小、修改時間快取在 `sync_files`），
  複製到自己資料夾的 `images/<h><e>`（已存在就不複製）。
- 讀入時決定本機 `image_path`：
  1. 本機這筆目前的圖片內容雜湊相同：不變（只記路徑的圖片仍指向原檔）。
  2. `p` 在本機存在且內容相同：用 `p`。
  3. 否則用 `<h><e>` 放進本機 `images/`，從任何裝置資料夾的 `images/` 複製；還沒傳到時先記檔名，之後每次同步補抓。

## 區網直連（手機不用同步 App）

電腦版（`app/lan_sync.py`）在區網開一個服務，把**自己的同步資料夾**提供給手機讀寫；手機的同步引擎照上面的規則讀寫同一個資料夾，只是改走網路。沒有 OneDrive 時電腦用程式旁的 `sync` 資料夾。

- **尋找**：手機往 UDP 8766 廣播 `PINBOARD-DISCOVER 1`，有開區網直連的電腦回 `{"pinboard":1,"name":電腦名稱,"port":8765}`（不含任何機密）。找不到時手動輸入位址。
- **配對碼**：16 碼（`ABCDEFGHJKMNPQRSTUVWXYZ23456789`，顯示時每 4 碼加 `-`），比對時去掉分隔符號、轉大寫。電腦可重新產生，舊的立刻失效。
- **加密**：`K = SHA256("PinBoard LAN v1|" + 配對碼)`，`encK = HMAC(K, "enc")`、`macK = HMAC(K, "mac")`（都是 HMAC-SHA256）。
  密文 = `nonce(16) + 明文 XOR 金鑰流 + HMAC(macK, nonce + 密文)(32)`；金鑰流第 i 塊 = `HMAC(encK, nonce + uint64_be(i))`。
  明文 = `uint32_be(標頭長度) + 標頭 JSON(UTF-8) + 資料`。
- **請求**：`POST /pb`，標頭 `{"op":…, "t":毫秒時間, …}`。電腦拒絕（HTTP 403）驗證失敗、時間差超過 10 分鐘、nonce 用過的請求。回應同樣加密，標頭有 `ok`、`error`、`re`（請求的 nonce 十六進位，用舊回應冒充會被發現）。
- **操作**：`hello`（電腦名稱、node）、`begin`（電腦先寫出自己的修改，傳回整個資料夾清單 `{路徑: [是資料夾, 大小, 修改毫秒]}`，略過 `*.part`）、`tree`、`read`（`path`；不存在時 `missing`）、`write`（`path`＋資料，先寫 `.part` 再改名）、`delete`、`end`（`device`；手機同步完，電腦馬上同步一次讀入）。
- **寫入限制**：路徑不能有 `..`、`.`、`:`、空段；只能寫兩層以上、而且不是電腦自己 node 的資料夾。
- 電腦同一時間只跑一個同步（`sync.LOCK`）：背景同步、關閉時寫出、手機的 `begin` 互相等待。
- Android 17 起連區網裝置要使用者允許「區域網路裝置」權限（`ACCESS_LOCAL_NETWORK`）；App 用 http（內容已加密），`network_security_config` 允許明文連線。
