# -*- coding: utf-8 -*-
"""375x812 手机视口抓图（供人工核对版面）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shoot import BASE, EDGE, PROFILE, Page, make_token, wait_debugger  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "mobile_audit")
PAGES = ["app.html", "books.html", "conflicts.html", "l4.html", "knowledge.html", "brief.html"]


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    tok = make_token()
    if os.path.isdir(PROFILE):
        shutil.rmtree(PROFILE, ignore_errors=True)
    proc = subprocess.Popen(
        [EDGE, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
         "--disable-extensions", "--remote-allow-origins=*", "--remote-debugging-port=9222",
         "--user-data-dir=" + PROFILE, "--window-size=375,812", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        p = Page(wait_debugger())
        p.cmd("Page.enable")
        p.cmd("Runtime.enable")
        p.viewport(375, 812, 2, True)
        p.goto(BASE + "/login.html", 1.0)
        p.eval("localStorage.setItem('cc_access_token', %s);"
               "localStorage.setItem('cc_username','111');"
               "localStorage.setItem('pwa_install_dismissed','1');'ok'" % json.dumps(tok))
        for path in PAGES:
            p.goto(BASE + "/" + path, 3.5)
            name = path.split("?")[0].replace(".html", "") + ".png"
            p.shot(os.path.join(OUT, name))
            print("截图", name)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
