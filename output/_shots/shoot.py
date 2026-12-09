# -*- coding: utf-8 -*-
"""用无头 Edge + CDP 截真实界面图（供 PPT 使用）。

只读：不写任何业务数据，仅在浏览器里注入一份本地登录态。
用法：python shoot.py [页面名...]
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import jwt
import requests
from websocket import create_connection

ROOT = r"D:\知识学习智能体"
BASE = "http://127.0.0.1:8000"
USER = "358825dd-4b7e-4bac-91f7-a32522c18b20"  # 数据最全的本地账号
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PROFILE = os.path.join(ROOT, "output", "_shots", "_profile")
OUT = os.path.join(ROOT, "output", "认知副驾半月工作汇报-2026-10-29", "assets")
BOOK = "dc2ecd47-0e7d-49ac-abac-0bfd962166e3"  # 高效能人士的七个习惯（读到 51%）

# name: (path, width, height, scale, mobile, [截图前要执行的 JS])
PAGES = {
    "chat": ("app.html", 1440, 900, 2, False, []),
    "conflict": (
        "conflicts.html",
        1440,
        900,
        2,
        False,
        ["document.querySelector('#cf-tabs button[data-state=\"accepted\"]').click()"],
    ),
    "books": ("books.html", 1440, 900, 2, False, []),
    "reader": ("reader.html?book=" + BOOK, 1440, 900, 2, False, []),
    "l5": ("l5.html", 1440, 900, 2, False, []),
    "l4": ("l4.html", 1440, 900, 2, False, []),
    "knowledge": ("knowledge.html", 1440, 900, 2, False, []),
    "mobile": ("app.html", 390, 844, 2, True, []),
    "mobile_books": ("books.html", 390, 844, 2, True, []),
}


def secret() -> str:
    for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
        s = line.strip()
        if s.startswith("JWT_SECRET="):
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("未找到 JWT_SECRET")


def make_token() -> str:
    now = int(time.time())
    payload = {
        "sub": USER,
        "typ": "access",
        "ver": 0,
        "iat": now,
        "exp": now + 7200,
        "jti": uuid4().hex,
    }
    return jwt.encode(payload, secret(), algorithm="HS256")


class Page:
    def __init__(self, ws_url: str):
        self.ws = create_connection(ws_url, timeout=60)
        self.i = 0

    def cmd(self, method: str, **params):
        self.i += 1
        self.ws.send(json.dumps({"id": self.i, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.i:
                if "error" in msg:
                    raise RuntimeError("%s: %s" % (method, msg["error"]))
                return msg.get("result", {})

    def eval(self, expr: str):
        r = self.cmd("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        return r.get("result", {}).get("value")

    def viewport(self, w: int, h: int, scale: int, mobile: bool):
        self.cmd(
            "Emulation.setDeviceMetricsOverride",
            width=w,
            height=h,
            deviceScaleFactor=scale,
            mobile=mobile,
        )

    def goto(self, url: str, wait: float = 3.0):
        self.cmd("Page.navigate", url=url)
        for _ in range(80):
            time.sleep(0.25)
            try:
                if self.eval("document.readyState") == "complete":
                    break
            except Exception:
                pass
        time.sleep(wait)

    def shot(self, path: str):
        r = self.cmd("Page.captureScreenshot", format="png", captureBeyondViewport=False)
        with open(path, "wb") as fh:
            fh.write(base64.b64decode(r["data"]))
        return path


def wait_debugger(timeout: float = 30.0) -> str:
    end = time.time() + timeout
    while time.time() < end:
        try:
            r = requests.get("http://127.0.0.1:9222/json/list", timeout=2)
            for t in r.json():
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.4)
    raise SystemExit("CDP 没有就绪")


def main() -> int:
    want = sys.argv[1:] or list(PAGES)
    tok = make_token()

    r = requests.get(BASE + "/api/v1/auth/me", headers={"Authorization": "Bearer " + tok}, timeout=10)
    print("auth/me ->", r.status_code, r.text[:100])
    if r.status_code != 200:
        print("登录态自检失败，停止")
        return 1

    if os.path.isdir(PROFILE):
        shutil.rmtree(PROFILE, ignore_errors=True)

    proc = subprocess.Popen(
        [
            EDGE,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--hide-scrollbars",
            "--remote-allow-origins=*",
            "--remote-debugging-port=9222",
            "--user-data-dir=" + PROFILE,
            "--window-size=1440,900",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        ws = wait_debugger()
        p = Page(ws)
        p.cmd("Page.enable")
        p.cmd("Runtime.enable")
        p.viewport(1440, 900, 2, False)

        p.goto(BASE + "/login.html", 1.0)
        p.eval(
            "localStorage.setItem('cc_access_token', %s);"
            "localStorage.setItem('cc_username', '111');"
            "localStorage.setItem('pwa_install_dismissed', '1');'ok'" % json.dumps(tok)
        )
        print("已注入登录态")

        for name in want:
            if name not in PAGES:
                print("跳过未知页面:", name)
                continue
            path, w, h, scale, mobile, actions = PAGES[name]
            p.viewport(w, h, scale, mobile)
            p.goto(BASE + "/" + path, 3.5)
            for js in actions:
                p.eval(js)
                time.sleep(2.0)
            out = os.path.join(OUT, name + ".png")
            p.shot(out)
            print("截好:", name, "->", os.path.basename(out))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
