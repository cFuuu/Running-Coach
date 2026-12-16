# 常用腳本指令

> 啟動 Dashboard 與匯出離線 HTML 的指令整理。以下都在**專案根目錄**執行。
> 離線檔的設計、iPhone 捷徑設定見 [OFFLINE_EXPORT.md](OFFLINE_EXPORT.md)。

---

## 1. 啟動 Dashboard

腳本：`scripts\dashboard.cmd`

| 指令 | 說明 |
|---|---|
| `scripts\dashboard` | 啟動 API，區網可連（手機可開），port 8765，就緒後自動開瀏覽器 |
| `scripts\dashboard --host 127.0.0.1 --no-browser` | 只限本機、不開瀏覽器 |
| `scripts\dashboard --port 8790` | 換 port |

- 額外參數會原樣轉給 `src.main.python.api.app`，後面的 `--host`／`--port` 會蓋掉前面的。
- ⚠️ 預設綁 `0.0.0.0` 且**沒有身分驗證**，只能放在可信任的家用區網，不要對外網開放。

### 啟動並在背景同步

腳本：`scripts\dashboard_sync.cmd`（背景跑 `garmin_sync_runner --yes`，同時呼叫 `scripts\dashboard.cmd`）

| 指令 | 說明 |
|---|---|
| `scripts\dashboard_sync` | Dashboard 馬上啟動，Garmin 同步在背景執行，其餘同 `scripts\dashboard` |
| `scripts\dashboard_sync --host 127.0.0.1 --no-browser` | 參數全部轉給 `scripts\dashboard`，不影響同步 |

- 同步範圍自動回推（上次同步＋3 天重疊），不詢問確認。同步訊息與 server log 印在同一個視窗；看到 `[OK] 同步區間…` 後重新整理頁面就會是新資料（約 33 秒，`RC_GARMIN_REQUEST_INTERVAL_SEC=0.5` 約 16 秒）。
- 同步失敗（token 過期、rate limit、沒網路）只印一則訊息，Dashboard 照常運作。token 過期要自己跑 `garmin_auth login`，腳本不會用帳密重登。
- 同步還沒跑完時，不要按 Dashboard 的「同步」鈕，兩邊同時寫入資料庫。不想在啟動時同步就用 `scripts\dashboard`。

---

## 2. 匯出離線 HTML

腳本：`scripts\export_offline.cmd`（內部呼叫 `scripts/build_dashboard_offline.py`）

| 指令 | 說明 |
|---|---|
| `scripts\export_offline` | 匯出到預設資料夾，完整歷史 |
| `scripts\export_offline --detail-months 12` | 單場明細只留近 12 個月（舊的長跑仍保留，見下） |
| `scripts\export_offline D:\某資料夾` | 匯出到指定資料夾 |
| `scripts\export_offline D:\某資料夾 --detail-months 12` | 指定資料夾＋12 個月 |
| `scripts\export_offline --detail-months 12 --keep-long-km 30` | 改長跑門檻 |
| `scripts\export_offline --deploy` | 匯出後一併部署到 Cloudflare Worker（見下） |

**參數規則**：第一個參數不是以 `-` 開頭，就當成目的資料夾；`--deploy` 由 cmd 自己處理；其餘參數原樣轉給匯出腳本。

**預設資料夾**：`%USERPROFILE%\iCloudDrive\HTML-decode`，不存在會自動建立。

**輸出**：
- 檔名帶匯出日期，例如 `dashboard_offline_2026-10-24.html`。
- 目的資料夾與專案的 `output\offline\` 各有一份，只有 html，沒有 txt。
- 同一天重跑會覆蓋；不同天的舊檔不會自動清掉。
- iPhone 捷徑「取得檔案」的路徑是寫死檔名，日期每天不同，所以需要改路徑，或改成選資料夾後取最新一個。

### 部署到 Cloudflare（`--deploy`）

- 匯出完成後，把 `output\offline\` 裡最新的 `dashboard_offline_*.html` 複製成 `RC_CF_PUBLISH_DIR\index.html`，再在該資料夾執行 `cf deploy .`。
- 發布資料夾須先以 `cf init .` 設定好，並已用 Cloudflare Access 限定 email（內容含健康資料，不可公開）；沒有 `cloudflare.config.ts` 時直接報錯、不匯出。
- `cf` CLI 須已登入（`cf auth login` 由使用者自己執行）。
- 須先設定系統環境變數 `CF_WORKERS_SUBDOMAIN`（帳號層級、所有專案共用，**不放 `.env`**）：`setx CF_WORKERS_SUBDOMAIN <子網域>`，設完開新的終端機。沒設時直接報錯、不匯出。
- 部署後會以未登入狀態開 `https://<Worker 名稱>.<子網域>.workers.dev/`，沒有被導到 Cloudflare Access 登入頁就報錯（代表頁面可能已公開，要立刻重新開啟 Access）。
- 不要和 `--out` 一起用：部署步驟只看 `output\offline\`。
- `publish/` 已列入 `.gitignore`；換電腦時要重新 `cf init`。

### 單場明細的保留規則（`--detail-months`）

- 近 N 個月的場次：保留單場明細（逐秒圖）。
- 更早的場次：預設只有距離 **≥21 km**（半馬以上）的長跑保留明細，不受月數限制，其餘只剩清單摘要。
- 門檻用 `--keep-long-km` 調整，`0` 表示不保留。
- 不帶 `--detail-months` 時，全部場次都有明細，此規則不影響。
- 舊場次的明細只有從「活動紀錄」清單點進去看得到；行事曆只涵蓋近 N 個月。

### 環境變數

| 變數 | 預設 | 用途 |
|---|---|---|
| `RC_PYTHON` | `<專案根目錄>\.venv\Scripts\python.exe` | uv 環境（`.venv`）的直譯器；不存在時先在專案根目錄跑 `uv sync` |
| `RC_DB_PATH` | `output\running_coach.db` | 來源資料庫（只讀） |
| `RC_OFFLINE_EXPORT_DIR` | `%USERPROFILE%\iCloudDrive\HTML-decode` | 預設目的資料夾 |
| `RC_CF_PUBLISH_DIR` | `publish\rc-dash` | `--deploy` 用的 Cloudflare 發布資料夾 |
| `RC_CF_WORKER_NAME` | 發布資料夾名稱 | 部署後 Access 檢查用的 Worker 名稱 |
| `CF_WORKERS_SUBDOMAIN` | （無，必填） | `--deploy` 用的 workers.dev 子網域；系統環境變數，不放 `.env` |

### 直接呼叫 Python

```bash
RC=".venv/Scripts/python.exe"
"$RC" scripts/build_dashboard_offline.py --db-path output/running_coach.db --copy-to "<資料夾>" --dated
```

| 參數 | 說明 |
|---|---|
| `--db-path` | 資料庫路徑，預設 `output/running_coach.db` |
| `--out` | 輸出 HTML 路徑，預設 `output/offline/dashboard_offline.html` |
| `--copy-to` | 另外複製一份到這個資料夾；預設讀 `RC_OFFLINE_EXPORT_DIR`，沒設就不複製 |
| `--dated` | 檔名加上匯出日期（`export_offline` 預設帶） |
| `--detail-months N` | 只保留近 N 個月的單場明細，`0` 為全部 |
| `--keep-long-km KM` | 搭配 `--detail-months`：更早的場次距離達 KM 以上仍保留明細，預設 21 |
| `--txt` | 同時輸出內容相同的 `.txt`（`export_offline` 不帶） |
| `--no-gzip` | 快照不壓縮，除錯用 |
| `--athlete-id` | 學員 ID，預設第一位 |
| `--profile-path` | 學員檔（賽事名稱來源） |

---

## 3. 跑測試

```bash
RC=".venv/Scripts/python.exe"
"$RC" -m unittest discover -s src/test/unit -p "test_*.py" -v
"$RC" -m unittest src.test.unit.test_build_dashboard_offline   # 只跑離線匯出
```
