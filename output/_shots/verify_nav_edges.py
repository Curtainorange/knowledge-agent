# -*- coding: utf-8 -*-
"""验证底部导航「两侧渐隐」在滑到两端时正确撤销（375 宽）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shoot import BASE, EDGE, PROFILE, Page, make_token, wait_debugger  # noqa: E402

PROBE = r"""
new Promise(function(resolve){
  var n = document.querySelector('.nav');
  var max = n.scrollWidth - n.clientWidth;
  function snap(){
    var last = n.children[n.children.length - 1].getBoundingClientRect();
    var cs = getComputedStyle(n);
    resolve(JSON.stringify({
      cls: n.className,
      scrollLeft: Math.round(n.scrollLeft),
      max: Math.round(max),
      mask: (cs.maskImage || cs.webkitMaskImage || 'none').slice(0, 90),
      lastText: (n.children[n.children.length - 1].textContent || '').trim(),
      lastRight: Math.round(last.right),
      viewW: innerWidth
    }));
  }
  n.scrollLeft = %s;
  setTimeout(snap, 350);
})
"""


def probe(p: Page, where: str) -> dict:
    raw = p.eval(PROBE % where)
    return json.loads(raw)


def main() -> int:
    tok = make_token()
    if os.path.isdir(PROFILE):
        shutil.rmtree(PROFILE, ignore_errors=True)
    proc = subprocess.Popen(
        [EDGE, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
         "--disable-extensions", "--hide-scrollbars", "--remote-allow-origins=*",
         "--remote-debugging-port=9222", "--user-data-dir=" + PROFILE,
         "--window-size=375,812", "about:blank"],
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
        p.goto(BASE + "/conflicts.html", 3.0)

        for label, target in [("初始", "n.scrollLeft"), ("滑到最左", "0"), ("滑到最右", "max")]:
            d = probe(p, target)
            print("== %s  cls=%r  scrollLeft=%d/%d" % (label, d["cls"], d["scrollLeft"], d["max"]))
            print("   mask=%s" % d["mask"])
            print("   最后一项 %r right=%d (视口 %d)" % (d["lastText"], d["lastRight"], d["viewW"]))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
