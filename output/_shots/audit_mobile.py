# -*- coding: utf-8 -*-
"""手机宽度(375x812)逐页体检：横向溢出 / JS 报错 / 触控目标过小 / 底部导航溢出。

只读：注入本地登录态后读 DOM，不改任何业务数据。
用法：python audit_mobile.py [页面名...]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shoot import BASE, EDGE, PROFILE, Page, make_token, wait_debugger  # noqa: E402

BOOK = "dc2ecd47-0e7d-49ac-abac-0bfd962166e3"

PAGES = [
    "login.html",
    "app.html",
    "knowledge.html",
    "books.html",
    "reader.html?book=" + BOOK,
    "mine.html",
    "conflicts.html",
    "brief.html",
    "l4.html",
    "l5.html",
    "notify.html",
    "reading_log.html",
    "index.html",
]

# 页面加载前注入：收集 JS 错误（含未捕获 Promise）
PRELUDE = r"""
window.__errs = [];
window.addEventListener('error', function(e){
  window.__errs.push('ERROR: ' + (e.message || '') + ' @ ' + (e.filename || '').split('/').pop() + ':' + (e.lineno || ''));
}, true);
window.addEventListener('unhandledrejection', function(e){
  window.__errs.push('REJECT: ' + String(e.reason).slice(0, 160));
});
(function(){
  var ce = console.error;
  console.error = function(){
    try { window.__errs.push('CONSOLE: ' + Array.prototype.slice.call(arguments).map(String).join(' ').slice(0, 160)); } catch(e){}
    ce.apply(console, arguments);
  };
})();
"""

AUDIT = r"""(function(){
  var W = innerWidth, H = innerHeight;
  var de = document.documentElement;

  function inScroller(el){
    var p = el.parentElement;
    while (p && p !== document.body) {
      var cs = getComputedStyle(p);
      if (/auto|scroll/.test(cs.overflowX) || /auto|scroll/.test(cs.overflowY)) return true;
      p = p.parentElement;
    }
    return false;
  }

  // 1) 右侧超出视口、且不在滚动容器里的元素
  var over = [];
  var all = document.querySelectorAll('body *');
  for (var i = 0; i < all.length; i++) {
    var el = all[i];
    var cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') continue;
    var r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    if (r.right > W + 2 && !inScroller(el)) {
      over.push({tag: el.tagName.toLowerCase(), cls: String(el.className || '').slice(0, 34),
                 right: Math.round(r.right), w: Math.round(r.width)});
    }
  }

  // 2) 触控目标过小(视觉尺寸 < 40x40)的可点元素
  var small = [];
  var ic = document.querySelectorAll('button, a, select, [role=button], input[type=checkbox], input[type=radio]');
  for (var j = 0; j < ic.length; j++) {
    var e2 = ic[j];
    var cs2 = getComputedStyle(e2);
    if (cs2.display === 'none' || cs2.visibility === 'hidden' || cs2.pointerEvents === 'none') continue;
    var r2 = e2.getBoundingClientRect();
    if (r2.width === 0 && r2.height === 0) continue;
    if (r2.width < 40 || r2.height < 40) {
      small.push({t: (e2.textContent || '').trim().slice(0, 12) || e2.value || e2.type || e2.tagName.toLowerCase(),
                  tag: e2.tagName.toLowerCase(), w: Math.round(r2.width), h: Math.round(r2.height)});
    }
  }

  // 3) 底部导航
  var nav = document.querySelector('.bottom-nav, nav.bottom, #bottom-nav, .tabbar, .bottom-bar');
  if (!nav) {
    var cands = Array.prototype.slice.call(document.querySelectorAll('nav,div'));
    cands = cands.filter(function(e){
      return /fixed/.test(getComputedStyle(e).position) && e.getBoundingClientRect().bottom > innerHeight - 8;
    });
    nav = cands[0] || null;
  }
  var navInfo = null;
  if (nav) {
    var nr = nav.getBoundingClientRect();
    navInfo = {
      cls: String(nav.className || '').slice(0, 30),
      scrollW: nav.scrollWidth, clientW: nav.clientWidth,
      overflow: nav.scrollWidth - nav.clientWidth,
      top: Math.round(nr.top), bottom: Math.round(nr.bottom),
      items: Array.prototype.slice.call(nav.children).map(function(c){
        var cr = c.getBoundingClientRect();
        return {t: (c.textContent || '').trim().slice(0, 8), left: Math.round(cr.left), right: Math.round(cr.right)};
      })
    };
  }

  // 4) 关键元素是否存在
  var seed = document.querySelector('#seed-text, textarea, input[type=text]');
  return JSON.stringify({
    url: location.pathname + location.search,
    innerW: W, innerH: H,
    docScrollW: de.scrollWidth,
    docOverflow: de.scrollWidth - W,
    errors: (window.__errs || []).slice(0, 6),
    overflowRight: over.slice(0, 8),
    overflowCount: over.length,
    smallTargets: small.slice(0, 10),
    smallCount: small.length,
    hasInput: !!seed,
    nav: navInfo,
    bodyBg: getComputedStyle(document.body).backgroundColor
  });
})()"""


def main() -> int:
    want = sys.argv[1:] or PAGES
    tok = make_token()

    if os.path.isdir(PROFILE):
        shutil.rmtree(PROFILE, ignore_errors=True)
    proc = subprocess.Popen(
        [EDGE, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
         "--disable-extensions", "--hide-scrollbars", "--remote-allow-origins=*",
         "--remote-debugging-port=9222", "--user-data-dir=" + PROFILE,
         "--window-size=375,812", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    rows = []
    try:
        p = Page(wait_debugger())
        p.cmd("Page.enable")
        p.cmd("Runtime.enable")
        p.cmd("Page.addScriptToEvaluateOnNewDocument", source=PRELUDE)
        p.viewport(375, 812, 2, True)

        p.goto(BASE + "/login.html", 1.0)
        p.eval("localStorage.setItem('cc_access_token', %s);"
               "localStorage.setItem('cc_username','111');"
               "localStorage.setItem('pwa_install_dismissed','1');'ok'" % json.dumps(tok))

        for path in want:
            p.cmd("Page.navigate", url=BASE + "/" + path)
            for _ in range(80):
                time.sleep(0.25)
                try:
                    if p.eval("document.readyState") == "complete":
                        break
                except Exception:
                    pass
            time.sleep(3.0)
            try:
                data = json.loads(p.eval(AUDIT))
            except Exception as exc:
                print("== %s 审计失败: %s" % (path, exc))
                continue
            rows.append(data)
            print("== %s  docOverflow=%d  overflowElems=%d  small=%d  errors=%d"
                  % (path, data["docOverflow"], data["overflowCount"], data["smallCount"], len(data["errors"])))
            if data["overflowRight"]:
                for o in data["overflowRight"][:5]:
                    print("   溢出:", o["tag"], "." + o["cls"], "right=", o["right"], "w=", o["w"])
            if data["errors"]:
                for e in data["errors"]:
                    print("   报错:", e)
            if data["nav"]:
                n = data["nav"]
                print("   导航:", n["cls"], "w=", n["clientW"], "scroll=", n["scrollW"], "溢出=", n["overflow"],
                      "top=", n["top"], "bottom=", n["bottom"])
            if data["smallCount"]:
                for s in data["smallTargets"][:5]:
                    print("   小目标:", s["tag"], repr(s["t"]), s["w"], "x", s["h"])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audit_mobile.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=2)
    print("\n明细已写入", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
