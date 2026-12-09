# -*- coding: utf-8 -*-
"""验证「回车即提交」在真实浏览器里生效（登录页真按 Enter，对话页判定同源）。

判据：
1. 登录页填假账号 → 聚焦密码框 → 按 Enter → 出现错误提示（说明回车真的走了提交流程）
2. placeholder 已无 Ctrl 字样
3. window.CC.enterIntent 三种语义正确（对话页与登录页共用这一份）
"""
import os
import sys
import time
from uuid import uuid4

import jwt
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8010"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
USER = "358825dd-4b7e-4bac-91f7-a32522c18b20"  # 数据最全的本地账号（与 output/_shots/shoot.py 一致）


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

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="msedge",
            args=["--no-proxy-server", "--proxy-bypass-list=*"],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(BASE + "/login.html", wait_until="domcontentloaded")

        placeholder = page.get_attribute("#auth-username", "placeholder")
        hints = page.evaluate("() => document.documentElement.outerHTML.indexOf('Ctrl')")
        check("登录页 placeholder 不含 Ctrl", hints == -1, placeholder or "")

        # 假账号：后端应返回 401/400，提示落到 #auth-hint。能看到提示 = 回车确实提交了
        page.fill("#auth-username", "enter_probe_user")
        page.fill("#auth-password", "not-a-real-password-123")
        page.press("#auth-password", "Enter")
        page.wait_for_timeout(1500)
        hint = page.inner_text("#auth-hint")
        check("密码框按 Enter 触发提交并显示后端结果", bool(hint.strip()), hint.strip()[:40])

        # 同一份判定函数（对话页也用这个）
        intents = page.evaluate(
            """() => {
              const f = window.CC && window.CC.enterIntent;
              if (typeof f !== 'function') { return null; }
              return {
                enter: f({ key: 'Enter' }),
                shift: f({ key: 'Enter', shiftKey: true }),
                ime: f({ key: 'Enter', isComposing: true }),
                legacyIme: f({ key: 'Enter', keyCode: 229 })
              };
            }"""
        )
        check("页面里能取到 CC.enterIntent", bool(intents))
        if intents:
            check("Enter → send", intents["enter"] == "send", str(intents))
            check("Shift+Enter → newline", intents["shift"] == "newline")
            check("输入法组合态 → ignore", intents["ime"] == "ignore")
            check("keyCode 229 → ignore", intents["legacyIme"] == "ignore")

        # 对话页：注入本地登录态后真按 Enter，拦下 /agent/chat 证明「回车确实发出了请求」
        token = access_token()
        chat_calls = []
        page2 = browser.new_page(viewport={"width": 1280, "height": 900})
        page2.route(
            "**/api/v1/agent/chat",
            lambda route: (chat_calls.append(route.request.post_data), route.abort()),
        )
        page2.add_init_script(
            "localStorage.setItem('cc_access_token', %r);"
            "localStorage.setItem('cc_refresh_token', 'stub');"
            "localStorage.setItem('cc_username', '358825dd');" % token
        )
        page2.goto(BASE + "/app.html", wait_until="domcontentloaded")
        page2.wait_for_timeout(1500)
        check("对话页已登录（没被弹回登录页）", "app.html" in page2.url, page2.url)

        ph2 = page2.evaluate(
            "() => { const el = document.getElementById('agent-input');"
            " return el ? el.getAttribute('placeholder') : null; }"
        )
        if ph2:
            check("对话输入框提示改为 Enter 发送", "Enter 发送" in ph2 and "Ctrl" not in ph2,
                  ph2.replace("\n", " | "))

        page2.fill("#agent-input", "回车发送自检（这条不会真的发出去）")
        page2.press("#agent-input", "Enter")
        page2.wait_for_timeout(800)
        check("对话输入框按 Enter 发出了 /agent/chat 请求", len(chat_calls) == 1, str(len(chat_calls)))

        # Shift+Enter 不能发出去（换行）
        before = len(chat_calls)
        page2.press("#agent-input", "Shift+Enter")
        page2.wait_for_timeout(600)
        check("Shift+Enter 不发送（只换行）", len(chat_calls) == before, str(len(chat_calls)))

        browser.close()

    print("")
    print("全部通过" if failed == 0 else "失败 %d 项" % failed)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
