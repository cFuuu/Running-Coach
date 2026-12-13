"""Garmin Connect API 的薄封裝：只負責取得 raw JSON，不做正規化。

分層原則（比照 `fit_parser.py` / `fit_import_runner.py` 的既有慣例）：
本模組**只抓資料**，回傳 Garmin API 的原始結構；單位換算、欄位對應、
去重與寫入一律屬於 `garmin_sync_runner.py` 的職責。這讓本模組可以在
不碰資料庫的情況下單獨測試。

認證一律透過 `garmin_auth.load_client()`（只讀 token），本模組**不含**
任何帳密登入路徑——理由見 `garmin_auth` 模組 docstring 與 CLAUDE.md §🔐。

## 兩個資料來源（N-47，PLAN §13）

- **官方 Personal API**：有設定 `GARMIN_PERSONAL_API_KEY` 才啟用，用 key 換來的
  bearer token 呼叫（`garmin_auth.load_personal_token()`）。
- **非官方**：`garminconnect` 模擬 App，需先 `garmin_auth login`。

兩者任一可用即可建立 client。各 `fetch_*` 的來源（2026-12-13 實測決定）：

| 資料 | 來源順序 | 理由 |
|---|---|---|
| 活動清單、HRV、每日彙總、日內心率 | 官方 → 非官方 | 實測格式與非官方相同 |
| 睡眠 | 非官方 → 官方 | 官方沒有睡眠階段時間軸 `sleepLevels` |
| 活動 FIT | 只有官方 | 分圈與逐點改從 FIT 解析 |
| 其他（Training Readiness 等、分圈、逐點、心率區間、性別、體能年齡） | 只有非官方 | 官方沒有，或格式未比對 |

前一個來源失敗（非 429）才試下一個；429 一律往外拋，停止整批同步。
各來源實際用了幾次記在 `source_counts`，同步結果會回報。

## 實測要點（2026-09-01 對 學員 的真實帳號驗證）

- **單位是標準公尺／秒**，與官方匯出包的 `CENTIMETER`／`MILLISECOND`
  **不同**。例：`distance=10158.57`（公尺）對應 10.16km。故正規化層
  不可重用 `garmin_export_parser.py` 的換算係數。
- **取活動摘要必須用 `get_activities_by_date()`**，不是 `get_activity()`
  ——後者實測只回 13 欄且 `distance`／`duration`／`averageHR` 全為 `None`；
  前者回 111 欄且填滿。
- 逐項比對 DB 既有值（距離／時長／avgHR／maxHR）全數一致。
"""

from __future__ import annotations

import datetime
import io
import math
import os
import time
import zipfile
from collections.abc import Callable
from typing import Any

from src.main.python.services.garmin_auth import (
    GarminAuthError,
    GarminAuthRequired,
    load_client,
    load_personal_token,
    personal_api_base_url,
    personal_api_key,
)

# 每次 API 呼叫之間的間隔（秒）。Garmin 對登入端點有明確 rate limit，
# 一般查詢端點雖未見上限，仍自我節制以免觸發風控——同步是背景作業，
# 慢一點沒有代價，被鎖帳號才有。
DEFAULT_REQUEST_INTERVAL_SEC = 1.0

# 環境變數 `RC_GARMIN_REQUEST_INTERVAL_SEC` 可調整間隔（N-46）。下限 0.5 秒：
# Garmin 的限流按 IP 累積，被擋後要停數分鐘，連手動同步也會失敗。
REQUEST_INTERVAL_ENV = "RC_GARMIN_REQUEST_INTERVAL_SEC"
MIN_REQUEST_INTERVAL_SEC = 0.5

# 單次同步允許回溯的最大天數，避免手滑打出巨量請求。
MAX_SYNC_DAYS = 365

# 官方 Personal API 的請求逾時與活動清單分頁大小。
PERSONAL_TIMEOUT_SEC = 30.0
PERSONAL_ACTIVITY_PAGE_SIZE = 100
# FIT 下載的 Accept 必須含 application/x-zip-compressed，否則回 406（實測 2026-12-13）。
FIT_ACCEPT = "application/zip, application/x-zip-compressed, application/octet-stream"

# 逐點序列（`get_activity_details`）的點數上限，沿用 Garmin 網頁的預設值。
# 入庫時再降到每 10 秒一點，這裡只要不比 10 秒粗即可（2000 點可涵蓋 5.5 小時）。
DETAIL_MAX_CHART_POINTS = 2000


class GarminFetchError(Exception):
    """抓取資料失敗（逾時、rate limit、伺服器錯誤等）。"""


class GarminRateLimited(GarminFetchError):
    """觸發 Garmin rate limit（429）——應停止本次同步，稍後再試。

    ⚠️ 攔到此例外時**不要**立即重試。Garmin 的限制以 IP 為單位累積，
    連續重試只會延長封鎖時間。
    """


def _classify(e: Exception) -> GarminFetchError:
    """把底層例外轉為本模組的錯誤型別。

    ⚠️ 不把原始訊息原樣帶出——它可能含 request header／token 片段
    （CLAUDE.md §🔐 第 3 條）。只保留型別名稱與 429 的判定結果。
    """
    name = type(e).__name__
    text = f"{name}: {e}"
    if "429" in text or "TooManyRequests" in name or "RateLimit" in name:
        return GarminRateLimited(
            f"觸發 Garmin rate limit（{name}）。請停止同步並等待數分鐘，"
            "勿連續重試——限制以 IP 累積，重試會延長封鎖時間。"
        )
    return GarminFetchError(f"抓取失敗（{name}）")


class PersonalApiSession:
    """官方 Personal API 的 HTTP 連線：帶 bearer token 發 GET，回原始資料。

    token 由 `garmin_auth.load_personal_token()` 管理（快取、到期前換新）。
    收到 401 時強制換一次新 token 再試一次（token 可能被撤銷）；仍失敗就報錯。
    錯誤訊息只含路徑與狀態碼，不含 header 或回應內容。
    """

    def __init__(self, tokenstore: str | None = None, *, _http: Any = None) -> None:
        self._tokenstore = tokenstore
        self._token, _ = load_personal_token(tokenstore)  # 失敗即拋，讓呼叫端決定是否只用非官方
        if _http is None:
            import httpx

            _http = httpx.Client(base_url=personal_api_base_url(), timeout=PERSONAL_TIMEOUT_SEC)
        self._http = _http

    def _request(self, path: str, params: dict | None, accept: str):
        for attempt in range(2):
            try:
                resp = self._http.get(
                    path, params=params,
                    headers={"Authorization": f"Bearer {self._token}", "Accept": accept},
                )
            except Exception as e:
                raise GarminFetchError(f"官方 API 連線失敗（{type(e).__name__}）") from None
            if resp.status_code == 401 and attempt == 0:
                try:
                    self._token, _ = load_personal_token(self._tokenstore, force_refresh=True)
                except GarminAuthError as e:
                    raise GarminFetchError(str(e)) from None
                continue
            break
        if resp.status_code == 429:
            raise GarminRateLimited(
                "觸發 Garmin 官方 API rate limit（HTTP 429）。請停止同步並等待數分鐘，勿連續重試。"
            )
        if resp.status_code != 200:
            raise GarminFetchError(f"官方 API 回 HTTP {resp.status_code}")
        return resp

    def get_json(self, path: str, params: dict | None = None) -> Any:
        resp = self._request(path, params, "application/json")
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            raise GarminFetchError("官方 API 回傳不是 JSON") from None

    def get_bytes(self, path: str, accept: str) -> bytes:
        return self._request(path, None, accept).content


def resolve_request_interval_sec() -> float:
    """讀 `RC_GARMIN_REQUEST_INTERVAL_SEC`；未設定或空字串回預設值。

    設了卻不是數字、非有限值或低於下限就拋 `ValueError`，**不默默改用預設值**，
    以免使用者以為已經加速、或不小心把間隔壓到會被限流的程度。
    """
    raw = os.environ.get(REQUEST_INTERVAL_ENV, "").strip()
    if not raw:
        return DEFAULT_REQUEST_INTERVAL_SEC
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(
            f"{REQUEST_INTERVAL_ENV} 必須是數字（收到 {raw!r}）"
        ) from None
    if not math.isfinite(value) or value < MIN_REQUEST_INTERVAL_SEC:
        raise ValueError(
            f"{REQUEST_INTERVAL_ENV} 不可低於 {MIN_REQUEST_INTERVAL_SEC} 秒"
            f"（收到 {raw!r}）：間隔太短會被 Garmin 限流"
        )
    return value


class GarminApiClient:
    """已認證的 Garmin client，附自我節制的請求間隔。

    用法：
        client = GarminApiClient()          # 只讀 token，未認證會拋 GarminAuthRequired
        acts = client.fetch_activities(start_date, end_date)
    """

    def __init__(
        self,
        tokenstore: str | None = None,
        request_interval_sec: float | None = None,
        _client: Any = None,
        _personal: Any = None,
    ) -> None:
        """建立 client。

        Args:
            tokenstore: token 路徑，省略時走 `garmin_auth` 的預設解析順序。
            request_interval_sec: 每次 API 呼叫之間的最小間隔。省略時讀環境變數
                `RC_GARMIN_REQUEST_INTERVAL_SEC`（預設 1 秒，下限 0.5 秒）；
                明確傳入的值不受下限限制（測試用 0）。
            _client: 測試用注入點（非官方），傳入後不做真實認證。
            _personal: 測試用注入點（官方，需有 `get_json`／`get_bytes`）。
                只注入 `_client` 時官方來源停用，讓既有測試不受本機 `.env` 影響。

        Raises:
            GarminAuthRequired: 兩個來源都不可用。訊息列出各自的原因。
        """
        self.personal_error: str | None = None
        self.unofficial_error: str | None = None

        if _personal is not None:
            self._personal = _personal
        elif _client is not None or personal_api_key() is None:
            self._personal = None
        else:
            try:
                self._personal = PersonalApiSession(tokenstore)
            except GarminAuthError as e:
                self._personal = None
                self.personal_error = str(e)

        if _client is not None:
            self._client = _client
        elif _personal is not None:
            self._client = None  # 測試只注入官方時，不碰真實 token
        else:
            try:
                self._client = load_client(tokenstore)
            except GarminAuthError as e:
                self._client = None
                self.unofficial_error = str(e)

        if self._personal is None and self._client is None:
            reasons = [r for r in (self.personal_error, self.unofficial_error) if r]
            raise GarminAuthRequired("\n".join(reasons) or "沒有可用的 Garmin 認證")

        self.source_counts = {"official": 0, "unofficial": 0}
        self._interval = (
            request_interval_sec if request_interval_sec is not None
            else resolve_request_interval_sec()
        )
        self._last_call_at: float | None = None

    def _throttle(self) -> None:
        if self._last_call_at is not None:
            elapsed = time.monotonic() - self._last_call_at
            if elapsed < self._interval:
                time.sleep(self._interval - elapsed)
        self._last_call_at = time.monotonic()

    @property
    def has_official(self) -> bool:
        """官方來源是否可用（決定分圈與逐點要不要改走 FIT）。"""
        return self._personal is not None

    def _require_unofficial(self) -> None:
        if self._client is None:
            raise GarminFetchError(
                "這項資料只有非官方來源，但非官方 token 不可用"
                "（請執行 python -m src.main.python.services.garmin_auth login）"
            )

    def _official(self, path: str, params: dict | None = None) -> Any:
        """呼叫官方 Personal API（GET JSON），套用節流。"""
        if self._personal is None:
            raise GarminFetchError("未設定官方 Personal API key")
        self._throttle()
        return self._personal.get_json(path, params)

    def _route(
        self,
        official: Callable[[], Any] | None,
        unofficial: Callable[[], Any] | None,
        *,
        prefer_official: bool = True,
    ) -> Any:
        """依序嘗試兩個來源。前一個失敗（非 429）才試下一個；全失敗拋最後的錯誤。"""
        order = [("official", official), ("unofficial", unofficial)]
        if not prefer_official:
            order.reverse()
        last_error: GarminFetchError | None = None
        for name, fn in order:
            if fn is None:
                continue
            if name == "official" and self._personal is None:
                continue
            if name == "unofficial" and self._client is None:
                continue
            try:
                result = fn()
            except GarminRateLimited:
                raise
            except GarminFetchError as e:
                last_error = e
                continue
            if name == "official":  # 非官方在 _call 內計數
                self.source_counts["official"] += 1
            return result
        if last_error is not None:
            raise last_error
        self._require_unofficial()  # 唯一可能：只有非官方路徑而非官方不可用
        raise GarminFetchError("沒有可用的資料來源")

    def _call(self, method_name: str, *args: Any) -> Any:
        """呼叫底層 client 的方法，套用節流與統一的錯誤轉換。"""
        self._require_unofficial()
        self._throttle()
        try:
            result = getattr(self._client, method_name)(*args)
        except Exception as e:
            raise _classify(e) from None
        self.source_counts["unofficial"] += 1
        return result

    def _call_kw(self, method_name: str, **kwargs: Any) -> Any:
        """同 `_call()`，但傳 keyword 引數。

        `garminconnect` 有部分方法為 keyword-only（如 `get_lactate_threshold`），
        用位置參數會 `TypeError`；該例外經 `_classify()` 轉為 `GarminFetchError`
        後被呼叫端的容錯吞掉，欄位靜默落成 NULL 而不報錯——故需獨立入口。
        """
        self._require_unofficial()
        self._throttle()
        try:
            result = getattr(self._client, method_name)(**kwargs)
        except Exception as e:
            raise _classify(e) from None
        self.source_counts["unofficial"] += 1
        return result

    # --- 活動 ---

    def fetch_activities(
        self, start_date: datetime.date, end_date: datetime.date
    ) -> list[dict]:
        """取得日期區間內的活動摘要（含 `distance`／`duration`／`averageHR` 等）。

        ⚠️ 用 `get_activities_by_date()` 而非 `get_activity()`——後者實測
        回傳的摘要欄位全為 None，見模組 docstring。
        """
        if start_date > end_date:
            raise ValueError(f"start_date ({start_date}) 不可晚於 end_date ({end_date})")
        span = (end_date - start_date).days
        if span > MAX_SYNC_DAYS:
            raise ValueError(
                f"單次同步區間 {span} 天超過上限 {MAX_SYNC_DAYS} 天；"
                "歷史資料請用官方匯出包走 garmin_import_runner。"
            )
        result = self._route(
            lambda: self._official_activities(start_date, end_date),
            lambda: self._call(
                "get_activities_by_date", start_date.isoformat(), end_date.isoformat()
            ),
        )
        return list(result or [])

    def _official_activities(
        self, start_date: datetime.date, end_date: datetime.date
    ) -> list[dict]:
        """官方 activities search 分頁取完整區間（格式與 `get_activities_by_date` 相同）。"""
        out: list[dict] = []
        start = 0
        while True:
            page = self._official(
                "/activitylist-service/activities/search/activities",
                {"start": start, "limit": PERSONAL_ACTIVITY_PAGE_SIZE,
                 "startDate": start_date.isoformat(), "endDate": end_date.isoformat()},
            ) or []
            out.extend(page)
            if len(page) < PERSONAL_ACTIVITY_PAGE_SIZE:
                return out
            start += PERSONAL_ACTIVITY_PAGE_SIZE

    def fetch_activity_fit(self, activity_id: str | int) -> bytes | None:
        """從官方 API 下載活動原始 FIT（解開 ZIP 後的 bytes），只有官方來源。

        實測 2026-12-13：回傳 ZIP，內含一個 `.fit`，未被拿掉 Garmin 專有訊息。
        ZIP 內沒有 `.fit` 時回 None。
        """
        if self._personal is None:
            raise GarminFetchError("FIT 下載需要官方 Personal API key")
        self._throttle()
        content = self._personal.get_bytes(
            f"/download-service/files/activity/{int(activity_id)}", FIT_ACCEPT
        )
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                name = next((n for n in z.namelist() if n.lower().endswith(".fit")), None)
                fit = z.read(name) if name else None
        except zipfile.BadZipFile:
            raise GarminFetchError("官方 API 回傳的 FIT 不是有效的 ZIP") from None
        if fit is not None:
            self.source_counts["official"] += 1
        return fit

    def fetch_activity_splits(self, activity_id: str | int) -> list[dict]:
        """取得單場活動的**逐圈明細**（每公里分圈的距離／時長／心率）。

        ⚠️ 分圈明細**不在**活動摘要裡：`get_activities_by_date` 只回
        `splitSummaries`——那是按 `RWD_RUN`／`RWD_WALK`／`RWD_STAND` 類型
        彙總的總和與平均（`noOfSplits` 只說該類型有幾段），**沒有逐圈序列**；
        `fastestSplit_1000` 之類也只是單一極值。摘要的 `lapCount` 告知圈數
        存在，明細需另打本端點。

        實測（2026-09-01，活動 10000000002）：摘要 `lapCount=16`，本端點回
        `{'activityId', 'lapDTOs', 'eventDTOs'}`，`lapDTOs` 為 16 圈完整明細，
        每圈含 `distance`（公尺）／`duration`（秒）／`averageHR`／`maxHR`。

        查無分圈時回傳空 list。
        """
        result = self._call("get_activity_splits", str(activity_id))
        if not result:
            return []
        return list(result.get("lapDTOs") or [])

    def fetch_activity_details(self, activity_id: str | int) -> dict | None:
        """取得單場活動的**逐點序列**（心率、速度、步頻、海拔、經緯度），N-32。

        實測（2026-10-24）：原始資料為每秒一點，`maxchart` 以內原樣回傳，超過
        則均勻降採樣（2 小時長跑回 1912 點，約每 4 秒一點）。`maxpoly=0` 不取
        `geoPolylineDTO`——那是另一份幾何簡化過的路線，地圖改用逐點序列的經緯度，
        避免同一份資料有兩個來源。

        ⚠️ `metricDescriptors` 每次呼叫的順序都不同，讀 `activityDetailMetrics`
        必須以 `metricsIndex` 對應，不可假設固定位置。
        """
        return self._call("get_activity_details", str(activity_id), DETAIL_MAX_CHART_POINTS, 0)

    # --- 每日身體數據 ---
    #
    # ⚠️ Training Readiness／Body Battery／HRV status 皆為 Garmin（Firstbeat）
    # 黑盒衍生值。**照抓照存**，但取用時必須帶 `garmin_blackbox` 標記
    # （`unusable`），只可作為校準與對照，不得作為判讀依據。
    # 見 PLAN.md §1「黑盒衍生值照抓照存、只當對照組」。

    def fetch_sleep(self, cdate: datetime.date) -> dict | None:
        """取得單日睡眠資料（非官方優先：官方沒有 `sleepLevels`）。

        官方回傳等同非官方的 `dailySleepDTO` 那一層，退回官方時包成相同結構。
        """
        def official() -> dict | None:
            data = self._official("/sleep-service/sleep/dailySleep", {"date": cdate.isoformat()})
            return {"dailySleepDTO": data} if data else None

        return self._route(
            official, lambda: self._call("get_sleep_data", cdate.isoformat()),
            prefer_official=False,
        )

    def fetch_hrv(self, cdate: datetime.date) -> dict | None:
        """取得單日 HRV（含 Garmin 的 status 評級，屬黑盒衍生值）。"""
        return self._route(
            lambda: self._official(f"/hrv-service/hrv/{cdate.isoformat()}"),
            lambda: self._call("get_hrv_data", cdate.isoformat()),
        )

    def fetch_training_readiness(self, cdate: datetime.date) -> list[dict]:
        """取得單日 Training Readiness（⚠️ Garmin 黑盒衍生值）。"""
        return list(self._call("get_training_readiness", cdate.isoformat()) or [])

    def fetch_stats(self, cdate: datetime.date) -> dict | None:
        """取得單日總覽統計（步數、靜止心率、壓力等）。"""
        return self._route(
            lambda: self._official(
                "/usersummary-service/usersummary/daily", {"calendarDate": cdate.isoformat()}
            ),
            lambda: self._call("get_stats", cdate.isoformat()),
        )

    def fetch_stress_intraday(self, cdate: datetime.date) -> dict | None:
        """取得單日壓力與身體能量的日內序列（每 3 分鐘一點）。

        實測 2026-10-22：`stressValuesArray` 為 `[時間戳(ms, GMT), 壓力]`，
        `bodyBatteryValuesArray` 為 `[時間戳, 狀態, 數值, 版本]`，同一支回傳。
        """
        return self._call("get_stress_data", cdate.isoformat())

    def fetch_heart_rate_intraday(self, cdate: datetime.date) -> dict | None:
        """取得單日心率日內序列（`heartRateValues`：`[時間戳(ms, GMT), bpm]`）。"""
        return self._route(
            lambda: self._official(
                "/wellness-service/wellness/dailyHeartRate", {"date": cdate.isoformat()}
            ),
            lambda: self._call("get_heart_rates", cdate.isoformat()),
        )

    def fetch_health_status(self, cdate: datetime.date) -> dict | None:
        """取得單日健康狀態（Garmin Connect「健康狀態」卡）。

        `garminconnect` 沒有對應方法，直接呼叫 Garmin Connect 網頁使用的端點
        （學員 於 2026-10-22 自網頁 Network 面板取得；網頁版前綴 `/gc-api` 是瀏覽器
        專用的轉接，經 connectapi 主機時不需要）。回傳 `metrics` 陣列：每個指標的
        睡眠期間數值、個人基準上下限、`status`（IN_RANGE 等）與 `percentage`
        （數值在範圍內的位置），另有 `outliersCount`。實測與網頁數字完全一致。
        """
        return self._call("connectapi", f"/healthstatus-service/healthstatus/summary/{cdate.isoformat()}")

    def fetch_user_sex(self) -> str | None:
        """取得 Garmin 個人資料中的性別（MALE／FEMALE），供 VO2max 分級查表。

        個人資料含生日等其他欄位，這裡只取性別一項往外傳，其餘不落地也不回傳。
        """
        profile = self._call("get_user_profile") or {}
        sex = (profile.get("userData") or {}).get("gender")
        return sex if sex in ("MALE", "FEMALE") else None

    def fetch_heart_rate_zones(self) -> list[dict]:
        """取得心率區間設定（手錶實際採用的 HRmax、靜止心率與各區下限）。

        `garminconnect` 沒有對應方法，直接呼叫 Garmin Connect 網頁使用的端點。
        實測 2026-10-23：回傳 list，每個運動一筆（學員 的帳號只有
        `sport='DEFAULT'`），含 `maxHeartRateUsed`（193）、
        `restingHeartRateUsed`（48，`restingHrAutoUpdateUsed=True` 時由 Garmin
        自動更新）、`trainingMethod`（`HR_RESERVE`）與 `zone1Floor`～`zone5Floor`。
        ⚠️ `get_user_profile` 的 `userData` **沒有** HRmax 欄位，只有乳酸閾值心率。
        """
        return list(self._call("connectapi", "/biometric-service/heartRateZones") or [])

    def fetch_training_status(self, cdate: datetime.date) -> dict | None:
        """取得單日訓練狀態與訓練負荷（Training Status）。

        一支端點同時帶回真 ACWR（急慢性負荷比，Acute:Chronic Workload
        Ratio）、急/慢性負荷、最佳負荷範圍、VO2Max 精確值、熱適應——
        每日僅 +1 次請求。⚠️ 回傳結構以 deviceId 字串為 key（非固定名稱），
        解析邏輯見 `garmin_sync_runner.normalize_training_status()`。
        """
        return self._call("get_training_status", cdate.isoformat())

    def fetch_race_predictions(self) -> dict | None:
        """取得賽事完賽預測（5K／10K／半馬／全馬）。

        簽章為 `(startdate, enddate, _type)` 但三者皆可省略；實測
        （2026-09-02）不帶引數即回傳當前推估值的單筆 dict，
        `fromCalendarDate`／`toCalendarDate` 為 None、`calendarDate`
        為當日——故不帶引數。
        """
        return self._call("get_race_predictions")

    def fetch_lactate_threshold(self) -> dict | None:
        """取得乳酸閾值心率與配速，以及功能性閾值功率（FTP）。

        ⚠️ 此方法為 **keyword-only**（簽章 `(*, latest=True, start_date=None,
        end_date=None, aggregation='daily')`）——傳位置參數會 `TypeError`，
        且該例外會被 `_call()` 轉成 `GarminFetchError` 後由呼叫端吞掉，
        欄位靜默落成 NULL。2026-09-02 實測確認，故明確以 `latest=True` 呼叫。

        回傳為兩個子區塊：`speed_and_heart_rate`（配速與心率）與
        `power`（FTP），非平坦結構。
        """
        return self._call_kw("get_lactate_threshold", latest=True)

    def fetch_endurance_score(self, cdate: datetime.date) -> dict | None:
        """取得耐力分數與來源貢獻拆解（P1，中長期趨勢用）。

        簽章為 `(startdate, enddate=None)`。省略 `enddate` 時回傳該日的
        單筆快照 dict（實測 2026-09-02 含 `overallScore`／`contributors`）；
        帶 `enddate` 則回傳區間彙整，結構不同——本專案只取單日快照。
        """
        return self._call("get_endurance_score", cdate.isoformat())

    def fetch_fitness_age(self, cdate: datetime.date) -> dict | None:
        """取得體能年齡與四項成分（P1）。"""
        return self._call("get_fitnessage_data", cdate.isoformat())

    def fetch_hill_score(self, cdate: datetime.date) -> dict | None:
        """取得爬坡分數（P1）。

        簽章與 `fetch_endurance_score()` 同為 `(startdate, enddate=None)`，
        省略 `enddate` 回傳單日快照。
        """
        return self._call("get_hill_score", cdate.isoformat())

    def fetch_daily_wellness_raw(self, cdate: datetime.date) -> dict:
        """彙整單日各來源的原始回傳，供正規化層使用。

        各項獨立容錯：某一項抓不到（該日無資料）不影響其他項，
        以 `None` 表示。但 rate limit 一律往外拋——那代表應停止整批同步。

        `training_status` 為 2026-09-02 新增（Task 1B-9）：每日 wellness
        端點數由 4 → 5，`garmin_sync_runner._WELLNESS_ENDPOINTS_PER_DAY`
        須同步更新，否則耗時預告會低估。2026-10-22 新增 `stress_intraday`／
        `heart_rate_intraday`（Garmin 卡片的日內圖），5 → 7；同日再加
        `health_status`（健康狀態卡），7 → 8。
        """
        out: dict[str, Any] = {"date": cdate.isoformat()}
        for key, fn in (
            ("stats", self.fetch_stats),
            ("sleep", self.fetch_sleep),
            ("hrv", self.fetch_hrv),
            ("training_readiness", self.fetch_training_readiness),
            ("training_status", self.fetch_training_status),
            ("stress_intraday", self.fetch_stress_intraday),
            ("heart_rate_intraday", self.fetch_heart_rate_intraday),
            ("health_status", self.fetch_health_status),
        ):
            try:
                out[key] = fn(cdate)
            except GarminRateLimited:
                raise
            except GarminFetchError:
                out[key] = None
        return out

    def fetch_performance_metrics_raw(self, cdate: datetime.date) -> dict:
        """彙整賽事預測／乳酸閾值／耐力分數／體能年齡／爬坡分數的原始回傳。

        這五個端點語意上是「快照」而非逐日序列（見 `performance_metrics`
        表 schema 註解），故本方法**不**放進 `fetch_daily_wellness_raw()`
        的逐日迴圈，改由呼叫端每次同步只呼叫一次，以同步當下日期落地。

        ⚠️ `get_endurance_score`／`get_fitnessage_data`／`get_hill_score`
        的實際函式簽章（是否吃日期、單日或區間）未經真實帳號驗證
        （審計報告僅確認 `get_race_predictions`／`get_lactate_threshold`
        不吃日期參數）。簽章不符時 `_call()` 會把 `TypeError` 轉為
        `GarminFetchError`，該項獨立容錯為 `None`，不影響其他四項，
        也不會讓整批同步失敗——但仍須待本機對真實帳號驗證後才能確認
        欄位語意正確。
        """
        out: dict[str, Any] = {}
        for key, fn in (
            ("race_predictions", self.fetch_race_predictions),
            ("lactate_threshold", self.fetch_lactate_threshold),
            ("endurance_score", lambda: self.fetch_endurance_score(cdate)),
            ("fitness_age", lambda: self.fetch_fitness_age(cdate)),
            ("hill_score", lambda: self.fetch_hill_score(cdate)),
        ):
            try:
                out[key] = fn()
            except GarminRateLimited:
                raise
            except GarminFetchError:
                out[key] = None
        return out


__all__ = [
    "GarminApiClient",
    "GarminFetchError",
    "GarminRateLimited",
    "GarminAuthError",
    "MAX_SYNC_DAYS",
]
