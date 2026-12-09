# -*- coding: utf-8 -*-
"""验证《玄鉴仙族》的目录在真实页面里能打开、条目数与后端一致。"""
import os
import sys
import time
from uuid import uuid4

import jwt
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8010"
BOOK = "36873d33-19ae-4a92-b9b9-1a4e59f96cce"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
USER = "358825dd-4b7e-4bac-91f7-a32522c18b20"


def access_token() -> str:
    for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
        s = line.strip()
        if s.startswith("JWT_SECRET="):
            secret = s.split("=", 1)[1].strip().strip('"').strip("'")
            break
    else:
        raise SystemExit("未找到 JWT_SECRET")
    now = int(time.time())
    return jwt.encode(
        {"sub": USER, "typ": "access", "ver": 0, "iat": now, "exp": now + 7200, "jti": uuid4().hex},
        secret,
        algorithm="HS256",
    )


def main() -> int:
    failed = 0

    def check(name, cond, extra=""):
        nonlocal failed
        if not cond:
            failed += 1
        print("  [%s] %s%s" % ("PASS" if cond else "FAIL", name, ("  -> " + extra) if extra else ""))

    token = access_token()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", args=["--no-proxy-server", "--proxy-bypass-list=*"])
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.add_init_script(
            "localStorage.setItem('cc_access_token', %r);"
            "localStorage.setItem('cc_refresh_token', 'stub');"
            "localStorage.setItem('cc_username', '358825dd');" % token
        )

        # 书架：书卡上的章节数
        page.goto(BASE + "/books.html", wait_until="networkidle")
        page.wait_for_timeout(1200)
        card = page.evaluate(
            """() => {
              const el = [...document.querySelectorAll('.book-item')].find(e =>
                (e.textContent || '').includes('玄鉴仙族'));
              return el ? (el.querySelector('.meta') || el).textContent.replace(/\\s+/g, ' ').trim() : null;
            }"""
        )
        check("书架能看到这本书", bool(card), str(card))
        check("书卡显示 1453 章（不是 1 章）", bool(card) and "1453 章" in card, str(card))

        # 阅读器：打开目录
        page.goto(BASE + "/reader.html?book=" + BOOK, wait_until="networkidle")
        page.wait_for_timeout(1500)
        page.click("#btn-toc")
        page.wait_for_timeout(600)
        count = page.inner_text("#toc-count")
        items = page.evaluate("() => document.querySelectorAll('#toc-list .toc-item').length")
        check("目录计数与后端一致（1453）", count.strip() == "1453", count)
        check("目录条目真的渲染出来了", items == 1453, str(items))
        first = page.evaluate(
            "() => { const el = document.querySelector('#toc-list .toc-item');"
            " return el ? el.textContent.replace(/\\s+/g, ' ').trim() : null; }"
        )
        check("首条是「开篇」", bool(first) and "开篇" in first, str(first))
        second = page.evaluate(
            "() => { const els = document.querySelectorAll('#toc-list .toc-item');"
            " return els[1] ? els[1].textContent.replace(/\\s+/g, ' ').trim() : null; }"
        )
        check("第二条是「第一章 初入」（标题已去掉【】）", bool(second) and "第一章 初入" in second, str(second))

        # 正文
        body = page.inner_text("#reader-body") if page.query_selector("#reader-body") else ""
        check("首屏正文不是空的", len(body) > 100, str(len(body)))
        check("正文含章节标题或首章内容", ("第一章" in body) or ("陆江仙" in body), body[:40].replace("\n", " "))

        browser.close()

    print("")
    print("全部通过" if failed == 0 else "失败 %d 项" % failed)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
