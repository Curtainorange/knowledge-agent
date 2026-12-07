/* 认知副驾 · 共享前端逻辑：会话 / 请求 / 提示 / 顶栏
 *
 * 三个页面（login / knowledge / mine）共用这一份；页面自身只写各自的业务逻辑。
 * 注意：本文件里所有语句都显式带分号——以 `[` 或 `(` 开头的续行会被解析成
 * 对上一行结果的索引/调用（ASI 不会补分号），这类错误语法检查查不出来、只在运行时崩。
 */
window.CC = (function () {
  'use strict';

  var TOKEN_KEY = 'cc_access_token';
  var REFRESH_KEY = 'cc_refresh_token';
  var NAME_KEY = 'cc_username';

  /* 这些端点的 401 表示「你给的凭证本身不对」（密码错 / 刷新令牌无效），
     必须把原因原样报给用户；若也当成「登录过期」跳转，就会把「密码错误」
     误报成「登录过期」，用户永远看不到真正的原因。

     ⚠️ 这里必须是**白名单**而不是「/api/v1/auth/ 前缀」：
     `/api/v1/auth/me` 是**会话探针**，它的 401 恰恰就是「登录已过期」，
     必须跳转登录页。早期版本排除了整个 auth 前缀，于是令牌一过期，
     页面既不跳登录也不报错，`requireAuth` 静默返回 null、`boot()` 直接
     结束——界面渲染成一个空壳：列表空、用户名空、退出按钮没绑事件
     （用户看到的就是「记录全没了 + 账号不显示 + 退不掉」）。 */
  var NO_AUTH_REDIRECT_PATHS = [
    'api/v1/auth/login',
    'api/v1/auth/register',
    'api/v1/auth/password',
    'api/v1/auth/account',
    'api/v1/auth/refresh'
  ];

  var _topbarBound = false;
  var _refreshInFlight = null;

  function $(selector) {
    return document.querySelector(selector);
  }

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function token() {
    return localStorage.getItem(TOKEN_KEY) || '';
  }

  function refreshToken() {
    return localStorage.getItem(REFRESH_KEY) || '';
  }

  function username() {
    return localStorage.getItem(NAME_KEY) || '';
  }

  function setSession(body) {
    localStorage.setItem(TOKEN_KEY, body.access_token);
    localStorage.setItem(REFRESH_KEY, body.refresh_token || '');
    localStorage.setItem(NAME_KEY, body.username || '');
  }

  function clearSession() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(REFRESH_KEY);
    localStorage.removeItem(NAME_KEY);
  }

  function toast(message) {
    var el = $('#toast');
    if (!el) {
      return;
    }
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () {
      el.classList.remove('show');
    }, 2600);
  }

  function isLoginPage() {
    return location.pathname.indexOf('login.html') !== -1;
  }

  function goLogin(message) {
    clearSession();
    var params = [];
    if (message) {
      params.push('msg=' + encodeURIComponent(message));
    }
    // 带上回跳目标：重新登录后回到刚才那一页，而不是一律丢到知识库。
    // 在登录页自身则不带（否则会自我嵌套）。
    if (!isLoginPage()) {
      params.push('next=' + encodeURIComponent(location.pathname + location.search));
    }
    location.replace('login.html' + (params.length ? '?' + params.join('&') : ''));
  }

  /* 把错误响应转成能直接显示给人看的短句。
     后端已把 422 校验错误翻译成中文，这里再兜一层：万一拿到的是对象/数组
     （pydantic 原始格式），也只取可读的 msg，绝不整串 JSON 怼到界面上。 */
  function errorText(data, res) {
    var detail = data && data.detail;
    if (typeof detail === 'string' && detail) {
      return detail;
    }
    if (Array.isArray(detail)) {
      var msgs = [];
      for (var i = 0; i < detail.length; i++) {
        var item = detail[i] || {};
        if (item.msg || item.message) {
          msgs.push(item.msg || item.message);
        }
      }
      if (msgs.length) {
        return msgs.join('；');
      }
    }
    if (detail && typeof detail === 'object') {
      if (detail.msg) {
        return detail.msg;
      }
      if (detail.message) {
        return detail.message;
      }
    }
    return 'HTTP ' + res.status;
  }

  function rawFetch(method, path, body) {
    var headers = { 'Content-Type': 'application/json' };
    var t = token();
    if (t) {
      headers.Authorization = 'Bearer ' + t;
    }
    var options = { method: method, headers: headers };
    if (body !== undefined && body !== null) {
      options.body = JSON.stringify(body);
    }
    return fetch(path, options);
  }

  /* 用 refresh token 静默续期：成功则换掉 access token 并返回 true。
     并发的多个请求共享同一次续期，避免同时打出多个 /refresh。 */
  function tryRefresh() {
    if (_refreshInFlight) {
      return _refreshInFlight;
    }
    var rt = refreshToken();
    if (!rt) {
      return Promise.resolve(false);
    }
    _refreshInFlight = fetch('api/v1/auth/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: rt })
    }).then(function (res) {
      if (!res.ok) {
        return false;
      }
      return res.json().then(function (data) {
        if (!data || !data.access_token) {
          return false;
        }
        localStorage.setItem(TOKEN_KEY, data.access_token);
        return true;
      });
    }).catch(function () {
      return false;
    }).then(function (ok) {
      _refreshInFlight = null;
      return ok;
    });
    return _refreshInFlight;
  }

  /* options.noAuthRedirect：401 时不跳登录页，由调用方自己处置
     （登录页的探针就是这么用的——它已经站在登录页上了）。 */
  async function api(method, path, body, options) {
    options = options || {};
    var basePath = path.split('?')[0];
    var res = await rawFetch(method, path, body);

    if (res.status === 401 && NO_AUTH_REDIRECT_PATHS.indexOf(basePath) === -1) {
      // access token 过期：先静默续期，再原样重试一次。
      // 读一本书动辄一两小时，access token 只有 2 小时——不续期的话
      // 「读完书退出来」必然撞上过期，用户就会看到一整页空白。
      if (await tryRefresh()) {
        res = await rawFetch(method, path, body);
      }
      if (res.status === 401 && !options.noAuthRedirect) {
        var expired = new Error('登录已过期，请重新登录');
        expired.authRedirect = true;
        goLogin('登录已过期，请重新登录');
        throw expired;
      }
    }

    var data = {};
    try {
      data = await res.json();
    } catch (err) {
      data = {};
    }
    if (!res.ok) {
      throw new Error(errorText(data, res));
    }
    return data;
  }

  function withLoading(button, task, loadingText) {
    var original = button.textContent;
    button.disabled = true;
    button.textContent = loadingText || '处理中…';
    return Promise.resolve().then(task).finally(function () {
      button.disabled = false;
      button.textContent = original;
    });
  }

  function renderTopbar() {
    var nameEl = $('#who-name');
    if (nameEl) {
      nameEl.textContent = username();
    }
    if (_topbarBound) {
      return; // 幂等：重复调用不会把退出按钮绑多次
    }
    var logout = $('#btn-logout');
    if (logout) {
      logout.addEventListener('click', function () {
        clearSession();
        location.replace('login.html');
      });
      _topbarBound = true;
    }
  }

  function injectCommunityTab() {
    var books = document.querySelector('.nav a[data-nav="books"]');
    if (!books || books.parentNode.querySelector('[data-nav="community"]')) {
      return;
    }
    var link = document.createElement('a');
    link.href = 'community.html';
    link.setAttribute('data-nav', 'community');
    if (document.body.getAttribute('data-page') === 'community') {
      link.setAttribute('aria-current', 'page');
    }
    var icon = document.createElement('span');
    icon.className = 'tab-ico community-tab-icon';
    icon.setAttribute('aria-hidden', 'true');
    link.append(icon, '社区');
    books.after(link);
  }

  /* 桌面导航直接列出各能力，移动端用「更多」收纳次要入口。 */
  function injectMoreTab() {
    var nav = document.querySelector('.nav');
    if (!nav || document.querySelector('.nav a[data-nav="more"]')) {
      return;
    }
    var a = document.createElement('a');
    a.href = 'more.html';
    a.setAttribute('data-nav', 'more');
    a.textContent = '更多';
    nav.appendChild(a);
  }

  /* 图标随主导航选中态变色，桌面横排胶囊隐藏图标。 */
  var TAB_ICONS = {
    app: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M4 4h12a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H9l-4 3v-3H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/></svg>',
    knowledge: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M3 5h14v11H3z"/><path d="M3 8h14"/><path d="M7 8v8"/><path d="M13 8v8"/></svg>',
    books: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M4 3h5a3 3 0 0 1 3 3v11H6a2 2 0 0 1-2-2z"/><path d="M16 3h-5a3 3 0 0 0-3 3v11h6a2 2 0 0 0 2-2z"/></svg>',
    more: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><circle cx="4" cy="10" r="1.4"/><circle cx="10" cy="10" r="1.4"/><circle cx="16" cy="10" r="1.4"/></svg>'
  };

  function injectTabIcons() {
    var links = document.querySelectorAll('.nav a');
    for (var i = 0; i < links.length; i++) {
      var key = links[i].getAttribute('data-nav');
      if (!TAB_ICONS[key] || links[i].querySelector('.tab-ico')) {
        continue;
      }
      var ico = document.createElement('span');
      ico.className = 'tab-ico';
      ico.innerHTML = TAB_ICONS[key];
      links[i].insertBefore(ico, links[i].firstChild);
    }
  }

  /* 二级页（从「更多」进入的 6 个能力页）移动端顶部给返回键：底部 4 tab 里没有
     它们的位置，没有返回键用户会困在页里。返回键桌面隐藏（桌面 9 项仍平铺）。 */
  var SECONDARY_PAGES = ['mine', 'conflicts', 'brief', 'l4', 'l5', 'notify'];

  function injectBackButton() {
    var page = document.body.getAttribute('data-page');
    if (SECONDARY_PAGES.indexOf(page) === -1) {
      return;
    }
    var bar = document.querySelector('.topbar');
    if (!bar || bar.querySelector('.back-btn')) {
      return;
    }
    var a = document.createElement('a');
    a.className = 'back-btn';
    a.href = 'more.html';
    a.setAttribute('aria-label', '返回更多');
    a.textContent = '返回';
    bar.insertBefore(a, bar.firstChild);
  }

  /* 高亮当前页对应的导航项。
     手机上底部导航是 8 项的横向滚动条（375px 屏只看得到约 4 项），靠后的页面
     （冲突 / 简报 / 路径修正 / 诊断 / 通知）高亮项默认停在屏幕外——用户既看不出
     自己在哪一页，也看不出右边还有入口。所以标完 active 把它滚到滚动条正中。 */
  function highlightNav() {
    var page = document.body.getAttribute('data-page');
    var links = document.querySelectorAll('.nav a');
    var active = null;
    for (var i = 0; i < links.length; i++) {
      if (links[i].getAttribute('data-nav') === page) {
        links[i].classList.add('active');
        active = links[i];
      }
    }
    if (active) {
      centerInScroller(active.parentNode, active);
    }
  }

  /* 把元素滚到横向滚动容器正中。
     只在容器真的能横向滚动时才动 scrollLeft：桌面导航排得下（scrollWidth ==
     clientWidth），这里必须原样不动，否则会因 offsetLeft 语义差异产生横向抖动。 */
  function centerInScroller(box, el) {
    if (!box || !box.clientWidth || box.scrollWidth <= box.clientWidth + 1) {
      return;
    }
    var left = el.offsetLeft - (box.clientWidth - el.offsetWidth) / 2;
    box.scrollLeft = Math.max(0, Math.min(left, box.scrollWidth - box.clientWidth));
  }

  /* 业务页统一入口：无令牌直接跳登录；令牌失效由 api() 负责续期或跳转。
     顶栏在**校验之前**就渲染好——这样即使校验失败，用户名仍可见、
     退出按钮仍可用，不会留下一个「退不掉」的死页面。 */
  async function requireAuth() {
    renderTopbar();
    highlightNav();
    if (!token()) {
      goLogin();
      return null;
    }
    try {
      var me = await api('GET', 'api/v1/auth/me');
      localStorage.setItem(NAME_KEY, me.username);
      renderTopbar();
      startNotifyPolling();
      return me;
    } catch (err) {
      // 401 已由 api() 跳转登录页；能走到这里说明是网络/服务端异常，
      // 必须让用户看得见，不能静默留一个空壳。
      if (!(err && err.authRedirect)) {
        toast('会话校验失败：' + ((err && err.message) || err) + '（可刷新页面重试）');
      }
      return null;
    }
  }

  /* ---------- PWA：Service Worker + 安装引导 ----------
     SW 注册在根路径 /sw.js（放 /assets 下 scope 只覆盖子路径，整站不受控）。
     策略是网络优先、缓存只兜底——见 sw.js 头注释的教训说明。
     安装引导只在浏览器给出安装机会时轻提示一次：「不用了」记 localStorage
     不再打扰；注册/提示失败都不影响正常使用（file:// 或非安全上下文直接跳过）。 */
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('sw.js').catch(function () { /* 无碍使用 */ });
    });
  }

  var _installPrompt = null;

  function showInstallBar() {
    if ($('#pwa-install')) {
      return;
    }
    // 安装引导只在「进入产品前」的首页/登录页出现：登录后的工作页顶部是
    // 对话头/用户卡等真实内容，悬浮横幅一盖就把它们遮掉（移动端尤其明显）。
    var page = document.body.getAttribute('data-page');
    if (page !== 'home' && page !== 'login') {
      return;
    }
    var bar = document.createElement('div');
    bar.id = 'pwa-install';
    bar.innerHTML = '<span>把「认知副驾」装到手机桌面，随时打开</span>' +
      '<button type="button" id="pwa-install-ok">安装</button>' +
      '<button type="button" id="pwa-install-no">不用了</button>';
    document.body.appendChild(bar);
    $('#pwa-install-ok').addEventListener('click', function () {
      bar.parentNode.removeChild(bar);
      if (!_installPrompt) {
        return;
      }
      _installPrompt.prompt();
      _installPrompt.userChoice.finally(function () {
        _installPrompt = null;
      });
    });
    $('#pwa-install-no').addEventListener('click', function () {
      localStorage.setItem('pwa_install_dismissed', '1');
      bar.parentNode.removeChild(bar);
    });
  }

  window.addEventListener('beforeinstallprompt', function (e) {
    e.preventDefault(); // 不用浏览器默认安装气泡，走自己的轻提示
    _installPrompt = e;
    if (!localStorage.getItem('pwa_install_dismissed')) {
      showInstallBar();
    }
  });

  /* 手机上没有 Shift 键：placeholder 里「Enter 发送，Shift + Enter 换行」那行对触屏是纯噪音，
     还白占一行高度，而窄屏输入框只有几十像素高，多一行就把真正该看的示例挤出可见区。
     按行过滤而不是整段重写：文案以后改了不用两处同步。放共享层是因为每个页面都引 app.js。 */
  function dropModifierEnterHint() {
    if (!window.matchMedia || !window.matchMedia('(max-width:720px)').matches) {
      return;
    }
    var boxes = document.querySelectorAll('.composer textarea');
    for (var i = 0; i < boxes.length; i++) {
      var text = boxes[i].getAttribute('placeholder');
      if (!text || text.indexOf('Shift') === -1) {
        continue;
      }
      boxes[i].setAttribute('placeholder', text.split('\n').filter(function (line) {
        return line.indexOf('Shift') === -1;
      }).join('\n'));
    }
  }
  dropModifierEnterHint();
  injectCommunityTab();
  injectMoreTab();
  injectTabIcons();
  injectBackButton();

  /* 底部导航在 375 宽下装不下 9 项（总宽 632px、可视 375px），两侧用 CSS 渐隐提示
     「屏幕外还有」。但遮罩固定在容器上，滑到最右端时最后一项会一直半淡——看不清，
     等于滑过去也没用。所以按滚动位置撤掉对应一侧的遮罩。
     渐隐能否成立完全取决于这一处同步：只看 CSS 是「对的」，实际最右一项是花的。 */
  function syncNavEdges() {
    var nav = document.querySelector('.nav');
    if (!nav) {
      return;
    }
    function sync() {
      var max = nav.scrollWidth - nav.clientWidth;
      nav.classList.toggle('at-start', nav.scrollLeft <= 1);
      nav.classList.toggle('at-end', max <= 1 || nav.scrollLeft >= max - 1);
    }
    nav.addEventListener('scroll', sync, { passive: true });
    window.addEventListener('resize', sync);
    sync();
  }
  syncNavEdges();

  /* ---------- 站内弹窗：打开项目时把未读提醒弹出来 ----------
     电脑端不再弹系统通知，改成打开项目时在网页内弹一层卡片（纯前端、零系统依赖）。
     登录后拉一次 + 每 60 秒轮询 pending 推送；localStorage 记录已弹过的 job_id 去重，
     同一浏览器不重复弹。拉取失败静默——后台轮询不该打扰用户。 */
  var NOTIFY_SEEN_KEY = 'cc_notified_jobs';
  var _notifyTimer = null;

  function notifySeen() {
    try {
      return JSON.parse(localStorage.getItem(NOTIFY_SEEN_KEY) || '[]');
    } catch (err) {
      return [];
    }
  }

  function notifyMarkSeen(ids) {
    var seen = notifySeen().concat(ids);
    if (seen.length > 300) {
      seen = seen.slice(seen.length - 300);
    }
    localStorage.setItem(NOTIFY_SEEN_KEY, JSON.stringify(seen));
  }

  function notifyStack() {
    var el = document.getElementById('notify-stack');
    if (!el) {
      el = document.createElement('div');
      el.id = 'notify-stack';
      el.className = 'notify-stack';
      document.body.appendChild(el);
    }
    return el;
  }

  function showNotifyPop(item) {
    var box = document.createElement('div');
    box.className = 'notify-pop';
    var href = (item.payload && item.payload.href) || '';
    box.innerHTML =
      '<div class="notify-pop-head">' +
        '<span class="notify-pop-title">' + esc(item.title || '通知') + '</span>' +
        '<button type="button" class="notify-pop-close" aria-label="关闭">×</button>' +
      '</div>' +
      '<div class="notify-pop-body">' + esc(item.body || '') + '</div>' +
      (href ? '<button type="button" class="notify-pop-go">查看</button>' : '');
    notifyStack().appendChild(box);

    box.querySelector('.notify-pop-close').addEventListener('click', function () {
      if (box.parentNode) {
        box.parentNode.removeChild(box);
      }
    });
    var go = box.querySelector('.notify-pop-go');
    if (go) {
      go.addEventListener('click', function () { location.href = href; });
    }
  }

  async function checkNotifications() {
    if (!token() || isLoginPage()) {
      return;
    }
    if (document.body.getAttribute('data-page') === 'notify') {
      return; // 通知页自己会列出来，不再弹
    }
    var data;
    try {
      data = await api('GET', 'api/v1/push/jobs', null, { noAuthRedirect: true });
    } catch (err) {
      return; // 静默：后台轮询失败不打扰用户
    }
    var items = (data && data.items) || [];
    var seen = notifySeen();
    var fresh = [];
    for (var i = 0; i < items.length; i++) {
      if (seen.indexOf(items[i].job_id) === -1) {
        fresh.push(items[i]);
      }
    }
    if (!fresh.length) {
      return;
    }
    var show = fresh.slice(0, 3); // 一次最多弹 3 条
    var later = typeof setTimeout === 'function'
      ? setTimeout
      : function (fn) { fn(); };  // 沙箱无定时器时同步弹
    for (var j = 0; j < show.length; j++) {
      (function (item, idx) {
        later(function () { showNotifyPop(item); }, idx * 250);
      })(show[j], j);
    }
    var ids = [];
    for (var k = 0; k < fresh.length; k++) {
      ids.push(fresh[k].job_id);
    }
    notifyMarkSeen(ids);
  }

  function startNotifyPolling() {
    if (_notifyTimer) {
      return;
    }
    // 无定时器的环境（Node 沙箱、老浏览器）直接不轮询：弹窗是增强，不能因为它
    // 让整份 app.js 抛 ReferenceError——那会把登录/续期一起带崩（11-11 实测）。
    if (typeof setInterval !== 'function') {
      return;
    }
    checkNotifications();
    _notifyTimer = setInterval(checkNotifications, 60000);
  }

  // 兜底启动：agent.js / app.html 这类不调 requireAuth 的页面，只要登录了也能轮询。
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', startNotifyPolling);
  } else {
    startNotifyPolling();
  }

  /* 输入框的回车语义（全站唯一实现：登录 / 注册 / 对话 / 找书共用）
   *   'send'    回车提交
   *   'newline' Shift+Enter 换行（textarea）
   *   'ignore'  其余按键，以及中文输入法的选字回车
   * 输入法那条是重点：拼音还在候选框里按回车是「选字」，不是「发送」。
   * isComposing 覆盖 Chrome / Safari / Edge，keyCode 229 覆盖部分安卓输入法与老 WebKit；
   * 只判其中一个，另一类环境会当场发出半截拼音。
   * 写成纯函数而不是各页面各绑一次，是因为这种判定一旦分叉，测的就不是线上跑的那份。 */
  function enterIntent(event) {
    if (!event || event.key !== 'Enter') {
      return 'ignore';
    }
    if (event.isComposing || event.keyCode === 229) {
      return 'ignore';
    }
    return event.shiftKey ? 'newline' : 'send';
  }

  return {
    $: $,
    esc: esc,
    enterIntent: enterIntent,
    token: token,
    refreshToken: refreshToken,
    username: username,
    setSession: setSession,
    clearSession: clearSession,
    toast: toast,
    api: api,
    withLoading: withLoading,
    requireAuth: requireAuth,
    goLogin: goLogin,
    tryRefresh: tryRefresh,
    notifyNow: checkNotifications
  };
})();
