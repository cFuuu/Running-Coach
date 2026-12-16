"""從學員檔（`output/athlete_profile.md`）的「比賽成績」表讀出賽事名稱。

賽事名稱由 學員 在學員檔裡手動維護：Garmin 的活動名稱多半是自動產生的
「信義區 跑步」，沒有意義，而學員檔本來就有一張人工整理過的比賽表。
讓那張表當名稱的唯一來源，就不必在資料庫再存一份、兩邊對不上。

只讀「日期」與「名稱」兩欄，以日期對應比賽場次；表格欄序調整不影響，
但標題或欄名改掉就讀不到——讀不到時回傳空 dict，呼叫端退回活動名稱，
不讓整個總覽因為一份個人筆記的格式而失敗。

本模組不碰資料庫，吃檔案路徑回傳 {日期 ISO 字串: 名稱}。
"""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Any, Iterable

# 學員檔裡比賽表所在小節的標題文字（含即可，不比對 # 的層級）
RACE_SECTION_HEADING = "比賽成績"
_DATE_COLUMN = "日期"
_NAME_COLUMN = "名稱"

# 名稱含這些字的場次是自己安排的計時測驗，不是報名的賽事
_PERSONAL_TEST_PATTERN = re.compile(r"測驗|測試")


def is_personal_test(name: str | None) -> bool:
    return bool(name and _PERSONAL_TEST_PATTERN.search(name))


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _clean(cell: str) -> str:
    """去掉粗體標記與註腳上標（¹²³…），保留使用者寫的其他文字。"""
    return re.sub(r"[¹²³⁴⁵⁶⁷⁸⁹⁰]", "", cell.replace("**", "")).strip()


def _read_lines(path: Path | str | None) -> list[str]:
    if path is None:
        return []
    try:
        return Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def _read_table(
    lines: list[str], heading: str, required_columns: tuple[str, ...]
) -> tuple[list[str], list[list[str]]]:
    """讀標題含 heading 的小節裡、表頭含 required_columns 的第一張表。

    回傳 (表頭欄名, 資料列)；找不到時回傳 ([], [])。儲存格已去掉粗體與註腳上標。
    """
    in_section = False
    header: list[str] | None = None
    rows: list[list[str]] = []
    for line in lines:
        if line.lstrip().startswith("#"):
            if in_section and header is not None:
                break  # 已讀完該表所在的小節
            in_section = heading in line
            continue
        if not in_section:
            continue
        if not line.lstrip().startswith("|"):
            if header is not None and rows:
                break  # 表格結束
            continue
        cells = _cells(line)
        if header is None:
            if all(col in cells for col in required_columns):
                header = cells
            continue
        if set("".join(cells)) <= set("-: "):
            continue  # 分隔列 |---|---|
        rows.append([_clean(c) for c in cells])
    return (header or []), rows


def load_race_names(path: Path | str | None) -> dict[str, str]:
    """讀比賽表的「日期 → 名稱」。檔案不存在或找不到表格時回傳空 dict。"""
    header, rows = _read_table(
        _read_lines(path), RACE_SECTION_HEADING, (_DATE_COLUMN, _NAME_COLUMN)
    )
    names: dict[str, str] = {}
    for cells in rows:
        row = dict(zip(header, cells))
        date, name = row.get(_DATE_COLUMN), row.get(_NAME_COLUMN)
        if date and name and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            names[date] = name
    return names


# 學員檔裡「目標賽事」小節（項目｜值 的鍵值表）與「賽程」小節（日期｜名稱 的清單）
TARGET_SECTION_HEADING = "目標賽事"
UPCOMING_SECTION_HEADING = "賽程"
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _valid_date(text: str | None) -> str | None:
    """從儲存格文字取出 ISO 日期（容許「2026-12-20（日）」這類後綴），無效回傳 None。"""
    match = _ISO_DATE.search(text or "")
    if not match:
        return None
    try:
        datetime.date.fromisoformat(match.group())
    except ValueError:
        return None
    return match.group()


_TRAILING_DISTANCE = re.compile(r"^(.*?)\s*(\d+(?:\.\d+)?\s*[Kk])$")


def _split_distance(name: str) -> tuple[str, str | None]:
    """把名稱結尾的距離（例如「2026 臺北馬拉松 42K」的 42K）拆成獨立欄位。

    學員檔的慣例是距離寫在名稱最後；沒有就回傳 (原名稱, None)。
    """
    match = _TRAILING_DISTANCE.match(name)
    if not match or not match.group(1):
        return name, None
    return match.group(1), match.group(2).replace(" ", "").upper()


def _race(name: str, date: str) -> dict[str, Any]:
    base_name, distance = _split_distance(name)
    return {
        "name": base_name,
        "distance": distance,
        # 數值公里數（「21.0975K」→ 21.0975），前端依此分級上色，不必再解析字串
        "distance_km": float(distance[:-1]) if distance else None,
        "date": date,
    }


def load_race_schedule(path: Path | str | None) -> dict[str, Any]:
    """讀學員檔的目標賽事與賽程。

    回傳 {"target": 賽事 | None, "upcoming": [賽事, ...]}，賽事為
    {"name", "distance", "distance_km", "date"}；distance 是從名稱結尾拆出的「42K」
    這類字串、distance_km 是對應的公里數，沒有距離則兩者皆為 None。
    upcoming 只放目標賽事以外的場次（暖身賽等），目標賽事不必在賽程重複列一次。
    檔案不存在或找不到表格時 target 為 None、upcoming 為空。
    """
    lines = _read_lines(path)

    target = None
    _, target_rows = _read_table(lines, TARGET_SECTION_HEADING, ("項目", "值"))
    fields = {cells[0]: cells[1] for cells in target_rows if len(cells) >= 2}
    target_date = _valid_date(fields.get("日期"))
    if fields.get("賽事") and target_date:
        target = _race(fields["賽事"], target_date)

    upcoming = []
    header, rows = _read_table(
        lines, UPCOMING_SECTION_HEADING, (_DATE_COLUMN, _NAME_COLUMN)
    )
    for cells in rows:
        row = dict(zip(header, cells))
        date = _valid_date(row.get(_DATE_COLUMN))
        if date and row.get(_NAME_COLUMN):
            upcoming.append(_race(row[_NAME_COLUMN], date))
    return {"target": target, "upcoming": upcoming}


# 學員檔裡「輕鬆跑能力」小節（項目｜值 的鍵值表）：輕鬆配速寫成「6:00~6:30 /km」
EASY_PACE_SECTION_HEADING = "輕鬆跑能力"
_EASY_PACE_RANGE = re.compile(r"(\d{1,2}):([0-5]\d)\s*[~～\-–—]\s*(\d{1,2}):([0-5]\d)")


def load_easy_pace_range(path: Path | str | None) -> tuple[int, int] | None:
    """讀學員檔的輕鬆配速區間，回傳 (較快, 較慢) 秒/公里；沒寫或格式不對回傳 None。

    課表只寫時間沒寫距離時，呼叫端用它的中點把時間換算成預計里程。
    讀不到就回 None，呼叫端不推算，不去猜一個預設配速。
    """
    _, rows = _read_table(_read_lines(path), EASY_PACE_SECTION_HEADING, ("項目", "值"))
    fields = {cells[0]: cells[1] for cells in rows if len(cells) >= 2}
    match = _EASY_PACE_RANGE.search(fields.get("輕鬆配速", ""))
    if not match:
        return None
    a = int(match.group(1)) * 60 + int(match.group(2))
    b = int(match.group(3)) * 60 + int(match.group(4))
    return (min(a, b), max(a, b))


def race_countdown(
    schedule: dict[str, Any],
    today: datetime.date,
    plan_names: Iterable[str] = (),
) -> dict[str, Any]:
    """由賽程算出「下場賽事」與「目標賽事」各還有幾天（比賽當天為 0）。

    下場賽事＝目標賽事與賽程裡、日期不早於 today 的最近一場；已過期的場次不顯示。
    兩者皆為 {"name", "distance", "distance_km", "date", "days_left", "is_target", "has_plan"}
    或 None。另附 "all"：所有未過期賽事（含目標），依日期由近到遠，供前端「全部賽事」清單用。

    plan_names：有賽前計畫的賽事名稱（呼叫端以 find_race_plans() 對應好再傳入，
    本函式維持純函式、不讀檔），決定各場的 has_plan。另附 "past_with_plan"：
    已過期且有計畫的賽事，依日期由新到舊（N-50，賽後仍可閱讀計畫）。
    """
    plans = set(plan_names)
    target = schedule.get("target")
    candidates = [
        {**race, "is_target": race is target}
        for race in [*schedule.get("upcoming", []), *([target] if target else [])]
    ]

    def entry(race: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": race["name"],
            "distance": race.get("distance"),
            "distance_km": race.get("distance_km"),
            "date": race["date"],
            "days_left": (datetime.date.fromisoformat(race["date"]) - today).days,
            "is_target": race["is_target"],
            "has_plan": race["name"] in plans,
        }

    entries = [entry(c) for c in candidates]
    upcoming = [r for r in entries if r["days_left"] >= 0]
    past = [r for r in entries if r["days_left"] < 0 and r["has_plan"]]
    return {
        "next": min(upcoming, key=lambda r: r["date"], default=None),
        "target": next((r for r in upcoming if r["is_target"]), None),
        "all": sorted(upcoming, key=lambda r: r["date"]),
        "past_with_plan": sorted(past, key=lambda r: r["date"], reverse=True),
    }


# ---------------------------------------------------------------------------
# 賽前計畫（N-50，PLAN §15）：`race_plan_*.md`，第一個 `# ` 標題包含賽事名稱即對應
# ---------------------------------------------------------------------------

RACE_PLAN_GLOB = "race_plan_*.md"
# 賽前準備清單（N-50 ⑧，PLAN §15.9）：與計畫檔同資料夾、同一套 H1 對應規則
RACE_CHECKLIST_GLOB = "race_checklist_*.md"


def schedule_race_names(schedule: dict[str, Any] | None) -> list[str]:
    """學員檔目標賽事＋賽程裡所有賽事名稱（含已過期，已去掉距離），保留順序、不重複。"""
    if not schedule:
        return []
    races = [*schedule.get("upcoming", []), *([schedule["target"]] if schedule.get("target") else [])]
    return list(dict.fromkeys(r["name"] for r in races if r.get("name")))


def _plan_title(path: Path) -> str | None:
    """計畫檔的第一個 H1（`# 標題`）；沒有 H1 或讀檔失敗回傳 None。"""
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.startswith("# "):
                    return line[2:].strip() or None
    except (OSError, UnicodeDecodeError):
        return None
    return None


def find_race_plans(
    plan_dir: Path | str | None, names: Iterable[str], pattern: str = RACE_PLAN_GLOB
) -> dict[str, Path]:
    """回傳 {賽事名稱: 計畫檔路徑}：計畫檔 H1 包含該名稱即對應，一場對到多檔取修改時間最新的。

    `pattern` 換成 RACE_CHECKLIST_GLOB 即用同一套規則找賽前準備清單。
    資料夾不存在、讀檔失敗、沒有 H1 一律當作沒有計畫，不報錯（不影響首頁其他內容）。
    """
    wanted = [n for n in dict.fromkeys(names) if n]
    if plan_dir is None or not wanted:
        return {}
    try:
        files = sorted(Path(plan_dir).glob(pattern))
    except OSError:
        return {}
    found: dict[str, tuple[float, Path]] = {}
    for path in files:
        title = _plan_title(path)
        if not title:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        for name in wanted:
            if name in title and (name not in found or mtime > found[name][0]):
                found[name] = (mtime, path)
    return {name: path for name, (_, path) in found.items()}


def _markdown_renderer():
    from markdown_it import MarkdownIt

    # html=False：檔案裡的原始 HTML 一律跳脫；連結沿用 markdown-it 內建的危險協定過濾
    return MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def render_race_plan(path: Path) -> dict[str, Any]:
    """讀計畫檔並轉成 {title, html, updated_at}。H1 當標題、不重複放進 html。

    第一個 `## ` 章節之前的前言不輸出：那裡放的是檔案說明（性質、不進版控、產出日期、
    資料來源），屬於維護資訊而非計畫內容，不該出現在 Dashboard 與離線快照
    （2026-12-15 學員）。檔案沒有任何 `## ` 章節時才整份輸出。

    讀檔失敗時拋 OSError，由呼叫端轉成 404。
    """
    text = Path(path).read_text(encoding="utf-8")
    title = None
    body_lines = []
    for line in text.splitlines():
        if title is None and line.startswith("# "):
            title = line[2:].strip()
            continue
        body_lines.append(line)
    first_section = next((i for i, line in enumerate(body_lines) if line.startswith("## ")), None)
    if first_section is not None:
        body_lines = body_lines[first_section:]
    updated = datetime.datetime.fromtimestamp(Path(path).stat().st_mtime)
    return {
        "title": title or Path(path).stem,
        "html": _markdown_renderer().render("\n".join(body_lines)),
        "updated_at": updated.isoformat(timespec="seconds"),
    }
