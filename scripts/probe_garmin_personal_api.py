"""N-47 ① Garmin 官方 Personal API 實測探測（一次性、唯讀）。

用法（專案根目錄）：
    .venv/Scripts/python.exe scripts/probe_garmin_personal_api.py

做什麼：
- 用 personal API key 換 bearer token，逐一打官方端點與幾個非官方路徑
  （確認官方 host 是否也接受），每次請求間隔 1 秒。
- 原始回傳寫到 `output/garmin_personal_probe/<時間戳>/`（已 gitignore）。
- 終端機只印端點名稱、HTTP 狀態、耗時、大小與 JSON 頂層欄位名稱，
  **不印任何值**——回傳可能含 email、userProfileId 等識別資料（CLAUDE.md §🔐 第 3 條）。

憑證：
- key 先讀環境變數 `GARMIN_PERSONAL_API_KEY`，沒有才讀專案根目錄 `.env`。
  `.env` 的正式載入方式待 PLAN §13.4 Q3 定案，這裡只是探測用的最小解析。
- key 與 token 只存在記憶體，不寫檔、不印出；例外只印類別名稱，不印訊息
  （httpx 例外訊息可能帶 URL 與 header）。
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
KEY_ENV = "GARMIN_PERSONAL_API_KEY"
INTERVAL_SEC = 1.0
TIMEOUT_SEC = 30.0
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _read_key() -> str:
    """取得 personal API key：環境變數優先，其次 `.env`。找不到就結束。"""
    key = os.environ.get(KEY_ENV, "").strip()
    if key:
        return key
    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == KEY_ENV:
                key = value.strip().strip('"').strip("'")
                if key:
                    return key
    sys.exit(f"找不到 {KEY_ENV}：請設定環境變數或寫在專案根目錄 .env")


def _shape(data: Any) -> str:
    """描述 JSON 結構但不含任何值：dict 列欄位名、list 列長度與第一筆的欄位名。"""
    if isinstance(data, dict):
        keys = list(data.keys())
        more = f" …+{len(keys) - 20}" if len(keys) > 20 else ""
        return f"dict{{{', '.join(keys[:20])}{more}}}"
    if isinstance(data, list):
        head = _shape(data[0]) if data else "空"
        return f"list[{len(data)}] 第一筆={head}"
    return type(data).__name__


def main() -> int:
    key = _read_key()
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = PROJECT_ROOT / "output" / "garmin_personal_probe" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    today = datetime.date.today()
    d1 = (today - datetime.timedelta(days=1)).isoformat()  # 昨天：睡眠、HRV 已算完
    d7 = (today - datetime.timedelta(days=7)).isoformat()
    d30 = (today - datetime.timedelta(days=30)).isoformat()
    d120 = (today - datetime.timedelta(days=120)).isoformat()
    old = (today - datetime.timedelta(days=730)).isoformat()  # 約兩年前：測可回溯多久

    client = httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_SEC)
    summary: list[dict[str, Any]] = []

    # --- 換 token ---
    try:
        resp = client.post(TOKEN_PATH, headers={"Accept": "*/*", "Authorization": f"ApiKey {key}"})
    except httpx.HTTPError as e:
        print(f"[token] 連線失敗：{type(e).__name__}")
        return 1
    print(f"[token] HTTP {resp.status_code}")
    if resp.status_code != 200:
        return 1
    token = resp.text.strip()
    del key
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        import base64

        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
        hours = (exp - time.time()) / 3600 if exp else None
        print(f"[token] 剩餘效期約 {hours:.1f} 小時" if hours else "[token] JWT 無 exp")
    except Exception as e:  # noqa: BLE001 探測用，只看格式
        print(f"[token] 不是可解析的 JWT：{type(e).__name__}")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def probe(name: str, path: str, params: dict | None = None, binary: bool = False) -> Any:
        time.sleep(INTERVAL_SEC)
        t0 = time.perf_counter()
        try:
            h = dict(headers)
            if binary:
                # 必須含 application/x-zip-compressed，否則回 406（實測 2026-12-13）
                h["Accept"] = "application/zip, application/x-zip-compressed, application/octet-stream"
            r = client.get(path, params=params, headers=h)
        except httpx.HTTPError as e:
            print(f"{name:32s} 連線失敗：{type(e).__name__}")
            summary.append({"name": name, "path": path, "error": type(e).__name__})
            return None
        ms = (time.perf_counter() - t0) * 1000
        row: dict[str, Any] = {"name": name, "path": path, "params": params,
                               "status": r.status_code, "ms": round(ms), "bytes": len(r.content)}
        data = None
        if r.status_code == 200 and r.content:
            if binary:
                (out_dir / f"{name}.zip").write_bytes(r.content)
                row["shape"] = r.headers.get("content-type", "")
            else:
                try:
                    data = r.json()
                    (out_dir / f"{name}.json").write_text(
                        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    row["shape"] = _shape(data)
                except ValueError:
                    row["shape"] = "非 JSON"
        elif r.status_code == 200:
            row["shape"] = "空回應"
        print(f"{name:32s} {r.status_code}  {ms:6.0f}ms  {len(r.content):8d}B  {row.get('shape', '')[:150]}")
        summary.append(row)
        if r.status_code == 429:
            print("遇到 429，停止探測")
            raise SystemExit(2)
        return data

    # --- 官方端點：健康 ---
    probe("profile_settings", "/userprofile-service/userprofile/settings")
    probe("heart_rate_zones", "/biometric-service/heartRateZones/v2")
    probe("sleep", "/sleep-service/sleep/dailySleep", {"date": d1})
    probe("sleep_summaries_7d", "/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": d7, "endDate": d1})
    probe("hrv", f"/hrv-service/hrv/{d1}")
    probe("hrv_summaries_30d", f"/hrv-service/hrv/daily/{d30}/{d1}")
    probe("heart_rate_day", "/wellness-service/wellness/dailyHeartRate", {"date": d1})
    probe("daily_summaries_7d", "/usersummary-service/v2/dailysummaries", {"startDate": d7, "endDate": d1})
    probe("daily_summaries_120d", "/usersummary-service/v2/dailysummaries", {"startDate": d120, "endDate": d1})
    probe("usersummary_daily", "/usersummary-service/usersummary/daily", {"calendarDate": d1})
    probe("stress_daily_7d", f"/usersummary-service/stats/stress/daily/{d7}/{d1}")
    probe("steps_daily_7d", f"/usersummary-service/stats/steps/daily/{d7}/{d1}")
    probe("body_battery_7d", "/wellness-service/wellness/bodyBattery/reports/daily", {"startDate": d7, "endDate": d1})
    probe("vo2max_30d", f"/metrics-service/metrics/maxmet/daily/{d30}/{d1}")
    probe("fitness_age", f"/fitnessage-service/fitnessage/v2/{d1}")
    probe("spo2", f"/wellness-service/wellness/daily/spo2acclimation/{d1}")
    probe("wellness_activity_7d", f"/wellnessactivity-service/activity/summary/range/{d7}/{d1}")
    probe("weight_7d", f"/weight-service/weight/range/{d7}/{d1}", {"includeAll": "true"})
    # 回溯深度
    probe("sleep_2y_ago", "/sleep-service/sleep/dailySleep", {"date": old})
    probe("hrv_2y_ago", f"/hrv-service/hrv/{old}")

    # --- 官方端點：活動 ---
    probe("activity_types", "/activity-service/activity/activityTypes/simple")
    acts = probe("activities_recent", "/activitylist-service/activities/search/activities",
                 {"start": 0, "limit": 10, "activityType": "running"})
    probe("activities_2y_ago", "/activitylist-service/activities/search/activities",
          {"start": 0, "limit": 5, "startDate": old, "endDate": (today - datetime.timedelta(days=700)).isoformat()})
    act_id = acts[0].get("activityId") if isinstance(acts, list) and acts and isinstance(acts[0], dict) else None
    if act_id:
        probe("activity", f"/activity-service/activity/{act_id}")
        probe("activity_workouts", f"/activity-service/activity/{act_id}/workouts")
        probe("activity_fit", f"/download-service/files/activity/{act_id}", binary=True)
        # 非官方路徑：確認官方 host 是否也接受（預期 4xx）
        probe("x_activity_splits", f"/activity-service/activity/{act_id}/splits")
        probe("x_activity_details", f"/activity-service/activity/{act_id}/details",
              {"maxChartSize": 100, "maxPolylineSize": 0})
    else:
        print("找不到最近的跑步活動，略過單場端點")

    # --- 非官方路徑：官方 host 是否也接受 ---
    probe("x_training_readiness", f"/metrics-service/metrics/trainingreadiness/{d1}")
    probe("x_training_status", f"/metrics-service/metrics/trainingstatus/aggregated/{d1}")
    probe("x_health_status", f"/healthstatus-service/healthstatus/summary/{d1}")
    probe("x_stress_intraday", f"/wellness-service/wellness/dailyStress/{d1}")
    probe("x_race_predictions", "/metrics-service/metrics/racepredictions/latest")
    probe("x_endurance_score", "/metrics-service/metrics/endurancescore", {"calendarDate": d1})

    client.close()
    # 摘要只含路徑、狀態與結構；活動 ID 出現在路徑中，但檔案位於已 gitignore 的 output/
    (out_dir / "_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    ok = sum(1 for s in summary if s.get("status") == 200)
    print(f"\n完成：{ok}/{len(summary)} 個請求回 200；原始回傳在 output/garmin_personal_probe/{stamp}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
