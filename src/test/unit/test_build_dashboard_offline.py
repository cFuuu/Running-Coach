"""scripts/build_dashboard_offline.py 的測試：fixture DB → 單一離線 HTML。

全部使用 fixtures.build_fixture_db() 的合成假資料；植入的 token／email 也都是假的。
"""

import base64
import datetime
import gzip
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.test.unit.fixtures import FAKE_USER_ID, build_fixture_db

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "build_dashboard_offline.py"
_spec = importlib.util.spec_from_file_location("build_dashboard_offline", _SCRIPT)
offline = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = offline  # dataclass 需要模組已註冊
_spec.loader.exec_module(offline)

FIXTURE_TODAY = datetime.date(2026, 3, 10)
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlLXVzZXIifQ.ZmFrZS1zaWduYXR1cmU"
FAKE_EMAIL = "planted.runner@example.org"


def _read_snapshot(html: str) -> dict:
    gz = re.search(r'window\.__SNAPSHOT_GZ__ = "([^"]+)";', html)
    if gz:
        return json.loads(gzip.decompress(base64.b64decode(gz.group(1))).decode("utf-8"))
    plain = re.search(r"window\.__SNAPSHOT__ = (.*?);</script>", html, re.S)
    return json.loads(plain.group(1).replace("<\\/", "</"))


class BuildDashboardOfflineTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db_path = self.tmp / "fixture.db"
        build_fixture_db(self.db_path).close()
        self.out = self.tmp / "out" / "dashboard_offline.html"

    def build(self, **kwargs) -> str:
        kwargs.setdefault("today", FIXTURE_TODAY)
        offline.build(self.db_path, self.out, **kwargs)
        return self.out.read_text(encoding="utf-8")

    def plant_title(self, title: str) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE activities SET title = ? WHERE id = 1", (title,))
        conn.commit()
        conn.close()


class TestOutput(BuildDashboardOfflineTestCase):
    def test_gzip_snapshot_has_expected_keys(self):
        html = self.build()
        self.assertNotIn("window.__SNAPSHOT__ =", html)
        self.assertIn("window.__SNAPSHOT_AT__ = ", html)
        snap = _read_snapshot(html)
        for key in ("generated_at", "exact", "calendar", "feels", "detail_since"):
            self.assertIn(key, snap)
        exact = snap["exact"]
        for key in ("/api/meta", "/api/today", "/api/overview?range=30d",
                    "/api/training-load?range=30d", "/api/garmin-cards?range=30d"):
            self.assertIn(key, exact)
        for range_key in ("7d", "30d", "90d", "1y", "all"):
            for endpoint in offline.RANGE_ENDPOINTS:
                self.assertIn(f"{endpoint}?range={range_key}", exact)
        # N-41：VDOT 對照表依首頁跑力卡的值烘入（未評時為不帶 vdot 的版本）
        vdot = offline.current_vdot(exact["/api/overview?range=30d"])
        self.assertEqual(len(exact[offline.vdot_table_request(vdot)]["rows"]), 66)
        # 全部歷史：每場活動都有明細（含非跑步），逐秒資料改成欄式
        detail_keys = [k for k in exact if re.fullmatch(r"/api/sessions/\d+", k)]
        self.assertEqual(len(detail_keys), 5)
        points = exact["/api/sessions/1"]["records"]["points"]
        self.assertEqual(set(points), {"cols", "rows"})
        self.assertIn("hr_bpm", points["cols"])
        # 行事曆涵蓋最早活動（2026-01-15）所在月曆格起點到今天所在月曆格
        days = snap["calendar"]["days"]
        self.assertLessEqual(days[0]["date"], "2026-01-01")
        self.assertGreaterEqual(days[-1]["date"], "2026-03-31")

    def test_old_reports_and_tracking_are_in_the_snapshot(self):
        """N-36：舊分析報告轉成對話進快照（不再另帶 analysis），追蹤事項與近期建議也帶上。"""
        from src.main.python.models.db import get_connection
        from src.main.python.services import analysis_report_store as reports
        from src.main.python.services import context_notes_store

        conn = get_connection(self.db_path)
        athlete_id = conn.execute("SELECT id FROM athlete_profile ORDER BY id LIMIT 1").fetchone()["id"]
        report_id = reports.create_report(conn, athlete_id, "請分析近況")
        reports.finish_report(conn, report_id, report_text="**目前狀態**：測試報告",
                              tools=[{"name": "get_today", "input": {}, "is_error": False}],
                              num_turns=2, duration_ms=1000)
        item_id = context_notes_store.add_tracking_item(conn, athlete_id, "左膝外側緊", "2026-03-01")
        conn.close()

        snap = _read_snapshot(self.build())
        self.assertNotIn("analysis", snap)
        messages = [m for c in snap["chat"]["byId"].values() for m in c["messages"]]
        analysis_texts = [b["text"] for m in messages if m["kind"] == "analysis"
                          for b in m["content"] if b["type"] == "text"]
        self.assertIn("**目前狀態**：測試報告", analysis_texts)
        self.assertEqual([i["id"] for i in snap["tracking"]], [item_id])
        self.assertIsInstance(snap["advice"], list)

    def test_chat_history_keeps_only_text_and_tool_names(self):
        """對話紀錄進快照供唯讀瀏覽；thinking 與 tool_result 不帶。"""
        from src.main.python.models.db import get_connection
        from src.main.python.services import coach_chat_store

        conn = get_connection(self.db_path)
        athlete_id = conn.execute("SELECT id FROM athlete_profile ORDER BY id LIMIT 1").fetchone()["id"]
        dashboard = coach_chat_store.create_conversation(conn, athlete_id)
        coach_chat_store.append_turn(conn, dashboard["id"], [
            {"role": "user", "content": [{"type": "text", "text": "今天練什麼"}]},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "查", "signature": "c2lnbmF0dXJl" * 8},
                {"type": "tool_use", "id": "t1", "name": "get_today", "input": {}},
            ]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "{}"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "輕鬆跑"}]},
        ])
        conn.close()

        chat = _read_snapshot(self.build())["chat"]
        self.assertEqual([c["id"] for c in chat["conversations"]], [dashboard["id"]])
        messages = chat["byId"][str(dashboard["id"])]["messages"]
        self.assertEqual(
            [[b["type"] for b in m["content"]] for m in messages],
            [["text"], ["tool_use"], ["text"]],
        )

    def test_no_gzip_writes_plain_snapshot(self):
        html = self.build(use_gzip=False)
        self.assertNotIn("__SNAPSHOT_GZ__ =", html)
        self.assertIn("/api/meta", _read_snapshot(html)["exact"])

    def test_page_is_self_contained(self):
        html = self.build()
        self.assertNotIn('<link rel="stylesheet"', html)
        self.assertNotIn('src="js/', html)
        self.assertIn('<script type="importmap">', html)
        imports = json.loads(re.search(r'<script type="importmap">(.*?)</script>', html, re.S).group(1))["imports"]
        self.assertIn("@rc/js/main.js", imports)
        self.assertIn("@rc/js/core/api.js", imports)
        main_src = base64.b64decode(imports["@rc/js/main.js"].split(",", 1)[1]).decode("utf-8")
        self.assertNotIn("from './", main_src)
        self.assertIn("from '@rc/js/core/api.js'", main_src)

    def test_detail_months_drops_older_details(self):
        html = self.build(detail_months=1)  # cutoff 2026-02-10
        snap = _read_snapshot(html)
        self.assertEqual(snap["detail_since"], "2026-02-10")
        sessions = snap["exact"]["/api/sessions?range=all"]["sessions"]
        old = [s["id"] for s in sessions if s["date"] < "2026-02-10"]
        recent = [s["id"] for s in sessions if s["date"] >= "2026-02-10"]
        self.assertTrue(old and recent)
        for sid in old:
            self.assertNotIn(f"/api/sessions/{sid}", snap["exact"])
        for sid in recent:
            self.assertIn(f"/api/sessions/{sid}", snap["exact"])
        # 清單摘要仍保留完整歷史
        self.assertIn(old[0], [s["id"] for s in sessions])

    def test_keep_long_km_retains_old_long_runs(self):
        """超過 detail_months 的舊場次，達 keep_long_km 以上的長跑仍要有明細；不到的照舊丟掉。
        fixture 只有一場舊的（2026-01-15、8 km），門檻 5 要留、門檻 20 要丟。"""
        snap = _read_snapshot(self.build(detail_months=1, keep_long_km=5))
        self.assertEqual(snap["detail_long_km"], 5)
        old = [s["id"] for s in snap["exact"]["/api/sessions?range=all"]["sessions"] if s["date"] < "2026-02-10"]
        self.assertEqual(len(old), 1)
        self.assertIn(f"/api/sessions/{old[0]}", snap["exact"])

        snap = _read_snapshot(self.build(detail_months=1, keep_long_km=20))
        self.assertNotIn(f"/api/sessions/{old[0]}", snap["exact"])

    def test_keep_long_km_off_by_default_in_build(self):
        snap = _read_snapshot(self.build(detail_months=1))
        self.assertIsNone(snap["detail_long_km"])

    def test_db_is_not_modified(self):
        def fingerprint():
            return hashlib.sha256(self.db_path.read_bytes()).hexdigest(), self.db_path.stat().st_mtime_ns

        before = fingerprint()
        self.build()
        self.assertEqual(fingerprint(), before)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["fixture.db", "out"])


class TestSecurityScan(BuildDashboardOfflineTestCase):
    def assert_aborts(self, secret: str) -> None:
        with self.assertRaises(offline.SecurityScanError) as ctx:
            self.build()
        self.assertNotIn(secret, str(ctx.exception))
        self.assertFalse(self.out.exists())

    def test_planted_token_aborts(self):
        self.plant_title(f"晨跑 {FAKE_JWT}")
        self.assert_aborts(FAKE_JWT)

    def test_planted_email_aborts(self):
        self.plant_title(f"晨跑 {FAKE_EMAIL}")
        self.assert_aborts(FAKE_EMAIL)

    def test_planted_api_key_inside_free_text_aborts(self):
        """夾在一般文字裡的金鑰，「整個值就是長亂碼」的規則抓不到。"""
        fake_key = "sk-ant-api03-" + "FAKEKEYfakekey0123456789"
        self.plant_title(f"晨跑 備註 {fake_key} 記得換")
        self.assert_aborts(fake_key)

    def test_planted_oauth_param_aborts(self):
        fake = "oauth_token=FAKEFAKEFAKE"
        self.plant_title(f"晨跑 {fake}&x=1")
        self.assert_aborts(fake)

    def test_identity_ref_from_db_aborts(self):
        self.plant_title(f"晨跑 {FAKE_USER_ID}")
        self.assert_aborts(FAKE_USER_ID)

    def test_cli_exits_non_zero_without_echoing(self):
        self.plant_title(f"晨跑 {FAKE_JWT}")
        with mock.patch("sys.stderr") as err:
            code = offline.main(["--db-path", str(self.db_path), "--out", str(self.out)])
        self.assertEqual(code, 2)
        written = "".join(str(c.args[0]) for c in err.write.call_args_list)
        self.assertIn("資安掃描未通過", written)
        self.assertNotIn(FAKE_JWT, written)

    def test_rules(self):
        cases = {
            "userProfileId 欄位": ('{"userProfileId":1}', ""),
            "displayName": ('{"x":"displayName"}', ""),
            "token 欄位": ('{"oauth_token":"x"}', ""),
            "cookie 欄位": ('{"cookies":[]}', ""),
            "字串型 session_id": ('{"session_id":"a1b2c3"}', ""),
            "Bearer": ("", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz"),
            "cookie 字串": ("", "JWT_FGP=abc"),
            "長 token": ('{"v":"a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0ab"}', ""),
            "email 在程式碼": ("{}", "// contact someone@example.com"),
        }
        for name, (data, page) in cases.items():
            with self.subTest(name), self.assertRaises(offline.SecurityScanError):
                offline.security_scan(data, page)
        # 一般資料不誤判
        offline.security_scan('{"title":"測試晨跑","token_count":null,"pace":"5:00"}', "@media (x) {}")
        # 純整數的 session_id 是訓練場次編號（分析報告的工具參數），不是憑證
        offline.security_scan('{"input":{"session_id":1107}}', "@media (x) {}")


class TestRacePlan(BuildDashboardOfflineTestCase):
    """賽前計畫帶入離線快照（N-50，PLAN §15.4a）；學員檔與計畫都是合成的。"""

    PROFILE = """# 學員檔

## 目標賽事

| 項目 | 值 |
|---|---|
| 賽事 | 範例目標馬拉松 42K |
| 日期 | 2026-04-19 |

## 賽程

| 日期 | 名稱 |
|---|---|
| 2026-01-11 | 範例冬季賽 21.0975K |
| 2026-03-22 | 範例暖身賽 10K |
"""

    def write_plans(self, target_extra: str = "") -> None:
        (self.tmp / "athlete_profile.md").write_text(self.PROFILE, encoding="utf-8")
        (self.tmp / "race_plan_target.md").write_text(
            "# 範例目標馬拉松 賽前計畫\n\n## 總結\n\n配速 6:00" + target_extra + "\n", encoding="utf-8")
        (self.tmp / "race_plan_winter.md").write_text("# 範例冬季賽\n\n## 總結\n", encoding="utf-8")

    def test_plans_for_upcoming_and_past_races_are_bundled(self):
        self.write_plans()
        exact = _read_snapshot(self.build())["exact"]
        self.assertIn("/api/race-plan?name=範例目標馬拉松", exact)
        self.assertIn("/api/race-plan?name=範例冬季賽", exact)
        self.assertNotIn("/api/race-plan?name=範例暖身賽", exact)
        self.assertIn("<h2>總結</h2>", exact["/api/race-plan?name=範例目標馬拉松"]["html"])

    def test_explicit_plan_dir(self):
        (self.tmp / "athlete_profile.md").write_text(self.PROFILE, encoding="utf-8")
        plans = self.tmp / "plans"
        plans.mkdir()
        (plans / "race_plan_t.md").write_text("# 範例目標馬拉松\n", encoding="utf-8")
        exact = _read_snapshot(self.build(race_plan_dir=plans))["exact"]
        self.assertIn("/api/race-plan?name=範例目標馬拉松", exact)

    def test_security_scan_covers_plan_content(self):
        self.write_plans(f" 聯絡 {FAKE_EMAIL}")
        with self.assertRaises(offline.SecurityScanError) as ctx:
            self.build()
        self.assertNotIn(FAKE_EMAIL, str(ctx.exception))
        self.assertFalse(self.out.exists())


class TestCli(BuildDashboardOfflineTestCase):
    def test_copy_to_from_env(self):
        dest = self.tmp / "icloud"
        dest.mkdir()
        with mock.patch.dict(os.environ, {offline.COPY_TO_ENV: str(dest)}), mock.patch("builtins.print"):
            code = offline.main(["--db-path", str(self.db_path), "--out", str(self.out)])
        self.assertEqual(code, 0)
        self.assertEqual((dest / self.out.name).read_bytes(), self.out.read_bytes())

    def test_txt_copy_alongside_html(self):
        dest = self.tmp / "icloud"
        dest.mkdir()
        with mock.patch("builtins.print"):
            code = offline.main(["--db-path", str(self.db_path), "--out", str(self.out),
                                 "--copy-to", str(dest), "--txt"])
        self.assertEqual(code, 0)
        html = self.out.read_bytes()
        self.assertEqual(self.out.with_suffix(".txt").read_bytes(), html)
        self.assertEqual((dest / self.out.name).read_bytes(), html)
        self.assertEqual((dest / self.out.with_suffix(".txt").name).read_bytes(), html)

    def test_dated_filename(self):
        dest = self.tmp / "icloud"
        dest.mkdir()
        name = f"{self.out.stem}_{datetime.date.today().isoformat()}.html"
        with mock.patch("builtins.print"):
            code = offline.main(["--db-path", str(self.db_path), "--out", str(self.out),
                                 "--copy-to", str(dest), "--dated"])
        self.assertEqual(code, 0)
        self.assertTrue((self.out.parent / name).is_file())
        self.assertTrue((dest / name).is_file())
        self.assertFalse(self.out.exists())

    def test_no_copy_when_env_unset(self):
        env = {k: v for k, v in os.environ.items() if k != offline.COPY_TO_ENV}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("builtins.print"):
            self.assertEqual(offline.main(["--db-path", str(self.db_path), "--out", str(self.out)]), 0)
        self.assertEqual(sorted(p.name for p in self.out.parent.iterdir()), [self.out.name])

    def test_offline_mode_hooks(self):
        """W4b：「今天」＝匯出日期、臨時浮動徽章已移除、線上功能有 data-online-only 標記。"""
        html = self.build()
        self.assertIn(f'window.__SNAPSHOT_TODAY__ = "{FIXTURE_TODAY.isoformat()}";', html)
        self.assertIn("today: window.__SNAPSHOT_TODAY__", html)
        self.assertNotIn("offline-snapshot-badge", html)
        def tag(element_id):
            return re.search(r'<[^>]*\bid="' + element_id + r'"[^>]*>', html).group(0)

        for element_id in ("sync-btn", "analyze-btn", "custom-range"):
            self.assertIn("data-online-only", tag(element_id), element_id)
        # N-33／N-36：AI 教練面板與收合鈕離線仍顯示，供唯讀瀏覽對話紀錄（分析報告已併入對話）
        for element_id in ("coach-toggle", "coach-panel", "coach-rail", "coach-scrim", "coach-collapse"):
            self.assertNotIn("data-online-only", tag(element_id), element_id)
        self.assertIn('id="offline-stamp"', html)

    def test_previous_period_requests_in_snapshot(self):
        """趨勢頁前期比較：每個有起日的 range 都有前一段等長期間的 custom: 回應。"""
        exact = _read_snapshot(self.build())["exact"]
        expected = 0
        for range_key in ("7d", "30d", "90d", "1y", "all"):
            win = exact[f"/api/wellness-trend?range={range_key}"]
            prev = offline.previous_range(win.get("start_date"), win["end_date"])
            if prev is None:
                continue
            expected += 1
            for endpoint in offline.PREV_ENDPOINTS:
                self.assertIn(f"{endpoint}?range={prev}", exact)
        self.assertGreaterEqual(expected, 4)

    def test_home_days_bakes_past_dates(self):
        """N-43：--home-days 逐日預烘首頁切日期的三支請求，並記下可切換的最早日期。"""
        html = self.build(home_days=3)
        snap = _read_snapshot(html)
        self.assertEqual(snap["home_since"], "2026-03-07")
        self.assertIn('window.__SNAPSHOT_HOME_SINCE__ = "2026-03-07";', html)
        exact = snap["exact"]
        for day, start in (("2026-03-07", "2026-02-06"), ("2026-03-09", "2026-02-08")):
            window = f"custom:{start}:{day}"
            self.assertIn(f"/api/today?date={day}", exact)
            self.assertIn(f"/api/training-load?range={window}", exact)
            cards = exact[f"/api/garmin-cards?range={window}"]["cards"]
            self.assertLessEqual(set(cards), set(offline.HOME_GARMIN_CARD_KEYS))
        self.assertNotIn("/api/today?date=2026-03-10", exact)  # 今天不用另烘

    def test_home_days_zero_disables_switching(self):
        html = self.build(home_days=0)
        self.assertIn("window.__SNAPSHOT_HOME_SINCE__ = null;", html)
        self.assertIsNone(_read_snapshot(html)["home_since"])

    def test_pooled_series_restore_to_original(self):
        """逐日預烘的走勢清單抽成資料點池後，依日期還原要與原回應完全相同。"""
        exact = {
            "/api/training-load?range=custom:a:b": {"series": [{"date": "d1", "v": 1}, {"date": "d2", "v": 2}]},
            "/api/training-load?range=custom:c:d": {"series": [{"date": "d2", "v": 2}, {"date": "d3", "v": 3}]},
            # 同一天內容不同 → 該路徑不抽，原樣保留
            "/api/garmin-cards?range=custom:a:b": {"cards": {"x": {"series": [{"date": "d1", "v": 1}]}}},
            "/api/garmin-cards?range=custom:c:d": {"cards": {"x": {"series": [{"date": "d1", "v": 9}]}}},
        }
        original = json.loads(json.dumps(exact))
        pool = offline._pool_home_series(exact)
        self.assertEqual(exact["/api/training-load?range=custom:a:b"]["series"],
                         {"$pool": "/api/training-load.series", "dates": ["d1", "d2"]})
        for key in ("/api/training-load?range=custom:a:b", "/api/training-load?range=custom:c:d"):
            node = exact[key]["series"]
            restored = [pool[node["$pool"]][d] for d in node["dates"]]
            self.assertEqual(restored, original[key]["series"])
        self.assertEqual(exact["/api/garmin-cards?range=custom:c:d"], original["/api/garmin-cards?range=custom:c:d"])


class TestHelpers(unittest.TestCase):
    def test_home_dates(self):
        d = offline.home_dates(FIXTURE_TODAY, 3, None)
        self.assertEqual([x.isoformat() for x in d], ["2026-03-07", "2026-03-08", "2026-03-09"])
        self.assertEqual(len(offline.home_dates(FIXTURE_TODAY, 90, "2026-03-01")), 9)  # 不早於資料起日
        self.assertEqual(offline.home_dates(FIXTURE_TODAY, 0, None), ())

    def test_canonical_key_drops_athlete_id_and_decodes(self):
        self.assertEqual(
            offline.canonical_key("/api/overview?range=custom%3A2026-01-01%3A2026-02-01&athlete_id=3"),
            "/api/overview?range=custom:2026-01-01:2026-02-01",
        )
        self.assertEqual(offline.canonical_key("/api/meta?athlete_id=1"), "/api/meta")

    def test_snapshot_requests_dedupes(self):
        ctx = offline.SnapshotContext(FIXTURE_TODAY, ("30d",), (7,), FIXTURE_TODAY, FIXTURE_TODAY)
        urls = offline.snapshot_requests(ctx)
        self.assertEqual(len(urls), len(set(urls)))
        self.assertIn("/api/sessions/7", urls)

    def test_previous_range_and_prev_requests(self):
        # 30 天（9/24–10/23）的前一段等長期間是 8/25–9/23；range=all 沒有起日 → 無前期
        self.assertEqual(offline.previous_range("2026-09-24", "2026-10-23"), "custom:2026-08-25:2026-09-23")
        self.assertIsNone(offline.previous_range(None, "2026-10-23"))
        ctx = offline.SnapshotContext(FIXTURE_TODAY, ("30d",), (), FIXTURE_TODAY, FIXTURE_TODAY,
                                      ("custom:2026-08-25:2026-09-23",))
        urls = offline.snapshot_requests(ctx)
        for endpoint in offline.PREV_ENDPOINTS:
            self.assertIn(f"{endpoint}?range=custom:2026-08-25:2026-09-23", urls)

    def test_vdot_table_request(self):
        # 與 views/home.js 的 toFixed(1) 一致；未評或超出對照表範圍改烘不帶 vdot 的版本
        self.assertEqual(offline.vdot_table_request(42.9), "/api/vdot-table?vdot=42.9")
        self.assertEqual(offline.vdot_table_request(43.0), "/api/vdot-table?vdot=43.0")
        self.assertEqual(offline.vdot_table_request(None), "/api/vdot-table")
        self.assertEqual(offline.vdot_table_request(18.2), "/api/vdot-table")
        ctx = offline.SnapshotContext(FIXTURE_TODAY, ("30d",), (), FIXTURE_TODAY, FIXTURE_TODAY,
                                      current_vdot=40.2)
        self.assertIn("/api/vdot-table?vdot=40.2", offline.snapshot_requests(ctx))
        self.assertIsNone(offline.current_vdot({"vdot": {"race": {"value": None}}}))
        self.assertEqual(offline.current_vdot({"vdot": {"race": {"value": {"value": 40.2}}}}), 40.2)

    def test_month_grid(self):
        # 2026-03：1 號是週日、31 號是週二 → 3/1 ~ 4/4
        self.assertEqual(offline._month_grid(datetime.date(2026, 3, 15)),
                         (datetime.date(2026, 3, 1), datetime.date(2026, 4, 4)))
        self.assertEqual(offline._months_back(datetime.date(2026, 3, 31), 1), datetime.date(2026, 2, 28))


if __name__ == "__main__":
    unittest.main()
