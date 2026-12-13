"""garmin_api_client 的單元測試——用 `_client` 注入點餵假回傳，不發網路請求、
不含真實憑證。

重點（Task 1B-9，2026-09-02 新增）：
1. 新的六個 fetch_* 方法確實呼叫底層 client 對應方法、參數正確
   （吃日期的傳 ISO 字串、審計報告確認不吃日期的不傳參數）。
2. `fetch_daily_wellness_raw()` 納入 training_status 後，單項失敗仍獨立
   容錯，不影響其他四項；rate limit 一律往外拋。
3. `fetch_performance_metrics_raw()` 五項獨立容錯，同樣只有 rate limit 往外拋。
"""

from __future__ import annotations

import datetime
import os
import unittest
import unittest.mock

from src.main.python.services import garmin_api_client as client_module
from src.main.python.services.garmin_api_client import GarminApiClient, GarminFetchError


class StubClient:
    """假的底層 garminconnect client——記錄呼叫、依設定回傳值或拋例外。

    ⚠️ `calls` 同時記錄位置參數與 keyword 參數。初版只記 `*args`，於是
    「該用 keyword 卻傳位置參數」這類錯誤在測試裡看不出來——`get_lactate_
    threshold` 為 keyword-only，真實呼叫會 `TypeError`，假 client 卻照收，
    測試全過而正式環境整欄靜默落 NULL（2026-09-02 實測發現）。
    """

    #: 底層函式庫中為 keyword-only 的方法——傳位置參數會 TypeError。
    #: 假 client 必須複製這個限制，否則測不出呼叫方式的錯誤。
    KEYWORD_ONLY = {"get_lactate_threshold"}

    def __init__(self, **methods):
        self._methods = methods
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name):
        def _invoke(*args, **kwargs):
            if name in self.KEYWORD_ONLY and args:
                raise TypeError(
                    f"{name}() takes 1 positional argument but {len(args) + 1} were given"
                )
            self.calls.append((name, args, kwargs))
            value = self._methods.get(name)
            if isinstance(value, BaseException):
                raise value
            return value

        return _invoke


def _make_client(**methods) -> GarminApiClient:
    """建立不節流（間隔 0 秒）的 client，避免測試因 `_throttle()` 變慢。"""
    return GarminApiClient(request_interval_sec=0, _client=StubClient(**methods))


class TestNewFetchMethods(unittest.TestCase):
    """六個新 fetch 方法：正確呼叫底層方法名與參數。"""

    def setUp(self):
        self.cdate = datetime.date(2026, 8, 31)

    def test_fetch_training_status_passes_iso_date(self):
        stub = StubClient(get_training_status={"trainingStatus": 4})
        client = GarminApiClient(request_interval_sec=0, _client=stub)
        result = client.fetch_training_status(self.cdate)
        self.assertEqual(result, {"trainingStatus": 4})
        self.assertEqual(stub.calls, [("get_training_status", ("2026-08-31",), {})])

    def test_fetch_race_predictions_takes_no_date_argument(self):
        """★ 審計報告 §2.4 實測：此端點不吃日期參數，回傳當前值。"""
        stub = StubClient(get_race_predictions={"time5K": 1403})
        client = GarminApiClient(request_interval_sec=0, _client=stub)
        result = client.fetch_race_predictions()
        self.assertEqual(result, {"time5K": 1403})
        self.assertEqual(stub.calls, [("get_race_predictions", (), {})])

    def test_fetch_lactate_threshold_uses_keyword_only_call(self):
        """★ 此端點為 keyword-only——傳位置參數會 TypeError 而靜默落 NULL。

        `StubClient.KEYWORD_ONLY` 複製了真實函式庫的限制，故若實作改回
        位置參數，這個測試會失敗而非誤過（2026-09-02 實測發現的缺陷）。
        """
        stub = StubClient(get_lactate_threshold={"speed_and_heart_rate": {}})
        client = GarminApiClient(request_interval_sec=0, _client=stub)
        client.fetch_lactate_threshold()
        self.assertEqual(stub.calls, [("get_lactate_threshold", (), {"latest": True})])

    def test_fetch_endurance_score_passes_iso_date(self):
        stub = StubClient(get_endurance_score={"overallScore": 5905})
        client = GarminApiClient(request_interval_sec=0, _client=stub)
        client.fetch_endurance_score(self.cdate)
        self.assertEqual(stub.calls, [("get_endurance_score", ("2026-08-31",), {})])

    def test_fetch_fitness_age_passes_iso_date(self):
        stub = StubClient(get_fitnessage_data={"fitnessAge": 19.8})
        client = GarminApiClient(request_interval_sec=0, _client=stub)
        client.fetch_fitness_age(self.cdate)
        self.assertEqual(stub.calls, [("get_fitnessage_data", ("2026-08-31",), {})])

    def test_fetch_hill_score_passes_iso_date(self):
        stub = StubClient(get_hill_score={"overallScore": 27})
        client = GarminApiClient(request_interval_sec=0, _client=stub)
        client.fetch_hill_score(self.cdate)
        self.assertEqual(stub.calls, [("get_hill_score", ("2026-08-31",), {})])


class TestFetchDailyWellnessRawIncludesTrainingStatus(unittest.TestCase):
    """★ Task 1B-9：training_status 併入每日彙整，端點數由 4 → 5。"""

    def setUp(self):
        self.cdate = datetime.date(2026, 8, 31)

    def test_all_five_sources_present(self):
        client = _make_client(
            get_stats={"totalSteps": 100},
            get_sleep_data={"dailySleepDTO": {}},
            get_hrv_data={"hrvSummary": {}},
            get_training_readiness=[{"score": 60}],
            get_training_status={"trainingStatus": 4},
        )
        out = client.fetch_daily_wellness_raw(self.cdate)
        self.assertEqual(out["date"], "2026-08-31")
        self.assertEqual(out["stats"], {"totalSteps": 100})
        self.assertEqual(out["training_status"], {"trainingStatus": 4})

    def test_training_status_failure_isolated_from_other_fields(self):
        """單項抓不到不影響其他項，該項回 None。"""
        client = _make_client(
            get_stats={"totalSteps": 100},
            get_sleep_data=None,
            get_hrv_data=None,
            get_training_readiness=[],
            get_training_status=GarminFetchError("Timeout"),
        )
        out = client.fetch_daily_wellness_raw(self.cdate)
        self.assertIsNone(out["training_status"])
        self.assertEqual(out["stats"], {"totalSteps": 100})

    def test_rate_limit_on_training_status_propagates(self):
        """★ 429 一律往外拋，不可被當成單項失敗吞掉。"""
        client = _make_client(
            get_stats={"totalSteps": 100},
            get_sleep_data=None,
            get_hrv_data=None,
            get_training_readiness=[],
            get_training_status=Exception("429 Too Many Requests"),
        )
        with self.assertRaises(client_module.GarminRateLimited):
            client.fetch_daily_wellness_raw(self.cdate)


class TestFetchPerformanceMetricsRaw(unittest.TestCase):
    """★ 新增：五個效能指標端點彙整成一個 dict，供 normalize_performance_metrics 使用。"""

    def setUp(self):
        self.cdate = datetime.date(2026, 9, 1)

    def test_aggregates_all_five_sources(self):
        client = _make_client(
            get_race_predictions={"time5K": 1403},
            get_lactate_threshold={"heartRate": 179.0},
            get_endurance_score={"overallScore": 5905},
            get_fitnessage_data={"fitnessAge": 19.8},
            get_hill_score={"overallScore": 27},
        )
        out = client.fetch_performance_metrics_raw(self.cdate)
        self.assertEqual(out["race_predictions"], {"time5K": 1403})
        self.assertEqual(out["lactate_threshold"], {"heartRate": 179.0})
        self.assertEqual(out["endurance_score"], {"overallScore": 5905})
        self.assertEqual(out["fitness_age"], {"fitnessAge": 19.8})
        self.assertEqual(out["hill_score"], {"overallScore": 27})

    def test_single_field_failure_isolated(self):
        """★ 簽章不符（如 hill_score 實際吃區間而非單日）僅讓該項回 None，
        不影響其他四項——見 fetch_performance_metrics_raw docstring。"""
        client = _make_client(
            get_race_predictions={"time5K": 1403},
            get_lactate_threshold=GarminFetchError("抓取失敗"),
            get_endurance_score={"overallScore": 5905},
            get_fitnessage_data=None,
            get_hill_score={"overallScore": 27},
        )
        out = client.fetch_performance_metrics_raw(self.cdate)
        self.assertIsNone(out["lactate_threshold"])
        self.assertIsNone(out["fitness_age"])
        self.assertEqual(out["race_predictions"], {"time5K": 1403})
        self.assertEqual(out["hill_score"], {"overallScore": 27})

    def test_rate_limit_propagates_and_aborts(self):
        client = _make_client(
            get_race_predictions={"time5K": 1403},
            get_lactate_threshold=Exception("429"),
            get_endurance_score={"overallScore": 5905},
            get_fitnessage_data=None,
            get_hill_score=None,
        )
        with self.assertRaises(client_module.GarminRateLimited):
            client.fetch_performance_metrics_raw(self.cdate)



class TestRequestIntervalFromEnv(unittest.TestCase):
    """N-46：請求間隔可用 RC_GARMIN_REQUEST_INTERVAL_SEC 設定，下限 0.5 秒。"""

    def _resolve(self, value):
        env = {} if value is None else {client_module.REQUEST_INTERVAL_ENV: value}
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            if value is None:
                os.environ.pop(client_module.REQUEST_INTERVAL_ENV, None)
            return client_module.resolve_request_interval_sec()

    def test_unset_or_blank_uses_default(self):
        self.assertEqual(self._resolve(None), client_module.DEFAULT_REQUEST_INTERVAL_SEC)
        self.assertEqual(self._resolve("  "), client_module.DEFAULT_REQUEST_INTERVAL_SEC)

    def test_valid_values_are_used(self):
        self.assertEqual(self._resolve("0.5"), 0.5)
        self.assertEqual(self._resolve("2"), 2.0)

    def test_below_floor_is_rejected_not_silently_defaulted(self):
        for bad in ("0.4", "0", "-1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self._resolve(bad)

    def test_non_numeric_is_rejected(self):
        for bad in ("fast", "nan", "inf"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self._resolve(bad)

    def test_client_reads_env_when_interval_omitted(self):
        with unittest.mock.patch.dict(
            os.environ, {client_module.REQUEST_INTERVAL_ENV: "0.5"}
        ):
            client = GarminApiClient(_client=StubClient())
        self.assertEqual(client._interval, 0.5)

    def test_explicit_interval_overrides_env_and_floor(self):
        """明確傳入的值（測試用 0）不受環境變數與下限影響。"""
        with unittest.mock.patch.dict(
            os.environ, {client_module.REQUEST_INTERVAL_ENV: "0.5"}
        ):
            client = GarminApiClient(request_interval_sec=0, _client=StubClient())
        self.assertEqual(client._interval, 0)



class StubPersonal:
    """假的官方 Personal API 連線：依路徑回傳設定值或拋例外，記錄呼叫。"""

    def __init__(self, responses=None, fit_zip=None):
        self._responses = responses or {}
        self._fit_zip = fit_zip
        self.calls: list[tuple[str, dict | None]] = []

    def get_json(self, path, params=None):
        self.calls.append((path, params))
        value = self._responses.get(path)
        if callable(value):
            value = value(params)
        if isinstance(value, BaseException):
            raise value
        return value

    def get_bytes(self, path, accept):
        self.calls.append((path, {"accept": accept}))
        if isinstance(self._fit_zip, BaseException):
            raise self._fit_zip
        return self._fit_zip


def _dual(personal=None, **methods) -> GarminApiClient:
    return GarminApiClient(
        request_interval_sec=0,
        _client=StubClient(**methods) if methods or personal is None else None,
        _personal=personal,
    )


class TestDualSourceRouting(unittest.TestCase):
    """N-47：官方優先、非官方補缺；睡眠反過來；429 不退回。"""

    D = datetime.date(2026, 12, 1)

    def test_hrv_prefers_official(self):
        personal = StubPersonal({"/hrv-service/hrv/2026-12-01": {"hrvSummary": {"x": 1}}})
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        self.assertEqual(c.fetch_hrv(self.D), {"hrvSummary": {"x": 1}})
        self.assertEqual(c._client.calls, [])
        self.assertEqual(c.source_counts, {"official": 1, "unofficial": 0})

    def test_falls_back_to_unofficial_when_official_fails(self):
        personal = StubPersonal({"/hrv-service/hrv/2026-12-01": GarminFetchError("404")})
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        self.assertEqual(c.fetch_hrv(self.D), {"from": "unofficial"})
        self.assertEqual(c.source_counts["unofficial"], 1)

    def test_rate_limit_on_official_switches_to_unofficial(self):
        """N-48 Q1：官方 429 時停用官方、改走非官方，不停止同步。"""
        personal = StubPersonal(
            {"/hrv-service/hrv/2026-12-01": client_module.GarminRateLimited("429")}
        )
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        self.assertEqual(c.fetch_hrv(self.D), {"from": "unofficial"})
        self.assertEqual(c.source_health()["official"], "down")

    def test_sleep_prefers_unofficial_for_sleep_levels(self):
        personal = StubPersonal({"/sleep-service/sleep/dailySleep": {"sleepTimeSeconds": 1}})
        c = _dual(personal, get_sleep_data={"dailySleepDTO": {}, "sleepLevels": []})
        self.assertIn("sleepLevels", c.fetch_sleep(self.D))
        self.assertEqual(personal.calls, [])

    def test_sleep_falls_back_to_official_wrapped_as_dto(self):
        personal = StubPersonal({"/sleep-service/sleep/dailySleep": {"sleepTimeSeconds": 1}})
        c = _dual(personal)  # 只有官方
        self.assertEqual(c.fetch_sleep(self.D), {"dailySleepDTO": {"sleepTimeSeconds": 1}})
        self.assertEqual(personal.calls[0][1], {"date": "2026-12-01"})

    def test_unofficial_only_data_fails_cleanly_without_unofficial(self):
        c = _dual(StubPersonal())
        with self.assertRaises(GarminFetchError) as ctx:
            c.fetch_training_readiness(self.D)
        self.assertIn("garmin_auth login", str(ctx.exception))

    def test_daily_wellness_tolerates_missing_unofficial(self):
        """只有官方時，官方沒有的項目落 None，其他照常。"""
        personal = StubPersonal({
            "/hrv-service/hrv/2026-12-01": {"hrvSummary": {}},
            "/usersummary-service/usersummary/daily": {"totalSteps": 1},
            "/wellness-service/wellness/dailyHeartRate": {"heartRateValues": []},
            "/sleep-service/sleep/dailySleep": {"sleepTimeSeconds": 1},
        })
        raw = _dual(personal).fetch_daily_wellness_raw(self.D)
        self.assertEqual(raw["stats"], {"totalSteps": 1})
        self.assertIsNone(raw["training_readiness"])
        self.assertIsNone(raw["health_status"])

    def test_activities_paginate_until_short_page(self):
        size = client_module.PERSONAL_ACTIVITY_PAGE_SIZE

        def page(params):
            return [{"activityId": i} for i in range(size)] if params["start"] == 0 else [{"activityId": -1}]

        personal = StubPersonal({"/activitylist-service/activities/search/activities": page})
        acts = _dual(personal).fetch_activities(self.D, self.D)
        self.assertEqual(len(acts), size + 1)
        self.assertEqual([p["start"] for _, p in personal.calls], [0, size])
        self.assertEqual(personal.calls[0][1]["startDate"], "2026-12-01")

    def test_fit_download_unzips_and_sends_required_accept(self):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("123_ACTIVITY.fit", b"FITDATA")
        personal = StubPersonal(fit_zip=buf.getvalue())
        c = _dual(personal)
        self.assertEqual(c.fetch_activity_fit(123), b"FITDATA")
        self.assertIn("application/x-zip-compressed", personal.calls[0][1]["accept"])

    def test_fit_download_requires_official(self):
        with self.assertRaises(GarminFetchError):
            _make_client().fetch_activity_fit(123)

    def test_injected_unofficial_only_disables_official(self):
        """既有測試只注入 `_client` 時，不受本機 .env 的官方 key 影響。"""
        with unittest.mock.patch.dict(
            os.environ, {"GARMIN_PERSONAL_API_KEY": "fake-key"}, clear=False
        ):
            c = _make_client()
        self.assertFalse(c.has_official)

    def test_no_source_raises_auth_required_with_both_reasons(self):
        from src.main.python.services.garmin_auth import GarminAuthRequired

        with unittest.mock.patch.object(
            client_module, "personal_api_key", return_value="fake-key"
        ), unittest.mock.patch.object(
            client_module, "PersonalApiSession",
            side_effect=client_module.GarminAuthError("官方失敗原因"),
        ), unittest.mock.patch.object(
            client_module, "load_client", side_effect=GarminAuthRequired("非官方失敗原因")
        ):
            with self.assertRaises(GarminAuthRequired) as ctx:
                GarminApiClient(request_interval_sec=0)
        self.assertIn("官方失敗原因", str(ctx.exception))
        self.assertIn("非官方失敗原因", str(ctx.exception))

    def test_official_only_when_unofficial_token_missing(self):
        from src.main.python.services.garmin_auth import GarminAuthRequired

        with unittest.mock.patch.object(
            client_module, "personal_api_key", return_value="fake-key"
        ), unittest.mock.patch.object(
            client_module, "PersonalApiSession", return_value=StubPersonal()
        ), unittest.mock.patch.object(
            client_module, "load_client", side_effect=GarminAuthRequired("沒 token")
        ):
            c = GarminApiClient(request_interval_sec=0)
        self.assertTrue(c.has_official)
        self.assertEqual(c.unofficial_error, "沒 token")


class TestPersonalApiSession(unittest.TestCase):
    """官方 HTTP 連線：401 換一次 token 重試、429 轉 rate limit、錯誤不帶 header。"""

    class _Resp:
        def __init__(self, status, body=b"{}"):
            self.status_code = status
            self.content = body

        def json(self):
            import json as _json

            return _json.loads(self.content)

    class _Http:
        def __init__(self, *resps):
            self.resps = list(resps)
            self.auth_headers = []

        def get(self, path, params=None, headers=None):
            self.auth_headers.append(headers["Authorization"])
            return self.resps.pop(0)

    def _session(self, http, tokens):
        with unittest.mock.patch.object(
            client_module, "load_personal_token", side_effect=[(t, 0) for t in tokens]
        ):
            s = client_module.PersonalApiSession(_http=http)
        return s

    def test_401_refreshes_token_once(self):
        http = self._Http(self._Resp(401), self._Resp(200, b'{"ok": 1}'))
        with unittest.mock.patch.object(
            client_module, "load_personal_token", side_effect=[("t1", 0), ("t2", 0)]
        ):
            s = client_module.PersonalApiSession(_http=http)
            self.assertEqual(s.get_json("/x"), {"ok": 1})
        self.assertEqual(http.auth_headers, ["Bearer t1", "Bearer t2"])

    def test_429_becomes_rate_limited(self):
        s = self._session(self._Http(self._Resp(429)), ["t1"])
        with self.assertRaises(client_module.GarminRateLimited):
            s.get_json("/x")

    def test_other_errors_hide_token(self):
        s = self._session(self._Http(self._Resp(500)), ["secret-token"])
        with self.assertRaises(GarminFetchError) as ctx:
            s.get_json("/x")
        self.assertNotIn("secret-token", str(ctx.exception))


class TestSourceFailover(unittest.TestCase):
    """N-48 §14.2：任一來源壞掉自動換路、停用後不再白打、一定回報給使用者。"""

    D = datetime.date(2026, 12, 1)
    HRV = "/hrv-service/hrv/2026-12-01"

    def _days(self, n):
        return [self.D + datetime.timedelta(days=i) for i in range(n)]

    def test_official_down_after_consecutive_failures(self):
        boom = GarminFetchError("官方 API 回 HTTP 500")
        personal = StubPersonal({f"/hrv-service/hrv/{d}": boom for d in self._days(5)})
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        for d in self._days(5):
            self.assertEqual(c.fetch_hrv(d), {"from": "unofficial"})
        self.assertEqual(len(personal.calls), 3, "停用後不再先試官方")
        health = c.source_health()
        self.assertEqual(health["official"], "down")
        self.assertTrue(any("官方 API已停用" in m and "連續 3 次" in m for m in health["messages"]))
        self.assertEqual(health["not_updated"], [])

    def test_success_resets_consecutive_failures(self):
        boom = GarminFetchError("500")
        days = self._days(4)
        responses = {f"/hrv-service/hrv/{days[0]}": boom, f"/hrv-service/hrv/{days[1]}": boom,
                     f"/hrv-service/hrv/{days[2]}": {"ok": 1}, f"/hrv-service/hrv/{days[3]}": boom}
        c = _dual(StubPersonal(responses), get_hrv_data={"from": "unofficial"})
        for d in days:
            c.fetch_hrv(d)
        self.assertEqual(c.source_health()["official"], "degraded")

    def test_not_found_does_not_count_towards_down(self):
        nf = client_module.GarminNotFound("404")
        personal = StubPersonal({f"/hrv-service/hrv/{d}": nf for d in self._days(5)})
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        for d in self._days(5):
            c.fetch_hrv(d)
        self.assertEqual(len(personal.calls), 5)
        self.assertEqual(c.source_health()["official"], "degraded")

    def test_auth_failure_disables_immediately(self):
        personal = StubPersonal({self.HRV: client_module.GarminSourceAuthFailed("401")})
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        c.fetch_hrv(self.D)
        self.assertEqual(c.source_health()["official"], "down")

    def test_unofficial_auth_failure_reports_items_not_updated(self):
        class AuthError(Exception):
            pass

        AuthError.__name__ = "GarminConnectAuthenticationError"
        personal = StubPersonal({self.HRV: {"hrvSummary": {}}})
        c = _dual(personal, get_training_readiness=AuthError("token expired"),
                  get_training_status={"ok": 1})
        with self.assertRaises(GarminFetchError):
            c.fetch_training_readiness(self.D)
        with self.assertRaises(GarminFetchError):
            c.fetch_training_status(self.D)  # 已停用，不再打
        self.assertEqual([n for n, _, _ in c._client.calls], ["get_training_readiness"])
        self.assertEqual(c.fetch_hrv(self.D), {"hrvSummary": {}})
        health = c.source_health()
        self.assertEqual(health["unofficial"], "down")
        self.assertEqual(health["not_updated"], ["training_readiness", "training_status"])
        self.assertTrue(any("Training Readiness" in m for m in health["messages"]))

    def test_rate_limit_on_both_stops_sync(self):
        rl = client_module.GarminRateLimited("429")
        c = _dual(StubPersonal({self.HRV: rl}), get_hrv_data=Exception("HTTP 429 Too Many Requests"))
        with self.assertRaises(client_module.GarminRateLimited):
            c.fetch_hrv(self.D)

    def test_rate_limit_on_unofficial_keeps_official(self):
        c = _dual(StubPersonal({self.HRV: {"ok": 1}}),
                  get_training_readiness=Exception("HTTP 429 Too Many Requests"))
        with self.assertRaises(GarminFetchError) as ctx:
            c.fetch_training_readiness(self.D)
        self.assertNotIsInstance(ctx.exception, client_module.GarminRateLimited)
        self.assertEqual(c.fetch_hrv(self.D), {"ok": 1})
        self.assertEqual(c.source_health()["unofficial"], "down")

    def test_all_healthy_has_no_messages(self):
        c = _dual(StubPersonal({self.HRV: {"ok": 1}}), get_training_readiness=[])
        c.fetch_hrv(self.D)
        c.fetch_training_readiness(self.D)
        health = c.source_health()
        self.assertEqual((health["official"], health["unofficial"]), ("ok", "ok"))
        self.assertEqual(health["messages"], [])

    def test_rescue_counted_per_failed_source(self):
        personal = StubPersonal({self.HRV: GarminFetchError("500")})
        c = _dual(personal, get_hrv_data={"ok": 1})
        c.fetch_hrv(self.D)
        msg = c.source_health()["messages"][0]
        self.assertIn("官方 API有 1 次請求失敗，其中 1 次已改走非官方來源補上", msg)

    def test_health_never_contains_secrets(self):
        personal = StubPersonal({self.HRV: GarminFetchError("官方 API 回 HTTP 500")})
        c = _dual(personal, get_hrv_data={"ok": 1})
        c.fetch_hrv(self.D)
        text = str(c.source_health())
        self.assertNotIn("Bearer", text)
        self.assertNotIn("hrv-service", text)


class TestPersonalSessionStatusCodes(unittest.TestCase):
    """官方 HTTP 狀態碼對應：204 為沒資料、404 不存在、403 認證失敗。"""

    def _session(self, status, body=b""):
        resp = TestPersonalApiSession._Resp(status, body)
        with unittest.mock.patch.object(client_module, "load_personal_token", return_value=("t", 0)):
            return client_module.PersonalApiSession(_http=TestPersonalApiSession._Http(resp))

    def test_204_is_empty_success(self):
        """實測 2026-12-14：當天 HRV 尚未算出時官方回 204。"""
        self.assertIsNone(self._session(204).get_json("/x"))

    def test_404_is_not_found(self):
        with self.assertRaises(client_module.GarminNotFound):
            self._session(404).get_json("/x")

    def test_403_is_auth_failure(self):
        with self.assertRaises(client_module.GarminSourceAuthFailed):
            self._session(403).get_json("/x")


class TestRangePrefetch(unittest.TestCase):
    """N-48 ④：官方區間查詢一次取整段 HRV 與睡眠，失敗退回逐日。"""

    D1, D2 = datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)
    HRV_RANGE = "/hrv-service/hrv/daily/2026-12-01/2026-12-02"
    SLEEP_RANGE = "/sleep-service/sleep/dailySleepSummariesByDate"

    def _personal(self, hrv=None, sleep=None):
        return StubPersonal({
            self.HRV_RANGE: hrv if hrv is not None else {"hrvSummaries": [
                {"calendarDate": "2026-12-01", "lastNightAvg": 50}]},
            self.SLEEP_RANGE: sleep if sleep is not None else [
                {"calendarDate": "2026-12-01", "sleepTimeSeconds": 25000}],
        })

    def test_hrv_served_from_range_without_daily_requests(self):
        personal = self._personal()
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        c.prefetch_wellness_range(self.D1, self.D2)
        self.assertEqual(c.fetch_hrv(self.D1), {"hrvSummary": {"calendarDate": "2026-12-01",
                                                               "lastNightAvg": 50}})
        self.assertIsNone(c.fetch_hrv(self.D2), "區間內沒有的日期視為當天沒有資料")
        self.assertEqual([path for path, _ in personal.calls], [self.HRV_RANGE, self.SLEEP_RANGE])
        self.assertEqual(c._client.calls, [])

    def test_sleep_still_prefers_unofficial(self):
        c = _dual(self._personal(), get_sleep_data={"dailySleepDTO": {}, "sleepLevels": [1]})
        c.prefetch_wellness_range(self.D1, self.D2)
        self.assertIn("sleepLevels", c.fetch_sleep(self.D1))

    def test_sleep_fallback_uses_range_without_request(self):
        personal = self._personal()
        c = _dual(personal, get_sleep_data=GarminFetchError("500"))
        c.prefetch_wellness_range(self.D1, self.D2)
        n = len(personal.calls)
        self.assertEqual(c.fetch_sleep(self.D1), {"dailySleepDTO": {
            "calendarDate": "2026-12-01", "sleepTimeSeconds": 25000}})
        self.assertEqual(len(personal.calls), n, "退回官方時用預抓結果，不再請求")

    def test_range_failure_falls_back_to_daily(self):
        personal = self._personal(hrv=GarminFetchError("500"))
        personal._responses["/hrv-service/hrv/2026-12-01"] = {"hrvSummary": {"x": 1}}
        c = _dual(personal, get_hrv_data={"from": "unofficial"})
        c.prefetch_wellness_range(self.D1, self.D2)
        self.assertEqual(c.fetch_hrv(self.D1), {"hrvSummary": {"x": 1}})

    def test_no_prefetch_without_official(self):
        c = _make_client(get_hrv_data={"from": "unofficial"})
        c.prefetch_wellness_range(self.D1, self.D2)
        self.assertEqual(c.fetch_hrv(self.D1), {"from": "unofficial"})

if __name__ == "__main__":
    unittest.main()
