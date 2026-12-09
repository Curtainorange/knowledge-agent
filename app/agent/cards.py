"""对话入口的卡片协议：后端与前端之间唯一的呈现契约。

前端只按 `kind` 渲染，不认识任何能力细节；后端换实现、前端换样式，都不需要动对方。
所以这里集中放**所有**卡片构造与配套回复文案，`copilot`（分发）与 `turns`（异步与操作）
都从这里取——两处各写一份文案，迟早会出现「同一个结果在两条路径上说法不一样」。

几个贯穿全篇的约定：

- **卡片里不放正文以外的东西**：标题、摘要等全部来自用户数据，前端一律转义
  （`web/assets/agent.js` 是纯函数渲染，`tests/js/agent_behavior.js` 锁转义）。
- **降级不是失败**：`state="degraded"` 的卡片必须带上「还有哪部分可用」，
  配套回复也不能只说一句失败——用户会因为一句「失败」而不看其实还能用的内容。
- **可操作的卡片带 `key`**：`key` 是这条卡片在会话里的地址，操作回流时前端按它
  原地替换（见 `turns.apply_action`）。不可操作的卡片不带。
"""
from __future__ import annotations

from app.agent.l1_orchestrator import L1Result
from app.agent.l3_orchestrator import L3Brief
from app.agent.l5_orchestrator import L5Result
from app.agent.plan_rules import PLAN_REQUEST_CONTEXT
from app.agent.router import capability_spec

PENDING_KIND = "pending"
FAILED_KIND = "failed"

# 录入渠道标记（A 模块 6.1）：写在 `tags` 里，不写 `source`。
# `source` 只表达内容来源（book / weread / manual 三种枚举），渠道不是来源。
# 定义在 cards 而不是 copilot：copilot 依赖 cards，反过来会成环；
# 卡片渲染与入库都要用它，放这里两边都能取。
CHANNEL_TAG_CHAT = "对话录入"

# 需要「卡片内直接操作」的卡片类型：读取会话时它们的展示状态要按数据库刷新，
# 否则重新打开页面会看到已经处理过的冲突又变回「待处理」——卡片在说谎。
ACTIONABLE_KINDS: frozenset[str] = frozenset({"l2_conflicts", "l5_diagnosis"})


# ---- 通用 ----------------------------------------------------------------


def pending_card(*, turn_id: str, capability: str, label: str, note: str) -> dict:
    """「已经开工、结果稍后」的占位卡。`turn_id` 既是任务幂等键也是这条卡片的地址。"""
    spec = capability_spec(capability)
    return {
        "kind": PENDING_KIND,
        "key": turn_id,
        "turn_id": turn_id,
        "capability": capability,
        "label": label,
        "note": note,
        "href": spec.href if spec else "",
    }


def failed_card(*, turn_id: str, capability: str, note: str) -> dict:
    """执行失败（重试耗尽）时的兜底卡。

    必须有这张卡：否则一条卡在 `pending` 的消息会永远转圈，用户既不知道出了事，
    也没有重试的入口。
    """
    spec = capability_spec(capability)
    return {
        "kind": FAILED_KIND,
        "key": turn_id,
        "turn_id": turn_id,
        "capability": capability,
        "note": note,
        "label": spec.label if spec else capability,
        "href": spec.href if spec else "",
    }


def guide_card(capability: str) -> dict:
    """未接入对话的能力 → 一张把用户送回原页面的引导卡。

    刻意**不**复用能力自己的编排器去「顺手做一下」：那样用户以为是对话在做，
    出了问题也不知道该找哪个页面看结果。说清楚「还没接进来、先去哪儿」更诚实。
    """
    spec = capability_spec(capability)
    label = spec.label if spec else "这个能力"
    href = spec.href if spec else "index.html"
    note = (
        f"「{label}」还没接进对话，先去原页面用；接进来之后这里可以直接操作。"
        if href
        else f"「{label}」还没接进对话。"
    )
    return {
        "kind": "guide",
        "capability": capability,
        "label": label,
        "href": href,
        "note": note,
    }


def note_empty_card() -> dict:
    return {
        "kind": "note_empty",
        "title": "没看出要记什么",
        "note": "换成「记一下：正文内容 #标签」的写法再试一次。",
    }


def notice_card(*, title: str, note: str, href: str = "", sends: list[dict] | None = None) -> dict:
    """「信息不够 / 前提不满足」的通用提示卡。

    比引导卡弱一档：引导卡说的是「这功能还没接进来」，提示卡说的是
    「这件事差一个条件」——差的那句话、那个目标、那把 Key。故意不复用 `note_empty`：
    那是知识录入专用的文案形状，混用会让前端没法单独调它的样式。
    """
    return {
        "kind": "notice",
        "title": title,
        "note": note,
        "href": href,
        "sends": list(sends or []),
    }


def goal_missing_card() -> dict:
    return notice_card(
        title="还差一句目标描述",
        note="想学什么？再说具体一点，例如「帮我定一个学习目标：三个月掌握数据分析」。",
    )


def no_goal_card() -> dict:
    return notice_card(
        title="还没有学习目标",
        note="先定一个目标，再说「生成周计划」——没有目标就无从拆起。",
    )


# ---- 微信读书同步 ----------------------------------------------------------


def weread_sync_card(*, key: str, result: dict) -> dict:
    """同步结果卡。

    `pending_books > 0` 说明这次到量即停、还有书没扫完（同步服务本身有单次上限），
    卡上给一个「继续」按钮把剩下的扫完——这比让用户自己再打一遍「同步微信读书」友好，
    也让「没同步完」这件事有个明确的出口，而不是看起来像漏了数据。
    """
    spec = capability_spec("weread_sync")
    pending = int(result.get("pending_books") or 0)
    return {
        "kind": "weread_sync",
        "key": key,
        "result": dict(result),
        "note": "",
        "href": spec.href if spec else "",
        "sends": (
            [_send(f"继续同步剩下的 {pending} 本", "同步微信读书")] if pending else []
        ),
    }


def sync_reply(result: dict) -> str:
    created = int(result.get("created") or 0)
    scanned = int(result.get("scanned_books") or 0)
    skipped = int(result.get("skipped") or 0)
    parts = [f"扫了 {scanned} 本，新增 {created} 条知识"]
    if skipped:
        parts.append(f"跳过 {skipped} 条已存在的")
    failed = int(result.get("failed_books") or 0)
    if failed:
        parts.append(f"{failed} 本拉取失败（下次同步会重试）")
    pending = int(result.get("pending_books") or 0)
    if pending:
        parts.append(f"还有 {pending} 本没扫完，点按钮继续")
    elif created == 0:
        parts.append("没有新的划线与想法")
    return "，".join(parts) + "。"


def weread_not_configured_card() -> dict:
    """没配 Key 时**不能**发 pending 卡去后台试一遍：那会让用户白等一个轮询周期，
    看到「正在同步…」之后才被告知「没配 Key」。前提检查放在发卡之前。"""
    spec = capability_spec("weread_sync")
    return notice_card(
        title="还没配置微信读书的 API Key",
        note="同步需要先在微信读书官方页面获取 Key，再填到本地配置里。这一步要扫码，对话里做不了。",
        href=spec.href if spec else "books.html",
    )


# ---- 书架 ------------------------------------------------------------------


def books_card(*, key: str, books: list[dict]) -> dict:
    """书架卡。

    **上传不在这里**：上传要选本地文件，对话里做不到。卡上给一句话说清这点，
    并把用户送到书架页——这比假装「说了就能传」诚实，也省得他反复尝试。
    """
    spec = capability_spec("books")
    href = spec.href if spec else "books.html"
    return {
        "kind": "books",
        "key": key,
        "books": books,
        "note": "" if books else "书架还是空的。上传电子书要选本地文件，对话里做不了，去书架页传。",
        "href": href,
        "sends": [],
    }


def books_reply(books: list[dict]) -> str:
    if not books:
        return "书架还是空的，去书架页上传一本电子书吧。"
    reading = [b for b in books if 0.0 < float(b.get("read_progress") or 0.0) < 1.0]
    finished = [b for b in books if float(b.get("read_progress") or 0.0) >= 1.0]
    parts = [f"书架上有 {len(books)} 本书"]
    if reading:
        parts.append(f"{len(reading)} 本在读")
    if finished:
        parts.append(f"{len(finished)} 本已读完")
    return "，".join(parts) + "。"


# ---- 书籍：通读 / 讨论 / 推荐 ------------------------------------------------
#
# 通读产出的存储与用户阅读完全隔离（book_agent_readings 表），卡片只负责呈现结果；
# 「聊聊这本书」是 sends 按钮：点它等于替用户发一句话，复用整条对话链路。


def book_digest_card(*, key: str, outcome) -> dict:
    return {
        "kind": "book_digest",
        "key": key,
        "state": outcome.state,            # ok | reused | degraded
        "book_id": outcome.book_id,
        "title": outcome.title,
        "author": outcome.author,
        "summary": outcome.summary,
        "chapters": [
            {
                "index": int(c.get("index") or 0),
                "title": str(c.get("title") or ""),
                "gist": str(c.get("gist") or ""),
                "points": [str(p) for p in (c.get("points") or [])],
            }
            for c in (outcome.chapters or [])
        ],
        "chunk_count": outcome.chunk_count,
        "failed_chunks": outcome.failed_chunks,
        "truncated": bool(outcome.truncated),
        "note": outcome.note,
        "href": "",
        # 「聊聊」接着讨论，「顺手扫」把新书的观点立刻和笔记对撞——
        # 通读的价值一半在讨论、一半在冲突，两个出口都给到
        "sends": (
            [
                _send(f"聊聊《{outcome.title}》", f"聊聊《{outcome.title}》这本书"),
                _send("顺手扫一遍冲突", "扫描知识冲突"),
            ]
            if outcome.state in ("ok", "reused")
            else []
        ),
    }


def digest_reply(outcome) -> str:
    if outcome.state == "reused":
        return f"《{outcome.title}》之前已经通读过，笔记直接给你用。"
    if outcome.state == "degraded":
        return outcome.note or f"《{outcome.title}》这次没读成，稍后再试一次。"
    return f"《{outcome.title}》读完了，{outcome.chunk_count} 段笔记都在卡里，想聊就说「聊聊这本书」。"


def book_recommend_card(*, key: str, result) -> dict:
    """书籍推荐卡。

    每条都标 `external`：推荐的书**不在用户知识库里**，它和「你的笔记怎么说」
    是两种不同的依据。不标出来的话，用户会以为这些书是自己库里的内容，
    甚至以为系统读过——这正是"外部推荐必须明确标注"要防的事。
    """
    return {
        "kind": "book_recommend",
        "key": key,
        "state": result.state,             # ok | empty | degraded
        "overview": result.overview,
        "items": [
            {
                "title": item.title,
                "author": item.author,
                "fit": item.fit,
                "reason": item.reason,
                "basis": "external",
                "external": True,
                "unverified": True,
                "external_source": "模型推荐（未入库，建议自行判断）",
            }
            for item in result.items
        ],
        "note": result.note,
        "href": "",
        "sends": [_send("换一批", "再推荐几本书")] if result.state == "ok" else [],
    }


def recommend_reply(result) -> str:
    if result.state == "ok":
        return f"挑了 {len(result.items)} 本，都和你现在的学习对得上。"
    return result.note or "这次没能给出推荐，稍后再试一次。"


# ---- 资料研究（联网检索，不入库）--------------------------------------------
#
# 这张卡片的全部意义在于**把「这是外部资料」和「这是你的知识」分开**：
# 来源带链接、可点开核对；卡片末尾明写没进知识库。
# 少了这两样，一份搜来的书单看起来和他自己摘录的内容一模一样，
# 用户会误以为系统读过、也会误以为冲突检测会把它们算进去。


def research_card(*, key: str, result, local_books=None, question: str = "") -> dict:
    sources = [
        {
            "title": (item.get("title") or item.get("url") or "")[:200],
            "url": item.get("url") or "",
            "site": (item.get("site") or "")[:60],
            "summary": str(item.get("summary") or item.get("snippet") or "")[:300],
        }
        for item in (result.sources or [])
        if item.get("url")
    ]
    sends = []
    topic = (getattr(result, "topic", "") or "").strip()[:256]
    if result.state in ("ok", "no_search") and topic:
        lines = [f"请为「{topic}」制定周学习计划，当前只需要排期。"]
        titles = [source["title"][:160] for source in sources if source["title"]][:6]
        if titles:
            lines.append("请使用这次已找到的资料：" + "、".join(titles))
        request = question.strip()
        if len(request) > 2200:
            request = f"{request[:1100]}…{request[-1100:]}"
        if request:
            lines.append(f"{PLAN_REQUEST_CONTEXT}{request}")
        label = "把这些材料排成周计划" if titles else "按这个主题排周计划"
        sends.append(_send(label, "\n".join(lines)))

    # 联网给的是「去哪了解」，本地离线书目给的是「去哪拿」。两者落点不同，
    # 所以分两块放，不合并成一份列表——混在一起用户分不清哪条能直接下。
    # 只取 epub 能读的那几本：网盘里只有 mobi/azw3 的条目给链接等于让人白下一份。
    local = [
        _resource_item(entry)
        for entry in (local_books or [])
        if getattr(entry, "has_epub", False)
    ][:5]

    return {
        "kind": "research",
        "key": key,
        "state": result.state,          # ok | no_search | search_failed | failed
        "title": "参考来源" if sources else "",
        "sources": sources,
        "local_books": local,
        "local_title": "本地书目里这几本能直接下" if local else "",
        "queries": list(result.queries or [])[:5],
        "tool_calls": result.tool_calls,
        # 这句必须留在卡上：它是「外部资料 ≠ 你的知识」的唯一提示，
        # 只写在正文里会被一段长建议盖过去。
        "note": result.note or "这些材料没有进你的知识库",
        "sends": sends,
    }



def research_reply(result) -> str:
    """回复正文由模型写，这里只负责**在降级时把话说在前面**。

    搜不到却照样给一段自信的建议，是这类功能最容易犯的错：用户没法从文字本身
    分辨「查过」和「凭记忆」。前缀不解释原因（原因在卡片上），只说清这次的性质。
    """
    body = (result.text or "").strip()
    if result.state == "search_failed":
        return "这次没搜到可用的外部资料，下面是凭已有知识说的，别当核实过的结论。\n\n" + body
    if result.state == "no_search":
        return "这次没有联网检索。\n\n" + body
    return body


# ---- 全网找书（book_find）---------------------------------------------------
#
# 三种视图共用一个 `kind`，靠 `mode` 区分：
# - `resource`：命中具体一本，重点是「有 epub，去哪拿」；
# - `browse`：用户只说了方向（「找本心理学的书」），按标签给一批候选；
# - `web`：本地目录没有，联网定位出来的候选（带出处与把握度）。
#
# 为什么不拆三个 kind：前端渲染的是同一种形状（一串书 + 一条说明），
# 拆开只会让 `agent.js` 里出现三段几乎一样的代码。

BOOK_FIND_ROWS = 8


def _resource_item(entry) -> dict:
    return {
        "title": entry.title,
        "author": entry.author,
        "tags": list(entry.categories),
        "resource_url": entry.link,
        "has_epub": entry.has_epub,
    }


def _found_item(book) -> dict:
    return {
        "title": book.title,
        "author": book.author,
        "why": book.why,
        "confidence": round(float(book.confidence or 0), 2),
        "url": book.url,
        "site": book.site,
        "tags": list(book.resource_tags),
        "resource_url": book.resource_url,
        "has_epub": book.has_epub,
    }


def _book_find_shell(*, key: str, mode: str, items: list[dict], **extra) -> dict:
    card = {
        "kind": "book_find",
        "key": key,
        "mode": mode,
        "href": "mine.html",
        "items": items,
        "note": "",
        "title": "",
    }
    card.update(extra)
    return card


def book_resource_card(*, key: str, entries, query: str) -> dict:
    """本地目录命中：重点是格式与链接。"""
    return _book_find_shell(
        key=key,
        mode="resource",
        items=[_resource_item(e) for e in entries[:3]],
        title=f"《{query}》",
        note="链接指向网盘分享页，选 epub 那一份下载。",
    )


def book_resource_reply(entries, query: str) -> str:
    """命中时的回复。**只有真的能进阅读器才说「可以读」**。

    上传白名单只认 .txt/.epub/.pdf；网盘里只有 mobi/azw3 时说「可以读」，
    用户会下一份打不开的文件，然后以为阅读器坏了。
    """
    top = entries[0]
    if top.has_epub:
        return f"《{top.title}》有 epub，点卡片上的「打开下载页」去拿。"
    return f"《{top.title}》找到了，但网盘只有 mobi/azw3，阅读器读不了这两种格式。"


def book_browse_card(*, key: str, entries, tags: list[str]) -> dict:
    label = "、".join(tags[:3])
    return _book_find_shell(
        key=key,
        mode="browse",
        items=[_resource_item(e) for e in entries[:BOOK_FIND_ROWS]],
        title=f"按「{label}」挑了几本",
        note="书目里的分类是粗标签，不代表内容一定对路；点链接自己翻一下目录再下。",
    )


def book_browse_reply(entries, tags: list[str]) -> str:
    label = "、".join(tags[:3])
    return f"按「{label}」挑了 {len(entries)} 本，看看有没有你要的。"


def book_find_card(*, key: str, result) -> dict:
    """联网定位的候选。与 l1 的找书不同：这里顺带给出「去哪拿」。"""
    items = [_found_item(b) for b in (result.books or [])]
    return _book_find_shell(
        key=key,
        mode="web",
        items=items,
        title="可能是什么书" if items else "",
        summary=result.summary or "",
        question=result.question or "",
        searched=result.searched,
        queries=list(result.queries or [])[:5],
        note=result.note or "候选只用于定位书名，没有进你的知识库。",
    )


def book_find_reply(result) -> str:
    if result.state == "found" and result.books:
        titles = "、".join(f"《{b.title}》" for b in result.books[:3])
        return f"找到 {len(result.books)} 个可能：{titles}"
    if result.state == "clarify":
        return result.question or "再多给我一点细节？"
    return result.note or "这次没找到，换个说法再试一次。"


# ---- L4 目标 / 计划 / 偏离 --------------------------------------------------
#
# L4 的卡片上有一类**特殊按钮**：`sends`——点它等于替用户发一句话。
# 用于「再做一件事」这类动作（生成周计划、重新同步），复用整条异步回合链路，
# 不需要为它单开一个动作端点；而真正改状态的快操作仍走 `/agent/actions`。
# 两类按钮的分界线是**耗时**：秒级以内改状态 → actions；要跑模型 → sends。


def _send(label: str, message: str) -> dict:
    return {"label": label, "message": message}


def l4_goal_card(*, goal_id: str, description: str, note: str = "") -> dict:
    spec = capability_spec("l4_goal")
    return {
        "kind": "l4_goal",
        "goal_id": goal_id,
        "description": description,
        "note": note,
        "href": spec.href if spec else "",
        "sends": [_send("生成周计划", "生成周计划")] if goal_id else [],
    }


def l4_plan_card(
    *, key: str, state: str, goal_description: str = "", plan_id: str = "",
    version: int = 0, rationale: str = "", tasks: list[dict] | None = None,
    progress: dict | None = None, note: str = "",
    rules_snapshot: dict | None = None,
    materials: list[dict] | None = None, materials_note: str = "",
) -> dict:
    spec = capability_spec("l4_plan")
    return {
        "kind": "l4_plan",
        "key": key,
        "state": state,                 # ok | degraded | no_goal
        "goal_description": goal_description,
        "plan_id": plan_id,
        "version": version,
        "rationale": rationale,
        "tasks": [
            {
                "task_id": t.get("task_id", ""),
                "week_index": int(t.get("week_index") or 0),
                "subject": str(t.get("subject") or ""),
                "status": str(t.get("status") or "pending"),
                # F 模块：时长 / 类型 / 依据。卡片上也给出来，
                # 用户不必跳去计划页才看得到"为什么排这一条"。
                "focus": str(t.get("focus") or ""),
                "minutes": int(t.get("minutes") or 0),
                "task_type": str(t.get("task_type") or "new"),
                "basis": dict(t.get("basis") or {}),
            }
            for t in (tasks or [])
        ],
        "progress": dict(progress or {}),
        # 本次排期用的规则参数：周容量 / 新复比 / 复习周 / 剩余进度
        "rules_snapshot": dict(rules_snapshot or {}),
        "note": note,
        # 主动收集的学习资料：联网搜来的外部来源，**默认不入库**，用户勾选后才存。
        # `saved` 由 research.save 动作翻成 True；摘要只用于帮助勾选，正文入库时才抓。
        "materials": [
            {
                "url": str(m.get("url") or ""),
                "title": str(m.get("title") or "")[:200],
                "site": str(m.get("site") or "")[:60],
                "summary": str(m.get("summary") or "")[:200],
                "saved": bool(m.get("saved")),
            }
            for m in (materials or [])
            if m.get("url")
        ],
        "materials_note": materials_note,
        "href": spec.href if spec else "",
        "sends": [_send("重新生成周计划", "重新生成周计划")] if state == "ok" else [],
    }


def l4_deviation_card(
    *, key: str, state: str, plan_id: str = "", signals: dict | None = None,
    analysis: dict | None = None, note: str = "",
) -> dict:
    """偏离卡。

    `state=ok` 才给两个按钮：快速那个只记录偏好（不调模型），
    慢的那个走异步重排。分开放是因为它们一个秒回、一个要十几秒，
    混成一个按钮会让「点一下等十秒」变成常态。
    """
    spec = capability_spec("l4_deviation")
    return {
        "kind": "l4_deviation",
        "key": key,
        "state": state,                 # ok | no_plan | no_deviation | degraded
        "plan_id": plan_id,
        "signals": dict(signals or {}),
        "analysis": dict(analysis or {}),
        "note": note,
        "href": spec.href if spec else "",
    }


def goal_reply(description: str) -> str:
    return f"目标已记下：{description}。说一句「生成周计划」就能拆成每周要做的事。"


def plan_reply(state: str, *, tasks: list[dict], progress: dict, note: str = "") -> str:
    if state != "ok":
        return note or "这次没能生成计划，稍后再试一次。"
    total = int(progress.get("total") or len(tasks) or 0)
    return f"拆好了：{total} 周任务（已完成 {int(progress.get('done') or 0)} 项）"


def deviation_reply(state: str, *, reasons: list[str], analysis: dict, note: str = "") -> str:
    if state == "no_plan":
        return note or "还没有学习计划，先定一个目标并生成计划。"
    if state == "no_deviation":
        return note or "计划执行正常，暂时没什么要调整的。"
    if state != "ok":
        return note or "检测没能完成，稍后再试一次。"
    headline = analysis.get("adjustment") or analysis.get("root_cause") or ""
    prefix = f"发现 {len(reasons)} 个偏离信号"
    return f"{prefix}：{headline}" if headline else prefix


# ---- L1 认知挖掘 -----------------------------------------------------------


def _candidates_payload(result: L1Result) -> list[dict]:
    """召回候选原样带出（含已命中项）。

    沿用 L1 端点的既有约定：这是「本次召回的完整视图」，由调用方自行排除已命中的 id。
    只给一条结果时用户无从判断模型是真定位到了、还是随手挑了一条，所以候选必须带出来。
    """
    return [
        {
            "item_id": c.item_id,
            "title": c.title,
            "snippet": c.snippet,
            "score": c.score,
            "channels": list(c.channels),
        }
        for c in result.candidates
    ]


def l1_located_card(result: L1Result) -> dict:
    return {
        "kind": "l1_located",
        "items": [
            {
                "item_id": item.item_id,
                "title": item.title,
                "snippet": item.snippet,
                "read_progress": round(float(item.read_progress or 0.0), 4),
                "embed_status": item.embed_status,
                "href": f"knowledge.html?item={item.item_id}",
            }
            for item in result.located_items
        ],
        "candidates": _candidates_payload(result),
        "hint": result.read_hint,
        "reason": result.reason,
    }


def l1_clarify_card(result: L1Result) -> dict:
    return {
        "kind": "l1_clarify",
        "question": result.question,
        "candidates": _candidates_payload(result),
        "turn": result.turn,
        "max_turns": result.max_turns,
        "reason": result.reason,
    }


def l1_empty_card() -> dict:
    return {
        "kind": "l1_empty",
        "title": "知识库还是空的",
        "note": "先录入几条知识再来挖掘——没有素材就没法按线索找回。",
        "href": "knowledge.html",
    }


def located_reply(result: L1Result) -> str:
    """命中后的那一句回复。标题列出来，细节交给卡片。"""
    if not result.located_items:
        return "没能定位到具体条目，换个说法再试试？"
    titles = "、".join(item.title for item in result.located_items[:3])
    reply = f"找到 {len(result.located_items)} 条：{titles}"
    if result.read_hint:
        reply = f"{reply}。{result.read_hint}"
    return reply


# ---- L2 冲突检测 -----------------------------------------------------------


def l2_conflicts_card(*, key: str, items: list[dict], summary: dict) -> dict:
    """冲突卡组。

    `items[].user_state` 是**会变的**：读取会话时由 `turns` 按数据库刷新。
    前端据此决定每张冲突卡上还能点哪些按钮（已处理的就只剩「标回待处理」）。
    """
    spec = capability_spec("l2")
    return {
        "kind": "l2_conflicts",
        "key": key,
        "items": items,
        "summary": summary,
        # 书观点 ↔ 笔记的互补对（快照，只随本次扫描结果变化）
        "echoes": [dict(e) for e in (summary.get("echoes") or [])],
        "href": spec.href if spec else "",
    }


def scan_reply(summary: dict) -> str:
    """扫描后的那一句回复。数字全部来自本地统计，模型不参与。"""
    found = int(summary.get("conflicts_found") or 0)
    scanned = int(summary.get("scanned_items") or 0)
    judged = int(summary.get("pairs_judged") or 0)
    parts = [f"扫了 {scanned} 条、判了 {judged} 对主张"]
    books = int(summary.get("book_readings_used") or 0)
    if books:
        parts.append(f"含 {books} 本书通读笔记的观点")
    if found:
        parts.append(f"发现 {found} 处矛盾")
    else:
        echoes = summary.get("echoes") or []
        if echoes:
            parts.append(f"没有新的矛盾，但有 {len(echoes)} 处书与笔记互相印证")
        else:
            parts.append("没有发现新的矛盾")
    suppressed = int(summary.get("conflicts_suppressed") or 0)
    if suppressed:
        parts.append(f"另有 {suppressed} 处因你反复忽略的同类冲突被收敛")
    failures = int(summary.get("extraction_failures") or 0)
    if failures:
        parts.append(f"{failures} 条条目主张提取失败，下次扫描会自动重试")
    return "，".join(parts) + "。"


# ---- 需求确认与建议（B 模块）----------------------------------------------


def reading_intake_card(
    *, key: str, round: int, inferred: dict, questions: list[dict],
    digest_payload: dict | None = None, note: str = "",
) -> dict:
    """需求确认卡：一次最多两题，全部可点选。

    `inferred` 是系统已经知道的（正在读哪本、读到哪），用户只需要确认或改——
    **能推断的不要问出口**。这是「最多 3 轮确认」能做到的前提：5 个确认项里，
    有 2 项是"我猜的，你确认下"，真正要用户打字/点选的只有 3 项。

    卡上没有「跳过」按钮：点它只是把同一批问题再问一遍（槽位没被填，`missing`
    不变），既没帮用户跳过什么，也没推进流程。用户想跳过时直接说话更省事。
    """
    return {
        "kind": "reading_intake",
        "key": key,
        "round": int(round),
        "inferred": dict(inferred or {}),
        "digest": dict(digest_payload or {}),
        "questions": [
            {
                "id": str(q.get("id") or ""),
                "slot": str(q.get("slot") or ""),
                "label": str(q.get("label") or ""),
                "hint": str(q.get("hint") or ""),
                "kind": str(q.get("kind") or "single"),
                "options": [
                    {
                        "value": str(o.get("value") or ""),
                        "label": str(o.get("label") or ""),
                        "hint": str(o.get("hint") or ""),
                    }
                    for o in (q.get("options") or [])
                ],
                "allow_other": bool(q.get("allow_other", True)),
                "skippable": bool(q.get("skippable", True)),
            }
            for q in (questions or [])
        ],
        "note": note,
    }


def suggestion_card(
    *, key: str, state: str, digest_payload: dict, items: list[dict],
    evidence: list[dict], references: list[dict] | None = None,
    confidence: float = 0.0, note: str = "",
) -> dict:
    """建议卡。

    `items[].basis_item_ids` 必须能在 `evidence[]` 里找到——这是 B 模块的硬规则，
    校验发生在 `grounding.verify_citations`，卡片只负责把结果呈现出来。

    `references[]` 是**外部推荐**：与 `items[]` 平级、严格隔离，永不参与引用校验。
    前端必须分组渲染（外部来源不能看起来像"你的知识库说的"）。
    """
    spec = capability_spec("suggestion")
    return {
        "kind": "suggestion",
        "key": key,
        "state": state,  # ok | insufficient_evidence | degraded | unconfirmed
        "digest": dict(digest_payload or {}),
        "items": [
            {
                "id": str(it.get("id") or ""),
                "action": str(it.get("action") or ""),
                "why": str(it.get("why") or ""),
                "steps": [str(s) for s in (it.get("steps") or [])][:4],
                "how_to_verify": str(it.get("how_to_verify") or ""),
                "basis_item_ids": [str(b) for b in (it.get("basis_item_ids") or [])],
                "confidence": float(it.get("confidence") or 0.0),
                # 效果回访（B 模块闭环）：`status` 表示「我去做了」，
                # `effect` 是试过之后的效果。两者分开存——「做了但没用」和
                # 「没做直接说没用」是两回事，混成一个字段就再也分不开。
                "status": str(it.get("status") or ""),   # "" | done
                "effect": str(it.get("effect") or ""),   # "" | worked | partial | none
            }
            for it in (items or [])
        ],
        "evidence": [dict(e) for e in (evidence or [])],
        # 外部推荐：固定标识，前端独立分区
        "references": [
            {
                "title": str(r.get("title") or ""),
                "author": str(r.get("author") or ""),
                "reason": str(r.get("reason") or ""),
                "external": True,
                "unverified": True,
                "external_source": str(r.get("external_source") or "模型推荐"),
            }
            for r in (references or [])
        ],
        "confidence": round(float(confidence or 0.0), 3),
        "note": note,
        "href": spec.href if spec else "",
        # 「这条不对」走快操作：记偏好并收敛同类建议，不追问原因。
        # 每条建议还有「我去做了 / 效果如何」两组按钮，由前端按 item.status /
        # item.effect 逐条渲染——它们**必须带 item id**，而这张卡片的 actions
        # 是卡级描述（不带 item），所以不在这里穷举。
        "actions": [
            {"action": "suggestion.reject", "label": "这条不对", "target_id": "", "value": ""}
        ] if state == "ok" else [],
    }


def insufficient_evidence_card(*, key: str, reason: str, hints: list[str] | None = None) -> dict:
    """依据不足：**不出建议**，给三条可走的路。

    这不是失败态，是"没有依据就不说话"的正常结果。做成失败卡会让用户以为功能坏了，
    于是反复重试——而他真正该做的是补内容或换个问法。
    """
    return {
        "kind": "suggestion",
        "key": key,
        "state": "insufficient_evidence",
        "digest": {},
        "items": [],
        "evidence": [],
        "references": [],
        "confidence": 0.0,
        "note": reason,
        "hints": [str(h) for h in (hints or [])],
        "href": "",
        "actions": [],
    }


# ---- 理解度探查（E 模块）---------------------------------------------------


def comprehension_probe_card(
    *, key: str, probe_id: str, step: str, topic: str = "",
    question: str = "", options: list[dict] | None = None,
    verdict: dict | None = None, note: str = "",
) -> dict:
    """理解度探查卡。`step` 决定这一屏问什么：

    - `level`：先问接触史（三个按钮）。不先问这个，就没法解释"答错是因为不会还是因为没学"。
    - `judge`：判断题（三个选项按钮）。
    - `recall`：复述（**靠用户直接说话**，卡片只做提示——文本框提交要另开一套交互，
      复用对话输入框更自然，也让"说错了再补一句"成为可能）。
    - `verdict`：结论 + 依据（覆盖了哪几条、漏了哪几条）。
    """
    verdict_value = str((verdict or {}).get("verdict") or "")
    # 结论卡要给下一步：否则用户看到"读的时候漏了关键内容"之后无事可做，
    # 只能说一句"诊断我的学习状态"——那本该是一个按钮。
    # guide（先读，别诊断）不给按钮：点了也只会被告知"先读"。
    sends = []
    if step == "verdict" and verdict_value and verdict_value != "guide":
        sends = [_send("继续诊断", "诊断我的学习状态")]

    return {
        "kind": "comprehension_probe",
        "key": key,
        "probe_id": probe_id,
        "step": step,
        "topic": str(topic or ""),
        "question": str(question or ""),
        "options": [
            {
                "key": str(o.get("key") or ""),
                "text": str(o.get("text") or ""),
                "why": str(o.get("why") or ""),
                # 结论页要展示"你选的对不对"，判断题页不能泄露答案
                **({"correct": bool(o.get("correct"))} if step == "verdict" else {}),
            }
            for o in (options or [])
        ],
        "verdict": dict(verdict or {}),
        "note": str(note or ""),
        "sends": sends,
    }


# ---- 书籍对比（C 模块）-----------------------------------------------------


def book_compare_card(
    *, key: str, state: str, book_a: dict | None = None, book_b: dict | None = None,
    overview: str = "", rows: list[dict] | None = None,
    only_a: list[dict] | None = None, only_b: list[dict] | None = None,
    note: str = "",
) -> dict:
    """两本书的逐主题对比。

    三块信息分开摆：

    1. `rows`：对齐上的主题——两边怎么说、差异在哪（对比的主体）
    2. `only_a` / `only_b`：只有一本讲到的主题
    3. `note`：状态说明（没通读 / 没有共同主题 / 用的缓存）

    第 2 块不是凑数：**"这本讲了、那本没讲"本身就是结论**，
    而且它把这次比较的边界摊开了——用户能看出对比覆盖了哪些、漏了哪些。
    """
    return {
        "kind": "book_compare",
        "key": key,
        "state": state,  # ok | cached | not_read | no_overlap | degraded | not_found
        "book_a": dict(book_a or {}),
        "book_b": dict(book_b or {}),
        "overview": str(overview or ""),
        "rows": [
            {
                "topic": str(r.get("topic") or ""),
                "relation": str(r.get("relation") or ""),
                "a_says": str(r.get("a_says") or ""),
                "b_says": str(r.get("b_says") or ""),
                "difference": str(r.get("difference") or ""),
                "a_index": int(r.get("a_index") or -1),
                "b_index": int(r.get("b_index") or -1),
                # 全文偏移（-1 = 跳不了，前端不渲染链接）
                "a_char": int(r.get("a_char") or -1),
                "b_char": int(r.get("b_char") or -1),
            }
            for r in (rows or [])
        ],
        "only_a": [str(x.get("title") or "") for x in (only_a or [])][:6],
        "only_b": [str(x.get("title") or "") for x in (only_b or [])][:6],
        "note": str(note or ""),
        "href": "books.html",
        "sends": [_send("重新对比", "重新对比这两本书")] if state in ("ok", "cached") else [],
    }


# ---- L3 认知助产 -----------------------------------------------------------


def l3_brief_card(result: L3Brief) -> dict:
    """L3 认知简报卡。

    `state` 一并带出：`degraded` 时主题分布仍有效、只是追问生成失败，前端要能
    **保留已有的部分**并把降级原因说清楚，而不是整张卡当成失败。
    """
    spec = capability_spec("l3")
    return {
        "kind": "l3_brief",
        "state": result.state,                 # ok | empty | degraded
        "analyzed_items": result.analyzed_items,
        "topics": [
            {"topic": stat.topic, "count": stat.count, "levels": dict(stat.levels)}
            for stat in result.topics
        ],
        "patterns": list(result.patterns),
        "questions": [
            {
                "question": q.question,
                "why": q.why,
                "evidence": q.evidence,
                "next_step": q.next_step,
            }
            for q in result.questions
        ],
        "conflicts": dict(result.conflict_stats),
        "overview": result.overview,
        "note": result.note,
        "href": spec.href if spec else "",
    }


def brief_reply(result: L3Brief) -> str:
    """简报那一句回复。

    降级时**不要**说「失败」：`degraded` 表示主题分布仍然有效、只是追问那一步没成，
    卡片里还有可用内容，一句「失败了」会让用户直接放弃看。
    """
    if result.state == "ok":
        return (
            f"分析了 {result.analyzed_items} 条，"
            f"{len(result.topics)} 个主题，{len(result.questions)} 个值得想的问题"
        )
    return result.note or "简报没能完整生成，稍后再试一次。"


# ---- L5 归因诊断 -----------------------------------------------------------


def l5_diagnosis_card(*, key: str, result: L5Result) -> dict:
    spec = capability_spec("l5")
    metrics = result.metrics
    return {
        "kind": "l5_diagnosis",
        "key": key,
        "state": result.state,
        "diagnosis_id": result.diagnosis_id,
        "pattern": result.pattern,
        "root_cause": result.root_cause,
        "confidence": result.confidence,
        "suggested_action": result.suggested_action,
        "reasoning_chain": list(result.reasoning_chain),
        "status": "pending",          # 由读取路径按数据库刷新（pending/accepted/rejected）
        "metrics": {
            "total_items": metrics.total_items,
            "completed_items": metrics.completed_items,
            "completion_ratio": round(float(metrics.completion_ratio or 0.0), 4),
            "study_events_week": metrics.study_events_week,
            "idle_days": metrics.idle_days,
            "unseen_conflicts": metrics.unseen_conflicts,
        } if metrics else {},
        "note": result.note,
        "href": spec.href if spec else "",
    }


def diagnosis_reply(result: L5Result) -> str:
    if result.state == "ok":
        return f"诊断完成：「{result.pattern}」，置信度 {round(result.confidence * 100)}%"
    return result.note or "这次没能得出诊断结论。"


# ---- 知识录入 --------------------------------------------------------------


def knowledge_created_card(item) -> dict:
    return {
        "kind": "knowledge_created",
        "item_id": item.id,
        "title": item.title,
        # 渠道标签（对话录入）存在 tags 里供统计与复盘用，但**不在卡片上展示**：
        # 用户看到的标签应该是内容相关的（数据库 / 划线），不是"你从哪录的"。
        "tags": [str(tag) for tag in (item.tags or []) if str(tag) != CHANNEL_TAG_CHAT],
        "embed_status": item.embed_status,
        "href": f"knowledge.html?item={item.id}",
    }
