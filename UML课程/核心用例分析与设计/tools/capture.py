"""真实运行界面截图：注入 JWT 后打开页面、按需点击，再整页截图。

只读：不写任何业务数据（只在浏览器 localStorage 里放令牌）。
用法：python capture.py            # 截全部
      python capture.py chat       # 只截某几张
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]          # D:/知识学习智能体
OUT = Path(__file__).resolve().parents[1] / "screenshots"
BASE = "http://127.0.0.1:8010"
USERNAME = "111"                                    # 库里有 34 条知识 / 207 条主张 / 27 个会话

# settings 与 .env 都按 cwd 解析：不切到项目根就会用临时 JWT 密钥签 token，
# 服务端验不过 → 页面直接跳登录（第一次就踩了）。
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

from app.core.security import create_access_token, create_refresh_token  # noqa: E402

# name -> (页面, 页面就绪选择器, 点击步骤, 截图后等待选择器)
PAGES: dict[str, tuple[str, str, list[str], str | None]] = {
    "chat": ("app.html", "#history-list, .bubble, .msg", ["[data-history-open]"], ".bubble, .msg, .card"),
    "conflicts": ("conflicts.html", "#cf-tabs", ['#cf-tabs button[data-state="accepted"]'], ".cf-card"),
}


def _tokens() -> tuple[str, str]:
    # 直接读库取 id/ver：settings.database_url 是相对路径，换个 cwd 就连错文件
    conn = sqlite3.connect(ROOT / "dev.db")
    try:
        user_id, ver = conn.execute(
            "select id, coalesce(token_version, 0) from users where username = ? and deleted_at is null",
            (USERNAME,),
        ).fetchone()
    finally:
        conn.close()
    return create_access_token(user_id, ver), create_refresh_token(user_id, ver)


def main(names: list[str]) -> None:
    from playwright.sync_api import sync_playwright

    access, refresh = _tokens()
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2,
                                  locale="zh-CN")
        page = ctx.new_page()
        page.goto(f"{BASE}/login.html", wait_until="domcontentloaded")
        page.evaluate(
            """([a, r, n]) => {
                localStorage.setItem('cc_access_token', a);
                localStorage.setItem('cc_refresh_token', r);
                localStorage.setItem('cc_username', n);
            }""",
            [access, refresh, USERNAME],
        )
        for name in names:
            path, ready, steps, after = PAGES[name]
            page.goto(f"{BASE}/{path}", wait_until="networkidle")
            try:
                page.wait_for_selector(ready, timeout=10000)
            except Exception as exc:
                print(f"[warn] {name}: 就绪选择器 {ready} 超时：{exc}")
            for sel in steps:
                try:
                    page.click(sel, timeout=6000)
                    page.wait_for_timeout(900)
                except Exception as exc:
                    print(f"[warn] {name}: 点击 {sel} 失败：{exc}")
            if after:
                try:
                    page.wait_for_selector(after, timeout=8000)
                except Exception as exc:
                    print(f"[warn] {name}: 内容选择器 {after} 超时：{exc}")
            page.wait_for_timeout(1200)
            target = OUT / f"{name}.png"
            page.screenshot(path=str(target), full_page=True)
            print(f"[ok] {target}  {target.stat().st_size // 1024} KB")
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1:] or list(PAGES))
