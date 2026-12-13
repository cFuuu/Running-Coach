"""Garmin Connect 認證：一次性互動式登入，與執行階段完全解耦。

用法（**由使用者手動執行一次**，需要互動輸入）：
    python -m src.main.python.services.garmin_auth login
    python -m src.main.python.services.garmin_auth status
    python -m src.main.python.services.garmin_auth logout

## 為何認證與執行必須分開（CLAUDE.md §🔐 第 2 條）

本模組是**唯一**允許以帳密登入 Garmin 的地方。匯入器與 MCP server 一律
只能呼叫 `load_client()` 讀既有 token；token 失效時 `load_client()` 會拋出
`GarminAuthRequired`，要求使用者重跑一次 `login`，**不會**自動用帳密重登。

這不是保守的預防措施，而是有實測依據的：2026-09-01 驗證時，單次帳密登入
會讓 `garminconnect` 依序嘗試多種策略——`mobile+cffi`（TLS
`WRONG_VERSION_NUMBER` 失敗）→ `mobile+requests`（**429 IP rate limited**）
→ 再換策略才成功。也就是**一次登入等於連打數次 SSO**。若執行階段允許
自動重登，失敗重試會快速累積 429，把帳號推向被鎖。改為只讀 token 後
重跑，零登入請求、零錯誤。

## 官方 Personal API（N-47）

另一條認證路徑：使用者在 Garmin Connect 網頁產生 personal API key，寫進 `.env`
的 `GARMIN_PERSONAL_API_KEY`。`load_personal_token()` 用它換 24 小時的 bearer
token，快取在 token 資料夾，剩不到 1 小時就自動換新。

這**不是**帳密登入：不打 `/sso/signin`，是 Garmin 官方設計的常規流程，
所以允許在執行階段自動進行（CLAUDE.md §🔐 第 2 條禁止的是執行階段用帳密登入）。
key 失效（401／403）時拋 `GarminPersonalKeyInvalid`，請使用者重建 key，不重試。

## 憑證處理

- 帳密以 `getpass` 當場輸入、不回顯，只存在記憶體，**不寫檔、不進 log**
- 登入成功後 token 由 `garminconnect` 存於 `~/.garminconnect/`（**專案目錄外**，
  預設路徑，可用環境變數 `GARMINTOKENS` 覆寫）
- 本模組不 print token、cookie、完整 email 或 userProfileId

⚠️ Windows 平台：`os.chmod(path, 0o700)` 幾乎是 no-op（只影響唯讀位元、
不設 ACL）。token 目錄的保護實際依賴「位於使用者 profile 內」的預設隔離。
本模組因此**不宣稱**已將權限限縮，僅在 `status` 提示此事實。
"""

from __future__ import annotations

import argparse
import base64
import datetime
import getpass
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from src.main.python.services.project_env import load_project_env

# token 儲存位置：預設 ~/.garminconnect，可用 GARMINTOKENS 覆寫（不 hardcode）。
DEFAULT_TOKENSTORE = "~/.garminconnect"

# --- 官方 Personal API（N-47）---
# key 來源：環境變數（`.env` 由進入點載入）。名稱與 Garmin 官方 client 相同。
PERSONAL_API_KEY_ENV = "GARMIN_PERSONAL_API_KEY"
# API host 可用環境變數覆寫（同官方 client 的 GARMIN_PERSONAL_API_BASE_URL），平常不需設定。
PERSONAL_API_BASE_URL_ENV = "GARMIN_PERSONAL_API_BASE_URL"
DEFAULT_PERSONAL_API_BASE_URL = "https://personal.connectapi.garmin.com"
PERSONAL_TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
# bearer token 快取檔，放在 token 資料夾內（專案目錄外）。
PERSONAL_TOKEN_CACHE_FILENAME = "personal_api_token.json"
# token 剩不到這麼多秒就換新，避免同步途中過期（官方 client 同為 1 小時）。
PERSONAL_TOKEN_REFRESH_MARGIN_SEC = 3600
PERSONAL_TOKEN_TIMEOUT_SEC = 30.0
# key 到期日（N-48 ③）：API 不回傳 key 的到期日，由使用者在 .env 手填 YYYY-MM-DD。
PERSONAL_API_KEY_EXPIRES_ENV = "GARMIN_PERSONAL_API_KEY_EXPIRES"
# 到期前幾天開始提醒，可用環境變數覆寫。
PERSONAL_API_KEY_WARN_DAYS_ENV = "GARMIN_PERSONAL_API_KEY_WARN_DAYS"
DEFAULT_PERSONAL_API_KEY_WARN_DAYS = 30


class GarminAuthError(Exception):
    """Garmin 認證相關錯誤的基底類別。"""


class GarminAuthRequired(GarminAuthError):
    """尚未認證，或 token 已失效——需要使用者手動重跑一次性登入。

    執行階段（匯入器／MCP）攔到此例外時，應把訊息原樣呈現給使用者，
    **不可**自行改用帳密登入重試。
    """


class GarminPersonalKeyInvalid(GarminAuthError):
    """官方 personal API key 無效、已到期或已被刪除——需要使用者重建 key。

    與 `GarminAuthRequired` 分開：這條路徑不需要帳密登入，處理方式是到
    Garmin Connect 網頁重建 key 並更新 `.env`。
    """


def get_tokenstore(tokenstore: str | None = None) -> str:
    """決定 token 儲存路徑：參數 > 環境變數 GARMINTOKENS > 預設值。"""
    return tokenstore or os.getenv("GARMINTOKENS") or DEFAULT_TOKENSTORE


def _mask_email(email: str) -> str:
    """遮蔽 email，只留首字與網域——避免完整帳號進入輸出或 log。"""
    if "@" not in email:
        return email[:1] + "***"
    user, _, domain = email.partition("@")
    return f"{user[:1]}***@{domain}"


def _import_garmin():
    """延遲載入 garminconnect，讓未安裝時給出可行動的錯誤訊息。"""
    try:
        from garminconnect import Garmin
    except ImportError as e:
        raise GarminAuthError(
            "未安裝 garminconnect。請執行："
            'pip install "garminconnect>=0.3.11"'
        ) from e
    return Garmin


def load_client(tokenstore: str | None = None):
    """以既有 token 建立已認證的 Garmin client（**執行階段唯一入口**）。

    ⚠️ 本函式**不會**、也**不得**以帳密登入。token 不存在或已失效時拋出
    `GarminAuthRequired`，由使用者手動重跑 `login`。

    Raises:
        GarminAuthRequired: token 不存在或已失效。
        GarminAuthError: garminconnect 未安裝。
    """
    Garmin = _import_garmin()
    store = get_tokenstore(tokenstore)
    path = Path(store).expanduser()

    if not path.exists():
        raise GarminAuthRequired(
            f"尚未認證（找不到 {path}）。請先執行一次：\n"
            "    python -m src.main.python.services.garmin_auth login"
        )

    try:
        client = Garmin()
        client.login(store)
        return client
    except Exception as e:
        # 不把原始例外訊息直接外流——它可能含 request 細節。
        raise GarminAuthRequired(
            f"token 載入失敗（{type(e).__name__}），可能已過期。請重新執行一次：\n"
            "    python -m src.main.python.services.garmin_auth login\n"
            "⚠️ 請勿連續重試，Garmin 對登入端點有 rate limit。"
        ) from None


def personal_api_key() -> str | None:
    """讀官方 personal API key；未設定或空字串回 None。值不得印出或寫進 log。"""
    key = os.environ.get(PERSONAL_API_KEY_ENV, "").strip()
    return key or None


def personal_key_expiry_notice(today: datetime.date | None = None) -> str | None:
    """官方 key 到期提醒（N-48 ③）：快到期、已到期或日期格式錯誤時回一句提醒，否則回 None。

    沒設定 key 或沒填到期日時回 None（`status` 另外提示可以填）。
    """
    if personal_api_key() is None:
        return None
    raw = os.environ.get(PERSONAL_API_KEY_EXPIRES_ENV, "").strip()
    if not raw:
        return None
    try:
        expires = datetime.date.fromisoformat(raw)
    except ValueError:
        return f"{PERSONAL_API_KEY_EXPIRES_ENV} 格式錯誤（收到 {raw!r}），請改成 YYYY-MM-DD"
    warn_days = _personal_key_warn_days()
    left = (expires - (today or datetime.date.today())).days
    if left < 0:
        return (f"官方 Personal API key 已於 {expires.isoformat()} 到期，同步改走非官方；"
                "請到 Garmin Connect「設定 → Personal API Key」重建，並更新 .env 的 key 與到期日")
    if left <= warn_days:
        return (f"官方 Personal API key 將於 {expires.isoformat()} 到期（剩 {left} 天），"
                "請到 Garmin Connect 重建，並更新 .env 的 key 與到期日")
    return None


def personal_key_expires() -> datetime.date | None:
    """讀 .env 的 key 到期日；沒填或格式錯誤回 None。"""
    try:
        return datetime.date.fromisoformat(os.environ.get(PERSONAL_API_KEY_EXPIRES_ENV, "").strip())
    except ValueError:
        return None


def _personal_key_warn_days() -> int:
    raw = os.environ.get(PERSONAL_API_KEY_WARN_DAYS_ENV, "").strip()
    try:
        return int(raw) if raw else DEFAULT_PERSONAL_API_KEY_WARN_DAYS
    except ValueError:
        return DEFAULT_PERSONAL_API_KEY_WARN_DAYS


def personal_api_base_url() -> str:
    """官方 Personal API 的 host（可用環境變數覆寫）。"""
    return (os.environ.get(PERSONAL_API_BASE_URL_ENV, "").strip()
            or DEFAULT_PERSONAL_API_BASE_URL).rstrip("/")


def _key_fingerprint(key: str) -> str:
    """key 的雜湊前綴：判斷快取的 token 是否由目前這把 key 換來，不存 key 本身。"""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _jwt_expires_at(token: str) -> float:
    """讀 JWT 的 `exp`（epoch 秒）。格式不符拋 `GarminAuthError`，不帶出 token 內容。"""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload))["exp"]
        return float(exp)
    except Exception:
        raise GarminAuthError("官方 API 回傳的 token 格式不符預期（不是含 exp 的 JWT）") from None


def _personal_cache_path(tokenstore: str | None) -> Path:
    return Path(get_tokenstore(tokenstore)).expanduser() / PERSONAL_TOKEN_CACHE_FILENAME


def _read_personal_cache(path: Path, fingerprint: str) -> tuple[str, float] | None:
    """讀快取；檔案不存在、壞掉、不是這把 key 換的、或快過期都回 None。"""
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
        token, expires_at = cache["access_token"], float(cache["expires_at"])
        if cache.get("key_fingerprint") != fingerprint:
            return None
    except Exception:
        return None
    if expires_at - time.time() < PERSONAL_TOKEN_REFRESH_MARGIN_SEC:
        return None
    return token, expires_at


def load_personal_token(
    tokenstore: str | None = None,
    *,
    force_refresh: bool = False,
    _http=None,
) -> tuple[str, float]:
    """取得官方 Personal API 的 bearer token 與到期時間（epoch 秒）。

    先用快取；快取不存在、不是目前這把 key 換的、或剩不到 1 小時，才用 key 換新的。

    Args:
        tokenstore: token 資料夾，省略時同 `get_tokenstore()`。
        force_refresh: 不看快取，直接換新（token 被撤銷而 401 時用）。
        _http: 測試用注入點（需有 `post(url, headers=, timeout=)`）。

    Raises:
        GarminAuthRequired: 沒有設定 `GARMIN_PERSONAL_API_KEY`。
        GarminPersonalKeyInvalid: key 無效、到期或已刪除（401／403）。
        GarminAuthError: 連線失敗、被限流或回傳格式不符。
    """
    key = personal_api_key()
    if key is None:
        raise GarminAuthRequired(
            f"未設定 {PERSONAL_API_KEY_ENV}：請在 Garmin Connect 網頁產生 personal API key，"
            "寫進專案根目錄的 .env"
        )
    fingerprint = _key_fingerprint(key)
    cache_path = _personal_cache_path(tokenstore)
    if not force_refresh:
        cached = _read_personal_cache(cache_path, fingerprint)
        if cached is not None:
            return cached

    if _http is None:
        import httpx

        _http = httpx
    url = personal_api_base_url() + PERSONAL_TOKEN_PATH
    try:
        resp = _http.post(
            url,
            headers={"Accept": "*/*", "Authorization": f"ApiKey {key}"},
            timeout=PERSONAL_TOKEN_TIMEOUT_SEC,
        )
    except Exception as e:
        # 不帶出例外訊息：可能含 request header
        raise GarminAuthError(f"官方 API 換 token 連線失敗（{type(e).__name__}）") from None

    if resp.status_code in (401, 403):
        raise GarminPersonalKeyInvalid(
            f"官方 personal API key 無效、已到期或已刪除（HTTP {resp.status_code}）。"
            f"請到 Garmin Connect 網頁「設定 → Personal API Key」重建，並更新 .env 的 {PERSONAL_API_KEY_ENV}"
        )
    if resp.status_code == 429:
        raise GarminAuthError("官方 API 換 token 被限流（HTTP 429），請等幾分鐘再試，勿連續重試")
    if resp.status_code != 200:
        raise GarminAuthError(f"官方 API 換 token 失敗（HTTP {resp.status_code}）")

    token = resp.text.strip()
    expires_at = _jwt_expires_at(token)
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"access_token": token, "expires_at": expires_at,
                        "key_fingerprint": fingerprint}),
            encoding="utf-8",
        )
    except OSError:
        # 快取寫不進去不影響這次使用，只是下次要重換
        pass
    return token, expires_at


def login(tokenstore: str | None = None) -> int:
    """互動式登入並儲存 token。**只應由使用者手動執行。**"""
    Garmin = _import_garmin()
    store = get_tokenstore(tokenstore)

    print("Garmin Connect 一次性認證")
    print("（密碼輸入不會顯示；帳密只存在記憶體，不寫檔、不進 log）")
    print()

    email = input("Email: ").strip()
    if not email:
        print("[!] Email 不可為空")
        return 1
    password = getpass.getpass("Password: ")
    if not password:
        print("[!] Password 不可為空")
        return 1

    def prompt_mfa() -> str:
        return input("MFA 驗證碼: ").strip()

    try:
        client = Garmin(email, password, prompt_mfa=prompt_mfa)
        needs_mfa, _ = client.login(store)
        if needs_mfa:
            print("[i] 需要 MFA，已透過提示處理")
    except Exception as e:
        print(f"[!] 登入失敗：{type(e).__name__}")
        print()
        print("可能原因：")
        print("  - 帳密錯誤，或 MFA 驗證碼已過期")
        print("  - 觸發 Garmin 的 IP rate limit（429）")
        print("  - Garmin 改變了登入機制（結構性失效，需評估備援來源）")
        print()
        print("⚠️ 請勿連續重試——單次登入即會嘗試多種策略、連打數次 SSO，")
        print("   連續重試會快速累積 429。請等待數分鐘後再試。")
        return 1
    finally:
        del password  # 盡早移除記憶體中的明文密碼

    path = Path(store).expanduser()
    print()
    print(f"[OK] 登入成功（帳號 {_mask_email(email)}）")
    print(f"[OK] token 已儲存於 {path}（內容不顯示）")
    print()
    print("之後匯入器與 MCP 會自動讀取此 token，不需再輸入帳密。")
    print("token 會自動 refresh；若日後提示失效，再重跑本指令一次即可。")
    return 0


def status(tokenstore: str | None = None) -> int:
    """檢查兩條認證路徑的狀態（不發出帳密登入請求）。任一可用即回 0。"""
    print("== 官方 Personal API ==")
    personal_ok = _status_personal(tokenstore)
    print()
    print("== 非官方（garminconnect）==")
    unofficial_ok = _status_unofficial(tokenstore) == 0
    return 0 if (personal_ok or unofficial_ok) else 1


def _status_personal(tokenstore: str | None) -> bool:
    """檢查官方 key：有設定就換一次 token（或用快取），只印效期，不印值。"""
    if personal_api_key() is None:
        print(f"狀態：— 未設定 {PERSONAL_API_KEY_ENV}（同步完全走非官方）")
        return False
    try:
        _, expires_at = load_personal_token(tokenstore)
    except GarminAuthError as e:
        print(f"狀態：❌ {e}")
        return False
    hours = (expires_at - time.time()) / 3600
    print(f"狀態：✅ key 可用，bearer token 剩約 {hours:.1f} 小時（到期會自動換新）")
    expires = personal_key_expires()
    if expires is not None:
        print(f"key 到期日：{expires.isoformat()}（剩 {(expires - datetime.date.today()).days} 天）")
    elif not os.environ.get(PERSONAL_API_KEY_EXPIRES_ENV, "").strip():
        print(f"[i] 可在 .env 填 {PERSONAL_API_KEY_EXPIRES_ENV}=YYYY-MM-DD，到期前會提醒")
    notice = personal_key_expiry_notice()
    if notice:
        print(f"[!] {notice}")
    return True


def _status_unofficial(tokenstore: str | None) -> int:
    store = get_tokenstore(tokenstore)
    path = Path(store).expanduser()

    print(f"token 路徑：{path}")
    if not path.exists():
        print("狀態：❌ 尚未認證")
        print()
        print("請執行：python -m src.main.python.services.garmin_auth login")
        return 1

    files = sorted(f.name for f in path.iterdir()
                   if f.is_file() and f.name != PERSONAL_TOKEN_CACHE_FILENAME)
    print(f"檔案：{files}（內容不顯示）")

    try:
        load_client(store)
    except GarminAuthRequired as e:
        print(f"狀態：❌ token 存在但無法使用\n{e}")
        return 1
    except GarminAuthError as e:
        print(f"狀態：⚠️ 無法檢查——{e}")
        return 1

    print("狀態：✅ 已認證，token 可用")
    if sys.platform == "win32":
        print()
        print("⚠️ Windows 平台：chmod 0700 對目錄權限幾乎無效（不設 ACL）。")
        print("   此 token 的保護依賴其位於使用者 profile 內的預設隔離。")
    return 0


def logout(tokenstore: str | None = None) -> int:
    """清除本機 token（不會撤銷 Garmin 端已發出的 token）。"""
    Garmin = _import_garmin()
    store = get_tokenstore(tokenstore)
    path = Path(store).expanduser()

    if not path.exists():
        print(f"[i] token 目錄不存在，無需清除：{path}")
        return 0

    try:
        Garmin().logout(store)
        print(f"[OK] 已清除本機 token：{path}")
        print("[i] 注意：這不會撤銷 Garmin 端已發出的 token。")
        return 0
    except Exception as e:
        print(f"[!] 清除失敗：{type(e).__name__}")
        return 1


def main() -> int:
    load_project_env()  # .env 的 key 補進環境變數（不覆寫 shell 已設定的值）
    # Windows 上輸出被導向（pipe／檔案／工具呼叫）時預設用 cp950，
    # 印不出說明與狀態訊息裡的 emoji 而直接崩潰；CLI 一律改用 UTF-8 輸出
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(
        description=(
            "Garmin Connect 一次性認證。這是專案中唯一允許帳密登入的入口——"
            "匯入器與 MCP 一律只讀 token（見 CLAUDE.md §🔐 第 2 條）。"
        )
    )
    ap.add_argument(
        "command",
        choices=["login", "status", "logout"],
        help="login：互動式登入並存 token；status：檢查官方 key 與非官方 token 的狀態；logout：清除本機 token",
    )
    ap.add_argument(
        "--tokenstore",
        default=None,
        help=f"token 儲存路徑（預設：環境變數 GARMINTOKENS，或 {DEFAULT_TOKENSTORE}）",
    )
    args = ap.parse_args()

    try:
        return {"login": login, "status": status, "logout": logout}[args.command](
            args.tokenstore
        )
    except GarminAuthError as e:
        print(f"[!] {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
