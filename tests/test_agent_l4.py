"""L4 路径修正接进对话的测试（全 Mock，不触网）。

L4 被拆成三个能力（`l4_goal` / `l4_plan` / `l4_deviation`），因为**异步是按能力名判定的**：
定目标只写本地库、拆计划调一次模型、偏离检查在 reasoning=on 上跑——合成一个能力就没法
给它们各自选同步还是异步。

这份测试重点钉三件事：

1. **三段不互相抢**（三者的触发词都绕着「计划/目标」转，规则一糊就串）。
2. **前提不足时说清楚差什么**：没目标就别说「生成失败了」，要说「还没有目标」。
3. **慢操作不阻塞**：按建议重排计划走后台，且失败时能**还原原卡**——
   用户不该因为一次执行失败就把已经拿到的偏离分析丢掉。
"""
from __future__ import annotations

import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent import turns
from app.api import deps
from app.core.config import settings
from app.domain.models.conversation import Conversation
from app.domain.models.learning_goal import LearningGoal
from app.domain.models.learning_plan import LearningPlan
from app.domain.models.plan_task import PlanTask
from app.domain.models.task_run import TaskRun
from app.domain.repositories.learning_event_repository import LearningEventRepository
from app.domain.repositories.learning_plan_repository import (
    LearningGoalRepository,
    LearningPlanRepository,
    PlanTaskRepository,
)
from app.feedback import events
from app.llm.completion import Completion
from app.llm.gateway import ModelGateway
from app.llm.provider import LLMProvider
from app.main import app
from tests.helpers import auth_headers, business_calls, looks_like_route, route_stub, sign_in

GOAL_TEXT = "帮我定一个学习目标：三个月掌握数据分析"
PLAN_TEXT = "生成周计划"
DEVIATION_TEXT = "检查我有没有偏离计划"


class ScriptedProvider(LLMProvider):
    def __init__(self) -> None:
        self.rows: list[str] = []
        self.task_types: list[str] = []
        self.plan_prompt = ""

    def chat(
        self, *, model, reasoning, messages, tools=None, response_format=None, task_type="default"
    ) -> Completion:
        self.task_types.append(task_type)
        if task_type == "plan_generation":
            self.plan_prompt = messages[-1]["content"]
        if task_type == "capability_routing":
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
    scripted = ScriptedProvider()

    def override_gateway():
        return ModelGateway(provider=scripted)

    app.dependency_overrides[deps.get_gateway] = override_gateway
    yield scripted
    app.dependency_overrides.pop(deps.get_gateway, None)


def _send(client, headers, message, conversation_id=None):
    resp = client.post(
        "/api/v1/agent/chat",
        json={"conversation_id": conversation_id, "message": message},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _read(client, headers, conversation_id):
    resp = client.get(f"/api/v1/agent/conversation/{conversation_id}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _action(client, headers, payload):
    return client.post("/api/v1/agent/actions", json=payload, headers=headers)


def _plan_payload(subject: str = "读完《数据分析入门》并写出三条判断标准") -> str:
    return json.dumps({
        "tasks": [{"week_index": 1, "subject": subject, "focus": "建立框架", "related_item_ids": []}],
        "rationale": "先打基础再上工具",
    })


def _deviation_payload() -> str:
    return json.dumps({
        "root_cause": "最近 7 天没有学习行为，计划停在第一周",
        "adjustment": "把第一周任务拆成每天 15 分钟能做完的小块",
        "expected_gain": "单周完成率从 0/2 提升到 1/2",
        "confidence": 0.7,
    })


def _seed_goal(session, user_id: str, description: str = "三个月掌握数据分析") -> LearningGoal:
    goal = LearningGoalRepository(session, user_id=user_id).create(
        user_id=user_id, description=description
    )
    session.commit()
    return goal


def _seed_plan(session, user_id: str, *, tasks: list[dict] | None = None, version: int = 1):
    goal = _seed_goal(session, user_id)
    plan = LearningPlanRepository(session, user_id=user_id).create(
        user_id=user_id, goal_id=goal.id, content={"rationale": "测试用"}, version=version
    )
    if tasks:
        PlanTaskRepository(session, user_id=user_id).create_many(
            user_id=user_id, plan_id=plan.id, tasks=tasks
        )
    session.commit()
    return goal, plan


# ---- l4_goal：定目标 / 查看 -------------------------------------------------


def test_l4_goal_creates_goal_and_offers_plan_button(client, session, provider):
    headers = auth_headers(client, "l4g_create")
    body = _send(client, headers, GOAL_TEXT)

    assert body["capability"] == "l4_goal"
    card = body["card"]
    assert card["kind"] == "l4_goal"
    assert card["description"] == "三个月掌握数据分析"
    # 「再做一件事」类按钮用 sends（前端发一句话），不走 actions 端点
    assert card["sends"] == [{"label": "生成周计划", "message": "生成周计划"}]
    assert business_calls(provider.task_types) == []   # 定目标不调业务模型（分流那一次除外）

    session.flush()
    goals = session.scalars(select(LearningGoal)).all()
    assert [g.description for g in goals] == ["三个月掌握数据分析"]


def test_l4_goal_without_description_asks_back(client, session, provider):
    """只说「帮我定个目标」没说定什么 → 反问一句，绝不建一个空目标。"""
    headers = auth_headers(client, "l4g_blank")
    body = _send(client, headers, "帮我定一个目标")

    assert body["card"]["kind"] == "notice"
    assert "具体一点" in body["reply"]
    session.flush()
    assert session.query(LearningGoal).count() == 0


def test_l4_goal_view_without_plan_points_at_the_next_step(client, session, provider):
    """有目标但还没计划 → 告诉用户差哪一步、并给他一句可以直接点的按钮。"""
    user = sign_in(client, "l4g_view")
    _seed_goal(session, user.user_id, "三个月掌握数据分析")

    body = _send(client, user.headers, "我的计划进展如何")

    assert body["capability"] == "l4_goal"
    assert body["card"]["kind"] == "notice"
    assert "三个月掌握数据分析" in body["reply"]
    assert body["card"]["sends"][0]["message"] == "生成周计划"


def test_l4_goal_view_returns_the_current_plan(client, session, provider):
    user = sign_in(client, "l4g_view2")
    _seed_plan(session, user.user_id, tasks=[{"week_index": 1, "subject": "第一周任务"}])

    body = _send(client, user.headers, "我的计划进展如何")

    assert body["card"]["kind"] == "l4_plan"
    assert body["card"]["tasks"][0]["subject"] == "第一周任务"
    assert "已完成" in body["reply"]


# ---- l4_plan：拆周计划 ------------------------------------------------------


def test_l4_plan_generates_weekly_tasks(client, session, provider):
    user = sign_in(client, "l4p_ok")
    _seed_goal(session, user.user_id)
    provider.rows.append(_plan_payload())

    body = _send(client, user.headers, PLAN_TEXT)

    assert body["capability"] == "l4_plan"
    card = body["card"]
    assert card["kind"] == "l4_plan"
    assert card["state"] == "ok"
    assert card["tasks"][0]["week_index"] == 1
    assert card["progress"] == {"total": 1, "done": 0, "pending": 1}
    assert "周任务" in body["reply"]

    session.flush()
    assert session.query(LearningPlan).count() == 1
    assert session.query(PlanTask).count() == 1


def test_explicit_goal_and_plan_are_completed_by_one_send_after_retry(client, session, provider, monkeypatch):
    from app.llm import gateway as gateway_module
    from app.workers.tasks import run_pending
    from tests.conftest import _TestingSession

    user = sign_in(client, "goal_then_plan")
    monkeypatch.setattr(settings, "worker_enabled", True)
    monkeypatch.setattr(gateway_module, "ModelGateway", lambda: ModelGateway(provider=provider))

    def unexpected_research(**kwargs):
        pytest.fail("a goal-and-plan request did not authorize web research")

    monkeypatch.setattr(turns.research, "advise", unexpected_research)
    provider.rows = [
        json.dumps({"capability": "l4_goal", "confidence": 0.95, "args": {
            "intent": "create", "goal": "统计推断", "plan_request": "生成四周学习计划",
        }}),
        "坏 JSON {",
        _plan_payload("练习区间估计"),
    ]
    request = {
        "message": "请建立学习统计推断的目标，并直接生成四周学习计划，每周最多两小时。",
        "send_id": str(uuid4()),
    }
    url = "/api/v1/agent/chat"
    accepted = client.post(url, json=request, headers=user.headers).raise_for_status().json()
    assert accepted["card"]["kind"] == "pending"
    with _TestingSession() as worker:
        assert run_pending(worker).retried == 1
    assert session.query(LearningGoal).filter_by(user_id=user.user_id).count() == 1
    assert session.query(LearningPlan).filter_by(user_id=user.user_id).count() == 0
    with _TestingSession() as worker:
        assert run_pending(worker).succeeded == 1
    replay = client.post(url, json=request, headers=user.headers).raise_for_status().json()
    plan = replay["messages"][-1]["card"]
    assert plan["kind"] == "l4_plan"
    assert plan["goal_description"] == "统计推断"
    assert plan["rules_snapshot"]["max_weeks"] == 4
    assert plan["rules_snapshot"]["weekly_minutes"] == 120
    assert session.query(LearningGoal).filter_by(user_id=user.user_id).count() == 1
    assert session.query(LearningPlan).filter_by(user_id=user.user_id).count() == 1


def test_plan_asks_which_active_goal_and_uses_the_selected_goal(client, session, provider):
    user = sign_in(client, "choose_active_goal")
    stats = _seed_goal(session, user.user_id, "统计推断")
    _seed_goal(session, user.user_id, "英语口语")
    provider.rows = [
        json.dumps({"capability": "l4_plan", "confidence": 0.95}),
        _plan_payload("练习置信区间"),
    ]
    first = _send(client, user.headers, "生成周计划")
    assert first["card"]["kind"] == "notice"
    assert "要为哪个目标" in first["reply"]
    assert session.query(LearningPlan).count() == 0
    button = next(item for item in first["card"]["sends"] if "统计推断" in item["label"])
    final = _send(client, user.headers, button["message"], first["conversation_id"])
    assert final["card"]["goal_description"] == "统计推断"
    assert session.query(LearningPlan).one().goal_id == stats.id
    assert provider.task_types.count("capability_routing") == 1


def test_l4_plan_attaches_materials(client, session, provider, monkeypatch):
    """拆完计划顺手联网找资料：来源清单附到计划卡上，默认一条都不入库。"""
    from app.agent import research as research_mod

    user = sign_in(client, "l4p_mat")
    _seed_goal(session, user.user_id)
    provider.rows.append(_plan_payload())
    monkeypatch.setattr(
        research_mod, "advise",
        lambda **kw: research_mod.ResearchResult(
            text="", state="ok",
            sources=[{"url": "https://a.example/x", "title": "资料 A",
                      "site": "example", "summary": "一段摘要"}],
            topic="三个月掌握数据分析",
        ),
    )

    body = _send(client, user.headers, PLAN_TEXT)

    card = body["card"]
    assert card["kind"] == "l4_plan"
    assert card["materials"] == [
        {"url": "https://a.example/x", "title": "资料 A", "site": "example",
         "summary": "一段摘要", "saved": False}
    ]
    assert card["materials_note"] == ""


def test_research_followup_plans_from_the_requested_materials_and_constraints(
    client, session, provider, monkeypatch,
):
    from app.agent import research

    user = sign_in(client, "l4p_from_research")
    _seed_goal(session, user.user_id)
    request = "我想学统计，先找三门课，再用这些课帮我排一个四周计划，每周只有两小时。"
    sources = [
        {"title": "概率入门课", "url": "https://example.test/probability", "site": "example.test"},
        {"title": "数据推断课", "url": "https://example.test/inference", "site": "example.test"},
    ]
    monkeypatch.setattr(
        research, "advise",
        lambda **kwargs: research.ResearchResult(text="找到课程。", topic="统计", sources=sources),
    )
    provider.rows = [json.dumps({"capability": "research", "confidence": 0.95, "args": {"topic": "统计"}})]
    found = _send(client, user.headers, request)
    button_message = found["card"]["sends"][0]["message"]
    provider.rows = [
        json.dumps({"capability": "l4_plan", "confidence": 0.95, "args": {"goal": "统计"}}),
        _plan_payload("学习概率入门课"),
    ]
    plan = _send(client, user.headers, button_message, found["conversation_id"])

    assert plan["card"]["kind"] == "l4_plan"
    assert plan["card"]["goal_description"] == "统计"
    assert "四周计划" in provider.plan_prompt and "每周只有两小时" in provider.plan_prompt
    assert all(source["title"] in provider.plan_prompt for source in sources)


@pytest.mark.parametrize("failure", ["before_plan", "after_plan"])
def test_authorized_research_plan_resumes_once_with_saved_sources(
    client, session, provider, monkeypatch, failure,
):
    from app.agent import research
    from app.agent.l4_orchestrator import L4Orchestrator
    from app.llm import gateway as gateway_module
    from app.workers.tasks import run_pending
    from tests.conftest import _TestingSession

    user = sign_in(client, f"research_chain_{failure}")
    monkeypatch.setattr(settings, "worker_enabled", True)
    monkeypatch.setattr(turns.websearch, "available", lambda: True)
    monkeypatch.setattr(gateway_module, "ModelGateway", lambda: ModelGateway(provider=provider))
    sources = [
        {"title": "概率课", "url": "https://example.test/probability", "site": "example.test"},
        {"title": "推断课", "url": "https://example.test/inference", "site": "example.test"},
    ]
    searches = []

    def advise(**kwargs):
        searches.append(kwargs["topic"])
        return research.ResearchResult(text="找到了两门课程。", topic="统计", sources=sources)

    monkeypatch.setattr(research, "advise", advise)
    original_generate = L4Orchestrator.generate_plan
    original_finish = turns.finish_turn

    def generate(self, **kwargs):
        if failure == "before_plan" and not failed:
            failed.append(True)
            raise RuntimeError("temporary planning failure")
        return original_generate(self, **kwargs)

    def finish(*args, **kwargs):
        if failure == "after_plan" and kwargs["card"]["kind"] == "l4_plan" and not failed:
            failed.append(True)
            raise RuntimeError("interrupted before writing back")
        return original_finish(*args, **kwargs)

    failed = []
    monkeypatch.setattr(L4Orchestrator, "generate_plan", generate)
    monkeypatch.setattr(turns, "finish_turn", finish)
    provider.rows = [
        json.dumps({"capability": "research", "confidence": 0.95, "args": {
            "topic": "统计", "plan_request": "用这两门课排四周计划", "source_count": 2,
        }}),
        json.dumps({"tasks": [
            {"week_index": 1, "subject": "学习概率", "source_ids": ["S1"]},
            {"week_index": 2, "subject": "学习推断", "source_ids": ["S2"]},
        ]}),
    ]
    request = {
        "message": "先找两门统计课，再用这两门课排四周计划，每周最多两小时。暂时别入库。不用等我确认再排四周计划。",
        "send_id": str(uuid4()),
    }
    url = "/api/v1/agent/chat"
    first = client.post(url, json=request, headers=user.headers).raise_for_status().json()
    cid = first["conversation_id"]
    assert first["card"]["kind"] == "pending"
    with _TestingSession() as worker:
        assert run_pending(worker).retried == 1
    pending = _read(client, user.headers, cid)["messages"][-1]["card"]
    assert pending["capability"] == "l4_plan"
    assert pending["restore"]["kind"] == "research"
    with _TestingSession() as worker:
        assert run_pending(worker).succeeded == 1

    replay = client.post(url, json=request, headers=user.headers).raise_for_status().json()
    result = replay["messages"][-1]
    plan = result["card"]
    assert plan["kind"] == "l4_plan"
    assert plan["rules_snapshot"]["weekly_minutes"] == 120
    assert plan["rules_snapshot"]["max_weeks"] == 4
    assert [material["url"] for material in plan["materials"]] == [source["url"] for source in sources]
    assert all(not material["saved"] for material in plan["materials"])
    assert "概率课" in result["content"] and "第 1 周" in result["content"]
    assert "推断课" in result["content"] and "第 2 周" in result["content"]
    assert searches == ["统计"]
    assert provider.task_types.count("plan_generation") == 1
    assert session.query(LearningPlan).filter_by(user_id=user.user_id).count() == 1


@pytest.mark.parametrize(("message", "paused"), [
    ("找两门统计课。", False),
    ("找两门统计课，先别排四周计划。", False),
    ("找两门统计课，暂不打算排四周计划。", False),
    ("找两门统计课，等我确认后再排四周计划。", True),
    ("找两门统计课，先给我看，再排四周计划。", True),
    ("找两门统计课，然后排四周计划。", True),
])
def test_research_only_and_incomplete_sources_do_not_start_a_plan(
    client, session, provider, monkeypatch, message, paused,
):
    from app.agent import research

    headers = auth_headers(client, "research_chain_partial")
    monkeypatch.setattr(research, "advise", lambda **kwargs: research.ResearchResult(
        text="找到一门。", topic="统计",
        sources=[{"title": "统计课", "url": "https://example.test/stats"}],
    ))
    provider.rows = [json.dumps({"capability": "research", "confidence": 0.95, "args": {
        "topic": "统计", "plan_request": "排四周计划", "source_count": 2,
    }})]
    result = _send(client, headers, message)
    assert result["card"]["kind"] == "research"
    assert bool(result["card"]["sends"]) == (not paused)
    if paused:
        assert result["card"]["research_plan"]["phase"] == "missing_source"
        assert "目前找到 1 份" in result["reply"] and "暂未生成计划" in result["reply"]
    assert "plan_generation" not in provider.task_types
    assert session.query(LearningGoal).count() == session.query(LearningPlan).count() == 0


@pytest.mark.parametrize("pause", ["confirmation", "missing_source", "both"])
@pytest.mark.parametrize("worker_enabled", [False, True])
def test_research_plan_resumes_from_conversation_with_prior_sources(
    client, session, provider, monkeypatch, pause, worker_enabled,
):
    from app.agent import research
    from app.llm import gateway as gateway_module
    from app.workers.tasks import run_pending
    from tests.conftest import _TestingSession

    user = sign_in(client, f"research_resume_{pause}_{worker_enabled}")
    monkeypatch.setattr(settings, "worker_enabled", worker_enabled)
    monkeypatch.setattr(turns.websearch, "available", lambda: True)
    monkeypatch.setattr(gateway_module, "ModelGateway", lambda: ModelGateway(provider=provider))
    sources = [
        {"title": "概率课", "url": "https://example.test/probability"},
        {"title": "推断课", "url": "https://example.test/inference"},
    ]
    searches = []

    def advise(**kwargs):
        searches.append(kwargs["question"])
        found = sources if pause == "confirmation" else [sources[len(searches) - 1]]
        return research.ResearchResult(text="找到了课程。", topic="统计", sources=found)

    monkeypatch.setattr(research, "advise", advise)
    provider.rows = [
        json.dumps({"capability": "research", "confidence": 0.95, "args": {
            "topic": "统计", "plan_request": "排四周计划", "source_count": 2,
        }}),
        json.dumps({"tasks": [
            {"week_index": 1, "subject": "学习概率", "source_ids": ["S1"]},
            {"week_index": 2, "subject": "学习推断", "source_ids": ["S2"]},
        ]}),
    ]
    condition = "用找到的课程排四周计划" if pause == "missing_source" else "等我确认后再排四周计划"
    first = _send(client, user.headers, f"找两门统计课，{condition}，每周最多两小时。")
    cid = first["conversation_id"]
    def complete_if_queued(response):
        if response["card"] and response["card"]["kind"] == "pending":
            with _TestingSession() as worker:
                assert run_pending(worker).succeeded == 1
        return _read(client, user.headers, cid)["messages"][-1]

    complete_if_queued(first)
    history = _read(client, user.headers, cid)
    paused = history["messages"][-1]["card"]
    assert paused["kind"] == "research"
    assert paused["research_plan"]["phase"] == ("missing_source" if pause == "both" else pause)
    assert session.query(LearningPlan).count() == 0
    followup = "确认，继续排计划" if pause == "confirmation" else "补找资料：优先中文课程"
    resumed = complete_if_queued(_send(client, user.headers, followup, cid))
    if pause == "both":
        assert resumed["card"]["research_plan"]["phase"] == "confirmation"
        assert session.query(LearningPlan).count() == 0
        resumed = complete_if_queued(_send(client, user.headers, "可以开始排计划了", cid))
    assert resumed["card"]["kind"] == "l4_plan"
    assert resumed["card"]["rules_snapshot"]["weekly_minutes"] == 120
    assert resumed["card"]["rules_snapshot"]["max_weeks"] == 4
    assert [item["url"] for item in resumed["card"]["materials"]] == [item["url"] for item in sources]
    assert len(searches) == (1 if pause == "confirmation" else 2)
    if pause != "confirmation":
        assert "优先中文课程" in searches[1] and "概率课" in searches[1]
    assert session.query(LearningPlan).count() == 1
    repeated = _send(client, user.headers, "确认继续排计划", cid)
    assert "没有等待" in repeated["reply"]
    assert session.query(LearningPlan).count() == 1


def test_research_plan_asks_which_paused_topic_before_saving(client, session, provider, monkeypatch):
    from app.agent import research

    headers = auth_headers(client, "research_resume_choose")
    monkeypatch.setattr(research, "advise", lambda **kwargs: research.ResearchResult(
        text="找到资料。", topic=kwargs["topic"],
        sources=[{"title": kwargs["topic"], "url": "https://example.test/course"}],
    ))
    provider.rows = [
        *[json.dumps({"capability": "research", "confidence": 0.95, "args": {
            "topic": topic, "plan_request": "排四周计划", "source_count": 1,
        }}) for topic in ("统计", "英语")],
        json.dumps({"tasks": [{"week_index": 1, "subject": "学习课程", "source_ids": ["S1"]}]}),
    ]
    first = _send(client, headers, "找一门统计课，等我确认再排四周计划。")
    cid = first["conversation_id"]
    _send(client, headers, "找一门英语课，等我确认再排四周计划。", cid)
    question = _send(client, headers, "确认继续排计划", cid)
    assert "统计" in question["reply"] and "英语" in question["reply"]
    assert session.query(LearningPlan).count() == 0
    result = _send(client, headers, "确认继续排计划：统计", cid)
    assert result["card"]["goal_description"] == "统计"
    assert session.query(LearningPlan).count() == 1


def test_research_plan_asks_for_missing_topic_then_uses_the_answer(client, session, provider, monkeypatch):
    from app.agent import research

    headers = auth_headers(client, "research_resume_topic")
    topics = []

    def advise(**kwargs):
        topics.append(kwargs["topic"])
        return research.ResearchResult(
            text="找到课程。", topic=kwargs["topic"],
            sources=[{"title": "统计课", "url": "https://example.test/stats"}],
        )

    monkeypatch.setattr(research, "advise", advise)
    provider.rows = [
        json.dumps({"capability": "research", "confidence": 0.95, "args": {
            "plan_request": "排四周计划", "source_count": 1,
        }}),
        json.dumps({"tasks": [{"week_index": 1, "subject": "学习课程", "source_ids": ["S1"]}]}),
    ]
    first = _send(client, headers, "先找一门课，再排四周计划，每周最多两小时。")
    assert "主题是" in first["reply"] and topics == []
    assert session.query(LearningGoal).count() == 0
    result = _send(client, headers, "主题是：统计", first["conversation_id"])
    assert topics == ["统计"]
    assert result["card"]["goal_description"] == "统计"
    assert result["card"]["rules_snapshot"]["weekly_minutes"] == 120


@pytest.mark.parametrize(("duration", "weekly", "minutes"), [
    ("四周", "只有两小时", 120),
    ("4 周的", "最多 90 分钟", 90),
    ("四周", "可用 1.5 小时", 90),
    ("四周", "可投入一小时十五分钟", 75),
    ("四周", "只能一个小时半", 90),
])
def test_plan_enforces_conversation_limits_after_model_drafting(
    client, session, provider, duration, weekly, minutes,
):
    user = sign_in(client, f"l4p_limits_{minutes}")
    _seed_goal(session, user.user_id)
    provider.rows = [
        json.dumps({"capability": "l4_plan", "confidence": 0.95}),
        json.dumps({"tasks": [{"week_index": week, "subject": f"第 {week} 周学习任务"}
                              for week in (1, 2, 3, 4, 5)]}),
    ]

    plan = _send(client, user.headers, f"帮我制定一个{duration}学习计划，每周{weekly}。")["card"]

    assert plan["kind"] == "l4_plan"
    assert plan["rules_snapshot"]["weekly_minutes"] == minutes
    assert plan["rules_snapshot"]["max_weeks"] == 4
    for week in range(1, 5):
        assert sum(task["minutes"] for task in plan["tasks"] if task["week_index"] == week) <= minutes
    assert all(task["week_index"] <= 4 for task in plan["tasks"])
    assert "1 个任务" in plan["note"]


def test_research_save_stores_checked_materials(client, session, provider, monkeypatch):
    """勾选入库：只存用户勾中的来源，其余保持未入库；抓取失败的跳过并计数。"""
    from app.agent import research as research_mod
    from app.domain.models.knowledge_item import KnowledgeItem
    from app.llm import websearch

    user = sign_in(client, "l4p_save")
    _seed_goal(session, user.user_id)
    provider.rows.append(_plan_payload())
    monkeypatch.setattr(
        research_mod, "advise",
        lambda **kw: research_mod.ResearchResult(
            text="", state="ok",
            sources=[
                {"url": "https://a.example/x", "title": "资料 A", "site": "example", "summary": ""},
                {"url": "https://b.example/y", "title": "资料 B", "site": "example", "summary": ""},
            ],
            topic="三个月掌握数据分析",
        ),
    )
    monkeypatch.setattr(
        websearch, "fetch",
        # `**kw` 是为了收下 `max_chars`：入库侧会传更大的上限（存全文，不是回灌模型）
        lambda url, **kw: {"ok": True, "title": "抓到的标题", "content": "正文内容" * 10, "error": ""},
    )

    body = _send(client, user.headers, PLAN_TEXT)
    cid = body["conversation_id"]
    key = body["card"]["key"]
    assert [m["saved"] for m in body["card"]["materials"]] == [False, False]

    resp = _action(client, user.headers, {
        "conversation_id": cid, "card_key": key,
        "action": "research.save", "target_id": "",
        "value": json.dumps(["https://a.example/x"]),
    })
    assert resp.status_code == 200, resp.text
    new_card = resp.json()["card"]
    flags = {m["url"]: m["saved"] for m in new_card["materials"]}
    assert flags["https://a.example/x"] is True
    assert flags["https://b.example/y"] is False

    session.flush()
    items = session.query(KnowledgeItem).all()
    assert len(items) == 1
    assert items[0].title == "资料 A"
    assert items[0].source == "manual"


def test_research_save_skips_failed_fetch(client, session, provider, monkeypatch):
    """抓取失败的那条跳过并说清楚，别假装存进去了。"""
    from app.agent import research as research_mod
    from app.domain.models.knowledge_item import KnowledgeItem
    from app.llm import websearch

    user = sign_in(client, "l4p_save_fail")
    _seed_goal(session, user.user_id)
    provider.rows.append(_plan_payload())
    monkeypatch.setattr(
        research_mod, "advise",
        lambda **kw: research_mod.ResearchResult(
            text="", state="ok",
            sources=[{"url": "https://a.example/x", "title": "资料 A", "site": "", "summary": ""}],
            topic="三个月掌握数据分析",
        ),
    )
    monkeypatch.setattr(
        websearch, "fetch",
        lambda url, **kw: {"ok": False, "title": "", "content": "", "error": "抓不到正文"},
    )

    body = _send(client, user.headers, PLAN_TEXT)
    resp = _action(client, user.headers, {
        "conversation_id": body["conversation_id"], "card_key": body["card"]["key"],
        "action": "research.save", "target_id": "",
        "value": json.dumps(["https://a.example/x"]),
    })
    assert resp.status_code == 200
    assert resp.json()["card"]["materials"][0]["saved"] is False
    assert "没抓到正文" in resp.json()["reply"]
    session.flush()
    assert session.query(KnowledgeItem).count() == 0


def test_l4_plan_without_goal_says_what_is_missing(client, session, provider):
    """没有目标时不能说「生成失败了」——那是与事实相反的提示，用户会以为模型坏了。"""
    headers = auth_headers(client, "l4p_nogoal")
    body = _send(client, headers, PLAN_TEXT)

    assert body["card"]["kind"] == "notice"
    assert body["card"]["title"] == "还没有学习目标"
    assert "先定一个目标" in body["reply"]
    assert business_calls(provider.task_types) == []   # 前提不足就别再调业务模型


COMPOSITE_TEXT = "我想学习人工智能，帮我收集整理相关的材料，制定一个学习计划"


def test_composite_request_creates_goal_then_plan(client, session, provider):
    """同一句里既给了目标又要求排计划 → 直接建目标再拆，不再反问「你想学什么」。

    用户已经说了要学什么，再问他一遍，本质上就是「没听懂关键词以外的话」。
    """
    headers = auth_headers(client, "l4p_composite")
    provider.rows.append(json.dumps({
        "capability": "l4_plan", "args": {"goal": "学习人工智能"},
        "confidence": 0.92, "reason": "用户给了目标并要求排计划",
    }))
    provider.rows.append(_plan_payload())

    body = _send(client, headers, COMPOSITE_TEXT)

    assert body["capability"] == "l4_plan"
    assert body["card"]["kind"] == "l4_plan", body["card"]
    session.flush()
    goals = session.query(LearningGoal).all()
    assert len(goals) == 1
    assert goals[0].description == "学习人工智能"


@pytest.mark.parametrize("worker_enabled", [False, True])
def test_unhandled_request_is_answered_not_dropped(client, session, provider, monkeypatch, worker_enabled):
    """做不到的那半句要明说。静默丢掉＝用户以为自己说了、系统当作没说。

    这里用「订机票」这种计划**不会**去做的诉求——守卫的是"不承诺就必须说清楚"，
    不能用「收集材料」（那条现在会被计划的主动收集承接，见下一条用例）。
    """
    headers = auth_headers(client, "l4p_unhandled")
    monkeypatch.setattr(settings, "worker_enabled", worker_enabled)
    provider.rows.append(json.dumps({
        "capability": "l4_plan", "args": {"goal": "学习人工智能"},
        "unhandled": ["帮我订一张去北京的机票"],
        "confidence": 0.9,
    }))
    provider.rows.append(_plan_payload())

    body = _send(client, headers, COMPOSITE_TEXT + "，另外帮我订一张去北京的机票")
    assert "订一张去北京的机票" in body["reply"]
    conv = _read(client, headers, body["conversation_id"])
    messages = conv["messages"]
    said = [m["content"] for m in messages if m["role"] == "assistant"]

    assert any("订一张去北京的机票" in text for text in said), said
    if worker_enabled:
        assert body["card"]["kind"] == "pending"
        assert "订一张去北京的机票" not in said[-1]
    else:
        assert said[-1] == body["reply"]
    # 顺序：说明必须跟在用户那句话之后。写在前面等于「你还没说完我就先解释」，
    # 读起来像系统自说自话（第一版就是插到了用户消息前面）。
    aside_at = next(
        i for i, m in enumerate(messages)
        if m["role"] == "assistant" and "订一张去北京的机票" in m["content"]
    )
    user_at = next(i for i, m in enumerate(messages) if m["role"] == "user")
    assert aside_at > user_at, "未承接说明排到了用户消息之前"


def test_collect_request_is_absorbed_when_plan_collects(client, session, provider, monkeypatch):
    """「帮我收集材料」被计划的主动收集承接后，不该再回一句「这件事我暂时做不了」。

    同一句话里既要计划、又要材料——计划拆完会顺手联网找资料，诉求已经被做了，
    再补一句「做不了」就是自相矛盾（这是上一轮交付时留下的已知边界）。
    """
    from app.agent import research as research_mod

    headers = auth_headers(client, "l4p_absorb")
    provider.rows.append(json.dumps({
        "capability": "l4_plan", "args": {"goal": "学习人工智能"},
        "unhandled": ["从网上收集人工智能的学习材料"],
        "confidence": 0.9,
    }))
    provider.rows.append(_plan_payload())
    monkeypatch.setattr(
        research_mod, "advise",
        lambda **kw: research_mod.ResearchResult(
            text="", state="ok",
            sources=[{"url": "https://a.example/x", "title": "资料 A", "site": "example"}],
            topic="学习人工智能",
        ),
    )

    body = _send(client, headers, COMPOSITE_TEXT)
    conv = _read(client, headers, body["conversation_id"])
    said = [m["content"] for m in conv["messages"] if m["role"] == "assistant"]

    assert not any("暂时做不了" in text for text in said), said
    assert body["card"]["kind"] == "l4_plan"
    assert body["card"]["materials"], "计划卡应带上主动收集的资料"


def test_l4_plan_degraded_keeps_user_informed(client, session, provider):
    user = sign_in(client, "l4p_bad")
    _seed_goal(session, user.user_id)
    provider.rows.append("这不是 JSON")

    body = _send(client, user.headers, PLAN_TEXT)

    assert body["card"]["kind"] == "l4_plan"
    assert body["card"]["state"] == "degraded"
    assert "失败" in body["reply"]


# ---- l4_deviation：偏离检查 -------------------------------------------------


def test_l4_deviation_without_plan(client, session, provider):
    headers = auth_headers(client, "l4d_noplan")
    body = _send(client, headers, DEVIATION_TEXT)

    assert body["capability"] == "l4_deviation"
    assert body["card"]["state"] == "no_plan"
    assert business_calls(provider.task_types) == []


def test_l4_deviation_ok_returns_signals_and_actions(client, session, provider):
    """有偏离时才调模型（本地无信号不调模型），并给出可操作的两个按钮。"""
    user = sign_in(client, "l4d_ok")
    _seed_plan(session, user.user_id, tasks=[{"week_index": 1, "subject": "第一周任务"}])
    provider.rows.append(_deviation_payload())

    body = _send(client, user.headers, DEVIATION_TEXT)

    card = body["card"]
    assert card["kind"] == "l4_deviation"
    assert card["state"] == "ok"
    assert card["signals"]["reasons"], "应该带上本地算出的偏离信号"
    assert card["analysis"]["adjustment"]
    assert card["plan_id"]
    assert business_calls(provider.task_types) == ["deep_reasoning"]
    assert "偏离信号" in body["reply"]


def test_l4_deviation_no_deviation_skips_the_model(client, session, provider):
    """本地统计没发现问题时不调模型——否则每次问一句都是一次白花的调用。"""
    user = sign_in(client, "l4d_clean")
    _seed_plan(session, user.user_id)          # 计划尚无任务，排除「主题脱节」那条信号
    # 造一次「刚刚发生过」的学习行为，把「连续无活动」那条信号也排除
    events.record(session, user_id=user.user_id, event_type=events.KNOWLEDGE_CREATED,
                  payload={"item_id": "x"})

    body = _send(client, user.headers, DEVIATION_TEXT)

    assert body["card"]["state"] == "no_deviation"
    assert business_calls(provider.task_types) == []


# ---- 卡片操作：保持原计划（快） ---------------------------------------------


def _attach_deviation_card(session, user_id: str, plan_id: str) -> tuple[str, str]:
    """构造「会话里已经有一张偏离卡」的状态，返回 (会话 id, 卡片 key)。

    真实路径下这张卡是偏离检查跑出来的；这里直接构造，是为了把「慢操作的后台管道」
    与「偏离检查能不能跑出结果」解耦——后者依赖模型输出，不该影响这条测试。
    """
    from app.agent.cards import l4_deviation_card
    from app.domain.repositories.conversation_repository import ConversationRepository

    repo = ConversationRepository(session, user_id=user_id)
    conversation = repo.create(user_id=user_id)
    key = "l4-dev-key-1"
    card = l4_deviation_card(
        key=key, state="ok", plan_id=plan_id,
        signals={"reasons": ["连续 7 天没有学习行为"], "plan_total": 1, "plan_done": 0},
        analysis={"root_cause": "门槛过高", "adjustment": "拆成每天 15 分钟",
                  "expected_gain": "完成率翻倍", "confidence": 0.7},
    )
    repo.append_message(conversation, "user", DEVIATION_TEXT, source=turns.SOURCE)
    repo.append_message(conversation, "assistant", "检测到偏离", source=turns.SOURCE, card=card)
    session.commit()
    return conversation.id, key


def test_keep_plan_records_the_preference(client, session, provider):
    user = sign_in(client, "l4d_keep")
    _goal, plan = _seed_plan(session, user.user_id, tasks=[{"week_index": 1, "subject": "第一周任务"}])
    cid, key = _attach_deviation_card(session, user.user_id, plan.id)

    resp = _action(client, user.headers, {
        "conversation_id": cid, "card_key": key,
        "action": "l4.adjustment.keep", "target_id": plan.id, "value": "kept",
    })

    assert resp.status_code == 200, resp.text
    assert "偏好" in resp.json()["reply"]
    # 拒绝也要留痕：L5 会用「用户曾拒绝过什么」避免重复打扰
    session.flush()
    decided = LearningEventRepository(session, user_id=user.user_id).list_recent(
        user.user_id, event_type=events.L4_ADJUSTMENT_DECIDED, limit=10
    )
    assert decided and decided[0].payload["accepted"] is False
    # 快操作不该产生后台任务
    assert session.query(TaskRun).filter(TaskRun.task_name == turns.TASK_NAME).count() == 0


def test_keep_plan_rejects_a_missing_plan(client, session, provider):
    user = sign_in(client, "l4d_keep_bad")
    _goal, plan = _seed_plan(session, user.user_id, tasks=[{"week_index": 1, "subject": "第一周任务"}])
    cid, key = _attach_deviation_card(session, user.user_id, plan.id)

    resp = _action(client, user.headers, {
        "conversation_id": cid, "card_key": key,
        "action": "l4.adjustment.keep", "target_id": "ghost-plan", "value": "kept",
    })
    assert resp.status_code == 422


# ---- 卡片操作：按建议重排（慢 → 后台） --------------------------------------


def test_replan_is_queued_when_worker_enabled(client, session, provider, monkeypatch):
    """慢操作不能在请求里等：先返回 pending 卡，把原卡存进 restore。"""
    monkeypatch.setattr(settings, "worker_enabled", True)
    user = sign_in(client, "l4d_apply")
    _goal, plan = _seed_plan(session, user.user_id, tasks=[{"week_index": 1, "subject": "第一周任务"}])
    cid, key = _attach_deviation_card(session, user.user_id, plan.id)

    resp = _action(client, user.headers, {
        "conversation_id": cid, "card_key": key,
        "action": "l4.adjustment.apply", "target_id": plan.id, "value": "accepted",
    })
    assert resp.status_code == 200, resp.text
    card = resp.json()["card"]

    assert card["kind"] == "pending"
    assert card["key"] == key, "key 不变，前端才能原地替换"
    assert card["restore"]["kind"] == "l4_deviation", "原卡要留着，失败时还原"
    assert card["action"]["name"] == "l4.adjustment.apply"

    session.flush()
    row = session.scalars(
        select(TaskRun).where(TaskRun.idempotency_key == turns.task_key(card["turn_id"]))
    ).first()
    assert row is not None and row.payload["kind"] == "action"


def test_replan_without_worker_runs_inline(client, session, provider):
    """没有 worker 就同步跑：慢，但一定出结果，不会留一张永远转圈的卡。"""
    user = sign_in(client, "l4d_apply_sync")
    _goal, plan = _seed_plan(session, user.user_id, tasks=[{"week_index": 1, "subject": "第一周任务"}])
    cid, key = _attach_deviation_card(session, user.user_id, plan.id)
    provider.rows.append(_plan_payload("重排后的第一周任务"))

    resp = _action(client, user.headers, {
        "conversation_id": cid, "card_key": key,
        "action": "l4.adjustment.apply", "target_id": plan.id, "value": "accepted",
    })
    assert resp.status_code == 200, resp.text
    card = resp.json()["card"]

    assert card["kind"] == "l4_plan"
    assert card["key"] == key
    assert card["version"] == 2                 # 重排 = 新版本，保留历史版本
    assert card["tasks"][0]["subject"] == "重排后的第一周任务"
    session.flush()
    assert session.query(TaskRun).filter(TaskRun.task_name == turns.TASK_NAME).count() == 0


def test_dead_replan_restores_the_original_card(client, session, provider, monkeypatch):
    """后台失败时把原卡还原回来并说明原因。

    否则用户会因为一次执行失败，把已经拿到的偏离分析也一起丢掉——
    那是比「失败」更糟的体验：他连自己刚才看到了什么都不知道了。
    """
    monkeypatch.setattr(settings, "worker_enabled", True)
    user = sign_in(client, "l4d_apply_dead")
    _goal, plan = _seed_plan(session, user.user_id, tasks=[{"week_index": 1, "subject": "第一周任务"}])
    cid, key = _attach_deviation_card(session, user.user_id, plan.id)

    resp = _action(client, user.headers, {
        "conversation_id": cid, "card_key": key,
        "action": "l4.adjustment.apply", "target_id": plan.id, "value": "accepted",
    })
    turn_id = resp.json()["card"]["turn_id"]

    session.flush()
    row = session.scalars(
        select(TaskRun).where(TaskRun.idempotency_key == turns.task_key(turn_id))
    ).first()
    row.status = "dead"
    row.last_error = "boom"
    session.commit()

    card = _read(client, user.headers, cid)["messages"][-1]["card"]
    assert card["kind"] == "l4_deviation", "原卡必须回来"
    assert card["key"] == key
    assert "可以再试一次" in card["note"]


def test_replan_on_the_wrong_card_is_rejected(client, session, provider):
    """动作只能在它自己那张卡上用：拿计划卡去发重排动作必须被拒。"""
    user = sign_in(client, "l4d_wrongcard")
    _seed_goal(session, user.user_id)
    provider.rows.append(_plan_payload())
    body = _send(client, user.headers, PLAN_TEXT)   # 得到一张 l4_plan 卡

    resp = _action(client, user.headers, {
        "conversation_id": body["conversation_id"], "card_key": body["card"]["key"],
        "action": "l4.adjustment.apply", "target_id": body["card"]["plan_id"], "value": "accepted",
    })
    assert resp.status_code == 422
    assert "不支持" in resp.json()["detail"]


def test_conversation_records_the_l4_exchange(client, session, provider):
    user = sign_in(client, "l4_hist")
    _seed_goal(session, user.user_id)
    provider.rows.append(_plan_payload())
    body = _send(client, user.headers, PLAN_TEXT)

    messages = session.get(Conversation, body["conversation_id"]).messages
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[-1]["card"]["kind"] == "l4_plan"
