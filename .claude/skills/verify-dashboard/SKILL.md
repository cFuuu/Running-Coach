---
name: verify-dashboard
description: 用合成資料啟動 Running Coach Dashboard，在 Chrome 逐頁檢查並截圖。改了 Dashboard 前端（assets/dashboard）或 /api 回傳格式後、宣告完成前使用。
---

# 驗證 Dashboard

從專案根目錄執行（約半分鐘，涵蓋 7 頁 × 3 種寬度 × 深淺色）：

```bash
uv run --with playwright python .claude/skills/verify-dashboard/verify.py
```

腳本自己建合成資料庫、啟動 server（只綁 127.0.0.1）、檢查、關閉 server。
需要本機裝有 Chrome。同一時間只跑一個，輸出資料夾是共用的。

改動範圍小時先縮小範圍，完成前再跑完整一次：

```bash
uv run --with playwright python .claude/skills/verify-dashboard/verify.py --pages home --widths mobile
```

## 怎樣算通過

1. 結束碼為 0。腳本檢查：JS 例外、console 錯誤、HTTP 4xx/5xx、畫面上的錯誤訊息、
   一直停在載入中、該頁應有的文字、頁面橫向溢出、開頁就送出寫入請求。
2. **用 Read 看過改到的頁面的截圖**（`output/verify-dashboard/<頁面>-<寬度>-<主題>.png`），
   確認改動真的出現，且沒有重疊、截斷或看不清楚。腳本判斷不了版面好不好看。
3. 改到點擊、展開等互動時，腳本沒有涵蓋，要另外實際操作一次。

FAIL 時先看截圖與 `output/verify-dashboard/server.log`，分清楚是 Dashboard 壞了，
還是畫面刻意改過、`verify.py` 的 `PAGES` 期望文字該更新。不要為了通過而刪檢查。

## 限制

- 合成資料來自 `src/test/unit/fixtures.py` 的 `build_fixture_db()`，日期平移到今天。
  只有幾場活動，沒有比賽、GPS、訓練狀態與身體能量，相關卡片顯示「沒有資料」是正常的。
  改到這些卡片時，在 `verify.py` 的 `build_db()` 補合成資料再驗。
- 不要改用 `output/running_coach.db`：那是學員的真實健康資料，截圖會進到對話。
  非用不可時先問使用者。
- 不驗證 Garmin 同步、AI 教練回覆與地圖圖磚（外部連線一律擋下）。
