"""race_names 的單元測試——用合成的學員檔，不含任何真實個人資料。"""

import datetime
import os
import tempfile
import unittest
from pathlib import Path

from src.main.python.services.race_names import (
    RACE_CHECKLIST_GLOB,
    find_race_plans,
    is_personal_test,
    load_easy_pace_range,
    load_race_names,
    load_race_schedule,
    race_countdown,
    render_race_plan,
    schedule_race_names,
)

_PROFILE = """# 學員檔

## 目標

| 項目 | 內容 |
|---|---|
| 日期 | 名稱 |

### 比賽成績

說明文字。

| 賽事 | 日期 | 名稱 | 時間 |
|---|---|---|---|
| 半馬 | 2025-12-21 | 城市馬拉松 | 1:57:27 |
| **10K** | **2025-11-23** | **城市 10K（PB）** | 52:30 |
| 3K | 2026-10-08 | 跑班 3K 速度測試 | 13:59² |
| 5K | 不是日期 | 應略過 | 25:00 |

² 註腳

| 日期 | 名稱 |
|---|---|
| 2020-01-01 | 下一張表不該讀到 |

### 首馬注意事項

| 日期 | 名稱 |
|---|---|
| 2021-01-01 | 別的小節 |
"""


class LoadRaceNamesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "athlete_profile.md"
        self.path.write_text(_PROFILE, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_only_the_race_table(self):
        self.assertEqual(
            load_race_names(self.path),
            {
                "2025-12-21": "城市馬拉松",
                "2025-11-23": "城市 10K（PB）",
                "2026-10-08": "跑班 3K 速度測試",
            },
        )

    def test_missing_file_returns_empty(self):
        self.assertEqual(load_race_names(Path(self.tmp.name) / "nope.md"), {})
        self.assertEqual(load_race_names(None), {})

    def test_file_without_race_section_returns_empty(self):
        self.path.write_text("# 學員檔\n\n| 日期 | 名稱 |\n|---|---|\n| 2025-01-01 | x |\n", encoding="utf-8")
        self.assertEqual(load_race_names(self.path), {})


_SCHEDULE_PROFILE = """# 學員檔

## 目標賽事

| 項目 | 值 |
|---|---|
| 賽事 | 範例馬拉松（全程）|
| 日期 | 2026-12-20（日）|
| 主要目標 | sub-4:30 |

### 賽程（未來賽事）

| 日期 | 名稱 |
|---|---|
| 2026-11-15 | 範例 10K |
| 不是日期 | 應略過 |
| 2026-13-45 | 無效日期應略過 |

### 比賽成績

| 賽事 | 日期 | 名稱 |
|---|---|---|
| 半馬 | 2025-12-21 | 已完成的賽事 |
"""


class LoadRaceScheduleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "athlete_profile.md"
        self.path.write_text(_SCHEDULE_PROFILE, encoding="utf-8")

    def test_reads_target_and_upcoming(self):
        self.assertEqual(
            load_race_schedule(self.path),
            {
                "target": {
                    "name": "範例馬拉松（全程）", "distance": None, "distance_km": None,
                    "date": "2026-12-20",
                },
                "upcoming": [
                    {"name": "範例", "distance": "10K", "distance_km": 10.0, "date": "2026-11-15"}
                ],
            },
        )

    def test_trailing_distance_is_split_from_name(self):
        self.path.write_text(
            "## 目標賽事\n\n| 項目 | 值 |\n|---|---|\n| 賽事 | 2026 範例馬拉松 42K |\n| 日期 | 2026-12-20 |\n\n"
            "### 賽程\n\n| 日期 | 名稱 |\n|---|---|\n"
            "| 2026-11-08 | 範例盃 21.0975 k |\n| 2026-11-09 | 10K 路跑 |\n",
            encoding="utf-8",
        )
        schedule = load_race_schedule(self.path)
        self.assertEqual(schedule["target"]["name"], "2026 範例馬拉松")
        self.assertEqual(schedule["target"]["distance"], "42K")
        self.assertEqual(schedule["target"]["distance_km"], 42.0)
        self.assertEqual(schedule["upcoming"][0]["distance"], "21.0975K")
        self.assertEqual(schedule["upcoming"][0]["distance_km"], 21.0975)
        # 距離不在結尾（或名稱只剩距離）時不拆，保留原名稱
        self.assertEqual(
            schedule["upcoming"][1],
            {"name": "10K 路跑", "distance": None, "distance_km": None, "date": "2026-11-09"},
        )

    def test_race_results_table_does_not_leak_into_upcoming(self):
        names = [r["name"] for r in load_race_schedule(self.path)["upcoming"]]
        self.assertNotIn("已完成的賽事", names)

    def test_missing_file_or_sections_returns_empty_schedule(self):
        empty = {"target": None, "upcoming": []}
        self.assertEqual(load_race_schedule(Path(self.tmp.name) / "nope.md"), empty)
        self.assertEqual(load_race_schedule(None), empty)
        self.path.write_text("# 學員檔\n", encoding="utf-8")
        self.assertEqual(load_race_schedule(self.path), empty)


class RaceCountdownTest(unittest.TestCase):
    TARGET = {"name": "目標馬", "date": "2026-12-20"}
    TODAY = datetime.date(2026, 10, 21)

    def test_next_is_nearest_upcoming_and_target_is_separate(self):
        schedule = {"target": self.TARGET, "upcoming": [{"name": "暖身賽", "date": "2026-11-15"}]}
        result = race_countdown(schedule, self.TODAY)
        self.assertEqual(result["next"]["name"], "暖身賽")
        self.assertEqual(result["next"]["days_left"], 25)
        self.assertFalse(result["next"]["is_target"])
        self.assertEqual(result["target"]["days_left"], 60)
        self.assertTrue(result["target"]["is_target"])

    def test_next_is_target_when_no_other_race(self):
        result = race_countdown({"target": self.TARGET, "upcoming": []}, self.TODAY)
        self.assertEqual(result["next"], result["target"])
        self.assertTrue(result["next"]["is_target"])

    def test_race_day_is_zero_and_past_races_are_dropped(self):
        schedule = {"target": self.TARGET, "upcoming": [{"name": "已過", "date": "2026-10-01"}]}
        self.assertEqual(race_countdown(schedule, datetime.date(2026, 12, 20))["target"]["days_left"], 0)
        after = race_countdown(schedule, datetime.date(2026, 12, 21))
        self.assertIsNone(after["next"])
        self.assertIsNone(after["target"])

    def test_empty_schedule(self):
        self.assertEqual(
            race_countdown({"target": None, "upcoming": []}, self.TODAY),
            {"next": None, "target": None, "all": [], "past_with_plan": []},
        )

    def test_all_lists_every_upcoming_race_by_date_and_skips_past(self):
        schedule = {
            "target": self.TARGET,
            "upcoming": [
                {"name": "較晚賽", "date": "2026-12-01"},
                {"name": "已過", "date": "2026-10-01"},
                {"name": "暖身賽", "date": "2026-11-15"},
            ],
        }
        result = race_countdown(schedule, self.TODAY)
        self.assertEqual([r["name"] for r in result["all"]], ["暖身賽", "較晚賽", "目標馬"])
        self.assertEqual([r["is_target"] for r in result["all"]], [False, False, True])


class LoadEasyPaceRangeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _load(self, heading, value):
        text = f"## {heading}\n\n| 項目 | 值 |\n|---|---|\n| 輕鬆配速 | {value} |\n"
        path = Path(self.tmp.name) / "profile.md"
        path.write_text(text, encoding="utf-8")
        return load_easy_pace_range(path)

    def test_reads_range(self):
        self.assertEqual(self._load("輕鬆跑能力", "6:00~6:30 /km"), (360, 390))

    def test_reversed_range_is_ordered_fast_to_slow(self):
        self.assertEqual(self._load("輕鬆跑能力", "**6:30–6:00** /km"), (360, 390))

    def test_missing_section_or_bad_value_is_none(self):
        self.assertIsNone(self._load("別的小節", "6:00~6:30"))
        self.assertIsNone(self._load("輕鬆跑能力", "很慢"))

    def test_missing_file_is_none(self):
        self.assertIsNone(load_easy_pace_range(Path(self.tmp.name) / "nope.md"))
        self.assertIsNone(load_easy_pace_range(None))


class IsPersonalTestTest(unittest.TestCase):
    def test_test_keywords(self):
        self.assertTrue(is_personal_test("跑班 3K 速度測試"))
        self.assertTrue(is_personal_test("5K 計時測驗"))

    def test_regular_race(self):
        self.assertFalse(is_personal_test("台北馬半程"))
        self.assertFalse(is_personal_test(None))


if __name__ == "__main__":
    unittest.main()


class RaceCountdownPlanTest(unittest.TestCase):
    """has_plan 與 past_with_plan（N-50）。"""

    TODAY = datetime.date(2026, 10, 21)
    SCHEDULE = {
        "target": {"name": "目標馬", "date": "2026-12-20"},
        "upcoming": [
            {"name": "暖身賽", "date": "2026-11-15"},
            {"name": "春季賽", "date": "2026-03-01"},
            {"name": "夏季賽", "date": "2026-07-01"},
            {"name": "無計畫舊賽", "date": "2026-05-01"},
        ],
    }

    def test_has_plan_marks_each_race(self):
        result = race_countdown(self.SCHEDULE, self.TODAY, {"目標馬"})
        self.assertTrue(result["target"]["has_plan"])
        self.assertFalse(result["next"]["has_plan"])
        self.assertEqual([r["has_plan"] for r in result["all"]], [False, True])

    def test_past_with_plan_only_lists_past_races_with_plans_newest_first(self):
        result = race_countdown(self.SCHEDULE, self.TODAY, {"春季賽", "夏季賽", "目標馬"})
        self.assertEqual([r["name"] for r in result["past_with_plan"]], ["夏季賽", "春季賽"])
        self.assertTrue(all(r["days_left"] < 0 for r in result["past_with_plan"]))

    def test_without_plans_nothing_is_marked(self):
        result = race_countdown(self.SCHEDULE, self.TODAY)
        self.assertEqual(result["past_with_plan"], [])
        self.assertFalse(any(r["has_plan"] for r in result["all"]))


def _write(path: Path, text: str, mtime: float | None = None) -> Path:
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


class FindRacePlansTest(unittest.TestCase):
    """計畫檔對應（N-50）：全部是合成的範例計畫。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_title_containing_name_matches(self):
        path = _write(self.dir / "race_plan_a.md", "# 2026 範例城市馬拉松 賽前計畫\n\n## 總結\n")
        self.assertEqual(find_race_plans(self.dir, ["範例城市馬拉松", "別場"]), {"範例城市馬拉松": path})

    def test_newest_file_wins_when_several_match(self):
        _write(self.dir / "race_plan_old.md", "# 範例賽 舊版\n", mtime=1_000_000)
        new = _write(self.dir / "race_plan_new.md", "# 範例賽 新版\n", mtime=2_000_000)
        self.assertEqual(find_race_plans(self.dir, ["範例賽"]), {"範例賽": new})

    def test_only_first_h1_counts_and_files_without_h1_are_ignored(self):
        _write(self.dir / "race_plan_noh1.md", "## 範例賽\n\n內文提到範例賽\n")
        _write(self.dir / "race_plan_other.md", "# 別場\n\n# 範例賽\n")
        self.assertEqual(find_race_plans(self.dir, ["範例賽"]), {})

    def test_other_file_names_are_ignored(self):
        _write(self.dir / "notes.md", "# 範例賽\n")
        self.assertEqual(find_race_plans(self.dir, ["範例賽"]), {})

    def test_checklist_pattern_uses_same_rule_and_keeps_files_apart(self):
        plan = _write(self.dir / "race_plan_a.md", "# 範例賽 賽前計畫\n")
        checklist = _write(self.dir / "race_checklist_a.md", "# Race Prep Checklist — 範例賽\n")
        self.assertEqual(find_race_plans(self.dir, ["範例賽"]), {"範例賽": plan})
        self.assertEqual(find_race_plans(self.dir, ["範例賽"], RACE_CHECKLIST_GLOB),
                         {"範例賽": checklist})

    def test_missing_dir_or_none_returns_empty(self):
        self.assertEqual(find_race_plans(self.dir / "nope", ["範例賽"]), {})
        self.assertEqual(find_race_plans(None, ["範例賽"]), {})

    def test_schedule_race_names_includes_past_and_target(self):
        schedule = {"target": {"name": "目標"}, "upcoming": [{"name": "甲"}, {"name": "目標"}]}
        self.assertEqual(schedule_race_names(schedule), ["甲", "目標"])
        self.assertEqual(schedule_race_names(None), [])


class RenderRacePlanTest(unittest.TestCase):
    def test_title_html_and_escaping(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp) / "race_plan_x.md", (
                "# 範例賽 賽前計畫\n\n## 總結\n\n~~舊配速~~\n\n"
                "| 距離 | 時刻 |\n|---|---|\n| 10K | 約 43 分 |\n\n"
                "<script>alert(1)</script>\n\n[壞連結](javascript:alert(1))\n"
            ))
            result = render_race_plan(path)
        self.assertEqual(result["title"], "範例賽 賽前計畫")
        html = result["html"]
        self.assertNotIn("<h1>", html)
        self.assertIn("<h2>總結</h2>", html)
        self.assertIn("<table>", html)
        self.assertIn("<s>舊配速</s>", html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn('href="javascript:', html)
        self.assertRegex(result["updated_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


class RenderRacePlanPreambleTest(unittest.TestCase):
    """第一個 ## 之前的檔案說明（性質、產出日期、資料來源）不輸出。"""

    def render(self, text: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            return render_race_plan(_write(Path(tmp) / "race_plan_x.md", text))["html"]

    def test_preamble_before_first_section_is_dropped(self):
        html = self.render("# 範例賽\n\n> **性質**：個人資料，不進版控\n> 資料來源：範例\n\n---\n\n## 總結\n\n內容\n")
        self.assertNotIn("性質", html)
        self.assertNotIn("資料來源", html)
        self.assertNotIn("<hr", html.split("<h2>")[0])
        self.assertTrue(html.startswith("<h2>總結</h2>"))
        self.assertIn("內容", html)

    def test_file_without_sections_is_kept_whole(self):
        self.assertIn("只有一段", self.render("# 範例賽\n\n只有一段\n"))
