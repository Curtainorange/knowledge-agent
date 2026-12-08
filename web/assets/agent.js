/* 认知副驾 · 对话工作台（app.html）
 *
 * 分两层：
 *   window.CCA —— **纯函数**：把后端返回的卡片渲染成 HTML。不碰 DOM，可以直接在
 *                 Node 里跑（tests/js/agent_behavior.js）。之所以把渲染单独摘出来，
 *                 是因为「转义」是最容易出漏洞又最难靠肉眼发现的地方——卡片里的标题、
 *                 摘要、标签全部来自用户输入，漏一个 esc 就是一个注入口。
 *   页面装配   —— 消息流、能力快捷入口、发送。只在浏览器里执行。
 *
 * 注意：本文件所有语句都显式带分号——以 `[` 或 `(` 开头的续行会被解析成对上一行的
 * 索引 / 调用（ASI 不补分号），这类错误语法检查查不出来，只在运行时崩（同 app.js）。
 */
window.CCA = (function () {
  'use strict';

  var esc = CC.esc;  // 复用共享转义。不提供「无转义兜底」——静默不转义比报错危险得多

  function pct(value) {
    var n = Number(value);
    if (isNaN(n)) {
      return 0;
    }
    return Math.round(n * 100);
  }

  /* 软键盘遮住了多少像素 = 布局视口高 − 可视区域高。
     刻意**不减** visualViewport.offsetTop：iOS 弹键盘时常把页面整体上推一段，
     offsetTop 记的就是那段位移。再减一次会把补偿算成 0，输入框照样被键盘盖住
     （而「算成 0」看起来一切正常，是最难查的那种错）。
     只依赖两个高度还有一个好处：滚动页面时不会抖动。 */
  function keyboardGap(innerHeight, vvHeight) {
    var gap = Number(innerHeight) - Number(vvHeight);
    if (!isFinite(gap) || gap <= 0) {
      return 0;
    }
    return Math.round(gap);
  }

  function embedBadge(status) {
    if (status === 'embedded') {
      return '<span class="badge ok">已向量化</span>';
    }
    if (status === 'embed_failed') {
      return '<span class="badge warn">关键词兜底</span>';
    }
    return '<span class="badge">待向量化</span>';
  }

  /* 召回候选：包含已命中项（后端约定），这里按 excludeIds 排掉。
     只给一条结果时用户无从判断模型是真定位到了还是随手挑了一条，所以必须摆出「其他可能」。 */
  function candidatesHtml(candidates, excludeIds) {
    var excluded = excludeIds || [];
    var rest = (candidates || []).filter(function (c) {
      return excluded.indexOf(c.item_id) === -1;
    });
    if (!rest.length) {
      return '';
    }
    var rows = rest.map(function (c) {
      var channels = (c.channels || []).join(' + ');
      return '<div class="cand">' +
        '<div class="cand-main">' +
          '<div class="cand-title">' + esc(c.title) + '</div>' +
          '<div class="cand-snip">' + esc(c.snippet) + '</div>' +
        '</div>' +
        '<div class="cand-side">相关度 ' + Number(c.score || 0).toFixed(2) + '<br>' + esc(channels) + '</div>' +
      '</div>';
    }).join('');
    return '<details class="candidates"><summary>其他可能（' + rest.length + '）</summary>' + rows + '</details>';
  }

  function locatedHtml(card) {
    var items = card.items || [];
    var ids = items.map(function (i) { return i.item_id; });
    var blocks = items.map(function (item) {
      return '<div class="hit">' +
        '<div class="row"><strong>' + esc(item.title) + '</strong>' + embedBadge(item.embed_status) + '</div>' +
        '<div class="snippet">' + esc(item.snippet) + '</div>' +
        '<div class="meta">已读 ' + pct(item.read_progress) + '%</div>' +
        '<div class="card-actions"><a href="' + esc(item.href) + '">查看全文</a></div>' +
      '</div>';
    }).join('');
    var hint = card.hint ? '<div class="hintline" style="font-size:13px;color:var(--warn);margin-top:8px">' + esc(card.hint) + '</div>' : '';
    var reason = card.reason ? '<div class="meta">判定依据：' + esc(card.reason) + '</div>' : '';
    return blocks + hint + reason + candidatesHtml(card.candidates, ids);
  }

  function clarifyHtml(card) {
    var turn = Number(card.turn || 0);
    var max = Number(card.max_turns || 3);
    var bar = turn > 0 ? '<div class="meta">已追问 ' + turn + ' / ' + max + ' 轮</div>' : '';
    var reason = card.reason ? '<div class="meta">为什么问这个：' + esc(card.reason) + '</div>' : '';
    return bar + reason + candidatesHtml(card.candidates, []);
  }

  function emptyHtml(card) {
    return '<div class="notice">' + esc(card.note) +
      (card.href ? '<div class="card-actions"><a href="' + esc(card.href) + '">去录入</a></div>' : '') +
      '</div>';
  }

  function createdHtml(card) {
    var tags = (card.tags || []).map(function (tag) {
      return '<span class="badge">' + esc(tag) + '</span>';
    }).join('');
    return '<div class="created">' +
      '<div class="row"><div class="c-head">已入库：' + esc(card.title) + '</div>' + embedBadge(card.embed_status) + '</div>' +
      (tags ? '<div class="c-tags">' + tags + '</div>' : '') +
      '<div class="card-actions"><a href="' + esc(card.href) + '">打开这条</a></div>' +
      '</div>';
  }

  function noteEmptyHtml(card) {
    return '<div class="notice">' + esc(card.note) + '</div>';
  }

  /* 「已经开工、结果稍后」的占位卡。前端看到这个 kind 就去轮询会话，
     直到它被结果卡替换（后端 worker 会就地改写那条消息）。 */
  function pendingHtml(card) {
    return '<div class="pending-card">' +
      '<div class="p-head"><span class="p-dot"></span>' + esc(card.label || '正在处理') + '</div>' +
      (card.note ? '<div class="p-note">' + esc(card.note) + '</div>' : '') +
    '</div>';
  }

  /* 执行失败（重试耗尽）的兜底卡：既要说清出了事，也要给一个重试的落点，
     否则用户只能对着一条永远「正在处理」的消息干等。 */
  function failedHtml(card) {
    return '<div class="notice">' + esc(card.note) +
      (card.href ? '<div class="card-actions"><a href="' + esc(card.href) + '">去原页面重试</a></div>' : '') +
    '</div>';
  }

  /* L2 冲突卡片组。
     类名与 conflicts.html 完全共用——同一份数据在对话和原页面里长得一样，
     用户不需要在两个地方学两套说法。 */
  var CONFLICT_STATE_LABEL = { unseen: '待处理', accepted: '已采纳', ignored: '已忽略' };

  function confidenceBadge(value) {
    var pct = Math.round(Number(value || 0) * 100);
    return '<span class="badge ' + (pct >= 80 ? 'ok' : 'warn') + '">置信度 ' + pct + '%</span>';
  }

  function conflictStateBadge(value) {
    var cls = value === 'accepted' ? 'ok' : (value === 'ignored' ? 'warn' : '');
    return '<span class="badge ' + cls + '">' +
      esc(CONFLICT_STATE_LABEL[value] || value) + '</span>';
  }

  function conflictSideHtml(title, itemId, claim) {
    /* 书籍通读来源（book:<id>）没有知识条目页，标题不做成链接 */
    var isBook = typeof itemId === 'string' && itemId.indexOf('book:') === 0;
    var who = isBook
      ? '<div class="cf-who">' + esc(title) + '</div>'
      : '<div class="cf-who"><a href="knowledge.html?item=' + esc(itemId) + '">' + esc(title) + '</a></div>';
    return '<div class="cf-side">' +
      who +
      '<div>' + esc(claim || '（该条主张已不存在）') + '</div>' +
    '</div>';
  }

  function actionButton(cardKey, action, targetId, value, label) {
    return '<button class="sm" data-agent-action="' + esc(action) + '"' +
      ' data-card-key="' + esc(cardKey) + '" data-target="' + esc(targetId) + '"' +
      ' data-value="' + esc(value) + '">' + esc(label) + '</button>';
  }

  /* 卡片上的第二类按钮：点它等于替用户说一句话。

     用于「再做一件耗时的事」（生成周计划、按建议重排、再同步一次）——
     复用整条异步回合链路，不必为它单开一个动作端点。
     与 `data-agent-action` 的分界线是**耗时**：秒级改状态走 actions，要跑模型就发消息。 */
  function sendsHtml(sends) {
    return (sends || []).map(function (s) {
      return '<button class="sm" data-agent-send="' + esc(s.message) + '">' + esc(s.label) + '</button>';
    }).join('');
  }

  function actionsRow(card) {
    var sends = sendsHtml(card.sends);
    var link = card.href
      ? '<a href="' + esc(card.href) + '">在原页面查看</a>'
      : '';
    if (!sends) {
      return link ? '<div class="card-actions">' + link + '</div>' : '';
    }
    return '<div class="cf-actions">' + sends + '</div>' +
      (link ? '<div class="card-actions">' + link + '</div>' : '');
  }

  function noticeHtml(card) {
    var parts = ['<div class="notice">' +
      (card.title ? '<div class="n-title">' + esc(card.title) + '</div>' : '') +
      esc(card.note || '') + '</div>'];
    parts.push(actionsRow(card));
    return '<div class="notice-card">' + parts.join('') + '</div>';
  }

  function l4GoalHtml(card) {
    var parts = ['<div class="diag">' +
      '<div class="row"><strong>' + esc(card.description) + '</strong>' +
      '<span class="badge">学习目标</span></div>' +
      '<div class="meta">目标已记下。拆成每周要做的事，执行进度才有据可查。</div>' +
    '</div>'];
    parts.push(actionsRow(card));
    return '<div class="l4-card">' + parts.join('') + '</div>';
  }

  /* 微信读书同步结果：数字用统计块摆出来。
     同步是「一次性拉一批」的动作，用户最关心的是「拉进来多少、还剩多少」。 */
  function wereadSyncHtml(card) {
    var r = card.result || {};
    var stats = [
      { label: '有笔记的书', value: r.total_books },
      { label: '本次扫描', value: r.scanned_books },
      { label: '新增知识', value: r.created },
      { label: '已存在跳过', value: r.skipped }
    ];
    if (r.failed_books) {
      stats.push({ label: '拉取失败', value: r.failed_books });
    }
    var parts = ['<div class="stats">' + stats.map(function (s) {
      return '<div class="stat"><div class="stat-num">' + Number(s.value || 0) + '</div>' +
        '<div class="stat-label">' + esc(s.label) + '</div></div>';
    }).join('') + '</div>'];

    if (Number(r.pending_books || 0) > 0) {
      parts.push('<div class="meta">还有 ' + Number(r.pending_books) +
        ' 本没扫完（单次有上限），点下面的按钮接着扫。</div>');
    }
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    parts.push(actionsRow(card));
    return '<div class="weread-card">' + parts.join('') + '</div>';
  }

  var TASK_STATE_LABEL = { done: '已完成', pending: '待办' };

  /* 书架：每本一行，带进度与「继续读」深链。
     阅读器是独立页面——正文阅读这种深度交互不适合塞进消息流。 */
  function booksHtml(card) {
    var parts = [];
    var books = card.books || [];
    if (!books.length) {
      parts.push('<div class="notice">' + esc(card.note || '书架还是空的。') + '</div>');
    } else {
      parts.push(books.map(function (b) {
        var pct = Math.round(Number(b.read_progress || 0) * 100);
        var label = pct >= 100 ? '已读完' : (pct > 0 ? '已读 ' + pct + '%' : '未开始');
        return '<div class="book-row">' +
          '<div class="book-main">' +
            '<div class="book-title">' + esc(b.title) + '</div>' +
            '<div class="book-meta">' + esc(b.author || '佚名') +
              (b.chapter_count ? ' · ' + Number(b.chapter_count) + ' 章' : '') + '</div>' +
          '</div>' +
          '<div class="book-side">' +
            '<span class="badge' + (pct >= 100 ? ' ok' : '') + '">' + esc(label) + '</span>' +
            '<a href="' + esc(b.href) + '">' + (pct > 0 && pct < 100 ? '继续读' : '打开') + '</a>' +
          '</div>' +
        '</div>';
      }).join(''));
    }
    if (card.note && books.length) {
      parts.push('<div class="meta">' + esc(card.note) + '</div>');
    }
    parts.push(actionsRow(card));
    return '<div class="books-card">' + parts.join('') + '</div>';
  }

  function l4PlanHtml(card) {
    var parts = [];
    if (card.state !== 'ok') {
      parts.push('<div class="notice">' + esc(card.note || '这次没能生成计划，稍后再试一次。') + '</div>');
      parts.push(actionsRow(card));
      return '<div class="l4-card">' + parts.join('') + '</div>';
    }

    parts.push('<div class="plan-head"><strong>' + esc(card.goal_description) + '</strong>' +
      '<span class="badge">v' + Number(card.version || 1) + '</span></div>');

    /* 每条任务带上时长与类型，并把「为什么排在这里」放进折叠细节。
       依据是规则算出来的（周容量 / 复习点 / 剩余进度），不是模型的说辞——
       用户能看到它、也能据此反驳规则。 */
    parts.push((card.tasks || []).map(function (t) {
      var done = t.status === 'done';
      var basis = t.basis || {};
      var meta = [];
      if (t.minutes) {
        meta.push(Number(t.minutes) + ' 分钟');
      }
      meta.push(t.task_type === 'review' ? '复习' : '新学');
      var row = '<div class="task-row' + (done ? ' done' : '') + '">' +
        '<span class="task-week">第 ' + Number(t.week_index) + ' 周</span>' +
        '<span class="task-subject">' + esc(t.subject) + '</span>' +
        '<span class="meta">' + esc(meta.join(' · ')) + '</span>' +
        '<span class="badge' + (done ? ' ok' : '') + '">' +
          esc(TASK_STATE_LABEL[t.status] || t.status) + '</span>' +
      '</div>';
      if (basis.why) {
        row += '<details class="task-basis"><summary>为什么排在这里</summary>' +
          '<div class="meta">' + esc(basis.why) + '</div></details>';
      }
      return row;
    }).join(''));

    var snapshot = card.rules_snapshot || {};
    if (snapshot.weekly_minutes) {
      parts.push('<div class="meta">排期规则：每周 ' + Number(snapshot.weekly_minutes) +
        ' 分钟 · 新学占 ' + Math.round(Number(snapshot.new_ratio || 0) * 100) + '%' +
        (snapshot.review_count ? (' · 含 ' + Number(snapshot.review_count) + ' 个复习任务') : '') +
        (Number(snapshot.remaining_ratio || 1) < 0.99
          ? (' · 只排剩下没学的 ' + Math.round(Number(snapshot.remaining_ratio) * 100) + '%')
          : '') +
      '</div>');
    }

    var progress = card.progress || {};
    parts.push('<div class="meta">共 ' + Number(progress.total || 0) + ' 项，已完成 ' +
      Number(progress.done || 0) + ' 项</div>');

    if (card.rationale) {
      parts.push('<div class="cf-block"><b>为什么这样排：</b>' + esc(card.rationale) + '</div>');
    }
    parts.push(materialsHtml(card));
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    parts.push(actionsRow(card));
    return '<div class="l4-card">' + parts.join('') + '</div>';
  }

  /* 计划卡上的资料清单：拆计划时顺手联网找的来源。
     默认一条都不入库——用户勾选哪条、点「入库选中项」，才抓正文存哪条。
     已入库的只标状态，不再给勾选框（重复入库没有意义）。 */
  function materialsHtml(card) {
    var materials = card.materials || [];
    if (!materials.length) {
      return card.materials_note
        ? '<div class="meta">' + esc(card.materials_note) + '</div>'
        : '';
    }
    var rows = materials.map(function (m) {
      var href = safeHref(m.url);
      var title = href
        ? '<a href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">' + esc(m.title || m.url) + '</a>'
        : esc(m.title || m.url);
      var badge = m.site ? '<span class="badge">' + esc(m.site) + '</span>' : '';
      if (m.saved) {
        return '<div class="mat-item"><span class="badge ok">已入库</span> ' + title + badge + '</div>';
      }
      var summary = m.summary ? '<div class="meta">' + esc(m.summary) + '</div>' : '';
      return '<div class="mat-item"><label class="mat-check">' +
        '<input type="checkbox" class="mat-select" value="' + esc(m.url) + '"> ' +
        title + badge + '</label>' + summary + '</div>';
    }).join('');
    return '<div class="mat-list">' +
      '<div class="sg-refs-title">学习资料（联网检索，勾选后入库）</div>' +
      rows +
      '<div class="cf-actions">' +
      '<button class="sm" data-agent-action="research.save" data-card-key="' + esc(card.key) + '"' +
      ' data-target="" data-value="" data-mat-save="1">入库选中项</button>' +
      '</div>' +
      '</div>';
  }

  function l4DeviationHtml(card) {
    var parts = [];
    if (card.state !== 'ok') {
      parts.push('<div class="notice">' + esc(card.note || '暂时没有可展示的偏离分析。') + '</div>');
      parts.push(actionsRow(card));
      return '<div class="l4-card">' + parts.join('') + '</div>';
    }

    var analysis = card.analysis || {};
    var signals = card.signals || {};
    parts.push('<div class="diag">' +
      '<div class="row"><strong>' + esc(analysis.root_cause || '检测到偏离') + '</strong>' +
      '<span class="badge ' + (Number(analysis.confidence || 0) >= 0.6 ? 'ok' : 'warn') +
      '">置信度 ' + Math.round(Number(analysis.confidence || 0) * 100) + '%</span></div>' +
      (analysis.adjustment
        ? '<div class="cf-block"><b>建议调整：</b>' + esc(analysis.adjustment) + '</div>' : '') +
      (analysis.expected_gain
        ? '<div class="cf-block"><b>预期改善：</b>' + esc(analysis.expected_gain) + '</div>' : '') +
    '</div>');

    var reasons = signals.reasons || [];
    if (reasons.length) {
      parts.push('<div class="patterns"><div class="meta">本地统计出的偏离信号</div>' +
        reasons.map(function (r) {
          return '<div class="pattern abundant">' + esc(r) + '</div>';
        }).join('') +
      '</div>');
    }

    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }

    parts.push('<div class="cf-actions">' +
      actionButton(card.key, 'l4.adjustment.apply', card.plan_id, 'accepted', '按建议重排计划') +
      actionButton(card.key, 'l4.adjustment.keep', card.plan_id, 'kept', '保持原计划') +
    '</div>');
    if (card.href) {
      parts.push('<div class="card-actions"><a href="' + esc(card.href) + '">在原页面查看</a></div>');
    }
    return '<div class="l4-card">' + parts.join('') + '</div>';
  }

  function conflictHtml(c, cardKey) {
    var done = c.user_state !== 'unseen';
    var body = '<div class="cf-head">' +
      '<span class="cf-type">' + esc(c.conflict_type || '冲突') + '</span>' +
      '<span class="cf-pair">' + esc(c.title_a) + ' ↔ ' + esc(c.title_b) + '</span>' +
      confidenceBadge(c.confidence) + conflictStateBadge(c.user_state) +
    '</div>';
    body += '<div class="cf-claims">' +
      conflictSideHtml(c.title_a, c.item_a_id, c.claim_a) +
      '<div class="cf-vs">↔</div>' +
      conflictSideHtml(c.title_b, c.item_b_id, c.claim_b) +
    '</div>';
    if (c.detail) {
      body += '<div class="cf-block"><b>依据：</b>' + esc(c.detail) + '</div>';
    }
    if (c.suggestion) {
      body += '<div class="cf-block"><b>建议：</b>' + esc(c.suggestion) + '</div>';
    }
    body += '<div class="cf-actions">';
    if (c.user_state !== 'accepted') {
      body += actionButton(cardKey, 'l2.conflict.state', c.conflict_id, 'accepted', '采纳');
    }
    if (c.user_state !== 'ignored') {
      body += actionButton(cardKey, 'l2.conflict.state', c.conflict_id, 'ignored', '忽略');
    }
    if (done) {
      body += actionButton(cardKey, 'l2.conflict.state', c.conflict_id, 'unseen', '标回待处理');
    }
    body += '</div>';
    return '<div class="conflict' + (done ? ' done' : '') + '">' + body + '</div>';
  }

  /* 书观点 ↔ 笔记的互补对：矛盾逼你修正，印证给你确认。 */
  function echoesHtml(card) {
    var echoes = card.echoes || [];
    if (!echoes.length) {
      return '';
    }
    var rows = echoes.map(function (e) {
      return '<div class="cand"><div class="cand-main">' +
        '<div class="cand-title">' + esc(e.title_a) + ' ↔ ' + esc(e.title_b) + '</div>' +
        '<div class="cand-snip">' + esc(e.claim_a) + '</div>' +
        '<div class="cand-snip">' + esc(e.claim_b) + '</div>' +
      '</div></div>';
    }).join('');
    return '<details class="candidates"><summary>互相印证（' + echoes.length + '）</summary>' +
      rows + '</details>';
  }

  function l2ConflictsHtml(card) {
    var items = card.items || [];
    var parts = [];
    if (!items.length) {
      parts.push('<div class="notice">这次没有再发现新的矛盾。</div>');
    } else {
      parts.push(items.map(function (c) { return conflictHtml(c, card.key); }).join(''));
    }
    parts.push(echoesHtml(card));
    var summary = card.summary || {};
    if (typeof summary.scanned_items === 'number') {
      parts.push('<div class="meta">本次扫描 ' + Number(summary.scanned_items) + ' 条 · 判定 ' +
        Number(summary.pairs_judged || 0) + ' 对主张 · 新增冲突 ' +
        Number(summary.conflicts_found || 0) + ' 处</div>');
    }
    if (card.href) {
      parts.push('<div class="card-actions"><a href="' + esc(card.href) + '">在原页面查看全部冲突</a></div>');
    }
    return '<div class="l2-card">' + parts.join('') + '</div>';
  }

  /* L5 归因诊断。诊断结论是**一次性**的处置对象（采纳/不用），
     所以按钮只在状态还是 pending 时出现。 */
  var DIAGNOSIS_STATE_LABEL = { pending: '待处理', accepted: '已采纳', rejected: '已拒绝' };

  function l5DiagnosisHtml(card) {
    var parts = [];
    if (card.state === 'ok') {
      parts.push('<div class="diag">' +
        '<div class="row"><strong>' + esc(card.pattern || '诊断') + '</strong>' +
        '<span class="badge ' + (card.confidence >= 0.6 ? 'ok' : 'warn') + '">置信度 ' +
        Math.round(Number(card.confidence || 0) * 100) + '%</span>' +
        '<span class="badge">' + esc(DIAGNOSIS_STATE_LABEL[card.status] || card.status || '') + '</span></div>' +
        '<div class="d-body">' + esc(card.root_cause) + '</div>' +
        (card.suggested_action
          ? '<div class="cf-block"><b>可以做什么：</b>' + esc(card.suggested_action) + '</div>'
          : '') +
      '</div>');
      var chain = card.reasoning_chain || [];
      if (chain.length) {
        parts.push('<details class="candidates"><summary>推理链（' + chain.length + ' 步）</summary>' +
          chain.map(function (step) {
            return '<div class="cand"><div class="cand-main">' + esc(step) + '</div></div>';
          }).join('') +
        '</details>');
      }
      var metrics = card.metrics || {};
      if (typeof metrics.total_items === 'number') {
        parts.push('<div class="meta">知识库 ' + Number(metrics.total_items) + ' 条 · 读完 ' +
          Number(metrics.completed_items || 0) + ' 条 · 本周学习行为 ' +
          Number(metrics.study_events_week || 0) + ' 次 · 未处理冲突 ' +
          Number(metrics.unseen_conflicts || 0) + ' 处</div>');
      }
      if (card.status !== 'rejected') {
        parts.push('<div class="cf-actions">' +
          actionButton(card.key, 'l5.diagnosis.decide', card.diagnosis_id, 'accepted', '采纳建议') +
          actionButton(card.key, 'l5.diagnosis.decide', card.diagnosis_id, 'rejected', '不用了') +
        '</div>');
      }
    }
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    if (card.href) {
      parts.push('<div class="card-actions"><a href="' + esc(card.href) + '">在原页面查看</a></div>');
    }
    return '<div class="l5-card">' + parts.join('') + '</div>';
  }

  /* L3 认知简报：主题分布 + 结构信号 + 追问。
     类名与 brief.html 共用（.topic-row / .patterns / .question-card），
     所以同一份结果在对话里和原页面长得一样，不出现两套视觉语言。 */
  var LEVELS = ['入门', '进阶', '实战', '未分类'];

  function topicRowsHtml(topics) {
    return (topics || []).map(function (t) {
      var levels = LEVELS.filter(function (lv) {
        return (t.levels || {})[lv];
      }).map(function (lv) {
        return '<span class="badge level">' + esc(lv) + ' ' + Number(t.levels[lv]) + '</span>';
      }).join(' ');
      return '<div class="topic-row">' +
        '<div class="topic-name">' + esc(t.topic) + '</div>' +
        '<div class="topic-levels"><span class="badge ok">' + Number(t.count) + ' 篇</span> ' + levels + '</div>' +
      '</div>';
    }).join('');
  }

  function patternListHtml(patterns) {
    var rows = (patterns || []).map(function (p) {
      var kind = String(p).indexOf('完全缺失') === 0 ? 'missing' : 'abundant';
      return '<div class="pattern ' + kind + '">' + esc(p) + '</div>';
    }).join('');
    if (!rows) {
      return '';
    }
    return '<div class="patterns"><div class="meta">结构信号</div>' + rows + '</div>';
  }

  function questionCardsHtml(questions) {
    return (questions || []).map(function (q) {
      var body = '<div class="q-head">' + esc(q.question) + '</div>';
      if (q.why) {
        body += '<div class="cf-block"><b>为什么问：</b>' + esc(q.why) + '</div>';
      }
      if (q.evidence) {
        body += '<div class="cf-block"><b>数据依据：</b>' + esc(q.evidence) + '</div>';
      }
      if (q.next_step) {
        body += '<div class="cf-block"><b>可以做什么：</b>' + esc(q.next_step) + '</div>';
      }
      return '<div class="question-card">' + body + '</div>';
    }).join('');
  }

  function l3BriefHtml(card) {
    var parts = [];
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    if (card.overview) {
      parts.push('<div class="meta">' + esc(card.overview) + '</div>');
    }

    var body = topicRowsHtml(card.topics);
    if (body) {
      parts.push(body);
    }
    parts.push(patternListHtml(card.patterns));
    parts.push(questionCardsHtml(card.questions));

    var stats = card.conflicts || {};
    if (typeof stats.this_week === 'number') {
      var delta = Number(stats.delta || 0);
      var arrow = delta > 0 ? ('↑' + delta) : (delta < 0 ? ('↓' + Math.abs(delta)) : '持平');
      parts.push(
        '<div class="meta">本周新增冲突 ' + Number(stats.this_week) + ' 处（上周 ' +
        Number(stats.last_week || 0) + '，' + arrow + '）· 本次分析 ' +
        Number(card.analyzed_items || 0) + ' 条</div>'
      );
    }
    if (card.href) {
      parts.push('<div class="card-actions"><a href="' + esc(card.href) + '">在原页面查看完整简报</a></div>');
    }
    return '<div class="brief">' + parts.join('') + '</div>';
  }

  /* 通读笔记：总评 + 分章要点折叠 + 「聊聊这本书」。
     类名复用现有卡片语言（.cf-block / .meta / details.candidates / .cand），不新增视觉样式。 */
  function bookDigestHtml(card) {
    var parts = [];
    if (card.summary) {
      parts.push('<div class="cf-block"><b>总评：</b>' + esc(card.summary) + '</div>');
    }
    var chapters = (card.chapters || []).filter(function (c) { return c.gist; });
    if (chapters.length) {
      parts.push('<details class="candidates"><summary>分章要点（' + chapters.length + ' 段）</summary>' +
        chapters.map(function (c) {
          var body = '<div class="cand"><div class="cand-main">' +
            '<div class="cand-title">' + esc(c.title) + '</div>' +
            '<div class="cand-snip">' + esc(c.gist) + '</div>' +
            ((c.points || []).length
              ? '<div class="cand-snip">' + c.points.map(esc).join('；') + '</div>'
              : '') +
          '</div></div>';
          return body;
        }).join('') +
      '</details>');
    }
    var meta = [];
    if (Number(card.chunk_count || 0) > 0) {
      meta.push('读了 ' + Number(card.chunk_count) + ' 段');
    }
    if (Number(card.failed_chunks || 0) > 0) {
      meta.push(Number(card.failed_chunks) + ' 段没读成');
    }
    if (card.truncated) {
      meta.push('全书超长，只精读了前一部分');
    }
    if (meta.length) {
      parts.push('<div class="meta">' + esc(meta.join(' · ')) + '</div>');
    }
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    var actions = actionsRow(card);
    if (actions) {
      parts.push(actions);
    }
    return '<div class="l4-card">' + parts.join('') + '</div>';
  }

  /* 书籍推荐：每本一张问题卡形状的条目（书名/作者 + 与你学习的关系 + 为什么值得读）。

     这些书**不在你的知识库里**，所以顶部固定一条说明——外部推荐与「你的笔记怎么说」
     是两种依据，混在一起用户会以为系统读过这些书。 */
  function bookRecommendHtml(card) {
    var parts = [];
    if (card.overview) {
      parts.push('<div class="meta">' + esc(card.overview) + '</div>');
    }
    if ((card.items || []).some(function (i) { return i.external; })) {
      parts.push('<div class="sg-refs-title">延伸参考（非你的知识库，未入库，仅作线索）</div>');
    }
    parts.push((card.items || []).map(function (item) {
      var body = '<div class="question-card"><div class="q-head">' + esc(item.title) +
        (item.author ? ' <span class="badge">' + esc(item.author) + '</span>' : '') +
        (item.external ? ' <span class="badge">外部</span>' : '') + '</div>';
      if (item.fit) {
        body += '<div class="cf-block"><b>和你现在的关系：</b>' + esc(item.fit) + '</div>';
      }
      if (item.reason) {
        body += '<div class="cf-block"><b>为什么值得读：</b>' + esc(item.reason) + '</div>';
      }
      return body + '</div>';
    }).join(''));
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    var actions = actionsRow(card);
    if (actions) {
      parts.push(actions);
    }
    return '<div class="brief">' + parts.join('') + '</div>';
  }

  /* ---- 资料研究（联网检索，不入库）-----------------------------------------
     这张卡片只做两件事：把出处摆出来让人能点开核对，把边界写在明面上
     （这些材料没有进知识库）。少任何一件，一份搜来的书单看起来就和
     「他自己摘录的内容」一样，用户会以为系统读过。 */
  function safeHref(url) {
    var text = String(url || '');
    // 只认 http(s)：卡片内容来自搜索结果的第三方文本，别的一律不给可点的链接
    return /^https?:\/\//i.test(text) ? text : '';
  }

  function researchHtml(card) {
    var parts = [];
    if (card.title) {
      parts.push('<div class="sg-refs-title">' + esc(card.title) + '</div>');
    }
    parts.push((card.sources || []).map(function (source) {
      var href = safeHref(source.url);
      var head = href
        ? '<a href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">' + esc(source.title) + '</a>'
        : esc(source.title);
      return '<div class="cf-block">' + head +
        (source.site ? '<span class="badge">' + esc(source.site) + '</span>' : '') + '</div>';
    }).join(''));
    if ((card.local_books || []).length) {
      /* 本地离线书目里同类、且真有 epub 的几本。
         和上面的「参考来源」分两块：那边是去了解，这边是去拿，混排会让人点错。 */
      parts.push('<div class="sg-refs-title">' + esc(card.local_title || '本地书目里能直接下') + '</div>');
      parts.push(card.local_books.map(function (item) {
        var head = '<strong>' + esc('《' + String(item.title || '') + '》') + '</strong>';
        if (item.author) {
          head += '<span class="meta">' + esc(item.author) + '</span>';
        }
        var rows = ['<div class="cf-block">' + head + '</div>'];
        var res = safeHref(item.resource_url);
        if (res && item.has_epub) {
          rows.push('<div class="meta">有 epub：<a href="' + esc(res) +
            '" target="_blank" rel="noopener noreferrer">打开下载页</a></div>');
        }
        return rows.join('');
      }).join(''));
    }
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    var actions = actionsRow(card);
    if (actions) {
      parts.push(actions);
    }
    return '<div class="brief">' + parts.join('') + '</div>';
  }

  /* ---- 全网找书（book_find）-------------------------------------------------

     三种 mode 共用一套渲染：
     - resource：命中具体一本，重点是「有 epub，去哪拿」；
     - browse：只说了方向，按标签给一批候选；
     - web：本地目录没有，联网定位出来的（带出处与把握度）。

     **只有 has_epub 才给「打开下载页」**：上传白名单只认 .txt/.epub/.pdf，
     网盘里只有 mobi/azw3 时给链接等于让人白下一份、还以为阅读器坏了。 */
  function bookFindHtml(card) {
    var parts = [];
    if (card.title) {
      parts.push('<div class="sg-refs-title">' + esc(card.title) + '</div>');
    }
    if (card.summary) {
      parts.push('<div class="meta">' + esc(card.summary) + '</div>');
    }
    parts.push((card.items || []).map(function (item) {
      var rows = [];
      var head = '<strong>' + esc('《' + String(item.title || '') + '》') + '</strong>';
      if (item.author) {
        head += '<span class="meta">' + esc(item.author) + '</span>';
      }
      if (typeof item.confidence === 'number' && item.confidence > 0) {
        head += '<span class="badge">' + Math.round(item.confidence * 100) + '%</span>';
      }
      rows.push('<div class="cf-block">' + head + '</div>');
      if ((item.tags || []).length) {
        rows.push('<div class="meta">分类：' + esc(item.tags.join(' · ')) + '</div>');
      }
      if (item.why) {
        rows.push('<div class="meta">' + esc(item.why) + '</div>');
      }
      var res = safeHref(item.resource_url);
      if (res && item.has_epub) {
        rows.push('<div class="meta">有 epub：<a href="' + esc(res) +
          '" target="_blank" rel="noopener noreferrer">打开下载页</a></div>');
      } else if (res) {
        rows.push('<div class="meta">网盘只有 mobi/azw3，阅读器读不了</div>');
      }
      var href = safeHref(item.url);
      if (href) {
        rows.push('<div class="meta">出处：<a href="' + esc(href) +
          '" target="_blank" rel="noopener noreferrer">' + esc(item.site || '网页') + '</a></div>');
      }
      return rows.join('');
    }).join(''));
    if (card.note) {
      parts.push('<div class="notice">' + esc(card.note) + '</div>');
    }
    if (card.href) {
      parts.push('<div class="meta"><a href="' + esc(card.href) + '">在我的页面里看</a></div>');
    }
    var actions = actionsRow(card);
    if (actions) {
      parts.push(actions);
    }
    return '<div class="brief">' + parts.join('') + '</div>';
  }

  /* ---- 需求确认卡（B 模块）-------------------------------------------------

     一次最多两题，全部是按钮（自由文本题直接让用户在下面输入框说）。
     系统已经推断出来的东西（正在读哪本、读到哪）放在最上面一行，
     用户看着不对可以直接说——**能推断的不要问出口**，这是「最多 3 轮」的前提。 */
  function intakeHtml(card) {
    var parts = ['<div class="intake">'];
    var inf = card.inferred || {};
    var book = inf.book || {};
    if (book.title) {
      var where = book.chapter ? ('，读到' + book.chapter) : '';
      parts.push('<div class="meta">我猜你在读《' + esc(book.title) + '》' + esc(where) + '。不对就直接说。</div>');
    }
    (card.questions || []).forEach(function (q) {
      parts.push('<div class="intake-q">');
      parts.push('<div class="q-label">' + esc(q.label) + '</div>');
      if (q.hint) {
        parts.push('<div class="meta">' + esc(q.hint) + '</div>');
      }
      var opts = q.options || [];
      if (q.kind === 'single' && opts.length) {
        parts.push('<div class="cf-actions">' + opts.map(function (o) {
          return actionButton(card.key, 'intake.answer', q.slot, o.value, o.label);
        }).join('') + '</div>');
      } else {
        parts.push('<div class="meta">直接在下面输入框说就行。</div>');
      }
      parts.push('</div>');
    });
    if (card.note) {
      parts.push('<div class="meta">' + esc(card.note) + '</div>');
    }
    parts.push('</div>');
    parts.push(actionsRow(card));
    return parts.join('');
  }

  /* 依据来源标签：用户的笔记、书里原文与智能体的通读笔记必须看得出差别 */
  function basisBadge(basis) {
    if (basis === 'agent_summary') {
      return '<span class="badge">通读笔记</span>';
    }
    if (basis === 'book') {
      return '<span class="badge">书里原文</span>';
    }
    return '<span class="badge">你的笔记</span>';
  }

  function evidenceJump(e) {
    if (!e.jumpable) {
      return '';
    }
    var loc = e.locator || {};
    if (e.source === 'weread' && loc.deep_link) {
      return '<a href="' + esc(loc.deep_link) + '" target="_blank" rel="noopener">看原文</a>';
    }
    if (e.source === 'book' && loc.book_id && loc.char_start !== undefined && loc.char_start !== null) {
      return '<a href="reader.html?book=' + esc(loc.book_id) + '&char=' + esc(loc.char_start) + '">看原文</a>';
    }
    if (e.source === 'agent' && loc.book_id) {
      return '<a href="reader.html?book=' + esc(loc.book_id) + '">看这本书</a>';
    }
    if (e.item_id) {
      return '<a href="knowledge.html?item=' + esc(e.item_id) + '">看这条</a>';
    }
    return '';
  }

  /* ---- 建议卡（B 模块）----------------------------------------------------

     三层信息：建议正文（做什么 / 为什么 / 怎么验）、依据（可展开、可跳转）、
     延伸参考（外部、未入库，独立分区）。**依据与外部参考不许混排**——
     外部内容看起来像"你的知识库说的"，是这个功能最容易失信的地方。 */
  var SUGGESTION_EFFECT_LABEL = { worked: '有用了', partial: '一般', none: '没用' };

  function suggestionHtml(card) {
    var parts = ['<div class="suggestion">'];

    if (card.state === 'insufficient_evidence') {
      parts.push('<div class="notice"><div class="n-title">依据不足，先不给建议</div>' +
        esc(card.note || '') + '</div>');
      (card.hints || []).forEach(function (h) {
        parts.push('<div class="meta">· ' + esc(h) + '</div>');
      });
      parts.push('</div>');
      return parts.join('');
    }

    if (card.state === 'degraded') {
      parts.push('<div class="notice"><div class="n-title">这次没生成成功</div>' +
        esc(card.note || '再试一次？') + '</div>');
      parts.push('</div>');
      return parts.join('');
    }

    var g = card.digest || {};
    if (g.question) {
      parts.push('<div class="meta">按你确认的：「' + esc(g.question) + '」</div>');
    }

    var evidenceById = {};
    (card.evidence || []).forEach(function (e) { evidenceById[e.evidence_id] = e; });

    (card.items || []).forEach(function (it) {
      parts.push('<div class="sg-item">');
      parts.push('<div class="sg-action">' + esc(it.action) + '</div>');
      if (it.why) {
        parts.push('<div class="meta">为什么：' + esc(it.why) + '</div>');
      }
      if (it.steps && it.steps.length) {
        parts.push('<ol class="sg-steps">' + it.steps.map(function (s) {
          return '<li>' + esc(s) + '</li>';
        }).join('') + '</ol>');
      }
      if (it.how_to_verify) {
        parts.push('<div class="meta">怎么判断有用：' + esc(it.how_to_verify) + '</div>');
      }
      var refs = (it.basis_item_ids || []).map(function (id) { return evidenceById[id]; })
        .filter(function (e) { return !!e; });
      if (refs.length) {
        parts.push('<details class="sg-evidence"><summary>依据 ' + refs.length + ' 条</summary>' +
          refs.map(function (e) {
            return '<div class="ev-row">' + basisBadge(e.basis) +
              '<strong>' + esc(e.title) + '</strong>' +
              '<span>' + esc(e.quote) + '</span>' + evidenceJump(e) + '</div>';
          }).join('') + '</details>');
      }
      /* 效果回访：先问「做了吗」，再问「有用吗」。
         两步各一次点击，总成本与一步三选相同，但能分清「没试就说没用」
         和「试了没用」——后者才是收敛的硬证据。 */
      var status = it.status || '';
      var effect = it.effect || '';
      if (effect) {
        parts.push('<div class="meta">效果：' + esc(SUGGESTION_EFFECT_LABEL[effect] || effect) + '</div>');
      } else if (status === 'done') {
        parts.push('<div class="meta">试过之后效果怎么样？</div>');
        parts.push('<div class="cf-actions">' +
          actionButton(card.key, 'suggestion.effect', it.id, 'worked', '有用了') +
          actionButton(card.key, 'suggestion.effect', it.id, 'partial', '一般') +
          actionButton(card.key, 'suggestion.effect', it.id, 'none', '没用') + '</div>');
      } else {
        parts.push('<div class="cf-actions">' +
          actionButton(card.key, 'suggestion.done', it.id, '', '我去做了') +
          actionButton(card.key, 'suggestion.reject', it.id, '', '这条不对') + '</div>');
      }
      parts.push('</div>');
    });

    if (card.note) {
      parts.push('<div class="meta">' + esc(card.note) + '</div>');
    }

    var refs = card.references || [];
    if (refs.length) {
      parts.push('<div class="sg-refs">' +
        '<div class="sg-refs-title">延伸参考（非你的知识库，未入库，仅作线索）</div>' +
        refs.map(function (r) {
          return '<div class="ev-row"><span class="badge">外部</span>' +
            '<strong>' + esc(r.title || '') + '</strong>' +
            '<span>' + esc(r.reason || '') + '</span>' +
            '<span class="meta">' + esc(r.external_source || '') + '</span></div>';
        }).join('') + '</div>');
    }

    parts.push('</div>');
    parts.push(actionsRow(card));
    return parts.join('');
  }

  /* ---- 理解度探查卡（E 模块）----------------------------------------------

     四个步骤：接触史 → 判断题 → 复述 → 结论。
     复述那一步没有按钮——直接让用户在下面输入框说，卡片只做提示。
     理由：文本框提交要另开一套交互，而对话本来就有一个输入框；
     用说话的方式还能"说错了再补一句"。 */
  var LEVEL_OPTIONS = [
    { value: 'first', label: '第一次接触' },
    { value: 'once', label: '读过一遍' },
    { value: 'teach', label: '能讲给别人听' }
  ];

  function probeHtml(card) {
    var parts = ['<div class="probe">'];
    if (card.topic) {
      parts.push('<div class="meta">内容：' + esc(card.topic) + '</div>');
    }

    if (card.step === 'level') {
      parts.push('<div class="q-label">这块内容你之前接触过吗？</div>');
      parts.push('<div class="meta">先说明基础，我才知道答错是"没学"还是"没读懂"。</div>');
      parts.push('<div class="cf-actions">' + LEVEL_OPTIONS.map(function (o) {
        return actionButton(card.key, 'probe.level', o.value, '', o.label);
      }).join('') + '</div>');
    } else if (card.step === 'judge') {
      parts.push('<div class="q-label">' + esc(card.question) + '</div>');
      parts.push('<div class="cf-actions">' + (card.options || []).map(function (o) {
        return actionButton(card.key, 'probe.answer', o.key, '', o.key.toUpperCase() + '. ' + o.text);
      }).join('') + '</div>');
    } else if (card.step === 'recall') {
      parts.push('<div class="q-label">用一句话说说它是什么</div>');
      parts.push('<div class="meta">直接在下面输入框说就行——说错没关系，我看的是你抓住了哪几点。</div>');
    } else if (card.step === 'verdict') {
      var v = card.verdict || {};
      parts.push('<div class="q-label">' + esc(v.verdict_label || card.note || '记下了') + '</div>');
      if ((v.covered || []).length) {
        parts.push('<div class="meta">你说到的：</div>');
        parts.push(v.covered.map(function (p) { return '<div class="meta">· ' + esc(p) + '</div>'; }).join(''));
      }
      if ((v.missed || []).length) {
        parts.push('<div class="meta">漏掉的：</div>');
        parts.push(v.missed.map(function (p) { return '<div class="meta">· ' + esc(p) + '</div>'; }).join(''));
      }
      if (typeof v.coverage === 'number' && v.coverage > 0) {
        parts.push('<div class="meta">覆盖要点 ' + Math.round(v.coverage * 100) + '%</div>');
      }
    }

    if (card.note && card.step !== 'verdict') {
      parts.push('<div class="meta">' + esc(card.note) + '</div>');
    }
    parts.push('</div>');
    return parts.join('');
  }

  /* ---- 书籍对比（C 模块）---------------------------------------------------
     表格本身在 assets/compare.js（书架页也要用同一份），这里只补卡片独有的动作按钮。 */
  function compareHtml(card) {
    var body = window.CCACompare ? window.CCACompare.render(card) : '';
    return body + actionsRow(card);
  }

  function guideHtml(card) {
    return '<div class="guide">' +
      '<div class="g-head">' + esc(card.label) + '</div>' +
      '<div class="g-note">' + esc(card.note) + '</div>' +
      (card.href ? '<div class="card-actions"><a href="' + esc(card.href) + '">去原页面</a></div>' : '') +
      '</div>';
  }

  var RENDERERS = {
    l1_located: locatedHtml,
    l1_clarify: clarifyHtml,
    l1_empty: emptyHtml,
    l2_conflicts: l2ConflictsHtml,
    l3_brief: l3BriefHtml,
    l4_goal: l4GoalHtml,
    l4_plan: l4PlanHtml,
    l4_deviation: l4DeviationHtml,
    l5_diagnosis: l5DiagnosisHtml,
    books: booksHtml,
    book_digest: bookDigestHtml,
    book_recommend: bookRecommendHtml,
    book_find: bookFindHtml,
    research: researchHtml,
    pending: pendingHtml,
    failed: failedHtml,
    knowledge_created: createdHtml,
    note_empty: noteEmptyHtml,
    notice: noticeHtml,
    weread_sync: wereadSyncHtml,
    guide: guideHtml,
    reading_intake: intakeHtml,
    suggestion: suggestionHtml,
    comprehension_probe: probeHtml,
    book_compare: compareHtml
  };

  /* 未知 kind 一律不渲染（而不是把原始对象塞进页面）：
     后端新增卡片类型时，旧前端应该是「少一块」而不是「崩一屏」。 */
  function renderCard(card) {
    if (!card || typeof card !== 'object' || !card.kind) {
      return '';
    }
    var render = RENDERERS[card.kind];
    if (!render) {
      return '';
    }
    return render(card);
  }

  /* 历史侧栏的时间标签：从「刚刚」渐退到日期。输入是 ISO 串，容错非法值。 */
  function relTime(iso) {
    if (!iso) {
      return '';
    }
    var t = new Date(iso).getTime();
    if (isNaN(t)) {
      return '';
    }
    var diff = Date.now() - t;
    if (diff < 0) {
      diff = 0;
    }
    var minute = 60 * 1000;
    var hour = 60 * minute;
    var day = 24 * hour;
    if (diff < minute) {
      return '刚刚';
    }
    if (diff < hour) {
      return Math.floor(diff / minute) + ' 分钟前';
    }
    if (diff < day) {
      return Math.floor(diff / hour) + ' 小时前';
    }
    if (diff < 2 * day) {
      return '昨天';
    }
    var d = new Date(t);
    var mm = d.getMonth() + 1;
    var dd = d.getDate();
    return (mm < 10 ? '0' : '') + mm + '-' + (dd < 10 ? '0' : '') + dd;
  }

  /* 历史侧栏一行。标题与预览都是用户数据，一律过 esc。
     行本身可点（data-history-open），改名/删除是行内小按钮（stopPropagation 由
     事件委托层按 closest 判断先后处理）。 */
  function historyRow(item, activeId) {
    var id = String(item && item.conversation_id || '');
    var title = String(item && item.title || '').trim() || '新会话';
    var preview = String(item && item.preview || '');
    var active = activeId && id === String(activeId) ? ' active' : '';
    return '<div class="item history-item' + active + '" data-history-open data-conversation-id="' + esc(id) + '">' +
      '<div class="row">' +
      '<button type="button" class="h-title"' + (active ? ' aria-current="true"' : '') + '>' + esc(title) + '</button>' +
      '<div class="history-actions">' +
      '<button type="button" class="h-act" data-history-rename title="重命名">改名</button>' +
      '<button type="button" class="h-act" data-history-delete title="删除会话">删除</button>' +
      '</div>' +
      '</div>' +
      (preview ? '<div class="snippet">' + esc(preview) + '</div>' : '') +
      '<div class="meta">' + esc(relTime(item && item.updated_at)) + '</div>' +
      '</div>';
  }

  /* ---- 气泡里的极简排版 ----------------------------------------------------
     模型写长回答时会用 Markdown（`**加粗**`、`### 小标题`、`- 列表`、裸链接）。
     气泡是纯文本容器（内容走 textContent，靠 `white-space:pre-wrap` 保留换行），
     标记会原样露出来，一屏星号看起来像乱码。

     这里只认四种最常见的写法，其余一律当文本：
       **粗体** / 行首 ### 小标题 / 行首 - 列表 / 裸 http(s) 链接。
     不引第三方解析器（项目约定前端零外部依赖）；也不生成块级元素——
     气泡的排版依赖 pre-wrap 的换行，塞进 <ul>/<h3> 会把行距和缩进全打乱。

     **先转义、再替换**：正文里可能有模型转述的网页原文，属于第三方不可信内容。
     转义必须在任何标签拼接之前完成，否则这里就是一个注入口。
     后面插进去的 <strong>/<a> 都由这一层生成，属于白名单。 */
  function bubbleHtml(text) {
    var safe = esc(text);
    // 行首小标题：最多 4 个 #，整行加粗并去掉井号
    safe = safe.replace(/^[ \t]*#{1,4}[ \t]+(.+)$/gm, '<strong>$1</strong>');
    // 行首列表符号：- * • 统一成圆点，保留逐行结构
    safe = safe.replace(/^[ \t]*[-*•][ \t]+/gm, '• ');
    // 粗体：**x**，且不跨行——跨行会把中间整段吞进标签里
    safe = safe.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>');
    // 裸链接：只有 http(s) 才给可点的。
    // 字符类里把 & 排除、只放行 &amp;：转义后 `"` 已经变成 &quot;，
    // 若放行裸 & 会把结尾的引号实体一起吞进 href；而查询串里的 & 一律是 &amp;。
    safe = safe.replace(/(https?:\/\/(?:[^\s<>"'&）)」】，。；、*]|&amp;)+)/g, function (raw) {
      var tail = '';
      var url = raw.replace(/[.,;:!?]+$/, function (t) { tail = t; return ''; });
      var href = safeHref(url);
      if (!href) {
        return raw;
      }
      return '<a href="' + href + '" target="_blank" rel="noopener noreferrer">' +
        url + '</a>' + tail;
    });
    return safe;
  }

  return {
    renderCard: renderCard,
    candidatesHtml: candidatesHtml,
    embedBadge: embedBadge,
    pct: pct,
    relTime: relTime,
    historyRow: historyRow,
    keyboardGap: keyboardGap,
    bubbleHtml: bubbleHtml
  };
})();


(function () {
  'use strict';

  if (typeof document === 'undefined') {
    return;  // Node 里只加载上面的纯函数（tests/js/agent_behavior.js）
  }
  var log = document.getElementById('agent-log');
  if (!log) {
    return;
  }

  var CONV_KEY = 'cc_agent_conversation';
  var POLL_MS = 2500;
  var POLL_MAX = 60;   // ≈2.5 分钟；L2 扫描最慢也就这个量级，超了就停手不再轮询

  /* 消息数组是**唯一事实来源**，DOM 是它的函数。
     这样三件事共用一条路径：发一轮对话、轮询后台结果、卡片内操作后刷新——
     各写各的 append/替换逻辑，迟早会出现「DOM 说已忽略、轮询又把它变回待处理」。 */
  var state = { convId: null, messages: [], notices: [], opening: false, ready: false, sending: false, polls: 0, timer: null };

  var input = document.getElementById('agent-input');
  var sendButton = document.getElementById('agent-send');

  function draftPrefix() {
    return 'cc_agent_draft:' + encodeURIComponent(CC.username()) + ':';
  }

  function draftKey(id) {
    return draftPrefix() + (id || 'new');
  }

  function draftIds() {
    var ids = [];
    try {
      var prefix = draftPrefix();
      for (var i = 0; i < sessionStorage.length && ids.length < 50; i++) {
        var key = sessionStorage.key(i);
        if (key.indexOf(prefix) === 0) {
          var id = key.slice(prefix.length);
          if (/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id)) {
            ids.push(id);
          }
        }
      }
    } catch (err) { /* 无持久化草稿可恢复 */ }
    return ids;
  }

  function saveDraft() {
    try {
      if (input.value) {
        sessionStorage.setItem(draftKey(state.convId), input.value);
      } else {
        sessionStorage.removeItem(draftKey(state.convId));
      }
    } catch (err) { /* 存储不可用时仍可发送 */ }
  }

  function sendAttempts() {
    try {
      return JSON.parse(sessionStorage.getItem(draftKey(state.convId) + ':attempts') || '[]');
    } catch (err) {
      return [];
    }
  }

  function rememberAttempt(message, id) {
    try {
      var key = draftKey(state.convId) + ':attempts';
      var attempts = sendAttempts().filter(function (attempt) { return attempt.message !== message; });
      if (id) {
        attempts.push({ message: message, id: id });
      }
      if (attempts.length) {
        sessionStorage.setItem(key, JSON.stringify(attempts));
      } else {
        sessionStorage.removeItem(key);
      }
    } catch (err) { /* 当前页面仍可用原发送编号重试 */ }
  }

  function newSendId() {
    // getRandomValues 在局域网 HTTP 上也可用。
    return Array.from(window.crypto.getRandomValues(new Uint8Array(16)), function (n) {
      return n.toString(16).padStart(2, '0');
    }).join('');
  }

  function restoreDraft() {
    input.value = '';
    try {
      input.value = sessionStorage.getItem(draftKey(state.convId)) || '';
    } catch (err) { /* 存储不可用时从空输入开始 */ }
  }

  function updateSendButton() {
    sendButton.disabled = state.opening || state.sending || !state.ready;
  }

  function rememberConversation(id) {
    state.convId = id;
    try {
      if (id) {
        localStorage.setItem(CONV_KEY, id);
      } else {
        localStorage.removeItem(CONV_KEY);
      }
    } catch (err) { /* 隐私模式下 localStorage 可能不可用，不影响使用 */ }
  }

  function savedConversation() {
    try {
      return localStorage.getItem(CONV_KEY) || '';
    } catch (err) {
      return '';
    }
  }

  function kindOf(message) {
    if (message.role === 'user') {
      return 'user';
    }
    if (message.role === 'assistant') {
      return 'bot';
    }
    return 'sys';
  }

  /* 用「内容 + 卡片」的指纹判断一条消息是否需要重建，
     避免每轮轮询都把整屏消息重建一遍（会闪、也会丢掉展开状态）。 */
  function signature(message) {
    return kindOf(message) + '\u0000' + (message.content || '') + '\u0000' +
      JSON.stringify(message.card || null) + '\u0000' + (message.sendId || message.reopen || '');
  }

  function messageNode(message, index) {
    var card = message.card;
    var cardHtml = CCA.renderCard(card);
    var node = document.createElement('div');
    node.className = 'msg ' + kindOf(message) + (cardHtml ? ' has-card' : '');
    node.setAttribute('data-index', String(index));
    node.setAttribute('data-sig', signature(message));

    var bubble = document.createElement('div');
    bubble.className = 'bubble';
    // 走极简排版而不是 textContent：模型会在长回答里写 Markdown，
    // 直接当纯文本贴上去就是一屏 `**`。转义在 CCA.bubbleHtml 里先做了。
    bubble.innerHTML = CCA.bubbleHtml(message.content || '');
    node.appendChild(bubble);

    if (message.source === 'agent' && index === 0 && !card &&
        message.content.indexOf('我是你的认知副驾。库里还是空的：') === 0) {
      var example = document.createElement('button');
      example.type = 'button';
      example.className = 'sm';
      example.textContent = '试试记一条';
      example.setAttribute('data-agent-example', '');
      bubble.appendChild(document.createElement('br'));
      bubble.appendChild(example);
    }

    if (message.reopen) {
      var reopen = document.createElement('button');
      reopen.type = 'button';
      reopen.className = 'sm';
      reopen.textContent = '重新打开会话';
      reopen.setAttribute('data-agent-reopen', '');
      node.appendChild(reopen);
    } else if (message.retry) {
      var retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'sm';
      retry.textContent = '重试发送';
      retry.setAttribute('data-agent-send', message.retry);
      retry.setAttribute('data-agent-send-id', message.sendId);
      node.appendChild(retry);
    }

    if (cardHtml) {
      var slot = document.createElement('div');
      slot.className = 'card-slot';
      if (card && card.key) {
        slot.setAttribute('data-card-key', card.key);   // 操作回流时就地替换的锚点
      }
      slot.innerHTML = cardHtml;
      node.appendChild(slot);
    }
    return node;
  }

  function allMessages() {
    return state.messages.concat(state.notices);
  }

  var newMessage = null;
  var progress = document.getElementById('agent-progress');
  var checkButton = document.getElementById('agent-check');
  var latestButton = document.getElementById('agent-latest');
  var pollStatus = document.getElementById('agent-poll-status');

  function nearBottom() {
    return log.scrollHeight - log.scrollTop - log.clientHeight <= 48;
  }

  function saveReadingPosition() {
    if (!state.ready || !state.convId) {
      return;
    }
    try {
      var key = draftKey(state.convId) + ':reading';
      if (nearBottom()) {
        sessionStorage.removeItem(key);
        return;
      }
      var pending = [];
      state.messages.forEach(function (message, index) {
        if (message.card && message.card.kind === 'pending') {
          pending.push(index);
        }
      });
      sessionStorage.setItem(key, JSON.stringify({
        top: log.scrollTop,
        count: state.messages.length,
        pending: pending,
        unread: newMessage ? Number(newMessage.getAttribute('data-index')) : -1
      }));
    } catch (err) { /* 存储不可用时仅保留当前页面内的阅读位置 */ }
  }

  function restoreReadingPosition() {
    try {
      var saved = JSON.parse(sessionStorage.getItem(draftKey(state.convId) + ':reading'));
      if (!saved) {
        return;
      }
      var latest = saved.unread;
      saved.pending.forEach(function (index) {
        var message = state.messages[index];
        if (message && (!message.card || message.card.kind !== 'pending')) {
          latest = Math.max(latest, index);
        }
      });
      if (state.messages.length > saved.count) {
        latest = state.messages.length - 1;
      }
      newMessage = log.children[latest] || null;
      renderProgress();
      log.scrollTop = saved.top;
    } catch (err) { /* 没有可恢复的阅读位置 */ }
  }

  function renderProgress() {
    var paused = hasPending() && state.polls >= POLL_MAX && !state.pollRequest;
    var checking = !!state.pollRequest && state.manualCheck;
    checkButton.hidden = !paused && !checking;
    checkButton.disabled = checking;
    pollStatus.textContent = checking ? '正在检查进度…' : paused ? '结果尚未返回' : '';
    latestButton.hidden = !newMessage;
    if (progress.hidden !== (checkButton.hidden && latestButton.hidden)) {
      // 控件进入布局也会改变消息区的可见高度。
      var follow = nearBottom();
      progress.hidden = checkButton.hidden && latestButton.hidden;
      if (follow && !newMessage) {
        log.scrollTop = log.scrollHeight;
      }
    }
  }

  function scrollToLatest() {
    newMessage = null;
    renderProgress();
    log.scrollTop = log.scrollHeight;
  }

  function syncMessages() {
    var follow = nearBottom();
    var changed = null;
    var messages = allMessages();
    var nodes = log.children;
    for (var i = 0; i < messages.length; i++) {
      var fresh = messageNode(messages[i], i);
      var existing = nodes[i];
      if (!existing) {
        log.appendChild(fresh);
        changed = fresh;
      } else if (existing.getAttribute('data-sig') !== fresh.getAttribute('data-sig')) {
        log.replaceChild(fresh, existing);
        changed = fresh;   // pending 卡变结果卡就走这里
      }
    }
    while (log.children.length > messages.length) {
      log.removeChild(log.lastChild);
    }
    if (follow) {
      scrollToLatest();
    } else if (changed) {
      newMessage = changed;
    }
    schedulePollIfPending();
  }

  function pushNotice(text, options) {
    state.notices.push(Object.assign({ role: 'sys', content: text, card: null }, options));
    syncMessages();
  }

  function hasPending() {
    return state.messages.some(function (m) {
      return m.card && m.card.kind === 'pending';
    });
  }

  /* 有 pending 卡就轮询：后端 worker 会就地改写那条消息，这里负责把更新后的
     会话读回来。用「重读会话」而不是专门的查询端点，顺带把刷新页面恢复历史
     一起解决了——两件事本来就是同一份数据。 */
  function schedulePollIfPending() {
    if (state.timer) {
      clearTimeout(state.timer);
      state.timer = null;
    }
    renderProgress();
    if (!hasPending() || state.pollRequest || state.polls >= POLL_MAX) {
      return;
    }
    state.timer = setTimeout(poll, POLL_MS);
  }

  async function poll() {
    state.timer = null;
    var convId = state.convId;
    if (!convId || !hasPending() || state.pollRequest) {
      return;
    }
    if (state.sending || state.opening) {
      schedulePollIfPending();
      return;
    }
    var request = {};
    state.pollRequest = request;
    var lastMessage = state.messages[state.messages.length - 1];
    state.polls += 1;
    renderProgress();
    try {
      var data = await CC.api('GET', 'api/v1/agent/conversation/' + encodeURIComponent(convId));
      if (state.pollRequest !== request || state.convId !== convId) {
        return;
      }
      if (state.sending || lastMessage !== state.messages[state.messages.length - 1]) {
        return;
      }
      state.messages = data.messages || [];
      syncMessages();
    } catch (err) {
      // 网络抖动后继续查询，达到上限时保留手动入口。
    } finally {
      if (state.pollRequest === request) {
        state.pollRequest = null;
        state.manualCheck = false;
        schedulePollIfPending();
      }
    }
  }

  function checkProgress(manual) {
    if (!state.ready || state.sending || state.opening || state.pollRequest || !hasPending()) {
      return;
    }
    clearTimeout(state.timer);
    state.timer = null;
    state.polls = manual ? POLL_MAX - 1 : 0;
    state.manualCheck = manual;
    poll();
  }

  function setStatus(text) {
    var el = document.getElementById('agent-status');
    if (el) {
      el.textContent = text || '';
    }
  }

  /* 进工作台只调一次 `/start`：新会话由副驾主动开场，已有会话把历史读回来。

     两件事共用一条路径，是因为它们本来就是同一件事的两面——分开写的话，
     「恢复历史」与「插入开场」迟早会对不上（开场重复插、或历史丢卡片）。

     这里原本还有一个 `loadChips()`：拉 /agent/capabilities 渲染一排能力按钮。
     已移除——把「能做什么」摊成一排按钮，等于要用户先学会这个产品的功能分类再点下去，
     那还是「点功能」而不是对话。现在「能做什么」由副驾主动说出来。 */
  async function startConversation() {
    var saved = state.convId;
    state.opening = true;
    state.ready = false;
    updateSendButton();
    setStatus('正在打开会话…');
    state.notices = [];
    syncMessages();
    try {
      var data = await CC.api('POST', 'api/v1/agent/start', {
        conversation_id: saved || null,
        fresh: !saved && draftIds().length > 0
      });
      if (!saved) {
        // 新会话打开期间写下的内容跟随这次会话。
        try {
          sessionStorage.removeItem(draftKey(null));
        } catch (err) { /* 存储不可用 */ }
      }
      rememberConversation(data.conversation_id);
      saveDraft();
      state.ready = true;
      state.messages = data.messages || [];
      state.polls = 0;
      syncMessages();
      restoreReadingPosition();
      return data;
    } catch (err) {
      pushNotice('暂时无法打开会话，请重试。', { reopen: true });
      return null;
    } finally {
      state.opening = false;
      setStatus('');
      updateSendButton();
    }
  }

  async function send(text, retryId) {
    var draft = String(text == null ? input.value : text);
    var message = draft.trim();
    if (!message || state.sending) {
      return;
    }
    if (!state.ready) {
      return;
    }
    var attempt = sendAttempts().find(function (entry) { return entry.message === message; });
    var failed = state.notices.find(function (notice) {
      return notice.retry && notice.retry.trim() === message;
    });
    var sendId = retryId || (attempt && attempt.id) || (failed && failed.sendId) || newSendId();
    rememberAttempt(message, sendId);
    if (input.value.trim() === message) {
      input.value = '';
    }
    state.notices = state.notices.filter(function (notice) {
      return !notice.retry || notice.retry.trim() !== message;
    });
    state.sending = true;
    updateSendButton();
    // 乐观追加用户那条：不等回包，输入立刻可见（后端也会落库，下一轮轮询会以
    // 服务端版本为准覆盖它，所以这里不需要更聪明的合并逻辑）
    state.messages.push({ role: 'user', content: message, card: null });
    syncMessages();
    scrollToLatest();
    setStatus('处理中…');
    try {
      var result = await CC.api('POST', 'api/v1/agent/chat', {
        message: message,
        conversation_id: state.convId,
        send_id: sendId
      });
      if (!result.conversation_id || typeof result.reply !== 'string') {
        throw new Error('服务响应中断，原文已保留。');
      }
      rememberAttempt(message, null);
      rememberConversation(result.conversation_id);
      saveDraft();
      if (Array.isArray(result.messages)) {
        // 刷新过的页面可能已加载这轮，重试回执以服务端历史为准。
        state.messages = result.messages;
      } else {
        state.messages.push({
          role: 'assistant', content: result.reply, card: result.card, source: 'agent'
        });
      }
      state.polls = 0;
      syncMessages();
      setStatus('');
      loadHistory();  // 首条消息可能刚定下标题，且该会话升到列表顶部
    } catch (err) {
      // 失败时把乐观追加的那条撤掉，避免界面里留下一条后端并不知道的「我说的」
      state.messages.pop();
      if (!input.value) {
        input.value = draft;
        saveDraft();
      }
      var reason = err instanceof TypeError ? '网络连接中断，原文已保留。' : ((err && err.message) || err);
      pushNotice('出错了：' + reason, { retry: draft, sendId: sendId });
      setStatus('');
    } finally {
      state.sending = false;
      updateSendButton();
    }
    input.focus();
  }

  /* 卡片内操作：采纳 / 忽略 / 标回。
     不追加新消息——对已有结果的处置不是新的一轮对话。服务端返回刷新后的卡片，
     这里替换 state 里的那张再整体重绘，保证界面与数据库一致。 */
  async function runAction(button) {
    var cardKey = button.getAttribute('data-card-key');
    var action = button.getAttribute('data-agent-action');
    var target = button.getAttribute('data-target') || '';
    var value = button.getAttribute('data-value') || '';
    /* target 允许为空：有些操作本来就没有目标对象。
       之前这里要求 !target 也 return，导致对应按钮点了完全没反应。 */
    if (!cardKey || !action || !state.convId) {
      return;
    }
    /* 点完最后一个确认项会**同步等一次建议生成**（几秒）。原来的实现只把按钮置灰，
       那几秒里界面一动不动，看起来就是「点了没反应」。这里给一个明确的等待文案。 */
    var originalText = button.textContent;
    button.disabled = true;
    button.textContent = '处理中…';
    try {
      var result = await CC.api('POST', 'api/v1/agent/actions', {
        conversation_id: state.convId,
        card_key: cardKey,
        action: action,
        target_id: target,
        value: value
      });
      /* 只替换**最后一条** key 匹配的消息：确认卡的 key 恒为 intake，
         会话里会有多张（开场 + 每次追问）。全部替换会把开场那张也改成建议卡，
         历史里于是出现两份一样的卡。 */
      for (var i = state.messages.length - 1; i >= 0; i--) {
        var message = state.messages[i];
        if (message.card && message.card.key === cardKey) {
          message.card = result.card;
          break;
        }
      }
      syncMessages();
      CC.toast(result.reply || '已处理');
    } catch (err) {
      button.disabled = false;
      button.textContent = originalText;
      CC.toast('操作失败：' + ((err && err.message) || err));
    }
  }

  /* ---- 历史侧栏：找回旧对话、切换、改名、删除 ----
     列表行由 CCA.historyRow 纯函数渲染（用户数据在那层已过 esc），
     这里只负责取数、事件委托与状态切换。 */

  var HISTORY_PAGE = 50;
  var historyLoaded = 0;
  var historyRequest = 0;
  var historyTimer;
  var historyQuery = '';
  var historyRetryAppend = false;
  var historySearch = document.getElementById('history-search');
  var historyStatus = document.getElementById('history-status');
  var historyRetry = document.getElementById('history-retry');
  var historyList = document.getElementById('history-list');
  var historyMore = document.getElementById('history-more-wrap');

  async function loadHistory(append) {
    clearTimeout(historyTimer);
    var request = ++historyRequest;
    var needle = historySearch.value.trim();
    if (needle !== historyQuery) {
      historyList.replaceChildren();
      historyLoaded = 0;
      historyQuery = needle;
      append = false;
    }
    historyRetry.hidden = true;
    historyMore.hidden = true;
    historyStatus.textContent = '正在加载会话…';
    try {
      var offset = append ? historyLoaded : 0;
      var query = new URLSearchParams({ limit: HISTORY_PAGE, offset: offset, q: needle });
      draftIds().forEach(function (id) { query.append('draft_id', id); });
      var data = await CC.api('GET', 'api/v1/agent/conversations?' + query.toString());
      if (request !== historyRequest) {
        return;
      }
      var items = data.items || [];
      var html = items.map(function (item) {
        return CCA.historyRow(item, state.convId);
      }).join('');
      historyLoaded = offset + items.length;
      if (append) {
        historyList.insertAdjacentHTML('beforeend', html);
      } else {
        historyList.innerHTML = html;
      }
      historyStatus.textContent = historyLoaded ? '' : needle ? '没有匹配的会话' : '暂无历史会话';
      historyMore.hidden = historyLoaded >= Number(data.total || 0);
    } catch (err) {
      if (request === historyRequest) {
        historyStatus.textContent = '加载历史会话失败';
        historyRetryAppend = append;
        historyRetry.hidden = false;
      }
    }
  }

  /* 抽屉开关。窄屏时它是 fixed 覆盖层：
     ① 出遮罩，给「点外面关闭」一个可见落点；
     ② 锁背景滚动——不锁的话手指在抽屉上滑到底会带动下面的聊天区一起滚（滚动穿透）；
     ③ 桌面宽度下侧栏是常驻栏，不锁页面也不出遮罩，所以两个动作都只在窄屏生效。 */
  function openHistoryDrawer(open) {
    var panel = document.getElementById('history-panel');
    if (panel) {
      panel.classList.toggle('open', !!open);
    }
    var narrow = !!(window.matchMedia && window.matchMedia('(max-width:720px)').matches);
    var locked = !!open && narrow;
    var trigger = document.getElementById('btn-history');
    trigger.setAttribute('aria-expanded', String(locked));
    if (locked) {
      document.getElementById('btn-history-close').focus();
    } else if (narrow && panel && panel.contains(document.activeElement)) {
      trigger.focus();
    }
    if (document.body && document.body.classList) {
      document.body.classList.toggle('drawer-open', locked);
    }
    var backdrop = document.getElementById('history-backdrop');
    if (backdrop) {
      backdrop.hidden = !locked;
    }
  }

  function resetConversationView() {
    state.pollRequest = null;
    state.manualCheck = false;
    newMessage = null;
    state.messages = [];
    state.notices = [];
    state.polls = 0;
    if (state.timer) {
      clearTimeout(state.timer);
      state.timer = null;
    }
    syncMessages();
    setStatus('');
  }

  /* 切换会话：清场后走 startConversation() 同一条恢复路径（不新开恢复函数——
     两条恢复路径迟早会对不上）。已删除的会话在服务端会被静默换成新会话，
     所以对比回包 id 提示用户，别让他对着一段不存在的历史继续说。 */
  async function switchConversation(id) {
    if (state.sending || state.opening) {
      CC.toast('正在处理，请稍候');
      return;
    }
    if (id && id === state.convId) {
      openHistoryDrawer(false);
      return;
    }
    saveDraft();
    saveReadingPosition();
    resetConversationView();
    rememberConversation(id || null);
    restoreDraft();
    openHistoryDrawer(false);
    var data = await startConversation();
    if (data && id && data.conversation_id !== id) {
      CC.toast('该会话已不存在，已开启新会话');
    }
    loadHistory();
    document.getElementById('agent-input').focus();
  }

  async function renameConversation(id, oldTitle) {
    var title = window.prompt('会话标题', oldTitle || '');
    if (title == null) {
      return;
    }
    title = title.trim();
    if (!title) {
      CC.toast('标题不能为空');
      return;
    }
    if (title.length > 128) {
      CC.toast('标题最多 128 个字符');
      return;
    }
    try {
      await CC.api('PATCH', 'api/v1/agent/conversations/' + encodeURIComponent(id), { title: title });
      CC.toast('已重命名');
      loadHistory();
    } catch (err) {
      CC.toast('重命名失败：' + ((err && err.message) || err));
    }
  }

  async function deleteConversation(id) {
    if (state.sending || state.opening) {
      CC.toast('正在处理，请稍候');
      return;
    }
    if (!window.confirm('确定删除该会话？（含全部消息记录，不可恢复）')) {
      return;
    }
    try {
      await CC.api('DELETE', 'api/v1/agent/conversations/' + encodeURIComponent(id));
      CC.toast('已删除');
      try {
        sessionStorage.removeItem(draftKey(id));
        sessionStorage.removeItem(draftKey(id) + ':attempts');
        sessionStorage.removeItem(draftKey(id) + ':reading');
      } catch (err) { /* 存储不可用 */ }
      if (id === state.convId) {
        // 删掉的正是当前会话：落回全新会话，副驾重新开场
        resetConversationView();
        rememberConversation(null);
        restoreDraft();
        await startConversation();
      }
      loadHistory();
    } catch (err) {
      CC.toast('删除失败：' + ((err && err.message) || err));
    }
  }

  /* iOS 的软键盘不改变 layout viewport——100dvh 在键盘弹起时纹丝不动，贴在卡片底部的
     输入框就被键盘盖住（Android 会缩 layout viewport，所以在 Android 上看不出问题）。
     visualViewport 才是键盘真正改变的量：把它被顶掉的高度写成 --kb-gap，交给 CSS 扣高度。
     纯 CSS 做不到这件事——M2a 那版「flex + dvh、刻意不引 visualViewport」的前提只对
     Android 成立，这是对它的修正。 */
  function bindKeyboardInset() {
    var vv = window.visualViewport;
    var root = document.documentElement;
    if (!vv || !root || !root.style || typeof root.style.setProperty !== 'function') {
      return;
    }
    if (window.matchMedia && !window.matchMedia('(max-width:720px)').matches) {
      return;  // 桌面没有软键盘；宽屏下 .agent-wrap 也不读这个变量
    }
    var lastGap = -1;
    function sync() {
      var gap = CCA.keyboardGap(window.innerHeight, vv.height);
      if (gap === lastGap) {
        return;  // 值没变就别写：iOS 滚动时 scroll 事件很密，反复写 CSS 变量会抖
      }
      lastGap = gap;
      root.style.setProperty('--kb-gap', gap + 'px');
      // 键盘弹起后用户正在打字：把消息流带到底部，别让最后一条回复被键盘挤在看不见的地方
      var input = document.getElementById('agent-input');
      if (gap > 0 && input && document.activeElement === input && log) {
        log.scrollTop = log.scrollHeight;
      }
    }
    vv.addEventListener('resize', sync);
    vv.addEventListener('scroll', sync);
    sync();
  }

  /* placeholder 里「Shift + Enter 换行」那行的窄屏过滤由 app.js 的 dropModifierEnterHint()
     统一处理（全站共享），这里不再重复一份——两处文案迟早会分叉。 */

  function bind() {
    bindKeyboardInset();
    checkButton.addEventListener('click', function () { checkProgress(true); });
    latestButton.addEventListener('click', function () {
      var target = newMessage;
      newMessage = null;
      renderProgress();
      if (target && log.contains(target)) {
        target.scrollIntoView({ block: 'nearest' });
      } else {
        scrollToLatest();
      }
    });
    log.addEventListener('scroll', function () {
      if (newMessage && nearBottom()) {
        newMessage = null;
        renderProgress();
      }
    });
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'visible') {
        checkProgress(false);
      }
    });
    window.addEventListener('pagehide', saveReadingPosition);
    window.addEventListener('pageshow', function (event) {
      if (event.persisted) {
        checkProgress(false);
      }
    });
    // 抽屉开着时把窗口拉宽：侧栏变回常驻栏，遮罩与滚动锁必须撤掉，否则页面卡住不能滚
    var drawerMq = window.matchMedia && window.matchMedia('(max-width:720px)');
    if (drawerMq) {
      var onDrawerMq = function (event) {
        if (!event.matches) {
          openHistoryDrawer(false);
        }
      };
      if (drawerMq.addEventListener) {
        drawerMq.addEventListener('change', onDrawerMq);
      } else if (drawerMq.addListener) {
        drawerMq.addListener(onDrawerMq);  // 老 Safari
      }
    }
    var drawerBackdrop = document.getElementById('history-backdrop');
    if (drawerBackdrop) {
      drawerBackdrop.addEventListener('click', function () {
        openHistoryDrawer(false);
      });
    }
    document.getElementById('agent-send').addEventListener('click', function () {
      send(null);
    });
    input.addEventListener('input', saveDraft);
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && document.body.classList.contains('drawer-open')) {
        openHistoryDrawer(false);
        document.getElementById('btn-history').focus();
      }
    });
    input.addEventListener('keydown', function (event) {
      // 回车即发送、Shift+Enter 换行；输入法选字回车由 CC.enterIntent 挡掉（全站同一份判定）
      if (CC.enterIntent(event) === 'send') {
        event.preventDefault();
        send(null);
      }
    });
    // 事件委托：卡片会被重建（轮询、操作后重绘），逐个绑监听会失效
    log.addEventListener('click', function (event) {
      var target = event.target;
      if (!target || !target.closest) {
        return;
      }
      var button = target.closest('[data-agent-action]');
      if (button) {
        event.preventDefault();
        // 勾选入库：按钮本身不带 data-value，点击时收集本卡内勾选的 checkbox 拼成 JSON。
        // 没勾选就不发请求、直接提示——「没选就存」正是这次改动要防的事。
        if (button.getAttribute('data-agent-action') === 'research.save') {
          var cardEl = button.closest('.mat-list');
          var urls = [];
          if (cardEl) {
            cardEl.querySelectorAll('.mat-select:checked').forEach(function (cb) {
              urls.push(cb.value);
            });
          }
          if (!urls.length) {
            CC.toast('先勾选要入库的资料');
            return;
          }
          button.setAttribute('data-value', JSON.stringify(urls));
        }
        runAction(button);
        return;
      }
      if (target.closest('[data-agent-reopen]')) {
        if (!state.opening) {
          startConversation();
        }
        return;
      }
      if (target.closest('[data-agent-example]')) {
        if (!input.value) {
          input.value = '帮我记一下：';
          saveDraft();
        }
        input.focus();
        return;
      }
      // 「再做一件事」类按钮：就当用户自己说了那句话，走完整的对话回合
      var sender = target.closest('[data-agent-send]');
      if (sender) {
        event.preventDefault();
        send(sender.getAttribute('data-agent-send'), sender.getAttribute('data-agent-send-id'));
      }
    });
    document.getElementById('btn-new').addEventListener('click', function () {
      switchConversation(null);
    });
    // 历史侧栏：行会因 loadHistory 重建，必须事件委托而不是逐行绑定
    historySearch.addEventListener('input', function () {
      historyRequest += 1;
      clearTimeout(historyTimer);
      historyTimer = setTimeout(loadHistory, 220);
    });
    historyRetry.addEventListener('click', function () { loadHistory(historyRetryAppend); });
    if (historyList) {
      historyList.addEventListener('click', function (event) {
        var target = event.target;
        if (!target || !target.closest) {
          return;
        }
        var del = target.closest('[data-history-delete]');
        if (del) {
          event.preventDefault();
          var delRow = del.closest('[data-conversation-id]');
          if (delRow) {
            deleteConversation(delRow.getAttribute('data-conversation-id'));
          }
          return;
        }
        var ren = target.closest('[data-history-rename]');
        if (ren) {
          event.preventDefault();
          var renRow = ren.closest('[data-conversation-id]');
          if (renRow) {
            var titleEl = renRow.querySelector('.h-title');
            renameConversation(
              renRow.getAttribute('data-conversation-id'),
              titleEl ? titleEl.textContent : ''
            );
          }
          return;
        }
        var open = target.closest('[data-history-open]');
        if (open) {
          event.preventDefault();
          switchConversation(open.getAttribute('data-conversation-id'));
        }
      });
    }
    var btnHistory = document.getElementById('btn-history');
    if (btnHistory) {
      btnHistory.addEventListener('click', function () {
        var panel = document.getElementById('history-panel');
        if (panel) {
          var open = !panel.classList.contains('open');
          openHistoryDrawer(open);
          if (open && !historyRetry.hidden) {
            loadHistory(historyRetryAppend);
          }
        }
      });
    }
    var btnHistoryClose = document.getElementById('btn-history-close');
    if (btnHistoryClose) {
      btnHistoryClose.addEventListener('click', function () {
        openHistoryDrawer(false);
      });
    }
    var btnHistoryMore = document.getElementById('btn-history-more');
    if (btnHistoryMore) {
      btnHistoryMore.addEventListener('click', function () {
        loadHistory(true);
      });
    }
  }

  (async function boot() {
    if (!(await CC.requireAuth())) {
      return;
    }
    rememberConversation(savedConversation() || null);
    restoreDraft();
    bind();
    input.focus();
    await startConversation();
    loadHistory();
  })();
})();
