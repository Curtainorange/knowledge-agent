# -*- coding: utf-8 -*-
"""冒烟：真实打字发一句话，等模型回卡，截图确认。"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive import Driver  # noqa: E402

OUT = r"D:\知识学习智能体\output\_shots"

d = Driver().start()
try:
    d.set_conv(None)
    d.goto("app.html", 2.5)
    print("页面:", d.eval("document.title"))

    t = time.time()
    d.type_text("#agent-input", "看看我的书架")
    print("打字耗时 %.1fs" % (time.time() - t))
    print("按钮:", d.click("#agent-send"))
    ok = d.wait_reply(timeout=180)
    print("回合结束:", ok, "耗时 %.1fs" % (time.time() - t))
    print("卡片数:", d.eval("document.querySelectorAll('#agent-log .card, #agent-log .msg').length"))
    print("尾部长相:", (d.eval("(function(){var l=document.querySelector('#agent-log');"
                              "return l.textContent.slice(-260);})()") or "").replace("\n", " / "))
    d.shot(os.path.join(OUT, "smoke_live.png"))
    print("截图已存")
finally:
    d.stop()
