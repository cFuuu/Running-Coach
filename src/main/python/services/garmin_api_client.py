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

前一個來源失敗才試下一個。N-48 起每個來源有健康狀態（`source_health()`）：
連續失敗 3 次或認證失敗即停用該來源，本次剩下的請求直接走另一條；某邊 429 也只停用
該邊，兩邊都不能用才拋 `GarminRateLimited` 停止同步。所有換路與失敗都會回報給使用者。
各來源實際用了幾次記在 `source_counts`。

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
    """觸發 Garmin rate limit（429），且**兩個來源都不能用了**——應停止本次同步，稍後再試。

    單一來源 429 時 client 會停用該來源、改走另一條（N-48 Q1），不會拋出本例外。
    ⚠️ 攔到此例外時**不要**立即重試。Garmin 的限制以 IP 為單位累積，
    連續重試只會延長封鎖時間。
    """


class GarminSourceAuthFailed(GarminFetchError):
    """某個來源的認證在同步途中失效（官方換 token 後仍 401／403、非官方 token 失效）。

    client 收到即停用該來源（N-48 Q2），不重試。
    """


class GarminNotFound(GarminFetchError):
    """該項資料不存在（404）。視為單筆資料問題，不計入「連續失敗」。"""


def _classify(e: Exception) -> GarminFetchError:
    """把底層（非官方 garminconnect）例外轉為本模組的錯誤型別。

    ⚠️ 不把原始訊息原樣帶出——它可能含 request header／token 片段
    （CLAUDE.md §🔐 第 3 條）。只保留型別名稱與狀態碼判定結果。
    """
    name = type(e).__name__
    text = f"{name}: {e}"
    if "429" in text or "TooManyRequests" in name or "RateLimit" in name:
        return GarminRateLimited(f"Garmin rate limit（{name}）")
    if "Authentication" in name or "401" in text or "403" in text:
        return GarminSourceAuthFailed(f"非官方認證失效（{name}），請重新執行 garmin_auth login")
    if "404" in text:
        return GarminNotFound(f"查無資料（{name}，HTTP 404）")
    return GarminFetchError(f"抓取失敗（{name}）")


class PersonalApiSession:
    """官方 Personal API 的 HTTP 連線：帶 bearer token 發 GET，回原始資料。

    token 由 `garmin_auth.load_personal_token()` 管理（快取、到期前換新）。
    收到 401 時強制換一次新 token 再試一次（token 可能被撤銷）；仍失敗就報錯。
    錯誤訊息只含狀態碼，不含 URL、header 或回應內容。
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
                    raise GarminSourceAuthFailed(str(e)) from None
                continue
            break
        if resp.status_code == 429:
            raise GarminRateLimited("Garmin 官方 API rate limit（HTTP 429）")
        if resp.status_code in (401, 403):
            raise GarminSourceAuthFailed(f"官方 API 認證失敗（HTTP {resp.status_code}）")
        if resp.status_code == 404:
            raise GarminNotFound("官方 API 查無資料（HTTP 404）")
        # 204：資料尚未產生（例如當天的 HRV 還沒算出來），視為成功但沒有內容（實測 2026-12-14）
        if resp.status_code not in (200, 204):
            raise GarminFetchError(f"官方 API 回 HTTP {resp.status_code}")
        return resp

    def get_json(self, path: str, params: dict | None = None) -> Any:
        resp = self._request(path, params, "application/json")
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            raise GarminFetchError("官方 API 回傳格式不符（不是 JSON）") from None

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


# --- 來源健康狀態（N-48 §14.2）---
OFFICIAL, UNOFFICIAL = "official", "unofficial"
SOURCE_LABELS = {OFFICIAL: "官方 API", UNOFFICIAL: "非官方來源"}
# 同一來源連續失敗幾次就停用（認證失敗、429 立即停用）。可用環境變數覆寫。
SOURCE_DOWN_AFTER_FAILURES_ENV = "RC_GARMIN_SOURCE_DOWN_AFTER_FAILURES"
DEFAULT_SOURCE_DOWN_AFTER_FAILURES = 3

# 給使用者看的資料項目名稱（item 鍵 → 中文）
ITEM_LABELS = {
    "activities": "活動清單",
    "activity_fit": "活動 FIT",
    "activity_splits": "分圈",
    "activity_details": "逐點資料",
    "sleep": "睡眠",
    "hrv": "HRV",
    "stats": "每日彙總",
    "heart_rate_intraday": "日內心率",
    "training_readiness": "Training Readiness",
    "training_status": "訓練狀態",
    "stress_intraday": "日內壓力",
    "health_status": "健康狀態",
    "user_sex": "性別",
    "heart_rate_zones": "心率區間",
    "race_predictions": "賽事預測",
    "lactate_threshold": "乳酸閾值",
    "endurance_score": "耐力分數",
    "fitness_age": "體能年齡",
    "hill_score": "爬坡分數",
}

# 錯誤類型（事件紀錄用）
_ERROR_KINDS = (
    (GarminRateLimited, "rate_limited"),
    (GarminSourceAuthFailed, "auth_failed"),
    (GarminNotFound, "not_found"),
)


def _error_kind(e: GarminFetchError) -> str:
    return next((kind for cls, kind in _ERROR_KINDS if isinstance(e, cls)), "error")


def _resolve_down_after() -> int:
    raw = os.environ.get(SOURCE_DOWN_AFTER_FAILURES_ENV, "").strip()
    try:
        return max(1, int(raw)) if raw else DEFAULT_SOURCE_DOWN_AFTER_FAILURES
    except ValueError:
        return DEFAULT_SOURCE_DOWN_AFTER_FAILURES


class GarminApiClient:
    """已認證的 Garmin client，附自我節制的請求間隔與雙來源備援（N-47／N-48）。

    用法：
        client = GarminApiClient()          # 兩個來源都不可用才拋 GarminAuthRequired
        acts = client.fetch_activities(start_date, end_date)
        client.source_health()              # 本次各來源狀態與給使用者的說明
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
        # 各來源狀態：ok／degraded／down／disabled（未設定）
        self._state = {OFFICIAL: "ok", UNOFFICIAL: "ok"}
        self._down_reason: dict[str, str] = {}
        self._consecutive = {OFFICIAL: 0, UNOFFICIAL: 0}
        self._events: dict[tuple[str, str, str], int] = {}
        self._item_ok: dict[str, int] = {}
        self._item_failed: dict[str, int] = {}
        # 某來源失敗後由另一條補上的次數（鍵為失敗的那個來源）
        self._rescued = {OFFICIAL: 0, UNOFFICIAL: 0}
        self._down_after = _resolve_down_after()

        if _personal is not None:
            self._personal = _personal
        elif _client is not None or personal_api_key() is None:
            self._personal = None
            self._state[OFFICIAL] = "disabled"
        else:
            try:
                self._personal = PersonalApiSession(tokenstore)
            except GarminAuthError as e:
                self._personal = None
                self.personal_error = str(e)
                self._mark_down(OFFICIAL, str(e))

        if _client is not None:
            self._client = _client
        elif _personal is not None:
            self._client = None  # 測試只注入官方時，不碰真實 token
            self._state[UNOFFICIAL] = "disabled"
        else:
            try:
                self._client = load_client(tokenstore)
            except GarminAuthError as e:
                self._client = None
                self.unofficial_error = str(e)
                self._mark_down(UNOFFICIAL, str(e))

        if self._personal is None and self._client is None:
            reasons = [r for r in (self.personal_error, self.unofficial_error) if r]
            raise GarminAuthRequired("\n".join(reasons) or "沒有可用的 Garmin 認證")

        self.source_counts = {OFFICIAL: 0, UNOFFICIAL: 0}
        # N-48 ④：官方區間查詢的預抓結果（ISO 日期 → 原始資料）；None 代表沒有預抓或預抓失敗
        self._range_hrv: dict[str, dict] | None = None
        self._range_sleep: dict[str, dict] | None = None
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

    # --- 來源健康狀態 ---

    def _usable(self, source: str) -> bool:
        backend = self._personal if source == OFFICIAL else self._client
        return backend is not None and self._state[source] != "down"

    def _mark_down(self, source: str, reason: str) -> None:
        self._state[source] = "down"
        self._down_reason.setdefault(source, reason)

    def _record_event(self, source: str, item: str, kind: str) -> None:
        key = (source, item, kind)
        self._events[key] = self._events.get(key, 0) + 1

    def _attempt(self, source: str, item: str, fn: Callable[[], Any]) -> Any:
        """呼叫單一來源一次，並更新健康狀態。

        - 成功：連續失敗歸零、計數。
        - 429：停用該來源；另一條還能用就讓呼叫端換路，否則拋 `GarminRateLimited` 停止同步。
        - 認證失敗：立即停用該來源。
        - 404：記事件，不計入連續失敗（多半是那天沒資料）。
        - 其他（連線、逾時、5xx、格式不符）：連續失敗達門檻就停用。
        """
        other = UNOFFICIAL if source == OFFICIAL else OFFICIAL
        try:
            result = fn()
        except GarminFetchError as e:
            kind = _error_kind(e)
            self._record_event(source, item, kind)
            if kind == "rate_limited":
                self._mark_down(source, "觸發 Garmin rate limit（HTTP 429）")
                if not self._usable(other):
                    raise GarminRateLimited(
                        "兩個來源都觸發 Garmin rate limit 或不可用。請停止同步並等待數分鐘，"
                        "勿連續重試——限制以 IP 累積，重試會延長封鎖時間。"
                    ) from None
                raise GarminFetchError(str(e)) from None
            if kind == "auth_failed":
                self._mark_down(source, str(e))
            elif kind == "not_found":
                if self._state[source] == "ok":
                    self._state[source] = "degraded"
            else:
                self._consecutive[source] += 1
                if self._state[source] == "ok":
                    self._state[source] = "degraded"
                if self._consecutive[source] >= self._down_after:
                    self._mark_down(source, f"連續 {self._consecutive[source]} 次請求失敗（{e}）")
            raise
        self._consecutive[source] = 0
        self.source_counts[source] += 1
        return result

    def _route(
        self,
        item: str,
        official: Callable[[], Any] | None,
        unofficial: Callable[[], Any] | None,
        *,
        prefer_official: bool = True,
    ) -> Any:
        """依序嘗試兩個來源。已停用的來源直接跳過（不再白打一次）；前一個失敗才試下一個。

        全部失敗時拋最後的錯誤，並把該項記為「未更新」。
        """
        order = [(OFFICIAL, official), (UNOFFICIAL, unofficial)]
        if not prefer_official:
            order.reverse()
        last_error: GarminFetchError | None = None
        failed_sources: list[str] = []
        for source, fn in order:
            if fn is None or not self._usable(source):
                continue
            try:
                result = self._attempt(source, item, fn)
            except GarminRateLimited:
                self._item_failed[item] = self._item_failed.get(item, 0) + 1
                raise
            except GarminFetchError as e:
                last_error = e
                failed_sources.append(source)
                continue
            self._item_ok[item] = self._item_ok.get(item, 0) + 1
            for failed in failed_sources:
                self._rescued[failed] += 1
            return result
        self._item_failed[item] = self._item_failed.get(item, 0) + 1
        if last_error is not None:
            raise last_error
        needs = [s for s, fn in order if fn is not None]
        hint = ("（非官方請執行 python -m src.main.python.services.garmin_auth login）"
                if UNOFFICIAL in needs else "（請檢查 .env 的 GARMIN_PERSONAL_API_KEY）")
        raise GarminFetchError(
            f"{ITEM_LABELS.get(item, item)}只能從{'或'.join(SOURCE_LABELS[x] for x in needs)}取得，"
            f"但目前不可用{hint}"
        )

    def source_health(self) -> dict:
        """本次同步各來源的狀態、事件與「未更新」項目，供同步結果與使用者提示（N-48）。

        `messages` 是給使用者看的中文句子；全部正常時為空 list。
        不含任何 token、URL 參數或回應內容。
        """
        events = [
            {"source": s, "item": i, "kind": k, "count": n}
            for (s, i, k), n in sorted(self._events.items())
        ]
        not_updated = sorted(i for i in self._item_failed if not self._item_ok.get(i))
        partial = sorted(i for i in self._item_failed if self._item_ok.get(i))
        messages: list[str] = []
        for source in (OFFICIAL, UNOFFICIAL):
            label = SOURCE_LABELS[source]
            other = SOURCE_LABELS[UNOFFICIAL if source == OFFICIAL else OFFICIAL]
            state = self._state[source]
            failures = sum(n for (s, _, k), n in self._events.items() if s == source)
            if state == "down":
                messages.append(f"{label}已停用：{self._down_reason.get(source, '原因不明')}。"
                                f"本次改走{other}")
            elif state == "degraded":
                rescued = self._rescued[source]
                messages.append(f"{label}有 {failures} 次請求失敗"
                                + (f"，其中 {rescued} 次已改走{other}補上" if rescued else ""))
        if not_updated:
            messages.append("以下項目本次未更新：" + "、".join(ITEM_LABELS.get(i, i) for i in not_updated))
        if partial:
            messages.append("以下項目部分日期未更新：" + "、".join(ITEM_LABELS.get(i, i) for i in partial))
        return {
            OFFICIAL: self._state[OFFICIAL],
            UNOFFICIAL: self._state[UNOFFICIAL],
            "events": events,
            "not_updated": not_updated,
            "partially_updated": partial,
            "messages": messages,
        }

    @property
    def has_official(self) -> bool:
        """官方來源目前是否可用（決定分圈與逐點要不要改走 FIT）。"""
        return self._usable(OFFICIAL)

    # --- 兩個來源的原始呼叫 ---

    def _official(self, path: str, params: dict | None = None) -> Any:
        """呼叫官方 Personal API（GET JSON），套用節流。只在 `_route` 內使用。"""
        self._throttle()
        return self._personal.get_json(path, params)

    def _unofficial(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        """呼叫非官方 garminconnect 的方法，套用節流與錯誤轉換。只在 `_route` 內使用。

        `garminconnect` 有部分方法為 keyword-only（如 `get_lactate_threshold`），
        用位置參數會 `TypeError`，故同時接受 keyword 引數。
        """
        self._throttle()
        try:
            return getattr(self._client, method_name)(*args, **kwargs)
        except Exception as e:
            raise _classify(e) from None

    def _call(self, item: str, method_name: str, *args: Any, **kwargs: Any) -> Any:
        """只有非官方來源的資料：經 `_route` 呼叫，讓失敗也記進健康狀態。"""
        return self._route(item, None, lambda: self._unofficial(method_name, *args, **kwargs))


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
            "activities",
            lambda: self._official_activities(start_date, end_date),
            lambda: self._unofficial(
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
        def download() -> bytes | None:
            self._throttle()
            content = self._personal.get_bytes(
                f"/download-service/files/activity/{int(activity_id)}", FIT_ACCEPT
            )
            try:
                with zipfile.ZipFile(io.BytesIO(content)) as z:
                    name = next((n for n in z.namelist() if n.lower().endswith(".fit")), None)
                    return z.read(name) if name else None
            except zipfile.BadZipFile:
                raise GarminFetchError("官方 API 回傳的 FIT 不是有效的 ZIP") from None

        # 只有官方；失敗時由同步端退回非官方的分圈／逐點（garmin_sync_runner._fit_points）
        return self._route("activity_fit", download, None)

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
        result = self._call("activity_splits", "get_activity_splits", str(activity_id))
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
        return self._call(
            "activity_details", "get_activity_details", str(activity_id), DETAIL_MAX_CHART_POINTS, 0
        )

    # --- 每日身體數據 ---
    #
    # ⚠️ Training Readiness／Body Battery／HRV status 皆為 Garmin（Firstbeat）
    # 黑盒衍生值。**照抓照存**，但取用時必須帶 `garmin_blackbox` 標記
    # （`unusable`），只可作為校準與對照，不得作為判讀依據。
    # 見 PLAN.md §1「黑盒衍生值照抓照存、只當對照組」。

    def prefetch_wellness_range(self, start_date: datetime.date, end_date: datetime.date) -> None:
        """以官方區間端點一次取整段的 HRV 與睡眠（N-48 ④），各 1 次請求。

        - HRV：區間版每筆與單日版的 `hrvSummary` 欄位相同（2026-12-14 實測），之後
          `fetch_hrv` 直接用預抓結果，不再逐日請求；區間內沒有的日期視為當天沒有資料。
        - 睡眠：仍以非官方為主（官方沒有睡眠階段時間軸），預抓結果只在非官方失敗時
          接手，省掉逐日打官方。區間版欄位是單日版的超集合。
        預抓失敗不影響同步：留空即照舊逐日查詢，失敗照樣記進健康狀態。
        """
        if not self._usable(OFFICIAL):
            return
        start, end = start_date.isoformat(), end_date.isoformat()
        try:
            data = self._attempt(OFFICIAL, "hrv", lambda: self._official(
                f"/hrv-service/hrv/daily/{start}/{end}"))
            self._range_hrv = {
                x["calendarDate"]: x for x in (data or {}).get("hrvSummaries") or []
                if isinstance(x, dict) and x.get("calendarDate")
            }
        except GarminRateLimited:
            raise
        except GarminFetchError:
            self._range_hrv = None
        if not self._usable(OFFICIAL):
            return
        try:
            data = self._attempt(OFFICIAL, "sleep", lambda: self._official(
                "/sleep-service/sleep/dailySleepSummariesByDate",
                {"startDate": start, "endDate": end}))
            self._range_sleep = {
                x["calendarDate"]: x for x in data or []
                if isinstance(x, dict) and x.get("calendarDate")
            }
        except GarminRateLimited:
            raise
        except GarminFetchError:
            self._range_sleep = None

    def fetch_sleep(self, cdate: datetime.date, prefer_official: bool = False) -> dict | None:
        """取得單日睡眠資料（預設非官方優先：官方沒有 `sleepLevels`）。

        `prefer_official=True` 用於兩階段同步的第一階段：先用官方（多半是已預抓的區間結果，
        不另請求）讓畫面先有睡眠分數，睡眠階段時間軸留給第二階段的非官方補上。

        官方回傳等同非官方的 `dailySleepDTO` 那一層，退回官方時包成相同結構。
        """
        def official() -> dict | None:
            if self._range_sleep is not None:  # 已預抓整段（N-48 ④），不必再請求
                data = self._range_sleep.get(cdate.isoformat())
            else:
                data = self._official("/sleep-service/sleep/dailySleep", {"date": cdate.isoformat()})
            return {"dailySleepDTO": data} if data else None

        return self._route(
            "sleep", official, lambda: self._unofficial("get_sleep_data", cdate.isoformat()),
            prefer_official=prefer_official,
        )

    def fetch_hrv(self, cdate: datetime.date) -> dict | None:
        """取得單日 HRV（含 Garmin 的 status 評級，屬黑盒衍生值）。

        已用 `prefetch_wellness_range` 預抓時直接取用，不發請求。
        """
        if self._range_hrv is not None:
            self._item_ok["hrv"] = self._item_ok.get("hrv", 0) + 1
            item = self._range_hrv.get(cdate.isoformat())
            return {"hrvSummary": item} if item else None
        return self._route(
            "hrv",
            lambda: self._official(f"/hrv-service/hrv/{cdate.isoformat()}"),
            lambda: self._unofficial("get_hrv_data", cdate.isoformat()),
        )

    def fetch_training_readiness(self, cdate: datetime.date) -> list[dict]:
        """取得單日 Training Readiness（⚠️ Garmin 黑盒衍生值）。"""
        return list(
            self._call("training_readiness", "get_training_readiness", cdate.isoformat()) or []
        )

    def fetch_stats(self, cdate: datetime.date) -> dict | None:
        """取得單日總覽統計（步數、靜止心率、壓力等）。"""
        return self._route(
            "stats",
            lambda: self._official(
                "/usersummary-service/usersummary/daily", {"calendarDate": cdate.isoformat()}
            ),
            lambda: self._unofficial("get_stats", cdate.isoformat()),
        )

    def fetch_stress_intraday(self, cdate: datetime.date) -> dict | None:
        """取得單日壓力與身體能量的日內序列（每 3 分鐘一點）。

        實測 2026-10-22：`stressValuesArray` 為 `[時間戳(ms, GMT), 壓力]`，
        `bodyBatteryValuesArray` 為 `[時間戳, 狀態, 數值, 版本]`，同一支回傳。
        """
        return self._call("stress_intraday", "get_stress_data", cdate.isoformat())

    def fetch_heart_rate_intraday(self, cdate: datetime.date) -> dict | None:
        """取得單日心率日內序列（`heartRateValues`：`[時間戳(ms, GMT), bpm]`）。"""
        return self._route(
            "heart_rate_intraday",
            lambda: self._official(
                "/wellness-service/wellness/dailyHeartRate", {"date": cdate.isoformat()}
            ),
            lambda: self._unofficial("get_heart_rates", cdate.isoformat()),
        )

    def fetch_health_status(self, cdate: datetime.date) -> dict | None:
        """取得單日健康狀態（Garmin Connect「健康狀態」卡）。

        `garminconnect` 沒有對應方法，直接呼叫 Garmin Connect 網頁使用的端點
        （學員 於 2026-10-22 自網頁 Network 面板取得；網頁版前綴 `/gc-api` 是瀏覽器
        專用的轉接，經 connectapi 主機時不需要）。回傳 `metrics` 陣列：每個指標的
        睡眠期間數值、個人基準上下限、`status`（IN_RANGE 等）與 `percentage`
        （數值在範圍內的位置），另有 `outliersCount`。實測與網頁數字完全一致。
        """
        return self._call(
            "health_status", "connectapi",
            f"/healthstatus-service/healthstatus/summary/{cdate.isoformat()}",
        )

    def fetch_user_sex(self) -> str | None:
        """取得 Garmin 個人資料中的性別（MALE／FEMALE），供 VO2max 分級查表。

        個人資料含生日等其他欄位，這裡只取性別一項往外傳，其餘不落地也不回傳。
        """
        profile = self._call("user_sex", "get_user_profile") or {}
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
        return list(
            self._call("heart_rate_zones", "connectapi", "/biometric-service/heartRateZones") or []
        )

    def fetch_training_status(self, cdate: datetime.date) -> dict | None:
        """取得單日訓練狀態與訓練負荷（Training Status）。

        一支端點同時帶回真 ACWR（急慢性負荷比，Acute:Chronic Workload
        Ratio）、急/慢性負荷、最佳負荷範圍、VO2Max 精確值、熱適應——
        每日僅 +1 次請求。⚠️ 回傳結構以 deviceId 字串為 key（非固定名稱），
        解析邏輯見 `garmin_sync_runner.normalize_training_status()`。
        """
        return self._call("training_status", "get_training_status", cdate.isoformat())

    def fetch_race_predictions(self) -> dict | None:
        """取得賽事完賽預測（5K／10K／半馬／全馬）。

        簽章為 `(startdate, enddate, _type)` 但三者皆可省略；實測
        （2026-09-02）不帶引數即回傳當前推估值的單筆 dict，
        `fromCalendarDate`／`toCalendarDate` 為 None、`calendarDate`
        為當日——故不帶引數。
        """
        return self._call("race_predictions", "get_race_predictions")

    def fetch_lactate_threshold(self) -> dict | None:
        """取得乳酸閾值心率與配速，以及功能性閾值功率（FTP）。

        ⚠️ 此方法為 **keyword-only**（簽章 `(*, latest=True, start_date=None,
        end_date=None, aggregation='daily')`）——傳位置參數會 `TypeError`，
        且該例外會被 `_unofficial()` 轉成 `GarminFetchError` 後由呼叫端吞掉，
        欄位靜默落成 NULL。2026-09-02 實測確認，故明確以 `latest=True` 呼叫。

        回傳為兩個子區塊：`speed_and_heart_rate`（配速與心率）與
        `power`（FTP），非平坦結構。
        """
        return self._call("lactate_threshold", "get_lactate_threshold", latest=True)

    def fetch_endurance_score(self, cdate: datetime.date) -> dict | None:
        """取得耐力分數與來源貢獻拆解（P1，中長期趨勢用）。

        簽章為 `(startdate, enddate=None)`。省略 `enddate` 時回傳該日的
        單筆快照 dict（實測 2026-09-02 含 `overallScore`／`contributors`）；
        帶 `enddate` 則回傳區間彙整，結構不同——本專案只取單日快照。
        """
        return self._call("endurance_score", "get_endurance_score", cdate.isoformat())

    def fetch_fitness_age(self, cdate: datetime.date) -> dict | None:
        """取得體能年齡與四項成分（P1）。"""
        return self._call("fitness_age", "get_fitnessage_data", cdate.isoformat())

    def fetch_hill_score(self, cdate: datetime.date) -> dict | None:
        """取得爬坡分數（P1）。

        簽章與 `fetch_endurance_score()` 同為 `(startdate, enddate=None)`，
        省略 `enddate` 回傳單日快照。
        """
        return self._call("hill_score", "get_hill_score", cdate.isoformat())

    def fetch_daily_wellness_raw(
        self,
        cdate: datetime.date,
        items: tuple[str, ...] | None = None,
        sleep_prefer_official: bool = False,
    ) -> dict:
        """彙整單日各來源的原始回傳，供正規化層使用。

        各項獨立容錯：某一項抓不到（該日無資料）不影響其他項，
        以 `None` 表示。但 rate limit 一律往外拋——那代表應停止整批同步。

        `training_status` 為 2026-09-02 新增（Task 1B-9）：每日 wellness
        端點數由 4 → 5，`garmin_sync_runner._WELLNESS_ENDPOINTS_PER_DAY`
        須同步更新，否則耗時預告會低估。2026-10-22 新增 `stress_intraday`／
        `heart_rate_intraday`（Garmin 卡片的日內圖），5 → 7；同日再加
        `health_status`（健康狀態卡），7 → 8。

        `items`（N-48 §14.4）：只抓指定的項目（兩階段同步用），省略即全部；
        沒抓的項目不放進回傳，正規化時視同沒有資料（COALESCE 不會蓋掉既有值）。
        """
        out: dict[str, Any] = {"date": cdate.isoformat()}
        for key, fn in (
            ("stats", self.fetch_stats),
            ("sleep", lambda d: self.fetch_sleep(d, prefer_official=sleep_prefer_official)),
            ("hrv", self.fetch_hrv),
            ("training_readiness", self.fetch_training_readiness),
            ("training_status", self.fetch_training_status),
            ("stress_intraday", self.fetch_stress_intraday),
            ("heart_rate_intraday", self.fetch_heart_rate_intraday),
            ("health_status", self.fetch_health_status),
        ):
            if items is not None and key not in items:
                continue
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
        不吃日期參數）。簽章不符時 `_unofficial()` 會把 `TypeError` 轉為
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
