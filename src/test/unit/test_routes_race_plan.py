"""`GET /api/race-plan` 與 `/api/today` 的 has_plan（N-50）——全部使用合成的學員檔與範例計畫。"""

import datetime
import logging
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from src.main.python.api.app import create_app
from src.main.python.services import coach_chat
from src.test.unit.fixtures import build_fixture_db

for _noisy in ("httpx", "httpx2"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

_FUTURE = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
_LATER = (datetime.date.today() + datetime.timedelta(days=60)).isoformat()
_PAST = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()

_PROFILE = f"""# 學員檔

## 目標賽事

| 項目 | 值 |
|---|---|
| 賽事 | 範例目標馬拉松 42K |
| 日期 | {_LATER} |

## 賽程

| 日期 | 名稱 |
|---|---|
| {_PAST} | 範例春季賽 21.0975K |
| {_FUTURE} | 範例暖身賽 10K |
"""

_PLAN = """# 範例目標馬拉松 賽前計畫

## 總結

<b>粗體標籤</b>

| 項目 | 內容 |
|---|---|
| 配速 | 6:00 |
"""


_CHECKLIST = """# Race Prep Checklist — 範例目標馬拉松

> 檔案說明前言，不輸出

## 必帶裝備

- [ ] 跑鞋
- [x] 手錶
"""


class RacePlanRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls._tmp.name)
        db_path = tmp / "test.db"
        build_fixture_db(db_path).close()
        (tmp / "athlete_profile.md").write_text(_PROFILE, encoding="utf-8")
        plans = tmp / "plans"
        plans.mkdir()
        (plans / "race_plan_target.md").write_text(_PLAN, encoding="utf-8")
        (plans / "race_plan_spring.md").write_text("# 範例春季賽 計畫\n\n## 總結\n", encoding="utf-8")
        (plans / "race_checklist_target.md").write_text(_CHECKLIST, encoding="utf-8")
        assets = tmp / "assets"
        assets.mkdir()
        app = create_app(
            str(db_path),
            assets_dir=assets,
            chat_config=coach_chat.ChatConfig(api_key_present=False),
            race_plan_dir=plans,
        )
        cls.client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_today_marks_has_plan_and_past_with_plan(self):
        races = self.client.get("/api/today").json()["races"]
        self.assertEqual({r["name"]: r["has_plan"] for r in races["all"]},
                         {"範例暖身賽": False, "範例目標馬拉松": True})
        self.assertTrue(races["target"]["has_plan"])
        self.assertEqual([r["name"] for r in races["past_with_plan"]], ["範例春季賽"])

    def test_plan_endpoint_returns_rendered_html(self):
        r = self.client.get("/api/race-plan", params={"name": "範例目標馬拉松"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["title"], "範例目標馬拉松 賽前計畫")
        self.assertIn("<h2>總結</h2>", body["html"])
        self.assertIn("<table>", body["html"])
        self.assertIn("&lt;b&gt;", body["html"])
        self.assertNotIn("<b>", body["html"])

    def test_plan_endpoint_includes_matching_checklist(self):
        checklist = self.client.get("/api/race-plan", params={"name": "範例目標馬拉松"}).json()["checklist"]
        self.assertEqual(checklist["title"], "Race Prep Checklist — 範例目標馬拉松")
        self.assertIn("<h2>必帶裝備</h2>", checklist["html"])
        self.assertIn("[ ] 跑鞋", checklist["html"])  # 勾選框由前端轉換，後端維持文字
        self.assertNotIn("前言", checklist["html"])
        self.assertIn("updated_at", checklist)

    def test_plan_without_checklist_has_null_checklist(self):
        body = self.client.get("/api/race-plan", params={"name": "範例春季賽"}).json()
        self.assertIsNone(body["checklist"])

    def test_checklist_alone_does_not_create_a_plan(self):
        # 只有清單、沒有計畫檔的賽事仍是 404，首頁也不顯示入口
        (Path(self._tmp.name) / "plans" / "race_checklist_warmup.md").write_text(
            "# Race Prep Checklist — 範例暖身賽\n\n## 裝備\n", encoding="utf-8")
        try:
            self.assertEqual(self.client.get("/api/race-plan", params={"name": "範例暖身賽"}).status_code, 404)
            races = self.client.get("/api/today").json()["races"]
            self.assertFalse({r["name"]: r["has_plan"] for r in races["all"]}["範例暖身賽"])
        finally:
            (Path(self._tmp.name) / "plans" / "race_checklist_warmup.md").unlink()

    def test_race_without_plan_is_404(self):
        self.assertEqual(self.client.get("/api/race-plan", params={"name": "範例暖身賽"}).status_code, 404)

    def test_name_not_in_profile_is_404(self):
        # 計畫檔 H1 雖含「計畫」二字，但學員檔沒有這個名稱，不得對應
        self.assertEqual(self.client.get("/api/race-plan", params={"name": "計畫"}).status_code, 404)


class RacePlanDefaultDirTest(unittest.TestCase):
    def test_defaults_to_db_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db_path = tmp / "test.db"
            build_fixture_db(db_path).close()
            (tmp / "athlete_profile.md").write_text(_PROFILE, encoding="utf-8")
            (tmp / "race_plan_target.md").write_text(_PLAN, encoding="utf-8")
            assets = tmp / "assets"
            assets.mkdir()
            app = create_app(str(db_path), assets_dir=assets,
                             chat_config=coach_chat.ChatConfig(api_key_present=False))
            with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1)) as client:
                r = client.get("/api/race-plan", params={"name": "範例目標馬拉松"})
            self.assertEqual(r.status_code, 200)


if __name__ == "__main__":
    unittest.main()
