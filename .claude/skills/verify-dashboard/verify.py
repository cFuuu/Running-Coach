"""用合成資料啟動 Dashboard，逐頁以 Chrome 開啟並檢查，結束後關閉 server。

用法見同資料夾的 SKILL.md。不碰真實資料庫；瀏覽器只放行對本機 server 的 GET，
所以不會觸發 Garmin 同步、AI 教練或任何寫入。
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from src.test.unit.fixtures import FAKE_ATHLETE_NAME, FAKE_TODAY, build_fixture_db  # noqa: E402

OUT_DIR = ROOT / "output" / "verify-dashboard"
WIDTHS = {"desktop": (1280, 900), "tablet": (768, 1024), "mobile": (390, 844)}
THEMES = ("light", "dark")
START_TIMEOUT_SEC = 30
PAGE_TIMEOUT_MS = 15000

# 頁面 → (網址 hash, 必須出現在該頁的文字)。文字取自合成資料或固定標題，
# 用來抓「頁面沒報錯但其實是空的」。首頁與手機版只顯示課別、不顯示活動名稱。
PAGES = {
    "home": ("#/home", ["訓練負荷", "輕鬆跑", "10.0 km"]),
    "trends": ("#/trends", ["HRV"]),
    "calendar": ("#/calendar", ["{month}"]),
    "sessions": ("#/sessions", ["輕鬆跑", "節奏跑"]),
    "session-detail": ("#/sessions/1", ["輕鬆跑", "平均心率", "隔天恢復"]),
    "tools": ("#/tools", ["配速"]),
    "settings": ("#/settings", ["外觀"]),
}

# 頁面會把橫向溢出裁掉，量 scrollWidth 看不出來，所以逐一量目前頁面裡的元素。
# 放在自己的橫向捲動／裁切容器裡的（例如寬表格）是刻意設計，略過；最多回報 3 個。
OVERFLOW_JS = """() => {
  const view = document.querySelector('section.view:not([hidden])');
  const limit = document.documentElement.clientWidth + 1;
  const contained = el => {
    for (let p = el.parentElement; p && p !== view.parentElement; p = p.parentElement)
      if (getComputedStyle(p).overflowX !== 'visible'
          && p.getBoundingClientRect().right <= limit) return true;
    return false;
  };
  return [...view.querySelectorAll('*')]
    .filter(el => el.checkVisibility() && el.getBoundingClientRect().right > limit && !contained(el))
    .slice(0, 3)
    .map(el => `<${el.tagName.toLowerCase()} class="${el.getAttribute('class') || ''}"> `
               + `到 ${Math.round(el.getBoundingClientRect().right)}px，畫面寬 ${limit - 1}px`);
}"""

# 有日期的欄位：平移到以今天為最新一天，首頁與行事曆才有內容可看
DATE_COLUMNS = {
    "activities": ["started_at", "fetched_at"],
    "daily_wellness": ["date", "fetched_at"],
    "training_plan": ["planned_date", "created_at"],
    "metric_coverage": ["earliest_date", "latest_date", "updated_at"],
}


def build_db(path: Path) -> None:
    conn = build_fixture_db(path)
    shift = (datetime.date.today() - datetime.date.fromisoformat(FAKE_TODAY)).days
    for table, columns in DATE_COLUMNS.items():
        for col in columns:
            # 前 10 碼是日期，後面的時間原樣保留
            conn.execute(
                f"UPDATE {table} SET {col} = date(substr({col}, 1, 10), ?) || substr({col}, 11)",
                (f"{shift:+d} days",),
            )
    conn.commit()
    conn.close()


def start_server(db_path: Path, log_path: Path) -> tuple[subprocess.Popen, str]:
    """啟動正式的進入點，從輸出取得實際網址（port 被占用時會自動往後找）。"""
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.main.python.api.app", "--db-path", str(db_path),
         "--host", "127.0.0.1", "--port", "7390", "--no-browser"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8",
    )
    found: dict[str, str] = {}
    ready = threading.Event()

    def pump() -> None:
        with log_path.open("w", encoding="utf-8") as log:
            for line in proc.stdout:
                log.write(line)
                log.flush()
                if match := re.search(r"Dashboard：(http://\S+)", line):
                    found["url"] = match.group(1)
                if "Uvicorn running" in line:
                    ready.set()
        ready.set()  # 程序提早結束也要放行，由下方判斷失敗

    threading.Thread(target=pump, daemon=True).start()
    ready.wait(START_TIMEOUT_SEC)
    if proc.poll() is not None or "url" not in found or not ready.is_set():
        stop_server(proc)
        raise SystemExit(f"[FAIL] server 沒有就緒，見 {log_path}")
    return proc, found["url"]


def stop_server(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def check_page(context, base: str, name: str, shot: Path) -> list[str]:
    url_hash, expected = PAGES[name]
    problems: list[str] = []
    page = context.new_page()

    def guard(route):
        req = route.request
        if not req.url.startswith(base):
            route.abort()  # 地圖圖磚等外部資源：不連外
        elif req.method != "GET":
            problems.append(f"開頁就送出 {req.method} {req.url}")
            route.abort()
        else:
            route.continue_()

    page.route("**/*", guard)
    page.on("pageerror", lambda e: problems.append(f"JS 例外：{e}"))
    page.on("console", lambda m: problems.append(f"console：{m.text}")
            if m.type == "error" and (m.location or {}).get("url", "").startswith(base) else None)
    page.on("response", lambda r: problems.append(f"HTTP {r.status} {r.url}")
            if r.status >= 400 else None)
    try:
        page.goto(base + url_hash, wait_until="networkidle", timeout=PAGE_TIMEOUT_MS)
        page.wait_for_function(
            "() => { const v = document.querySelector('section.view:not([hidden])');"
            " return v && ![...v.querySelectorAll('.state-loading')].some(e => e.offsetParent); }",
            timeout=PAGE_TIMEOUT_MS,
        )
        text = page.locator("section.view:not([hidden])").inner_text()
        month = str(datetime.date.today().month)
        for want in expected:
            want = want.format(month=month)
            if want not in text:
                problems.append(f"畫面找不到「{want}」")
        for el in page.locator(".state-error:visible, .state-error-inline:visible").all():
            problems.append(f"錯誤訊息：{el.inner_text()!r}")
        problems += [f"超出畫面右緣：{x}" for x in page.evaluate(OVERFLOW_JS)]
        if FAKE_ATHLETE_NAME not in page.content():
            problems.append("學員名稱不是合成資料，可能連到別的 server")
    except PlaywrightError as e:
        problems.append(f"頁面沒有就緒：{str(e).splitlines()[0]}")
    try:
        page.screenshot(path=str(shot), full_page=True)
    except PlaywrightError as e:
        problems.append(f"截圖失敗：{str(e).splitlines()[0]}")
    page.close()
    return problems


def check_width(width: str, themes: list[str], names: list[str], base: str) -> list[tuple]:
    """一種寬度一個瀏覽器；Playwright sync API 不能跨執行緒共用，故各自啟動。"""
    results = []
    w, h = WIDTHS[width]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        for theme in themes:
            context = browser.new_context(viewport={"width": w, "height": h}, color_scheme=theme)
            for name in names:
                shot = OUT_DIR / f"{name}-{width}-{theme}.png"
                results.append((shot.name, check_page(context, base, name, shot)))
            context.close()
        browser.close()
    return results


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pages", nargs="+", choices=PAGES, default=list(PAGES))
    ap.add_argument("--widths", nargs="+", choices=WIDTHS, default=list(WIDTHS))
    ap.add_argument("--themes", nargs="+", choices=THEMES, default=list(THEMES))
    args = ap.parse_args()

    # 只清自己的輸出資料夾，避免把上次的截圖當成這次的
    shutil.rmtree(OUT_DIR, ignore_errors=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    db_path = OUT_DIR / "synthetic.db"
    db_path.unlink(missing_ok=True)
    build_db(db_path)

    proc, base = start_server(db_path, OUT_DIR / "server.log")
    try:
        with ThreadPoolExecutor(len(args.widths)) as pool:
            jobs = [pool.submit(check_width, w, args.themes, args.pages, base) for w in args.widths]
            results = [item for job in jobs for item in job.result()]
    finally:
        stop_server(proc)
    for name, problems in results:
        print(f"[{'FAIL' if problems else 'PASS'}] {name}")
        for p in dict.fromkeys(problems):
            print(f"       {p}")
    total = len(results)
    failed = sum(bool(problems) for _, problems in results)
    print(f"\n{total - failed}/{total} 通過；截圖在 {OUT_DIR}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
