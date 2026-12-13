"""garmin_auth 的單元測試——不含真實憑證，不發出任何網路請求。

重點驗證 CLAUDE.md §🔐 第 2 條：執行階段只讀 token，token 失效時必須
拋出 GarminAuthRequired 要求人工重跑認證，**絕不可**自動改用帳密登入。
"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from src.main.python.services import garmin_auth


class TestMaskEmail(unittest.TestCase):
    """email 遮蔽——避免完整帳號進入輸出或 log。"""

    def test_masks_local_part_keeps_domain(self):
        self.assertEqual(garmin_auth._mask_email("someone@example.com"), "s***@example.com")

    def test_masks_string_without_at_sign(self):
        self.assertEqual(garmin_auth._mask_email("nobody"), "n***")

    def test_never_leaks_full_local_part(self):
        masked = garmin_auth._mask_email("longusername@example.com")
        self.assertNotIn("longusername", masked)


class TestGetTokenstore(unittest.TestCase):
    """token 路徑不可 hardcode：參數 > 環境變數 > 預設值。"""

    def test_explicit_argument_wins(self):
        with mock.patch.dict("os.environ", {"GARMINTOKENS": "/from/env"}):
            self.assertEqual(garmin_auth.get_tokenstore("/explicit"), "/explicit")

    def test_falls_back_to_env_var(self):
        with mock.patch.dict("os.environ", {"GARMINTOKENS": "/from/env"}):
            self.assertEqual(garmin_auth.get_tokenstore(None), "/from/env")

    def test_falls_back_to_default(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(garmin_auth.get_tokenstore(None), garmin_auth.DEFAULT_TOKENSTORE)


class TestLoadClientNeverLogsInWithPassword(unittest.TestCase):
    """load_client() 是執行階段唯一入口，必須只讀 token。"""

    def test_raises_auth_required_when_tokenstore_missing(self):
        with TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "does_not_exist")
            with self.assertRaises(garmin_auth.GarminAuthRequired) as ctx:
                garmin_auth.load_client(missing)
            # 錯誤訊息必須告訴使用者怎麼修
            self.assertIn("garmin_auth login", str(ctx.exception))

    def test_constructs_client_without_credentials(self):
        """Garmin() 必須以零參數建構——傳帳密進去就等於允許密碼登入。"""
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "garmin_tokens.json").write_text("{}", encoding="utf-8")
            fake_client = mock.MagicMock()
            fake_garmin_cls = mock.MagicMock(return_value=fake_client)
            with mock.patch.object(
                garmin_auth, "_import_garmin", return_value=fake_garmin_cls
            ):
                result = garmin_auth.load_client(tmp)
            self.assertIs(result, fake_client)
            fake_garmin_cls.assert_called_once_with()  # 零參數，無帳密
            fake_client.login.assert_called_once_with(tmp)

    def test_expired_token_raises_instead_of_password_fallback(self):
        """token 失效時必須拋例外要求人工重跑，不可自動用帳密重登。"""
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "garmin_tokens.json").write_text("{}", encoding="utf-8")
            fake_client = mock.MagicMock()
            fake_client.login.side_effect = RuntimeError("token expired")
            fake_garmin_cls = mock.MagicMock(return_value=fake_client)
            with mock.patch.object(
                garmin_auth, "_import_garmin", return_value=fake_garmin_cls
            ):
                with self.assertRaises(garmin_auth.GarminAuthRequired) as ctx:
                    garmin_auth.load_client(tmp)
            msg = str(ctx.exception)
            self.assertIn("garmin_auth login", msg)
            self.assertIn("rate limit", msg)
            # Garmin 只被建構一次（讀 token），沒有第二次帶帳密的嘗試
            fake_garmin_cls.assert_called_once_with()

    def test_underlying_exception_detail_is_not_leaked(self):
        """原始例外訊息可能含 request 細節，不應原樣外流。"""
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "garmin_tokens.json").write_text("{}", encoding="utf-8")
            secret = "Bearer super-secret-token-value"
            fake_client = mock.MagicMock()
            fake_client.login.side_effect = RuntimeError(secret)
            fake_garmin_cls = mock.MagicMock(return_value=fake_client)
            with mock.patch.object(
                garmin_auth, "_import_garmin", return_value=fake_garmin_cls
            ):
                with self.assertRaises(garmin_auth.GarminAuthRequired) as ctx:
                    garmin_auth.load_client(tmp)
            self.assertNotIn(secret, str(ctx.exception))
            # 只保留例外類型名稱，足以除錯又不外流內容
            self.assertIn("RuntimeError", str(ctx.exception))


class TestCliOutputEncoding(unittest.TestCase):
    """Windows 輸出被導向時預設 cp950，CLI 必須改用 UTF-8 才印得出 emoji。"""

    def test_help_does_not_crash_on_cp950_stdout(self):
        import io

        cp950_out = io.TextIOWrapper(io.BytesIO(), encoding="cp950")
        with mock.patch("sys.stdout", cp950_out), mock.patch(
            "sys.argv", ["garmin_auth", "--help"]
        ):
            with self.assertRaises(SystemExit) as ctx:
                garmin_auth.main()
            cp950_out.flush()
            text = cp950_out.buffer.getvalue().decode("utf-8")
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("一次性認證", text)



def _fake_jwt(exp: float) -> str:
    """合成的 JWT（只有 exp），不是真實 token。"""
    import base64
    import json as _json

    payload = base64.urlsafe_b64encode(_json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{payload}.sig"


class _Resp:
    def __init__(self, status_code: int, text: str = ""):
        self.status_code = status_code
        self.text = text


class _FakeHttp:
    """記錄換 token 請求的假 HTTP，不發網路請求。"""

    def __init__(self, *responses: _Resp):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers})
        return self._responses.pop(0)


class TestLoadPersonalToken(unittest.TestCase):
    """N-47：官方 Personal API 用 key 換 bearer token，快取、到期前換新、失效明確報錯。"""

    KEY = "fake-personal-key-for-tests"

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.env = mock.patch.dict(
            "os.environ", {garmin_auth.PERSONAL_API_KEY_ENV: self.KEY}, clear=False
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _now_plus(self, hours: float) -> float:
        import time as _time

        return _time.time() + hours * 3600

    def test_missing_key_raises_auth_required(self):
        with mock.patch.dict("os.environ", {garmin_auth.PERSONAL_API_KEY_ENV: ""}):
            with self.assertRaises(garmin_auth.GarminAuthRequired):
                garmin_auth.load_personal_token(self.tmp.name, _http=_FakeHttp())

    def test_exchanges_key_and_caches_token(self):
        token = _fake_jwt(self._now_plus(24))
        http = _FakeHttp(_Resp(200, token))
        got, exp = garmin_auth.load_personal_token(self.tmp.name, _http=http)
        self.assertEqual(got, token)
        self.assertEqual(http.calls[0]["headers"]["Authorization"], f"ApiKey {self.KEY}")
        self.assertTrue(http.calls[0]["url"].endswith(garmin_auth.PERSONAL_TOKEN_PATH))
        # 第二次用快取，不再換
        again, _ = garmin_auth.load_personal_token(self.tmp.name, _http=_FakeHttp())
        self.assertEqual(again, token)

    def test_cache_never_stores_the_key(self):
        http = _FakeHttp(_Resp(200, _fake_jwt(self._now_plus(24))))
        garmin_auth.load_personal_token(self.tmp.name, _http=http)
        cache = (Path(self.tmp.name) / garmin_auth.PERSONAL_TOKEN_CACHE_FILENAME).read_text(
            encoding="utf-8"
        )
        self.assertNotIn(self.KEY, cache)

    def test_refreshes_when_token_near_expiry(self):
        old = _fake_jwt(self._now_plus(0.5))  # 剩 30 分鐘，低於 1 小時門檻
        new = _fake_jwt(self._now_plus(24))
        http = _FakeHttp(_Resp(200, old), _Resp(200, new))
        garmin_auth.load_personal_token(self.tmp.name, _http=http)
        got, _ = garmin_auth.load_personal_token(self.tmp.name, _http=http)
        self.assertEqual(got, new)
        self.assertEqual(len(http.calls), 2)

    def test_refreshes_when_key_changes(self):
        first = _fake_jwt(self._now_plus(24))
        second = _fake_jwt(self._now_plus(23))
        http = _FakeHttp(_Resp(200, first), _Resp(200, second))
        garmin_auth.load_personal_token(self.tmp.name, _http=http)
        with mock.patch.dict("os.environ", {garmin_auth.PERSONAL_API_KEY_ENV: "another-key"}):
            got, _ = garmin_auth.load_personal_token(self.tmp.name, _http=http)
        self.assertEqual(got, second)

    def test_force_refresh_ignores_cache(self):
        first = _fake_jwt(self._now_plus(24))
        second = _fake_jwt(self._now_plus(24))
        http = _FakeHttp(_Resp(200, first), _Resp(200, second))
        garmin_auth.load_personal_token(self.tmp.name, _http=http)
        got, _ = garmin_auth.load_personal_token(self.tmp.name, force_refresh=True, _http=http)
        self.assertEqual(got, second)

    def test_401_raises_key_invalid_without_leaking_key(self):
        http = _FakeHttp(_Resp(401, "unauthorized"))
        with self.assertRaises(garmin_auth.GarminPersonalKeyInvalid) as ctx:
            garmin_auth.load_personal_token(self.tmp.name, _http=http)
        self.assertNotIn(self.KEY, str(ctx.exception))
        self.assertIn(garmin_auth.PERSONAL_API_KEY_ENV, str(ctx.exception))

    def test_non_jwt_response_is_rejected(self):
        http = _FakeHttp(_Resp(200, "not-a-jwt"))
        with self.assertRaises(garmin_auth.GarminAuthError):
            garmin_auth.load_personal_token(self.tmp.name, _http=http)

    def test_connection_error_hides_details(self):
        class Boom:
            def post(self, *a, **k):
                raise RuntimeError("Authorization: ApiKey fake-personal-key-for-tests")

        with self.assertRaises(garmin_auth.GarminAuthError) as ctx:
            garmin_auth.load_personal_token(self.tmp.name, _http=Boom())
        self.assertNotIn(self.KEY, str(ctx.exception))


class TestPersonalKeyExpiryNotice(unittest.TestCase):
    """N-48 ③：官方 key 到期前提醒。"""

    TODAY = __import__("datetime").date(2027, 11, 1)

    def _notice(self, expires="", key="k", warn=""):
        env = {garmin_auth.PERSONAL_API_KEY_ENV: key,
               garmin_auth.PERSONAL_API_KEY_EXPIRES_ENV: expires,
               garmin_auth.PERSONAL_API_KEY_WARN_DAYS_ENV: warn}
        with mock.patch.dict("os.environ", env):
            return garmin_auth.personal_key_expiry_notice(self.TODAY)

    def test_no_notice_when_far_away(self):
        self.assertIsNone(self._notice("2027-12-13"))  # 剩 42 天

    def test_notice_within_warn_days(self):
        msg = self._notice("2027-11-20")
        self.assertIn("剩 19 天", msg)

    def test_warn_days_configurable(self):
        self.assertIn("剩 42 天", self._notice("2027-12-13", warn="60"))

    def test_expired(self):
        self.assertIn("已於 2027-10-31 到期", self._notice("2027-10-31"))

    def test_bad_format_is_reported(self):
        self.assertIn("格式錯誤", self._notice("2027/12/13"))

    def test_silent_without_date_or_key(self):
        self.assertIsNone(self._notice(""))
        self.assertIsNone(self._notice("2027-11-02", key=""))

if __name__ == "__main__":
    unittest.main()
