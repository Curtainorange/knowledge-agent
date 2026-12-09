# -*- coding: utf-8 -*-
"""核对手机宽度下各页底部导航是否溢出（390 宽）。"""
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shoot import BASE, EDGE, PROFILE, Page, make_token, wait_debugger  # noqa: E402

PAGES = ["app.html", "books.html", "conflicts.html", "knowledge.html"]

JS = r"""(function(){
  var nav = document.querySelector('.bottom-nav, nav.bottom, #bottom-nav, .tabbar, .bottom-bar');
  if (!nav) {
    var cands = Array.prototype.slice.call(document.querySelectorAll('nav,div'));
    cands = cands.filter(function(e){ return /fixed/.test(getComputedStyle(e).position) && e.getBoundingClientRect().bottom > innerHeight - 8; });
    nav = cands[0] || null;
  }
  var docOverflow = document.documentElement.scrollWidth - window.innerWidth;
  var out = {found: !!nav, docOverflow: docOverflow};
  if (nav) {
    var r = nav.getBoundingClientRect();
    out.navClass = nav.className;
    out.navScrollW = nav.scrollWidth;
    out.navClientW = nav.clientWidth;
    out.navOverflow = nav.scrollWidth - nav.clientWidth;
    out.navTop = Math.round(r.top);
    out.navBottom = Math.round(r.bottom);
    out.items = Array.prototype.slice.call(nav.children).map(function(c){
      var cr = c.getBoundingClientRect();
      return {t: (c.textContent||'').trim().slice(0,10), left: Math.round(cr.left), right: Math.round(cr.right)};
    });
  }
  return JSON.stringify(out);
})()"""


def main():
    tok = make_token()
    if os.path.isdir(PROFILE):
        shutil.rmtree(PROFILE, ignore_errors=True)
    proc = subprocess.Popen(
        [EDGE, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
         "--remote-allow-origins=*", "--remote-debugging-port=9222",
         "--user-data-dir=" + PROFILE, "--window-size=390,844", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        p = Page(wait_debugger())
        p.cmd("Page.enable")
        p.cmd("Runtime.enable")
        p.viewport(390, 844, 2, True)
        p.goto(BASE + "/login.html", 1.0)
        p.eval("localStorage.setItem('cc_access_token', %s);"
               "localStorage.setItem('cc_username','111');"
               "localStorage.setItem('pwa_install_dismissed','1');'ok'" % json.dumps(tok))
        for path in PAGES:
            p.goto(BASE + "/" + path, 3.0)
            raw = p.eval(JS)
            data = json.loads(raw)
            print("==", path, "docOverflow=", data.get("docOverflow"))
            if data.get("found"):
                print("   nav:", data.get("navClass"), "overflow=", data.get("navOverflow"),
                      "top=", data.get("navTop"), "bottom=", data.get("navBottom"))
                for it in data.get("items", []):
                    print("    -", it["t"], it["left"], "→", it["right"])
            else:
                print("   未找到底部导航")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
