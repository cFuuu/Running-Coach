"""vdot_engine 的單元測試——全部使用合成活動資料，不含任何真實個人資料。"""

import datetime
import unittest

from src.main.python.services.vdot_engine import (
    compute_pace_zones,
    detraining_factor,
    estimate_max_effort_pace,
    estimate_vdot,
    estimate_vdot_and_paces,
    longest_run_gap_days,
    project_to_marathon_time_sec,
    running_vo2,
    select_candidate,
    vdot_equivalence_table,
    vdot_from_race,
)

# 與引擎 _DISTANCE_KM 一致的標準距離，測試用
KM = {"3k": 3.0, "5k": 5.0, "10k": 10.0, "half_marathon": 21.0975, "marathon": 42.195}

REFERENCE_DATE = datetime.date(2026, 8, 19)
RESTING_HR = 60


def _activity(
    days_ago: int,
    distance_category: str,
    is_max_effort: bool = True,
    label: str | None = None,
    avg_hr_bpm: float | None = None,
    pace_sec_per_km: float | None = None,
) -> dict:
    return {
        "date": REFERENCE_DATE - datetime.timedelta(days=days_ago),
        "distance_category": distance_category,
        "is_max_effort": is_max_effort,
        "label": label or f"{distance_category}-{days_ago}d",
        "avg_hr_bpm": avg_hr_bpm,
        "pace_sec_per_km": pace_sec_per_km,
    }


class TestSelectCandidate(unittest.TestCase):
    def test_short_distance_beyond_90_days_is_excluded(self):
        activities = [_activity(days_ago=91, distance_category="10k")]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertFalse(result["available"])

    def test_short_distance_within_90_days_is_selected(self):
        activities = [_activity(days_ago=89, distance_category="10k")]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertTrue(result["available"])
        self.assertEqual(result["distance_category"], "10k")
        self.assertEqual(result["confidence"], "high")

    def test_long_distance_beyond_90_but_within_long_gate_is_selected_with_low_confidence(self):
        activities = [_activity(days_ago=150, distance_category="half_marathon")]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertTrue(result["available"])
        self.assertEqual(result["distance_category"], "half_marathon")
        self.assertEqual(result["confidence"], "low")

    def test_long_distance_beyond_long_gate_is_excluded(self):
        activities = [_activity(days_ago=200, distance_category="marathon")]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertFalse(result["available"])

    def test_recent_short_distance_loses_to_older_but_valid_long_distance(self):
        """較新的短距離候選 vs 較舊但通過門檻的長距離候選——代表性排序優先於新鮮度。"""
        activities = [
            _activity(days_ago=10, distance_category="10k", label="recent-10k"),
            _activity(days_ago=150, distance_category="half_marathon", label="older-half"),
        ]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertTrue(result["available"])
        self.assertEqual(result["distance_category"], "half_marathon")
        self.assertEqual(result["activity"]["label"], "older-half")

    def test_same_rank_candidates_take_the_newest(self):
        activities = [
            _activity(days_ago=80, distance_category="half_marathon", label="half-80d"),
            _activity(days_ago=30, distance_category="half_marathon", label="half-30d"),
        ]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertTrue(result["available"])
        self.assertEqual(result["activity"]["label"], "half-30d")

    def test_empty_candidate_list_returns_unavailable_with_reason(self):
        result = select_candidate([], reference_date=REFERENCE_DATE)
        self.assertFalse(result["available"])
        self.assertIn("reason", result)
        self.assertTrue(result["reason"])

    def test_all_candidates_fail_freshness_gate_returns_unavailable(self):
        activities = [
            _activity(days_ago=200, distance_category="5k"),
            _activity(days_ago=400, distance_category="marathon"),
        ]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertFalse(result["available"])

    def test_non_max_effort_activity_without_hr_data_is_not_a_candidate(self):
        """沒有心率/配速資料的非全力活動無法換算，維持排除。"""
        activities = [
            _activity(days_ago=10, distance_category="10k", is_max_effort=False),
        ]
        result = select_candidate(activities, reference_date=REFERENCE_DATE, max_hr_bpm=190)
        self.assertFalse(result["available"])

    def test_unknown_distance_category_is_ignored(self):
        activities = [
            {
                "date": REFERENCE_DATE - datetime.timedelta(days=10),
                "distance_category": "some_unrecognized_category",
                "is_max_effort": True,
            }
        ]
        result = select_candidate(activities, reference_date=REFERENCE_DATE)
        self.assertFalse(result["available"])

    def test_default_reference_date_is_today_when_not_supplied(self):
        activity = _activity(days_ago=1, distance_category="5k")
        # _activity() 以固定的 REFERENCE_DATE 推算日期，這裡要改用真正的今天
        activity["date"] = datetime.date.today() - datetime.timedelta(days=1)
        activities = [activity]
        # reference_date 省略時應退回 datetime.date.today()，這筆活動昨天發生，
        # 無論今天實際日期為何都應通過新鮮度門檻。
        result = select_candidate(activities)
        self.assertTrue(result["available"])


class TestEstimateMaxEffortPace(unittest.TestCase):
    def _convert(self, pace, avg_hr, category="10k"):
        return estimate_max_effort_pace(
            pace_sec_per_km=pace, avg_hr_bpm=avg_hr, max_hr_bpm=190,
            resting_hr_bpm=RESTING_HR, distance_category=category,
        )

    def test_vdot_of_converted_pace_equals_vo2r_estimate(self):
        """換算後的配速代回 Daniels 公式，VDOT 必須等於 %HRR≈%VO2R 推出的
        VO2max——兩段公式互為反運算。"""
        pace, hr = 360, 140
        hrr = (hr - RESTING_HR) / (190 - RESTING_HR)
        expected = 3.5 + (running_vo2(pace) - 3.5) / hrr
        for category in ("3k", "10k", "half_marathon"):
            with self.subTest(category=category):
                converted = self._convert(pace, hr, category)
                vdot = vdot_from_race(KM[category], converted * KM[category])
                self.assertAlmostEqual(vdot, expected, places=1)

    def test_lower_hr_at_same_pace_means_faster_equivalent(self):
        self.assertLess(self._convert(360, 130), self._convert(360, 150))

    def test_hr_above_max_hr_is_clamped(self):
        """avg_hr 因感測器雜訊略高於 max_hr 時，視同 %HRR = 100%。"""
        self.assertAlmostEqual(self._convert(300, 195), self._convert(300, 190), places=3)

    def test_hr_at_or_below_resting_cannot_be_converted(self):
        self.assertIsNone(self._convert(400, RESTING_HR))

    def test_easy_run_no_longer_inflated(self):
        """回歸：2026-10-14 實測的輕鬆 10K（5:46、146bpm、HRmax 195、RHR 56）
        舊公式推出 VDOT 48.5。新公式仍會偏高（次最大推估的已知偏誤），
        但必須明顯低於舊值。"""
        converted = estimate_max_effort_pace(346, 146, 195, 56, "10k")
        vdot = vdot_from_race(10.0, converted * 10.0)
        self.assertLess(vdot, 46)
        self.assertGreater(vdot, 38)


class TestSelectCandidateWithHrConversion(unittest.TestCase):
    def _select(self, activities, **kwargs):
        kwargs.setdefault("max_hr_bpm", 190)
        kwargs.setdefault("resting_hr_bpm", RESTING_HR)
        return select_candidate(activities, reference_date=REFERENCE_DATE, **kwargs)

    def _easy(self, category="10k", days_ago=5):
        return _activity(days_ago=days_ago, distance_category=category, is_max_effort=False,
                         avg_hr_bpm=123.5, pace_sec_per_km=400)

    def test_low_intensity_activity_is_converted_and_usable(self):
        """低強度活動（65% HRmax）換算後仍可用，且信賴度標記較低。"""
        result = self._select([self._easy()])
        self.assertTrue(result["available"])
        self.assertEqual(result["confidence"], "low")
        self.assertTrue(result["hr_converted"])
        self.assertLess(result["effective_pace_sec_per_km"], 400)

    def test_activity_without_hr_data_remains_excluded(self):
        activities = [
            _activity(days_ago=5, distance_category="10k", is_max_effort=False)
        ]
        self.assertFalse(self._select(activities)["available"])

    def test_missing_max_hr_bpm_excludes_non_max_effort_candidates(self):
        """呼叫端未提供 max_hr_bpm 時，非全力候選無法換算，視為不合格。"""
        self.assertFalse(self._select([self._easy()], max_hr_bpm=None)["available"])

    def test_missing_resting_hr_excludes_low_intensity_candidates(self):
        """%HRR 需要靜止心率，缺了就不換算（而不是退回舊的 %HRmax 公式）。"""
        self.assertFalse(self._select([self._easy()], resting_hr_bpm=None)["available"])

    def test_high_intensity_non_max_effort_activity_is_not_downgraded(self):
        """心率已接近全力（>=85% HRmax）的候選，即使 is_max_effort=False 也不需要換算降級。"""
        activities = [
            _activity(
                days_ago=5,
                distance_category="10k",
                is_max_effort=False,
                avg_hr_bpm=170,  # 170/190 ≈ 89.5%，高於門檻
                pace_sec_per_km=330,
            )
        ]
        result = self._select(activities, resting_hr_bpm=None)  # 不需換算，故不需 RHR
        self.assertTrue(result["available"])
        self.assertEqual(result["confidence"], "high")
        self.assertFalse(result["hr_converted"])
        self.assertEqual(result["effective_pace_sec_per_km"], 330)

    def test_real_effort_beats_converted_candidate_regardless_of_distance(self):
        """2026-10-14 修正：換算候選即使距離代表性較高，也不能壓過真實全力成績
        （原本換算的半馬會贏過真實 10K，錯誤的換算因此主導結果）。"""
        activities = [
            _activity(days_ago=5, distance_category="3k", is_max_effort=True, pace_sec_per_km=280),
            self._easy(category="half_marathon", days_ago=10),
        ]
        result = self._select(activities)
        self.assertEqual(result["distance_category"], "3k")
        self.assertFalse(result["hr_converted"])

    def test_converted_candidates_still_ranked_by_distance_among_themselves(self):
        activities = [self._easy(category="5k"), self._easy(category="half_marathon", days_ago=10)]
        self.assertEqual(self._select(activities)["distance_category"], "half_marathon")

    def test_max_effort_candidate_pace_is_untouched(self):
        """既有全力程度候選（is_max_effort=True）行為不變：不做任何換算。"""
        activities = [
            _activity(days_ago=5, distance_category="10k", is_max_effort=True, pace_sec_per_km=300)
        ]
        result = self._select(activities)
        self.assertTrue(result["available"])
        self.assertFalse(result["hr_converted"])
        self.assertEqual(result["effective_pace_sec_per_km"], 300)
        self.assertEqual(result["confidence"], "high")


class TestProjectToMarathonTimeSec(unittest.TestCase):
    def test_marathon_pace_projects_to_itself(self):
        """距離已經是全馬時，Riegel 推算應等於原始完賽時間。"""
        pace = 360  # 6:00/km
        time_sec = project_to_marathon_time_sec("marathon", pace)
        self.assertAlmostEqual(time_sec, pace * 42.195, places=1)

    def test_half_marathon_projects_slower_than_its_own_pace_scaled(self):
        """半馬推算全馬時間，應比「半馬配速直接乘以全馬距離」慢（Riegel 指數 >1 的效果）。"""
        pace = 356  # 5:56/km，學員 的半馬配速
        time_sec = project_to_marathon_time_sec("half_marathon", pace)
        naive_time_sec = pace * 42.195
        self.assertGreater(time_sec, naive_time_sec)

    def test_short_interval_has_no_standard_distance_and_raises(self):
        with self.assertRaises(ValueError):
            project_to_marathon_time_sec("short_interval", 240)


class TestVdotFromRace(unittest.TestCase):
    def test_matches_published_daniels_table(self):
        """Daniels' Running Formula 的 VDOT 40 列：5K 24:08、10K 50:03、
        半馬 1:50:59、全馬 3:49:45——四個距離都應回推出 40（±0.1）。"""
        for km, time_sec in [(5, 1448), (10, 3003), (21.0975, 6659), (42.195, 13785)]:
            with self.subTest(km=km):
                self.assertAlmostEqual(vdot_from_race(km, time_sec), 40, delta=0.1)

    def test_pipeline_uses_actual_distance_not_riegel(self):
        """半馬成績直接代公式，不先經 Riegel 換算全馬（2026-10-14 改為 Daniels 原版）。"""
        pace = 7047 / 21.0975  # 1:57:27
        result = estimate_vdot_and_paces(
            [_activity(days_ago=30, distance_category="half_marathon", pace_sec_per_km=pace)],
            reference_date=REFERENCE_DATE,
        )
        self.assertAlmostEqual(result["vdot"], vdot_from_race(21.0975, 7047), places=6)
        via_riegel = estimate_vdot(project_to_marathon_time_sec("half_marathon", pace))
        self.assertNotAlmostEqual(result["vdot"], via_riegel, places=1)


class TestEstimateVdot(unittest.TestCase):
    def test_known_marathon_time_produces_plausible_vdot(self):
        """4:24 全馬（學員 的 Riegel 推算值，見 athlete_profile.md）應落在合理 VDOT 範圍。"""
        marathon_time_sec = 4 * 3600 + 24 * 60
        vdot = estimate_vdot(marathon_time_sec)
        self.assertGreater(vdot, 30)
        self.assertLess(vdot, 40)

    def test_faster_marathon_time_yields_higher_vdot(self):
        faster = estimate_vdot(3 * 3600)
        slower = estimate_vdot(4 * 3600)
        self.assertGreater(faster, slower)


class TestComputePaceZones(unittest.TestCase):
    def test_zones_are_ordered_fastest_to_slowest(self):
        zones = compute_pace_zones(vdot=35.0)
        # interval 最快、easy/lsd 最慢，配速數字（秒/km）方向相反。
        self.assertLess(
            zones["interval"]["fast_sec_per_km"], zones["tempo"]["fast_sec_per_km"]
        )
        self.assertLess(
            zones["tempo"]["fast_sec_per_km"], zones["marathon"]["fast_sec_per_km"]
        )
        self.assertLess(
            zones["marathon"]["fast_sec_per_km"], zones["easy"]["fast_sec_per_km"]
        )

    def test_lsd_matches_easy_zone(self):
        zones = compute_pace_zones(vdot=35.0)
        self.assertEqual(zones["lsd"], zones["easy"])

    def test_higher_vdot_yields_faster_zones(self):
        low_vdot_zones = compute_pace_zones(vdot=30.0)
        high_vdot_zones = compute_pace_zones(vdot=50.0)
        self.assertLess(
            high_vdot_zones["easy"]["fast_sec_per_km"],
            low_vdot_zones["easy"]["fast_sec_per_km"],
        )


class TestVdotEquivalenceTable(unittest.TestCase):
    """N-41 VDOT 對照表：範圍、單調性、與既有公式一致。"""

    @classmethod
    def setUpClass(cls):
        cls.table = vdot_equivalence_table()

    def test_covers_20_to_85_step_1(self):
        vdots = [row["vdot"] for row in self.table["rows"]]
        self.assertEqual(len(vdots), 66)
        self.assertEqual(vdots[0], 20)
        self.assertEqual(vdots[-1], 85)
        self.assertEqual(vdots, [float(v) for v in range(20, 86)])
        self.assertEqual((self.table["vdot_min"], self.table["vdot_max"]), (20, 85))
        self.assertIsNone(self.table["current"])

    def test_columns(self):
        self.assertEqual(self.table["distances"], ["3k", "5k", "10k", "half_marathon", "marathon"])
        self.assertEqual(self.table["pace_zones"], ["easy", "marathon", "tempo", "interval"])
        for row in self.table["rows"]:
            self.assertEqual(list(row["race_times_sec"]), self.table["distances"])
            self.assertEqual(list(row["paces"]), self.table["pace_zones"])

    def test_times_and_paces_strictly_decrease_with_vdot(self):
        rows = self.table["rows"]
        for slower, faster in zip(rows, rows[1:]):
            for key in self.table["distances"]:
                self.assertGreater(slower["race_times_sec"][key], faster["race_times_sec"][key])
            for key in self.table["pace_zones"]:
                self.assertGreater(
                    slower["paces"][key]["fast_sec_per_km"], faster["paces"][key]["fast_sec_per_km"]
                )

    def test_race_times_round_trip_to_same_vdot(self):
        for row in self.table["rows"]:
            for key, time_sec in row["race_times_sec"].items():
                self.assertAlmostEqual(vdot_from_race(KM[key], time_sec), row["vdot"], places=1)

    def test_paces_equal_compute_pace_zones(self):
        for row in self.table["rows"]:
            zones = compute_pace_zones(row["vdot"])
            for key in self.table["pace_zones"]:
                self.assertEqual(row["paces"][key], zones[key])

    def test_exact_vdot_row(self):
        table = vdot_equivalence_table(42.9)
        current = table["current"]
        self.assertEqual(current["vdot"], 42.9)
        self.assertEqual(current["paces"]["tempo"], compute_pace_zones(42.9)["tempo"])
        # 介於 42 與 43 兩列之間
        row42, row43 = table["rows"][22], table["rows"][23]
        self.assertEqual((row42["vdot"], row43["vdot"]), (42, 43))
        for key in table["distances"]:
            self.assertLess(row43["race_times_sec"][key], current["race_times_sec"][key])
            self.assertLess(current["race_times_sec"][key], row42["race_times_sec"][key])

    def test_bounds_inclusive_and_out_of_range_rejected(self):
        self.assertEqual(vdot_equivalence_table(20)["current"]["vdot"], 20)
        self.assertEqual(vdot_equivalence_table(85)["current"]["vdot"], 85)
        for bad in (19.9, 85.1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                vdot_equivalence_table(bad)


class TestEstimateVdotAndPaces(unittest.TestCase):
    def test_full_pipeline_with_known_half_marathon_produces_expected_range(self):
        """端到端驗證：用近似 學員 真實半馬成績（5:56/km）算出的 VDOT 應落在
        athlete_profile.md 記載的可信區間（約 34~35）附近。"""
        activities = [
            _activity(
                days_ago=30,
                distance_category="half_marathon",
                is_max_effort=True,
                pace_sec_per_km=356,
            )
        ]
        result = estimate_vdot_and_paces(
            activities,
            max_hr_bpm=190,
            max_hr_source="observed_from_data",
            reference_date=REFERENCE_DATE,
        )
        self.assertTrue(result["available"])
        self.assertGreater(result["vdot"], 32)
        self.assertLess(result["vdot"], 37)
        self.assertIn("easy", result["pace_zones"])
        self.assertIn("marathon", result["pace_zones"])
        self.assertIn("tempo", result["pace_zones"])
        self.assertIn("interval", result["pace_zones"])
        self.assertIn("lsd", result["pace_zones"])

    def test_max_hr_source_is_passed_through_unchanged(self):
        activities = [
            _activity(days_ago=5, distance_category="10k", is_max_effort=True, pace_sec_per_km=300)
        ]
        result = estimate_vdot_and_paces(
            activities,
            max_hr_bpm=190,
            max_hr_source="watch_display",
            reference_date=REFERENCE_DATE,
        )
        self.assertEqual(result["max_hr_source"], "watch_display")

    def test_source_candidate_summary_matches_select_candidate_output(self):
        activities = [
            _activity(
                days_ago=5,
                distance_category="10k",
                is_max_effort=False,
                avg_hr_bpm=123.5,
                pace_sec_per_km=400,
            )
        ]
        result = estimate_vdot_and_paces(
            activities, max_hr_bpm=190, reference_date=REFERENCE_DATE,
            resting_hr_bpm=RESTING_HR,
        )
        self.assertTrue(result["available"])
        self.assertTrue(result["source_candidate"]["hr_converted"])
        self.assertEqual(result["source_candidate"]["confidence"], "low")

    def test_no_available_candidate_returns_unavailable_without_raising(self):
        result = estimate_vdot_and_paces([], max_hr_bpm=190, reference_date=REFERENCE_DATE)
        self.assertFalse(result["available"])
        self.assertIn("reason", result)

    def test_short_interval_only_candidate_returns_unavailable_without_raising(self):
        """short_interval 沒有標準距離，即使是唯一候選也不應拋例外，而是回傳無法推算。"""
        activities = [
            _activity(
                days_ago=5,
                distance_category="short_interval",
                is_max_effort=True,
                pace_sec_per_km=240,
            )
        ]
        result = estimate_vdot_and_paces(activities, max_hr_bpm=190, reference_date=REFERENCE_DATE)
        self.assertFalse(result["available"])
        self.assertIn("reason", result)


class DetrainingTest(unittest.TestCase):
    """Daniels 表 9.1 停訓折減。"""

    def test_factor_matches_daniels_table_points(self):
        self.assertEqual(detraining_factor(5), 1.0)
        self.assertAlmostEqual(detraining_factor(14), 0.973, places=3)
        self.assertAlmostEqual(detraining_factor(28), 0.931, places=3)

    def test_factor_is_capped_at_table_end(self):
        self.assertEqual(detraining_factor(200), detraining_factor(72))

    def test_longest_gap_between_runs(self):
        d = datetime.date
        runs = [d(2026, 8, 1), d(2026, 8, 3), d(2026, 8, 13)]  # 8/3→8/13 中間停 9 天
        self.assertEqual(longest_run_gap_days(runs, d(2026, 8, 1), d(2026, 8, 15)), 9)

    def test_ongoing_gap_counts_until_reference_date(self):
        d = datetime.date
        self.assertEqual(longest_run_gap_days([d(2026, 8, 1)], d(2026, 8, 1), d(2026, 8, 20)), 18)

    def test_gaps_before_the_race_are_ignored(self):
        d = datetime.date
        runs = [d(2026, 6, 1), d(2026, 8, 1), d(2026, 8, 2)]
        self.assertEqual(longest_run_gap_days(runs, d(2026, 8, 1), d(2026, 8, 3)), 0)

    def test_estimate_applies_factor_to_vdot_and_zones(self):
        race = [_activity(days_ago=30, distance_category="10k", pace_sec_per_km=300)]
        race_day = REFERENCE_DATE - datetime.timedelta(days=30)
        # 比賽後停 14 天，之後每天都跑
        runs = [race_day] + [
            race_day + datetime.timedelta(days=n) for n in range(15, 31)
        ]
        plain = estimate_vdot_and_paces(race, reference_date=REFERENCE_DATE)
        adjusted = estimate_vdot_and_paces(race, reference_date=REFERENCE_DATE, run_dates=runs)
        self.assertIsNone(plain["detraining"])
        self.assertEqual(adjusted["detraining"]["longest_gap_days"], 14)
        self.assertAlmostEqual(adjusted["vdot"], plain["vdot"] * 0.973, places=6)
        self.assertGreater(
            adjusted["pace_zones"]["easy"]["fast_sec_per_km"],
            plain["pace_zones"]["easy"]["fast_sec_per_km"],
        )


if __name__ == "__main__":
    unittest.main()
