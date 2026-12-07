"""对话历史会话测试：列表 / 归类过滤 / 自动命名 / 重命名 / 删除（全 Mock，不触网）。

四条最值得钉死的不变量：

1. **自动命名 write-once**。首条用户消息派生标题，但用户重命名后永不覆盖——
   重命名是显式意图，被下一条消息冲掉等于「改了也白改」。
2. **列表对老数据要兜底**。`title` 列上线前一直是空串，列表必须现场派生，
   否则历史侧栏全是「新会话」，等于没有历史。
3. **越权语义与 GET /conversation 一致**。他人会话 403、不存在 404——
   列表/改名/删除三个入口不能成为越权的旁门。
4. **检测与挖掘记录不进对话历史**（「彻底分开」）。默认列表只回对话：带冲突卡的
   会话归 l2、mine.html 的纯 L1 会话归 l1，都不出现；kind 参数给挖掘页 / 检测页
   各自取自己的记录。分页在归类过滤**之后**切，total 与 items 同口径。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from app.domain.models.conversation import Conversation
from app.domain.repositories.conversation_repository import (
    ConversationRepository,
    derive_kind,
    derive_title,
)
from tests.helpers import sign_in


def _send(client, headers, message, conversation_id=None):
    resp = client.post(
        "/api/v1/agent/chat",
        json={"conversation_id": conversation_id, "message": message},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _list(client, headers, **params):
    resp = client.get("/api/v1/agent/conversations", params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _repo(session, user_id) -> ConversationRepository:
    return ConversationRepository(session, user_id=user_id)


def test_list_is_empty_for_a_fresh_user(client):
    """新用户没有任何会话：items 为空、total 为 0。"""
    user = sign_in(client, "hist_empty")
    data = _list(client, user.headers)
    assert data["items"] == []
    assert data["total"] == 0


def test_list_hides_empty_conversations(client, session):
    """空会话（副驾开了场、用户没说话）不进历史列表。

    它们只是「点新会话 / 进工作台后没接话」的残留，摆出来只会让历史列表看起来
    全是重复的「我是你的认知副驾…」。
    """
    user = sign_in(client, "hist_hide_empty")
    repo = _repo(session, user.user_id)

    empty = repo.create(user_id=user.user_id)
    repo.append_message(empty, "assistant", "我是你的认知副驾。")
    real = repo.create(user_id=user.user_id)
    repo.append_message(real, "user", "你好")
    session.commit()

    data = _list(client, user.headers)
    ids = [i["conversation_id"] for i in data["items"]]
    assert real.id in ids
    assert empty.id not in ids
    assert data["total"] == 1


def test_list_orders_latest_first_and_carries_title_preview(client, session):
    """列表最近活跃在前，行内带标题、预览与消息数。"""
    user = sign_in(client, "hist_order")
    repo = _repo(session, user.user_id)

    first = repo.create(user_id=user.user_id)
    repo.append_message(first, "user", "第一个会话的消息")
    second = repo.create(user_id=user.user_id)
    repo.append_message(second, "user", "第二个会话的消息")
    # updated_at 只精确到秒，同秒时按 id 二级排序——手动拉开时间才能断言「最近在前」
    first.updated_at = datetime(2026, 1, 1, 12, 0, 0)
    second.updated_at = datetime(2026, 1, 2, 12, 0, 0)
    session.commit()

    data = _list(client, user.headers)
    assert [i["conversation_id"] for i in data["items"]] == [second.id, first.id]
    top = data["items"][0]
    assert top["title"] == "第二个会话的消息"
    assert top["preview"] == "第二个会话的消息"
    assert top["message_count"] == 1
    assert top["state"] == "idle"


def test_title_is_derived_from_first_user_message_only_once(client, session):
    """自动命名：换行压平、超长截断；后续消息不再改标题。"""
    user = sign_in(client, "hist_autoname")
    repo = _repo(session, user.user_id)
    conv = repo.create(user_id=user.user_id)
    long_text = "这是一段很长的首条消息\n带着换行和    连续空白" + "，继续写下去直到超过四十个字的限制为止还要更长一些"
    repo.append_message(conv, "user", long_text)
    session.commit()

    assert "\n" not in conv.title
    assert "  " not in conv.title
    assert conv.title.startswith("这是一段很长的首条消息")
    assert len(conv.title) <= 41  # 40 字截断 + 省略号
    if len(derive_title(long_text)) > 40:
        assert conv.title.endswith("…")

    repo.append_message(conv, "user", "第二条消息不应该覆盖标题")
    session.commit()
    assert conv.title.startswith("这是一段很长的首条消息")


def test_rename_is_not_overwritten_by_later_messages(client, session):
    """用户重命名后，自动命名不得再覆盖。"""
    user = sign_in(client, "hist_rename_keep")
    repo = _repo(session, user.user_id)
    conv = repo.create(user_id=user.user_id)
    repo.append_message(conv, "user", "最初的消息")
    session.commit()

    resp = client.patch(
        f"/api/v1/agent/conversations/{conv.id}",
        json={"title": "我的自定义标题"},
        headers=user.headers,
    )
    assert resp.status_code == 200, resp.text

    session.refresh(conv)  # 请求与测试用不同 session，先刷掉本地缓存
    repo.append_message(conv, "user", "改名之后的消息")
    session.commit()
    assert conv.title == "我的自定义标题"


def test_list_falls_back_to_preview_when_title_is_empty(client, session):
    """老数据（title 空串）在列表里现场派生标题，不回写库。"""
    user = sign_in(client, "hist_legacy")
    repo = _repo(session, user.user_id)
    conv = repo.create(user_id=user.user_id)
    repo.append_message(conv, "user", "老会话的第一句话")
    conv.title = ""  # 模拟自动命名上线前的存量行
    session.commit()

    data = _list(client, user.headers)
    assert data["items"][0]["title"] == "老会话的第一句话"
    session.refresh(conv)
    assert conv.title == ""  # 列表兜底是展示逻辑，不写库


def test_list_falls_back_to_new_conversation_label(client, session):
    """无用户消息的会话：title 兜底为「新会话」（仅 all 列表；chat 列表已过滤空会话）。"""
    user = sign_in(client, "hist_blank_title")
    repo = _repo(session, user.user_id)
    conv = repo.create(user_id=user.user_id)
    session.commit()

    data = _list(client, user.headers, kind="all")
    assert data["items"][0]["title"] == "新会话"
    assert data["items"][0]["message_count"] == 0


def test_list_is_scoped_and_paginated(client, session):
    """列表按用户隔离，分页参数与 total 一致。"""
    alice = sign_in(client, "hist_scope_a")
    bob = sign_in(client, "hist_scope_b")
    repo_a = _repo(session, alice.user_id)
    a1 = repo_a.create(user_id=alice.user_id)
    repo_a.append_message(a1, "user", "alice 的旧会话")
    a2 = repo_a.create(user_id=alice.user_id)
    repo_a.append_message(a2, "user", "alice 的新会话")
    a1.updated_at = datetime(2026, 1, 1, 12, 0, 0)
    a2.updated_at = datetime(2026, 1, 2, 12, 0, 0)
    repo_b = _repo(session, bob.user_id)
    b1 = repo_b.create(user_id=bob.user_id)
    repo_b.append_message(b1, "user", "bob 的会话")
    session.commit()

    data = _list(client, alice.headers, limit=1, offset=1)
    assert data["total"] == 2
    assert len(data["items"]) == 1
    assert data["items"][0]["conversation_id"] == a1.id

    bob_data = _list(client, bob.headers)
    assert [i["conversation_id"] for i in bob_data["items"]] == [b1.id]
    assert all(i["title"].startswith("bob") for i in bob_data["items"])


def test_rename_updates_title(client, session):
    """重命名成功后回包与库内一致。"""
    user = sign_in(client, "hist_rename_ok")
    repo = _repo(session, user.user_id)
    conv = repo.create(user_id=user.user_id)
    session.commit()

    resp = client.patch(
        f"/api/v1/agent/conversations/{conv.id}",
        json={"title": "  B+树笔记  "},
        headers=user.headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["title"] == "B+树笔记"  # 前后空白被剥掉
    session.refresh(conv)
    assert conv.title == "B+树笔记"


def test_rename_rejects_blank_and_too_long(client, session):
    """纯空格标题 422；超过 128 字 422。"""
    user = sign_in(client, "hist_rename_bad")
    repo = _repo(session, user.user_id)
    conv = repo.create(user_id=user.user_id)
    session.commit()

    resp = client.patch(
        f"/api/v1/agent/conversations/{conv.id}",
        json={"title": "   "},
        headers=user.headers,
    )
    assert resp.status_code == 422
    assert "标题" in resp.text

    resp = client.patch(
        f"/api/v1/agent/conversations/{conv.id}",
        json={"title": "x" * 129},
        headers=user.headers,
    )
    assert resp.status_code == 422
    assert "标题" in resp.text


def test_rename_rejects_foreign_and_unknown(client, session):
    """改名：他人会话 403、不存在 404、无 token 401。"""
    owner = sign_in(client, "hist_rename_owner")
    stranger = sign_in(client, "hist_rename_stranger")
    repo = _repo(session, owner.user_id)
    conv = repo.create(user_id=owner.user_id)
    session.commit()

    resp = client.patch(
        f"/api/v1/agent/conversations/{conv.id}",
        json={"title": "偷改标题"},
        headers=stranger.headers,
    )
    assert resp.status_code == 403

    resp = client.patch(
        "/api/v1/agent/conversations/no-such-id",
        json={"title": "新标题"},
        headers=owner.headers,
    )
    assert resp.status_code == 404

    resp = client.patch(
        f"/api/v1/agent/conversations/{conv.id}",
        json={"title": "新标题"},
    )
    assert resp.status_code == 401


def test_delete_removes_the_whole_conversation(client, session):
    """删除是硬删：行消失、消息消失，单会话读取 404。"""
    user = sign_in(client, "hist_delete_ok")
    repo = _repo(session, user.user_id)
    conv = repo.create(user_id=user.user_id)
    repo.append_message(conv, "user", "将要消失的对话")
    session.commit()

    resp = client.delete(f"/api/v1/agent/conversations/{conv.id}", headers=user.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["deleted"] is True

    resp = client.get(f"/api/v1/agent/conversation/{conv.id}", headers=user.headers)
    assert resp.status_code == 404
    # 用新 SELECT 查库（session.get 会命中本地身份映射里的陈旧对象）
    rows = session.execute(
        select(Conversation).where(Conversation.id == conv.id)
    ).scalars().all()
    assert rows == []

    data = _list(client, user.headers)
    assert data["items"] == []


def test_delete_rejects_foreign_and_unknown(client, session):
    """删除：他人会话 403、不存在 404、无 token 401。"""
    owner = sign_in(client, "hist_delete_owner")
    stranger = sign_in(client, "hist_delete_stranger")
    repo = _repo(session, owner.user_id)
    conv = repo.create(user_id=owner.user_id)
    session.commit()

    resp = client.delete(f"/api/v1/agent/conversations/{conv.id}", headers=stranger.headers)
    assert resp.status_code == 403

    resp = client.delete("/api/v1/agent/conversations/no-such-id", headers=owner.headers)
    assert resp.status_code == 404

    resp = client.delete(f"/api/v1/agent/conversations/{conv.id}")
    assert resp.status_code == 401


def test_first_chat_message_sets_the_title(client, session):
    """端到端：POST /agent/chat 的首条消息即写入标题（覆盖 Copilot 路径）。"""
    user = sign_in(client, "hist_e2e")
    result = _send(client, user.headers, "记一下：B+树更适合范围查询 #数据库")
    conversation_id = result["conversation_id"]

    data = _list(client, user.headers)
    row = next(i for i in data["items"] if i["conversation_id"] == conversation_id)
    assert row["title"].startswith("记一下：B+树更适合范围查询")


# ---- 归类与「彻底分开」 ------------------------------------------------------


def test_derive_kind_classifies_detection_mining_and_chat():
    """归类三条线：带检测卡→l2；纯 L1 会话→l1；其余→chat。"""
    assert derive_kind(None) == "chat"
    assert derive_kind([]) == "chat"
    # 裸 /api/v1/chat 的老数据没有 source 字段，也算对话
    assert derive_kind([{"role": "user", "content": "你好"}]) == "chat"
    assert derive_kind([{"role": "user", "content": "你好", "source": ""}]) == "chat"

    # 检测记录：结果卡 / pending 卡 / failed 卡（异步三态都算）
    for card in (
        {"kind": "l2_conflicts", "key": "k1"},
        {"kind": "pending", "capability": "l2", "turn_id": "t1"},
        {"kind": "failed", "capability": "l2", "turn_id": "t1"},
    ):
        assert derive_kind([
            {"role": "user", "content": "帮我检测冲突", "source": "agent"},
            {"role": "assistant", "content": "结果", "source": "agent", "card": card},
        ]) == "l2"

    # 别的能力的 pending/failed 卡不是检测
    assert derive_kind([
        {"role": "user", "content": "按建议重排计划", "source": "agent"},
        {"role": "assistant", "content": "处理中", "source": "agent",
         "card": {"kind": "pending", "capability": "l4", "turn_id": "t1"}},
    ]) == "chat"

    # 混合会话的主分类仍是 l2，对话侧栏的补充过滤由接口用例验证。
    assert derive_kind([
        {"role": "assistant", "content": "开场白", "source": "agent"},
        {"role": "user", "content": "聊聊最近学的东西", "source": "agent"},
        {"role": "assistant", "content": "好呀", "source": "agent"},
        {"role": "user", "content": "帮我检测冲突", "source": "agent"},
        {"role": "assistant", "content": "找到 1 处", "source": "agent",
         "card": {"kind": "l2_conflicts", "key": "k2"}},
    ]) == "l2"

    # 挖掘记录：mine.html 工具会话——没有开场白，全部消息 source="l1"
    assert derive_kind([
        {"role": "user", "content": "咖啡馆", "source": "l1"},
        {"role": "assistant", "content": "想找回哪段线索？", "source": "l1"},
    ]) == "l1"
    # 空挖掘会话（只有用户消息）同样是挖掘记录
    assert derive_kind([{"role": "user", "content": "咖啡馆", "source": "l1"}]) == "l1"

    # 工作台里顺手挖过料的对话不算挖掘记录：开场白是 agent 写的，混不进纯 L1
    assert derive_kind([
        {"role": "assistant", "content": "开场白", "source": "agent"},
        {"role": "user", "content": "之前存的那段讲查询优化的内容", "source": "l1"},
        {"role": "assistant", "content": "找到了", "source": "agent",
         "card": {"kind": "l1_located", "items": []}},
    ]) == "chat"


def test_history_excludes_detection_and_mining_sessions(client, session):
    """「彻底分开」端到端：检测会话与挖掘会话都不进默认列表，只剩对话。

    检测走对话入口真路由出 l2 卡；挖掘走 /api/v1/l1/mine 真路径（与 mine.html
    同一入口），两边都是真实写入形状，不是手工摆的数据。
    """
    user = sign_in(client, "hist_separate")
    chat_id = _send(client, user.headers, "记一下：B+树更适合范围查询 #数据库")["conversation_id"]

    det = _send(client, user.headers, "扫描知识冲突")
    assert det["card"]["kind"] == "l2_conflicts"
    det_id = det["conversation_id"]

    resp = client.post(
        "/api/v1/l1/mine",
        json={"message": "咖啡馆那本书的读书笔记"},
        headers=user.headers,
    )
    assert resp.status_code == 200, resp.text
    mine_id = resp.json()["conversation_id"]

    data = _list(client, user.headers)
    assert [i["conversation_id"] for i in data["items"]] == [chat_id]
    assert data["total"] == 1
    assert data["items"][0]["kind"] == "chat"

    # 记录本身没丢：kind=all 三条都在，各归各位
    everything = _list(client, user.headers, kind="all")
    assert everything["total"] == 3
    kinds = {i["conversation_id"]: i["kind"] for i in everything["items"]}
    assert kinds == {chat_id: "chat", det_id: "l2", mine_id: "l1"}


def test_history_kind_filter_slices_each_class(client, session):
    """kind 参数各取所需；分页在过滤之后切，total 与 items 同口径。"""
    user = sign_in(client, "hist_kind_filter")
    chat_id = _send(client, user.headers, "记一下：哈希索引不适合范围查询 #数据库")["conversation_id"]
    det_id = _send(client, user.headers, "扫描知识冲突")["conversation_id"]
    repo = _repo(session, user.user_id)
    mine = repo.create(user_id=user.user_id)
    repo.append_message(mine, "user", "时间管理", source="l1")
    repo.append_message(mine, "assistant", "想找回哪段线索？", source="l1")
    session.commit()

    assert [i["conversation_id"] for i in _list(client, user.headers, kind="chat")["items"]] == [chat_id]

    det = _list(client, user.headers, kind="l2")
    assert [i["conversation_id"] for i in det["items"]] == [det_id]
    assert det["items"][0]["kind"] == "l2"

    mining = _list(client, user.headers, kind="l1")
    assert [i["conversation_id"] for i in mining["items"]] == [mine.id]
    assert mining["items"][0]["kind"] == "l1"

    # 过滤后分页：l1 只有一条，第二页为空，但 total 仍是过滤口径下的 1
    page2 = _list(client, user.headers, kind="l1", limit=1, offset=1)
    assert page2["total"] == 1
    assert page2["items"] == []


def test_workbench_history_keeps_conversation_that_also_scanned_conflicts(client):
    user = sign_in(client, "hist_mixed")
    created = _send(client, user.headers, "记一下：B+树更适合范围查询")
    cid = created["conversation_id"]
    result = client.post(
        "/api/v1/agent/chat", headers=user.headers,
        json={"conversation_id": cid, "message": "扫描知识冲突"},
    )
    assert result.status_code == 200
    assert result.json()["card"]["kind"] == "l2_conflicts"
    for kind in ("chat", "l2", "all"):
        history = _list(client, user.headers, kind=kind)
        assert [item["conversation_id"] for item in history["items"]] == [cid]


def test_history_rejects_unknown_kind(client):
    """kind 只认 chat/l1/l2/all，乱写 422。"""
    user = sign_in(client, "hist_kind_bad")
    resp = client.get(
        "/api/v1/agent/conversations",
        params={"kind": "conflict"},
        headers=user.headers,
    )
    assert resp.status_code == 422
