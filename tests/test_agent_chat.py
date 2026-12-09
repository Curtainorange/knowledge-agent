"""对话入口端到端测试（全 Mock，不触网）。

覆盖三件在「对话即入口」里最容易悄悄做错的事：

1. **谁写了消息**。各能力自己追加消息（Orchestrator 写两条、L1 写追问），
   本层只补它没写的那条。写重了用户会看到两条同样的提问，写漏了历史就断片。
2. **未接入的能力不能假装做完**。路由认得 L2~L5，但这一轮只接了 L1 与知识录入，
   其余必须回一张「去哪儿」的引导卡，且**不能产生任何副作用**。
3. **有副作用的入口要能拒绝**。「记一下」但没说记什么时，不能落一条空条目。
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.agent.copilot import Copilot
from app.agent.router import CapabilityRoute, CapabilityRouter
from app.api import deps
from app.domain.db import _ensure_sqlite_columns
from app.domain.models.book import Book
from app.domain.models.conversation import Conversation
from app.domain.models.knowledge_item import KnowledgeItem
from app.llm.completion import Completion
from app.llm.gateway import ModelGateway
from app.llm.provider import LLMProvider
from app.main import app
from app.agent.cards import guide_card
from tests.helpers import auth_headers, business_calls, looks_like_route, route_stub

NOTE_TEXT = "记一下：B+树更适合范围查询 #数据库"
LOCATE_TEXT = "之前存的那段讲查询优化的内容"


class ScriptedProvider(LLMProvider):
    """按脚本回放的供应商：`rows` 用完则回一段非 JSON（触发分流兜底路径）。"""

    def __init__(self) -> None:
        self.rows: list[str] = []
        self.task_types: list[str] = []

    def chat(
        self, *, model, reasoning, messages, tools=None, response_format=None, task_type="default"
    ) -> Completion:
        self.task_types.append(task_type)
        if task_type == "capability_routing":
            # 预置了路由结论就用它；否则按本地先验造一条，不消耗脚本行
            if self.rows and looks_like_route(self.rows[0]):
                text = self.rows.pop(0)
            else:
                text = route_stub(messages)
        else:
            text = self.rows.pop(0) if self.rows else "（脚本已用尽）"
        return Completion(
            text=text, prompt_tokens=1, completion_tokens=1, finish_reason="stop",
            model=model, reasoning=reasoning,
        )


@pytest.fixture()
def provider():
    """把网关换成脚本供应商。注意依赖覆盖只作用于本次用例。"""
    scripted = ScriptedProvider()

    def override_gateway():
        return ModelGateway(provider=scripted)

    app.dependency_overrides[deps.get_gateway] = override_gateway
    yield scripted
    app.dependency_overrides.pop(deps.get_gateway, None)


def _send(client: TestClient, headers: dict, message: str, conversation_id: str | None = None) -> dict:
    resp = client.post(
        "/api/v1/agent/chat",
        json={"conversation_id": conversation_id, "message": message},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _seed_item(client: TestClient, headers: dict, title: str, content: str) -> str:
    resp = client.post(
        "/api/v1/knowledge/items", json={"title": title, "content": content}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["item_id"]


def _messages(session, conversation_id: str) -> list[dict]:
    conv = session.get(Conversation, conversation_id)
    assert conv is not None
    return list(conv.messages or [])


# ---- 知识录入 ---------------------------------------------------------------


def test_note_creates_item_and_card(client, session, provider):
    headers = auth_headers(client, "agent_note")
    body = _send(client, headers, NOTE_TEXT)

    assert body["capability"] == "knowledge_add"
    # 分流现在每次都会问模型（本地规则只当先验），所以这里有且只有一条 routing 调用
    assert body["decided_by"] == "model"
    assert provider.task_types == ["capability_routing"]
    assert body["card"]["kind"] == "knowledge_created"
    assert body["card"]["title"] == "B+树更适合范围查询"
    assert body["card"]["tags"] == ["数据库"]

    session.flush()
    items = session.query(KnowledgeItem).filter(KnowledgeItem.title == "B+树更适合范围查询").all()
    assert len(items) == 1
    # 来源只表达内容来源（口述记一条 = manual）；「从对话录的」是渠道信息，放 tags。
    # 原断言（source == "agent"）把渠道混进了来源枚举，已按下述方式保住区分能力。
    assert items[0].source == "manual"
    assert "对话录入" in (items[0].tags or [])


def test_note_without_body_writes_nothing(client, session, provider):
    """「记一下」但没说记什么 → 明确拒绝，绝不留一条空条目。"""
    headers = auth_headers(client, "agent_note_empty")
    body = _send(client, headers, "记一下")

    assert body["card"]["kind"] == "note_empty"
    session.flush()
    assert session.query(KnowledgeItem).count() == 0


def test_note_reply_and_history_are_consistent(client, session, provider):
    """用户消息只写一条，助手消息只写一条——重复写会让历史里冒出两条同样的回复。"""
    headers = auth_headers(client, "agent_note_hist")
    body = _send(client, headers, NOTE_TEXT)
    messages = _messages(session, body["conversation_id"])

    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == NOTE_TEXT
    assert messages[1]["card"]["kind"] == "knowledge_created"


def test_explicit_topic_change_releases_reading_intake(client, session, provider):
    headers = auth_headers(client, "agent_intake_exit")
    _seed_item(client, headers, "训练", "刻意练习需要反馈")
    start = client.post("/api/v1/agent/start", json={}, headers=headers).json()
    cid = start["conversation_id"]
    assert start["messages"][0]["card"]["kind"] == "reading_intake"
    question = "先不聊读书，帮我解释什么是沉没成本，20字以内。"
    provider.rows = [json.dumps({"capability": "chat", "confidence": 1}), "已付出且无法收回的成本。"]
    answer = _send(client, headers, question, cid)
    assert answer["card"] is None
    assert answer["reply"] == "已付出且无法收回的成本。"
    session.expire_all()
    assert not session.get(Conversation, cid).reading_context["awaiting"]


def test_new_question_can_bypass_reading_intake_without_cancel_phrase(client, session, provider):
    headers = auth_headers(client, "agent_intake_new_topic")
    _seed_item(client, headers, "训练", "刻意练习需要反馈")
    start = client.post("/api/v1/agent/start", json={}, headers=headers).json()
    cid = start["conversation_id"]
    assert start["messages"][0]["card"]["kind"] == "reading_intake"
    provider.rows = [
        json.dumps({"capability": "chat", "confidence": 0.9, "answers_pending": False}),
        "机会成本是你为了一个选择而放弃的最佳替代收益。",
    ]
    answer = _send(client, headers, "什么是机会成本？用买咖啡举个生活例子。", cid)
    assert answer["card"] is None
    assert answer["reply"] == "机会成本是你为了一个选择而放弃的最佳替代收益。"
    session.expire_all()
    assert session.get(Conversation, cid).reading_context["awaiting"]


@pytest.mark.parametrize(("selection", "resolved_content", "saved"), [
    ("B", "B，写概念卡。", True),
    ("就 B。", "方案 B：写概念卡。", True),
    ("我选方案 B", "写概念卡", True),
    ("就 B 吧", "写概念卡", True),
    ("就 B。", "方案 A：做错题。", False),
    ("选 B", "做错题", False),
    ("就那个吧", "写概念卡", False),
    ("B", "虚构的内容", False),
    ("B，写概念卡。", "虚构的内容", True),
    ("记一下：写概念卡", "虚构的内容", True),
])
def test_ambiguous_reference_asks_once_before_writing_and_resumes_after_answer(
    client, session, provider, selection, resolved_content, saved,
):
    headers = auth_headers(client, "agent_ambiguous_reference")
    provider.rows = [
        json.dumps({"capability": "chat", "confidence": 0.9}),
        "方案 A 是做错题，方案 B 是写概念卡，两种都可以。",
        json.dumps({
            "capability": "knowledge_add", "confidence": 0.3,
            "args": {"content": "做错题"}, "clarification": "你想存哪个？方案 A（做错题）还是方案 B（写概念卡）？",
        }),
    ]
    first = _send(client, headers, "我在考虑做错题或写概念卡，先说说这两个选项。")
    cid = first["conversation_id"]
    answer = _send(client, headers, "把刚才那个方案记下来。", cid)
    assert answer["reply"].count("？") == 1
    assert all(option in answer["reply"] for option in ("做错题", "写概念卡"))
    assert answer["card"] is None
    assert provider.task_types.count("multi_turn_dialogue") == 1
    assert session.query(KnowledgeItem).count() == 0
    assert _messages(session, cid)[-1]["content"] == answer["reply"]

    provider.rows = [json.dumps({
        "capability": "knowledge_add", "confidence": 0.9,
        "args": {"title": "写概念卡", "content": resolved_content},
    })]
    resumed = _send(client, headers, selection, cid)
    if not saved:
        assert resumed["card"] is None
        assert "原文" in resumed["reply"]
        assert session.query(KnowledgeItem).count() == 0
    else:
        assert resumed["card"]["kind"] == "knowledge_created"
        item = session.query(KnowledgeItem).one()
        assert item.raw_content == item.title == "写概念卡"


@pytest.mark.parametrize("connector", ["，同时给我", "，"])
def test_note_and_example_share_one_reply(client, session, provider, connector):
    headers = auth_headers(client, "agent_note_example")
    message = f"记一下：相关不代表因果 #统计{connector}举一个工作中的反例。"
    example = "冰饮销量和空调销量同时上升，是因为天气热。"
    provider.rows = [
        json.dumps({
            "capability": "knowledge_add", "confidence": 1,
            "args": {"title": "相关不代表因果", "content": "相关不代表因果", "tags": ["统计"]},
            "unhandled": ["举一个工作中的反例"],
        }),
        example,
    ]
    body = _send(client, headers, message)
    assert body["card"]["kind"] == "knowledge_created"
    assert body["reply"] == f"已记下：相关不代表因果\n\n{example}"
    saved = _messages(session, body["conversation_id"])
    assert [m["content"] for m in saved] == [message, body["reply"]]
    assert session.query(KnowledgeItem).one().raw_content == "相关不代表因果"


@pytest.mark.parametrize(("text", "wrong_capability", "reply"), [
    ("现在换成同一个超市的场景。你先出一道题，别告诉我答案。", "book_discuss", "超市先标原价20元，再标15元，你觉得便宜，这是哪种偏差？"),
    ("改成每天10分钟，周三没空。先复述修改。", "l4_plan", "每天10分钟，周三不安排。"),
])
def test_text_followup_does_not_execute_a_tool(client, session, provider, text, wrong_capability, reply):
    headers = auth_headers(client, "agent_text_followup")
    provider.rows = [json.dumps({"capability": "chat", "confidence": 1}), "用买菜场景区分偏差，也可以做每周练习。"]
    first = _send(client, headers, "用买菜场景解释偏差，我每天可以练习15分钟。")
    provider.rows = [
        json.dumps({"capability": wrong_capability, "confidence": 1}),
        reply,
    ]
    answer = _send(client, headers, text, first["conversation_id"])
    assert answer["capability"] == "chat"
    assert answer["card"] is None
    assert answer["reply"] == reply
    assert _messages(session, first["conversation_id"])[-1]["content"] == reply


@pytest.mark.parametrize(("message", "first_draft", "final_reply"), [
    ("请用一句话解释锚定。", "第一个数字会影响判断。要不要举例？", "第一个数字会影响之后的判断。"),
    ("20字以内解释沉没成本。", "已经付出、收不回来的成本，不该影响当下决策。", "已经付出且收不回的成本。"),
    ("每天改成10分钟，周三没空。先复述修改。", "每天10分钟，周三没空。要不要我继续修改？", "每天10分钟，周三没空。"),
])
def test_explicit_reply_format_is_repaired_before_persisting(
    client, session, provider, message, first_draft, final_reply,
):
    headers = auth_headers(client, "agent_reply_format")
    provider.rows = [json.dumps({"capability": "chat", "confidence": 1}), first_draft, final_reply]
    body = _send(client, headers, message)
    assert body["reply"] == final_reply
    assert _messages(session, body["conversation_id"])[-1]["content"] == final_reply
    assert provider.task_types.count("multi_turn_dialogue") == 2


# ---- L1 挖掘 ---------------------------------------------------------------


def test_l1_located_returns_card_with_link(client, session, provider):
    headers = auth_headers(client, "agent_l1_hit")
    item_id = _seed_item(client, headers, "数据库索引", "B+树与哈希索引的适用场景")
    provider.rows.append(json.dumps({"decision": "located", "item_ids": [item_id]}))

    body = _send(client, headers, LOCATE_TEXT)

    assert body["capability"] == "l1"
    card = body["card"]
    assert card["kind"] == "l1_located"
    assert card["items"][0]["item_id"] == item_id
    assert card["items"][0]["href"] == f"knowledge.html?item={item_id}"


def test_l1_clarify_question_is_written_once(client, session, provider):
    """追问由 L1 自己落库；本层再写一遍，用户会看到两条一模一样的提问。"""
    headers = auth_headers(client, "agent_l1_clarify")
    _seed_item(client, headers, "数据库索引", "B+树与哈希索引的适用场景")
    provider.rows.append(json.dumps({"decision": "clarify", "question": "是数据库还是哈希？"}))

    body = _send(client, headers, LOCATE_TEXT)

    assert body["card"]["kind"] == "l1_clarify"
    assert body["state"] == "clarifying"
    assistants = [m for m in _messages(session, body["conversation_id"]) if m["role"] == "assistant"]
    assert len(assistants) == 1
    assert assistants[0]["content"] == "是数据库还是哈希？"


def test_l1_empty_knowledge_is_reported(client, provider):
    headers = auth_headers(client, "agent_l1_empty")
    body = _send(client, headers, LOCATE_TEXT)

    assert body["card"]["kind"] == "l1_empty"
    assert business_calls(provider.task_types) == []   # 空库不必再调业务模型


def test_l1_located_card_is_persisted_for_history(client, session, provider):
    """结论要留在历史里：刷新页面后重新渲染的是卡片，不是一句干巴巴的文本。"""
    headers = auth_headers(client, "agent_l1_hist")
    item_id = _seed_item(client, headers, "数据库索引", "B+树与哈希索引的适用场景")
    provider.rows.append(json.dumps({"decision": "located", "item_ids": [item_id]}))

    body = _send(client, headers, LOCATE_TEXT)
    last = _messages(session, body["conversation_id"])[-1]

    assert last["role"] == "assistant"
    assert last["source"] == "agent"              # 与 L1 自己的追问（source=l1）区分
    assert last["card"]["kind"] == "l1_located"


# ---- L3 认知简报 -----------------------------------------------------------

BRIEF_TEXT = "生成认知简报"


def _topic_payload(item_id: str, topic: str = "数据库", level: str = "进阶") -> str:
    return json.dumps({
        "assignments": [{"item_id": item_id, "topic": topic, "level": level}],
        "overview": "整体偏入门",
    })


def _draft_payload() -> str:
    return json.dumps({
        "patterns": ["大量存在：入门层内容", "完全缺失：实战层内容"],
        "questions": [{
            "question": "你打算怎么把索引原理用到真实慢查询上？",
            "why": "只有原理没有落地",
            "evidence": "1 篇里 0 篇是实战层",
            "next_step": "挑一条线上慢查询做一次执行计划分析",
        }],
        "overview": "结构上有明显缺口",
    })


def test_l3_brief_returns_full_card(client, session, provider):
    headers = auth_headers(client, "agent_l3_ok")
    item_id = _seed_item(client, headers, "数据库索引", "B+树与哈希索引的适用场景")
    provider.rows.extend([_topic_payload(item_id), _draft_payload()])

    body = _send(client, headers, BRIEF_TEXT)

    assert body["capability"] == "l3"
    assert body["decided_by"] == "model"
    card = body["card"]
    assert card["kind"] == "l3_brief"
    assert card["state"] == "ok"
    assert card["topics"] == [{"topic": "数据库", "count": 1, "levels": {"进阶": 1}}]
    assert card["questions"][0]["evidence"] == "1 篇里 0 篇是实战层"
    assert card["href"] == "brief.html"          # 卡片上留一条回原页面的深链
    assert "值得想的问题" in body["reply"]


def test_l3_brief_on_empty_knowledge_skips_the_model(client, provider):
    """空知识库直接返回提示，不该为了「生成简报」白花两次模型调用。"""
    headers = auth_headers(client, "agent_l3_empty")
    body = _send(client, headers, BRIEF_TEXT)

    assert body["card"]["state"] == "empty"
    assert business_calls(provider.task_types) == []


def test_l3_degraded_keeps_the_usable_part(client, session, provider):
    """主题归类成功、追问生成失败 → 保留主题分布，并把降级原因说清楚。

    这里最容易做错的是「一句失败就把整张卡丢掉」——实际上分布表仍然有效，
    用户看得到东西；而且在回复文案里也不能说「失败」（那会让人直接不看了）。
    """
    headers = auth_headers(client, "agent_l3_degraded")
    item_id = _seed_item(client, headers, "数据库索引", "B+树与哈希索引的适用场景")
    provider.rows.extend([_topic_payload(item_id), "追问那一步我没输出 JSON"])

    body = _send(client, headers, BRIEF_TEXT)

    assert body["card"]["state"] == "degraded"
    assert body["card"]["topics"], "降级时主题分布必须保留"
    assert body["card"]["note"]
    # 锁的是「必须说明还有哪部分可用」，而不是「不许出现失败二字」：
    # 只丢一句「生成失败」会让用户直接不看，而分布表其实还是好的
    assert "主题分布仍然有效" in body["reply"]


def test_l3_writes_exactly_one_exchange(client, session, provider):
    """L3 自己什么都不写，两条消息都要本层补——漏一条历史就断片。"""
    headers = auth_headers(client, "agent_l3_hist")
    item_id = _seed_item(client, headers, "数据库索引", "B+树与哈希索引的适用场景")
    provider.rows.extend([_topic_payload(item_id), _draft_payload()])

    body = _send(client, headers, BRIEF_TEXT)
    messages = _messages(session, body["conversation_id"])

    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[-1]["card"]["kind"] == "l3_brief"
    assert messages[-1]["source"] == "agent"


# ---- 能力目录与引导卡兜底 ---------------------------------------------------


def test_every_capability_is_now_wired(client, session):
    """能力目录里每一项都已接进对话。

    引导卡（「这功能还没接，先去原页面」）从「有待接入的能力」变成了纯安全网——
    它仍然必须存在（万一有人把某个能力加进 KNOWN 却忘了接线），但正常路径上
    不该再出现，否则就是接线漏了。
    """
    headers = auth_headers(client, "agent_all_wired")

    for path in ("我的书架里有什么", "同步微信读书"):
        body = _send(client, headers, path)
        assert body["card"]["kind"] != "guide", path
    session.flush()
    assert session.query(Book).count() == 0     # 走真实路径，不是引导卡


def test_guide_fallback_still_produces_a_usable_card():
    """安全网本身要没坏：引导卡必须带得出原页面地址，否则是个死胡同。"""
    card = guide_card("books")
    assert card["kind"] == "guide"
    assert card["href"] == "books.html"
    assert card["label"] and card["note"]


# ---- 通用对话 ---------------------------------------------------------------


def test_plain_chat_has_no_card(client, provider):
    """闲聊/提问走通用对话：不带卡，也不能被硬塞进某个能力。"""
    headers = auth_headers(client, "agent_chat")
    # 先分流（模型判定为 chat），再走一轮通用对话
    provider.rows.append(
        json.dumps({"capability": "chat", "args": {}, "confidence": 0.9, "reason": "只是闲聊"})
    )
    provider.rows.append("这是一句闲聊回复")

    body = _send(client, headers, "今天天气不错")

    assert body["capability"] == "chat"
    assert body["decided_by"] == "model"
    assert body["card"] is None
    assert body["reply"] == "这是一句闲聊回复"
    assert provider.task_types == ["capability_routing", "multi_turn_dialogue"]


def test_unclassifiable_text_falls_back_to_chat(client, provider):
    """判不出来就落到通用对话——这是设计好的安全方向。

    「模型输出解析失败 → fallback」那条分支由 `test_agent_router` 直接覆盖；
    这里测的是端到端的结果：一句话没有任何可归类的意图时，用户拿到的是聊天，
    而不是被硬塞进某个能力去执行。
    """
    headers = auth_headers(client, "agent_fallback")

    body = _send(client, headers, "嗯……那个")

    assert body["capability"] == "chat"
    assert body["card"] is None
    assert provider.task_types == ["capability_routing", "multi_turn_dialogue"]


# ---- 会话与鉴权 -------------------------------------------------------------


def test_conversation_is_reused_across_capabilities(client, session, provider):
    """一条长线程：换能力不换会话，历史自然连在一起。"""
    headers = auth_headers(client, "agent_thread")
    first = _send(client, headers, NOTE_TEXT)
    second = _send(client, headers, "今天天气不错", first["conversation_id"])

    assert second["conversation_id"] == first["conversation_id"]
    roles = [m["role"] for m in _messages(session, first["conversation_id"])]
    assert roles == ["user", "assistant", "user", "assistant"]


def test_foreign_conversation_id_starts_a_new_one(client, session, provider):
    """拿到别人的（或过期的）会话 id 时开新会话，而不是抛 500 或读别人的历史。"""
    owner = auth_headers(client, "agent_owner")
    owner_conv = _send(client, owner, NOTE_TEXT)["conversation_id"]

    intruder = auth_headers(client, "agent_intruder")
    body = _send(client, intruder, "今天天气不错", owner_conv)

    assert body["conversation_id"] != owner_conv
    assert _messages(session, body["conversation_id"])[0]["content"] == "今天天气不错"


def test_agent_chat_requires_auth(client):
    assert client.post("/api/v1/agent/chat", json={"message": "你好"}).status_code == 401


def test_request_id_is_returned(client, provider):
    headers = auth_headers(client, "agent_reqid")
    body = _send(client, headers, "今天天气不错")
    assert body["request_id"]


# ---- 能力目录 ---------------------------------------------------------------


def test_capabilities_endpoint_lists_wired_flags(client):
    resp = client.get("/api/v1/agent/capabilities")
    assert resp.status_code == 200

    items = {item["capability"]: item for item in resp.json()}
    wired = {name for name, item in items.items() if item["wired"]}
    assert wired == {
        "l1", "l2", "l3", "l4_goal", "l4_plan", "l4_deviation", "l5",
        "knowledge_add", "weread_sync", "books",
        "book_digest", "book_discuss", "book_recommend", "suggestion",
        "book_compare", "book_find", "research",
    }
    for item in items.values():
        assert item["label"] and item["example"]


def test_chat_replays_send_id_and_rejects_a_different_message(client):
    headers = auth_headers(client, "agent_send_id")
    body = {"message": NOTE_TEXT, "send_id": "92182477-7c9d-4d87-9a2c-12176fe35058"}
    first = client.post("/api/v1/agent/chat", json=body, headers=headers)
    assert first.status_code == 200
    replay = client.post("/api/v1/agent/chat", json=body, headers=headers)
    assert replay.status_code == 200
    fields = ["conversation_id", "capability", "reply", "card", "state", "decided_by"]
    assert {key: replay.json()[key] for key in fields} == {key: first.json()[key] for key in fields}
    assert [m["content"] for m in replay.json()["messages"] if m["role"] == "user"] == [NOTE_TEXT]
    changed = client.post("/api/v1/agent/chat", json={**body, "message": "另一条消息"}, headers=headers)
    assert changed.status_code == 409

    conversation_id = first.json()["conversation_id"]
    history = client.get("/api/v1/agent/conversations", headers=headers).json()
    assert history["total"] == 1
    assert history["items"][0]["message_count"] == 2
    deleted = client.delete(f"/api/v1/agent/conversations/{conversation_id}", headers=headers)
    assert deleted.status_code == 200
    assert client.post("/api/v1/agent/chat", json=body, headers=headers).status_code == 410

def test_same_send_id_cannot_run_twice_while_processing(client, monkeypatch):
    headers = auth_headers(client, "agent_concurrent_send")
    entered = Event()
    release = Event()
    original_handle = Copilot.handle

    def handle(self, **kwargs):
        entered.set()
        assert release.wait(5)
        return original_handle(self, **kwargs)

    monkeypatch.setattr(Copilot, "handle", handle)
    body = {"message": NOTE_TEXT, "send_id": "dc55e248-a51d-43f5-85f9-1b5400ea0999"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, "/api/v1/agent/chat", json=body, headers=headers)
        try:
            assert entered.wait(5)
            concurrent = client.post("/api/v1/agent/chat", json=body, headers=headers)
            assert concurrent.status_code == 409
            assert "处理中" in concurrent.json()["detail"]
        finally:
            release.set()
    assert first.result().status_code == 200
    replay = client.post("/api/v1/agent/chat", json=body, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["card"] == first.result().json()["card"]


def test_distinct_concurrent_sends_preserve_history_after_retry(client, monkeypatch):
    headers = auth_headers(client, "agent_concurrent_distinct")
    opened = client.post("/api/v1/agent/start", json={}, headers=headers).json()
    conversation_id = opened["conversation_id"]
    entered = Event()
    release = Event()

    def route(self, message, **kwargs):
        if message == "第一条消息" and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return CapabilityRoute(capability="chat", confidence=1)

    monkeypatch.setattr(CapabilityRouter, "route", route)
    first = {
        "conversation_id": conversation_id, "message": "第一条消息",
        "send_id": "11223344-7c9d-4d87-9a2c-12176fe35058",
    }
    second = {
        "conversation_id": conversation_id, "message": "第二条消息",
        "send_id": "55667788-7c9d-4d87-9a2c-12176fe35058",
    }
    url = "/api/v1/agent/chat"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, url, json=first, headers=headers)
        try:
            assert entered.wait(5)
            accepted = client.post(url, json=second, headers=headers)
        finally:
            release.set()
    assert accepted.status_code == 200, accepted.text
    conflict = pending.result()
    assert conflict.status_code == 409, conflict.text
    assert "请重试" in conflict.json()["detail"]
    replay = client.post(url, json=first, headers=headers)
    assert replay.status_code == 200, replay.text
    history = client.get(f"/api/v1/agent/conversation/{conversation_id}", headers=headers).json()
    assert [m["content"] for m in history["messages"] if m["role"] == "user"] == [
        "第二条消息", "第一条消息",
    ]


def test_existing_sqlite_history_gets_a_version_on_startup(monkeypatch):
    monkeypatch.setattr("app.domain.db.settings.database_url", "sqlite://")
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT, state TEXT, "
                "title TEXT, messages JSON, reading_context JSON, created_at DATETIME, updated_at DATETIME)"
            ))
            connection.execute(text("INSERT INTO conversations (id, messages) VALUES ('existing', '[]')"))
        _ensure_sqlite_columns(engine)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT id, messages, version FROM conversations")).one() == (
                "existing", "[]", 1,
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize("committed", [False, True])
def test_chat_retry_observes_whether_the_failed_attempt_committed(client, monkeypatch, committed):
    headers = auth_headers(client, f"agent_failed_send_{committed}")
    body = {"message": NOTE_TEXT, "send_id": "5d55a30a-aba1-44e9-bcdc-11433cc496d3"}
    original_handle = Copilot.handle

    def stop_after_commit(self, **kwargs):
        original_handle(self, **kwargs)
        raise HTTPException(status_code=503, detail="响应暂不可用")

    def stop_before_commit(self, **kwargs):
        raise HTTPException(status_code=503, detail="服务暂不可用")

    with monkeypatch.context() as patch:
        patch.setattr(Copilot, "handle", stop_after_commit if committed else stop_before_commit)
        assert client.post("/api/v1/agent/chat", json=body, headers=headers).status_code == 503
    retry = client.post("/api/v1/agent/chat", json=body, headers=headers)
    assert retry.status_code == 200
    history = client.get("/api/v1/agent/conversations", headers=headers).json()
    assert history["total"] == 1
    assert history["items"][0]["message_count"] == 2
