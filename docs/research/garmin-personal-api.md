# Garmin 官方 Personal API 調查

> **建立日期**：2026-12-13
> **調查目的**：Garmin 於 2026-10 開放個人使用的官方 API。評估它能否取代（或部分取代）現行以 `garminconnect` 模擬 App 登入的非官方路徑。
> **資料來源**：
> - Garmin 官方 FAQ 與說明頁：[Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api)、[Personal API FAQ](https://developer.garmin.com/gc-developer-program/personal/personal-faq/)、[Program Overview](https://developer.garmin.com/gc-developer-program/overview/)
> - Garmin 官方 Python client 原始碼：[`garmin/connect-personal-api-python`](https://github.com/garmin/connect-personal-api-python)（Apache-2.0，只依賴 `requests`，Python ≥3.12）
> - 官方 Swagger 頁面的前端 bundle（頁面在瀏覽器內才渲染，端點清單是從 JS bundle 抽出來的）
> - 媒體報導：[DC Rainmaker 2026-10-21](https://www.dcrainmaker.com/2026/10/garmin-connect-api-revamps-connect-developer.html)
>
> ## ⚠️ 信賴度警語
>
> **本文還沒有對真實帳號發出過任何請求。** 端點清單出自官方文件與官方 client，可信度高；
> 但「每個端點回傳哪些欄位、與非官方端點的 JSON 是否相同」都還沒驗證。
> 依本專案的教訓（雲端寫的 API 解析碼曾因 fixture 與實作共用同一個錯誤猜測而通過測試），
> **實作前必須先對真實帳號 dump 原始回傳**（見 §6）。

---

## 1. 結論摘要

1. **認證問題可以徹底解決**：個人 API key 換 bearer token，完全不走 SSO 帳密登入，不會再撞 Cloudflare 對 `/sso/signin` 的限流，也不需要 `curl_cffi` 偽裝 TLS 指紋。
2. **資料不夠完整**：官方只開 28 個唯讀端點。本專案目前用到的 **training readiness、training status、health status、日內壓力、賽事預測、乳酸閾值、耐力分數、爬坡分數、分圈 splits、活動逐點 details** 都**不在**清單內。
3. **分圈與逐點資料可以用 FIT 補**：官方有 `download-service/files/activity/{id}`（原始檔 ZIP），專案已有 `fit_parser`。但 DC Rainmaker 提到 API 取得的 FIT 可能被移除部分「專有」欄位，需實測。
4. **建議**：不整個切換，改成「官方優先、非官方補缺」的雙來源 adapter（細節與待決事項見 [PLAN §13](../dev/PLAN.md)）。

## 2. 認證流程

| 項目 | 內容 | 出處 |
|---|---|---|
| 產生 key | 登入 Garmin Connect 網頁 → 設定 → Personal API Key；接受條款、選到期時間 | FAQ |
| key 到期 | 30／90／180 天或一年，建立時選 | FAQ |
| key 只顯示一次 | 遺失無法找回，只能刪除後重建 | FAQ |
| 換 token | `POST https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token`，header `Authorization: ApiKey <key>` | FAQ、官方 client `constants.py` |
| token 期限 | 24 小時，或 key 到期時，取較早者；格式為 JWT（有 `exp`） | FAQ、官方 client |
| refresh token | **不支援**，過期就再用 key 換一張 | FAQ |
| 撤銷 | 刪除 key 後，它換出的 token 一併失效 | FAQ |
| 呼叫資料端點 | 同一個 host，header `Authorization: Bearer <token>`，全部 `GET` | 官方 client `client.py` |

官方 client 的慣例（可參考，不一定照搬）：
- key 來源優先序：明確參數 → `--api-key-file` → 環境變數 `GARMIN_PERSONAL_API_KEY` → 預設檔 `~/.config/garmin/connect-personal-api-key`
- bearer token 快取在 `~/.config/garmin/connect-personal-api-bearer-token.json`；剩不到 1 小時就換新
- 401 不自動重試

**與 CLAUDE.md §🔐 第 2 條的關係**：該條禁止的是「執行階段用**帳密**登入」，理由是 SSO 限流。用 key 換 token 是官方設計的常規流程，不打 SSO，執行階段自動換 token 不違反該條的精神；但條文要補一句說明，避免日後誤讀。

## 3. 端點清單（全部 28 個，皆為 GET）

從官方 Swagger bundle 抽出，與官方 client 的 wrapper 表一致。路徑和非官方 `connectapi` 用的**是同一組服務**，只是 host 與認證不同。

| 類別 | 路徑 |
|---|---|
| 活動 | `/activitylist-service/activities/search/activities`（分頁、可依日期與類型篩選） |
| | `/activity-service/activity/{activityId}`、`/activity-service/activity/{activityId}/workouts` |
| | `/activity-service/activity/activityTypes/simple` |
| | `/download-service/files/activity/{activityId}`（原始檔 ZIP） |
| 睡眠 | `/sleep-service/sleep/dailySleep`、`/sleep-service/sleep/dailySleepSummariesByDate` |
| HRV | `/hrv-service/hrv/{calendarDate}`、`/hrv-service/hrv/daily/{fromDate}/{toDate}` |
| 心率 | `/wellness-service/wellness/dailyHeartRate`、`/biometric-service/heartRateZones/v2` |
| 每日彙總 | `/usersummary-service/v2/dailysummaries`、`/usersummary-service/usersummary/daily` |
| | `/usersummary-service/stats/stress/daily/{startDate}/{endDate}`（每日壓力統計，非日內曲線） |
| | `/usersummary-service/stats/steps/daily/...`、`/usersummary-service/stats/hydration/daily/...` |
| Body Battery | `/wellness-service/wellness/bodyBattery/reports/daily` |
| 體能指標 | `/metrics-service/metrics/maxmet/daily/{startDate}/{endDate}`（VO2max）、`/fitnessage-service/fitnessage/v2/{calendarDate}` |
| 其他 | `/wellness-service/wellness/daily/spo2acclimation/{calendarDate}`、`/wellnessactivity-service/activity/summary/range/...` |
| | `/userprofile-service/userprofile/settings`、體重 ×2、體重目標、飲食紀錄、生理週期 ×2 |

**沒有寫入端點**：推課表、推路線到手錶的 Training／Courses API 只開放給 Starter／Enterprise 方案（Program Overview）。

## 4. 與現行 `garmin_api_client.py` 的對照

| 現行方法 | 官方 Personal API | 備註 |
|---|---|---|
| `fetch_activities` | ✅ activities search | |
| `fetch_activity_splits` | ❌ | 可改從 FIT 的 lap 訊息取得 |
| `fetch_activity_details`（逐點） | ❌ | 可改從 FIT 的 record 訊息取得 |
| `fetch_sleep` | ✅ dailySleep | |
| `fetch_hrv` | ✅ hrv | |
| `fetch_stats` | ✅（推測）dailysummaries／usersummary daily | 欄位需比對 |
| `fetch_training_readiness` | ❌ | Dashboard 卡片與 N-44 依賴 |
| `fetch_training_status` | ❌ | 卡片依賴；依 2026-10-21 決策，Garmin 負荷只是參考值，主值是我們自己的 TRIMP TSB |
| `fetch_stress_intraday` | ❌ | 只有每日壓力統計 |
| `fetch_heart_rate_intraday` | ✅ dailyHeartRate | |
| `fetch_health_status` | ❌ | 卡片與 MCP 依賴 |
| `fetch_user_sex` | ✅（推測）userprofile settings | 欄位需確認 |
| `fetch_heart_rate_zones` | ✅ heartRateZones/v2 | |
| `fetch_race_predictions` | ❌ | |
| `fetch_lactate_threshold` | ❌ | 卡片依賴 |
| `fetch_endurance_score` | ❌ | 卡片依賴 |
| `fetch_fitness_age` | ✅ fitnessage/v2 | |
| `fetch_hill_score` | ❌ | |
| （未使用） | ✅ VO2max 逐日、Body Battery、SpO2、步數 | 現行從 training status 取 VO2max；官方有獨立端點 |

DC Rainmaker 留言區有讀者回報 training readiness、training status 打官方 API 會得到「not found」，與上表一致。

## 5. 未知事項（文件沒寫，需實測或另查）

- **Rate limit**：FAQ、Swagger、官方 client 都沒寫。官方 client 沒有任何節流邏輯。
- **單次查詢的日期範圍上限**、**可回溯多久**：文件沒寫。Overview 只把「歷史回補」列為 Enterprise 功能，但那是 push 模式的 backfill，不確定是否限制 pull 查詢舊日期。
- **API 下載的 FIT 少了哪些欄位**：DC Rainmaker 說會移除部分專有資料；讀者對 VO2max 是否被移除說法不一。
- **回傳 JSON 與非官方端點是否相同**：路徑相同，推測欄位相同，但未驗證。若相同，現有正規化層可直接沿用。
- **條款中與 AI 使用相關的條文**：建立 key 時接受的條款全文沒有公開在文件頁。有讀者引用一段被截斷的條文，似乎限制用 Garmin 裝置資料「建立 AI 模型或 AI 知識庫」。本專案只把資料給 LLM 當對話 context，不拿來訓練模型，但仍需讀原文確認。學員建立 key 時應已看過，可從 Garmin Connect 設定頁再打開。
- **使用目的**：FAQ 寫明「給想以程式存取自己資料的個人使用者，不適用於服務多個使用者的商業應用」。本專案自用沒問題；PLAN §11.5「將來開放給別人使用」若成真，則每位使用者須用自己的 key。

## 6. 下一步：實測探測

用一支一次性腳本，以 personal key 換 token 後打每個端點（含 FIT 下載），把原始回傳存到 `output/`（已 gitignore），再與非官方路徑同一天的回傳比對欄位。完成後回頭更新本文 §4、§5 的「推測」與「未知」。計畫見 [PLAN §13](../dev/PLAN.md)、[TODO N-47](../dev/TODO.md#n-47)。
