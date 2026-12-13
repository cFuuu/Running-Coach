"""載入專案根目錄的 `.env`（N-47）。

各程式進入點（Dashboard、MCP server、同步 CLI、認證 CLI）在 `main()` 開頭呼叫
`load_project_env()` 一次。

- 路徑固定為專案根目錄，不依賴目前工作目錄：MCP server 由 Claude Code 啟動，
  cwd 不一定是專案根目錄。
- `override=False`：shell 已設定的環境變數優先，`.env` 只補沒設定的項目。
- 只載入、不印出：不 log 任何 key 或值（CLAUDE.md §🔐 第 3 條）。
- `.env` 不存在時什麼都不做，行為與導入前相同。
"""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv

# src/main/python/services/project_env.py → 往上四層是專案根目錄
PROJECT_ROOT = Path(__file__).resolve().parents[4]
ENV_FILE = PROJECT_ROOT / ".env"


def load_project_env(env_file: Path | None = None) -> bool:
    """載入 `.env` 到 `os.environ`（不覆寫既有值）。回傳是否找到並載入檔案。"""
    path = env_file or ENV_FILE
    if not path.is_file():
        return False
    return load_dotenv(path, override=False)
