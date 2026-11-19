"""把一場實際活動配對到當初的計畫課表——規則為純函式，只有載入器唯讀資料庫，不寫入任何決策。

## 為什麼需要這層

`training_plan.linked_activity_id` 是明確的連結欄位，但 2026-09-03 時**全專案
沒有任何一行寫入它**（實測：246 筆課表中 0 筆有值；2026-10-24 起只有學員在
行事曆手動確認時會寫，見原則 4）。因此實務上絕大多數配對都走「同一天」的啟發式，而先前的實作只做了「同日期 + 取第一筆」——
不看運動類型、不管同一天有沒有別場活動也在搶同一份課表、歧義時直接選一個
而不告訴呼叫端這是猜的。

本專案 65 天有多場活動，最常見組合是 `walking, running`。舊邏輯會把走路那場
配到當天的跑步課表，而且以裸資料的形式送進 MCP `get_session_detail` 給教練，
沒有任何信賴度標記——違反 PLAN.md §7.3「事實層輸出必附信賴度」。

## 本模組的原則

1. **精確優先**：先看 `linked_activity_id`，再退到啟發式。
2. **啟發式要有防護**：日期相符**且**運動類型相容**且**該課表沒有被同一天
   其他活動同時競爭。
3. **歧義就說歧義**：候選超過一個時回傳 `ambiguous` 並附原因，**不選**。
   呼叫端據此不輸出計畫，而非硬塞一個可能錯的。
4. **不落地**：本模組只回傳判斷結果，不寫 `linked_activity_id`，啟發式的
   `inferred` 結果也**永遠不持久化**。唯一的例外是**學員親自確認**的連結：
   PLAN.md §1「課表配對歧義時由學員確認，確認結果寫入 `linked_activity_id`」
   （2026-10-24／N-29）開放 `PUT /api/plan/{plan_id}/link` 寫入這一欄，實作在
   `training_plan_store.set_plan_link()`，本模組仍然不寫。寫入後步驟 1 的精確
   配對即生效。其餘配對結果的持久化仍屬 N-7 爭點②（版本化模型），未定案。

5. **跨日（2026-11-19／N-42）**：學員確認的連結不論日期都算 `exact`；
   週末（週六↔週日）另有一條自動推論 `weekend_window`，規則見
   `_match_weekend_window()`。同日配對永遠優先。

## 分層

配對規則全部是純函式（`match_activity_to_plan()`、`match_activities()`）。
`load_match_context()` 是本模組唯一的資料庫存取，而且只讀：把「日期範圍＋
週末鄰日＋跨日連結」的課表與活動一次抓齊，給行事曆、單場明細、課種判定
三處共用，避免各自抓資料時範圍不一致。

## 尚未涵蓋

反方向的「計畫 → 有沒有被執行」（漏課偵測）不在本模組——那是 N-7 的 B2，
需要先定義「脫節」的門檻與出處。本模組只回答「這場活動當初排的是什麼」。
"""

from __future__ import annotations

import datetime
import sqlite3
from typing import Any, Literal

from src.main.python.services.activity_types import (
    RUNNING_ACTIVITY_TYPES,
    STRENGTH_ACTIVITY_TYPES,
)

MatchState = Literal["exact", "inferred", "ambiguous", "none"]

# `training_plan.workout_type` → 可視為執行了該課表的 `activities.activity_type`。
#
# `rest` 刻意不列：休息日沒有「對應的活動」，當天真的去跑了不代表執行了休息課表。
# `cross_training` 用排除法（非跑步、非重訓）——交叉訓練的定義本來就是「跑步與
# 重訓以外的有氧」，逐一列舉單車/游泳/健行只會漏掉沒想到的種類。
#
# 公開（去底線）供 dashboard_queries.get_calendar() 重用，判斷「當天是否
# 排了跑步類課表」——不可另抄一份判斷邏輯（見 AGENTS.md 技術債預防原則）。
RUNNING_WORKOUT_TYPES = frozenset({"easy", "tempo", "interval", "lsd", "race"})
_STRENGTH_WORKOUT_TYPES = frozenset({"strength"})
_CROSS_TRAINING_WORKOUT_TYPES = frozenset({"cross_training"})


def is_compatible(workout_type: str | None, activity_type: str | None) -> bool:
    """該課種是否可能由這個運動類型的活動來執行。"""
    if not workout_type or not activity_type:
        return False
    if workout_type in RUNNING_WORKOUT_TYPES:
        return activity_type in RUNNING_ACTIVITY_TYPES
    if workout_type in _STRENGTH_WORKOUT_TYPES:
        return activity_type in STRENGTH_ACTIVITY_TYPES
    if workout_type in _CROSS_TRAINING_WORKOUT_TYPES:
        return (
            activity_type not in RUNNING_ACTIVITY_TYPES
            and activity_type not in STRENGTH_ACTIVITY_TYPES
        )
    # 'rest' 與任何未來新增的課種：不臆測相容性
    return False


def match_activity_to_plan(
    activity: dict[str, Any],
    plan_rows: list[dict[str, Any]],
    same_day_activities: list[dict[str, Any]],
) -> dict[str, Any]:
    """把一場活動配對到計畫課表。

    參數：
        activity            ：至少含 `id`、`activity_type`
        plan_rows           ：**該活動當天**的生效課表列，含 `id`、`workout_type`、
                              `linked_activity_id`
        same_day_activities ：同一天的所有活動（含 `activity` 自己），至少含
                              `id`、`activity_type`

    回傳 `{state, method, plan, reason}`：
        state  ：exact / inferred / ambiguous / none
        method ：linked_activity_id / date_and_sport / None
        plan   ：配對到的課表列；state 非 exact/inferred 時為 None
        reason ：未能配對或歧義的原因代碼；配對成功時為 None
    """
    activity_id = activity.get("id")

    # 1) 精確配對：明確的連結欄位，來源是學員在行事曆的手動確認（見原則 4）。
    for plan in plan_rows:
        if activity_id is not None and plan.get("linked_activity_id") == activity_id:
            return {
                "state": "exact",
                "method": "linked_activity_id",
                "plan": plan,
                "reason": None,
            }

    # 2) 啟發式候選：運動類型相容，且該課表未被連結到「別場」活動。
    candidates = [
        plan
        for plan in plan_rows
        if is_compatible(plan.get("workout_type"), activity.get("activity_type"))
        and (
            plan.get("linked_activity_id") is None
            or plan.get("linked_activity_id") == activity_id
        )
    ]
    if not candidates:
        return {
            "state": "none",
            "method": None,
            "plan": None,
            "reason": "no_compatible_plan",
        }
    if len(candidates) > 1:
        return {
            "state": "ambiguous",
            "method": None,
            "plan": None,
            "reason": "multiple_plan_candidates",
        }

    # 3) 反向競爭：同一天有多場活動同樣相容於這份課表時，無法斷定是哪一場
    #    執行了它。硬選一場會讓另一場也宣稱自己執行了同一份課表。
    plan = candidates[0]
    competitors = [
        other
        for other in same_day_activities
        if other.get("id") != activity_id
        and is_compatible(plan.get("workout_type"), other.get("activity_type"))
    ]
    if competitors:
        return {
            "state": "ambiguous",
            "method": None,
            "plan": None,
            "reason": "multiple_activities_for_one_plan",
        }

    return {
        "state": "inferred",
        "method": "date_and_sport",
        "plan": plan,
        "reason": None,
    }


# --------------------------------------------------------------------------
# 跨日配對（2026-11-19／N-42）
# --------------------------------------------------------------------------

# 週末窗口不挪的課種：rest 沒有對應活動；race 日期固定，另一天的跑步不可能是那場比賽。
_WINDOW_EXCLUDED_WORKOUT_TYPES = frozenset({"rest", "race"})

WEEKEND_WINDOW_METHOD = "weekend_window"


def weekend_partner(date_iso: str) -> str | None:
    """週六回傳隔天（週日）、週日回傳前一天（週六），平日回 None。

    週六與週日屬同一個課表週（週一到週日），所以窗口不會跨週。
    """
    day = datetime.date.fromisoformat(date_iso)
    if day.weekday() == 5:
        return (day + datetime.timedelta(days=1)).isoformat()
    if day.weekday() == 6:
        return (day - datetime.timedelta(days=1)).isoformat()
    return None


def with_weekend_partners(dates: list[str]) -> list[str]:
    """日期清單加上各自的週末鄰日（去重、排序）。課表或連結變動時，鄰日的活動
    配對也可能跟著變，重算課種要把鄰日一起算進去。"""
    out = set(dates)
    for d in dates:
        partner = weekend_partner(d)
        if partner is not None:
            out.add(partner)
    return sorted(out)


def _match_weekend_window(
    activity: dict[str, Any],
    activity_date: str,
    activities_by_date: dict[str, list[dict[str, Any]]],
    plans_by_date: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    """週末窗口：週六的課在週日做、或週日的課在週六做，推論為已執行。

    全部成立才配對（呼叫端已確認同日配對為 none）：
      1. 活動在週六或週日
      2. 活動當天沒有任何運動種類相容的課表（有的話代表當天自己有課，不挪）
      3. 週末另一天恰好一份相容、未被連結、課種不是 rest／race 的課表
      4. 那份課表當天沒有任何相容活動（當天有做就是當天做的）
      5. 活動當天沒有別場相容主課在搶（同 match_activity_to_plan 的反向競爭）

    不看距離：這裡只回答「課表有沒有被執行」（Fu 2026-11-19 決定）；課種要不要
    因此改標由 workout_type_resolution 另設門檻。
    """
    partner = weekend_partner(activity_date)
    if partner is None:
        return None
    activity_id = activity.get("id")
    activity_type = activity.get("activity_type")

    if any(
        is_compatible(p.get("workout_type"), activity_type)
        for p in plans_by_date.get(activity_date, [])
    ):
        return None

    candidates = [
        p
        for p in plans_by_date.get(partner, [])
        if p.get("workout_type") not in _WINDOW_EXCLUDED_WORKOUT_TYPES
        and is_compatible(p.get("workout_type"), activity_type)
        and p.get("linked_activity_id") is None
    ]
    if len(candidates) != 1:
        return None
    plan = candidates[0]

    if any(
        is_compatible(plan.get("workout_type"), other.get("activity_type"))
        for other in activities_by_date.get(partner, [])
    ):
        return None
    if any(
        other.get("id") != activity_id
        and is_compatible(plan.get("workout_type"), other.get("activity_type"))
        for other in activities_by_date.get(activity_date, [])
    ):
        return None

    return {
        "state": "inferred",
        "method": WEEKEND_WINDOW_METHOD,
        "plan": plan,
        "reason": None,
    }


def match_activities(
    activities_by_date: dict[str, list[dict[str, Any]]],
    plans_by_date: dict[str, list[dict[str, Any]]],
) -> dict[int, dict[str, Any]]:
    """一次配對所有活動，回傳 `{activity_id: match}`。

    參數（通常來自 `load_match_context()`）：
        activities_by_date：主課（**不含暖身**），每筆至少 `id`、`activity_type`
        plans_by_date     ：生效課表，每筆至少 `id`、`planned_date`、`workout_type`、
                            `linked_activity_id`

    match 同 `match_activity_to_plan()` 的 `{state, method, plan, reason}`，另加
    `plan_date`（配到的課表日期，可能與活動不同天；沒配到為 None）。順序：
        1. 學員確認的連結（`linked_activity_id`），**不論日期**皆為 exact
        2. 同日啟發式（`match_activity_to_plan`）
        3. 同日為 none 時才試週末窗口（`_match_weekend_window`）
    """
    linked: dict[int, dict[str, Any]] = {}
    for plans in plans_by_date.values():
        for plan in plans:
            if plan.get("linked_activity_id") is not None:
                linked[plan["linked_activity_id"]] = plan

    matches: dict[int, dict[str, Any]] = {}
    for activity_date, activities in activities_by_date.items():
        for activity in activities:
            activity_id = activity.get("id")
            if activity_id in linked:
                result = {
                    "state": "exact",
                    "method": "linked_activity_id",
                    "plan": linked[activity_id],
                    "reason": None,
                }
            else:
                result = match_activity_to_plan(
                    activity, plans_by_date.get(activity_date, []), activities
                )
                if result["state"] == "none":
                    shifted = _match_weekend_window(
                        activity, activity_date, activities_by_date, plans_by_date
                    )
                    if shifted is not None:
                        result = shifted
            plan = result["plan"]
            result["plan_date"] = plan.get("planned_date") if plan else None
            matches[activity_id] = result
    return matches


def load_match_context(
    conn: sqlite3.Connection, athlete_id: int, start: str, end: str
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """唯讀：抓 [start, end] 配對所需的活動與課表，回傳 `(activities_by_date, plans_by_date)`。

    範圍比 [start, end] 大，否則邊界上的配對會錯：
        - 前後各多抓一天：週末窗口要看鄰日（週六在範圍末端時，週日在範圍外）
        - 範圍內活動被連結到的課表，不論日期（跨日手動連結）
        - 範圍內課表連結到的活動，不論日期（課表日要知道自己被哪一場執行）

    活動只取主課（`warmup_for_activity_id IS NULL`）：暖身不參與配對（N-25）。
    """
    span_start = (datetime.date.fromisoformat(start) - datetime.timedelta(days=1)).isoformat()
    span_end = (datetime.date.fromisoformat(end) + datetime.timedelta(days=1)).isoformat()

    activity_sql = (
        "SELECT id, date(started_at) AS d, activity_type, distance_km FROM activities "
        "WHERE athlete_id = ? AND warmup_for_activity_id IS NULL AND "
    )
    plan_sql = (
        "SELECT id, planned_date, workout_type, planned_distance_km, planned_duration_sec, "
        "planned_pace_sec_per_km, plan_source, linked_activity_id, notes FROM training_plan "
        "WHERE athlete_id = ? AND is_active = 1 AND "
    )

    activities = {
        row["id"]: dict(row)
        for row in conn.execute(
            activity_sql + "date(started_at) >= ? AND date(started_at) <= ?",
            (athlete_id, span_start, span_end),
        )
    }
    plans = {
        row["id"]: dict(row)
        for row in conn.execute(
            plan_sql + "planned_date >= ? AND planned_date <= ?",
            (athlete_id, span_start, span_end),
        )
    }
    if activities:
        ids = list(activities)
        placeholders = ",".join("?" for _ in ids)
        for row in conn.execute(
            plan_sql + f"linked_activity_id IN ({placeholders})", (athlete_id, *ids)
        ):
            plans.setdefault(row["id"], dict(row))
    linked_ids = [
        p["linked_activity_id"]
        for p in plans.values()
        if p["linked_activity_id"] is not None and p["linked_activity_id"] not in activities
    ]
    if linked_ids:
        placeholders = ",".join("?" for _ in linked_ids)
        for row in conn.execute(
            activity_sql + f"id IN ({placeholders})", (athlete_id, *linked_ids)
        ):
            activities.setdefault(row["id"], dict(row))

    activities_by_date: dict[str, list[dict[str, Any]]] = {}
    for activity in sorted(activities.values(), key=lambda a: (a["d"], a["id"])):
        activities_by_date.setdefault(activity["d"], []).append(activity)
    plans_by_date: dict[str, list[dict[str, Any]]] = {}
    for plan in sorted(plans.values(), key=lambda p: (p["planned_date"], p["id"])):
        plans_by_date.setdefault(plan["planned_date"], []).append(plan)
    return activities_by_date, plans_by_date
