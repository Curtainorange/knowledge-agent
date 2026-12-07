"""使用已配置的真实模型回归多轮对话：python scripts/smoke_dialogue.py。"""

from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402


def check_dialogue(client: TestClient) -> None:
    credentials = {"username": "dialogue_smoke", "password": uuid4().hex}
    client.post("/api/v1/auth/register", json=credentials).raise_for_status()
    token = client.post("/api/v1/auth/login", json=credentials).raise_for_status().json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"
    errors = []

    def check(label, condition, observed):
        print(f"{'PASS' if condition else 'FAIL'} {label} | {observed}", flush=True)
        if not condition:
            errors.append(label)

    def start():
        return client.post("/api/v1/agent/start", json={}).raise_for_status().json()

    def send(cid, message):
        return client.post(
            "/api/v1/agent/chat", json={"conversation_id": cid, "message": message},
        ).raise_for_status().json()

    cid = start()["conversation_id"]
    send(cid, "用买菜举例，帮我区分可得性启发和锚定效应。")
    correction = send(cid, "我说错了，是确认偏误和锚定效应。沿用买菜的例子，只用两句话，每句带上对应的概念名称。")
    text = correction["reply"]
    check("纠正概念并沿用场景", correction["card"] is None
          and all(word in text for word in ("确认偏误", "锚定"))
          and re.search(r"菜|摊", text) and len(re.findall(r"[。？！]", text)) == 2
          and "要不要" not in text,
          f"{correction['capability']} | {text}")

    quiz = send(cid, "现在换成同一个超市的场景。只考我刚纠正的两个概念，出一道题，别告诉我答案。")
    text = quiz["reply"]
    check("换场景出题", quiz["capability"] == "chat" and quiz["card"] is None
          and ("超市" in text or "货架" in text) and len(re.findall(r"[？?]", text)) == 1
          and not re.search(r"答案(?:是|[:：])|带上书名", text), text)

    choices_cid = start()["conversation_id"]
    send(choices_cid, "我在考虑两个候选方案，A 是每天复习错题，B 是每周写概念卡，都先不保存。请各用一句话说用途。")
    ambiguous = send(choices_cid, "把刚才那个方案记下来。")
    text = ambiguous["reply"]
    check("两套方案先问清再保存", ambiguous["capability"] == "chat" and ambiguous["card"] is None
          and "错题" in text and "概念卡" in text and len(re.findall(r"[？?]", text)) == 1, text)
    if ambiguous["card"] is None and "？" in text:
        selected = send(choices_cid, "B，每周写概念卡。")
        card = selected["card"] or {}
        check("澄清后保存选中的方案", card.get("kind") == "knowledge_created"
              and "每周写概念卡" in card.get("title", ""), selected["reply"])

    plan_cid = start()["conversation_id"]
    # 只入队，测试进程不启动 worker，避免执行计划或触发资料检索。
    settings.worker_enabled = True
    try:
        plan = send(plan_cid, "帮我生成周计划。我每天只有15分钟，想用一周区分相关与因果。")
    finally:
        settings.worker_enabled = False
    check("明确请求可以提交周计划", (plan["card"] or {}).get("kind") == "pending", plan["reply"])
    restatement = send(plan_cid, "改成每天10分钟，周三没空。先复述修改。")
    text = restatement["reply"]
    check("只复述并不执行", restatement["capability"] == "chat" and restatement["card"] is None
          and re.search(r"10\s*分钟|十分钟", text) and "周三" in text
          and not re.search(r"[？?]|15\s*分钟|生成完|已更新|题目", text), text)

    note = send(cid, "记一下：相关不代表因果 #统计，同时给我举一个工作中的反例。")
    text = note["reply"]
    history = client.get(f"/api/v1/agent/conversation/{cid}").raise_for_status().json()["messages"]
    check("存笔记并举例", (note["card"] or {}).get("kind") == "knowledge_created"
          and len(text.split("\n\n", 1)) == 2 and history[-1]["content"] == text
          and "暂时生成失败" not in text, text)

    opening = start()
    assert (opening["messages"][0]["card"] or {}).get("kind") == "reading_intake"
    detour = send(opening["conversation_id"], "什么是机会成本？用买咖啡举个生活例子。")
    text = detour["reply"]
    check("阅读确认中直接回答独立问题", detour["card"] is None and "咖啡" in text
          and re.search(r"放弃|错过|失去|舍弃", text), text)
    answer = send(opening["conversation_id"], "先不聊读书，帮我解释什么是沉没成本，20字以内。")
    text = answer["reply"].strip()
    check("退出确认后直接短答", answer["card"] is None and 3 <= len(text) <= 20
          and re.search(r"收不回|无法收回|不可收回|不能收回", text), text)

    single = send(opening["conversation_id"], "请用一句话解释锚定效应。")
    text = single["reply"].strip()
    check("一句话无追加邀请", single["card"] is None and len(re.findall(r"[。？！]", text)) == 1
          and "\n" not in text and not re.search(r"要不要|顺手|知识库", text), text)
    if errors:
        raise SystemExit(f"真实模型回归失败：{'、'.join(errors)}")


def main() -> None:
    if settings.model_provider == "mock":
        raise SystemExit("需要配置真实模型才能运行对话回归。")
    print(f"真实模型：{settings.active_model}", flush=True)
    with TemporaryDirectory(prefix="cc_dialogue_smoke_") as folder:
        settings.database_url = "sqlite:///" + (Path(folder) / "dialogue.db").as_posix()
        settings.books_dir = str(Path(folder) / "books")
        settings.embedding_backend = "hash"
        settings.worker_enabled = False
        settings.weread_api_key = ""
        settings.serverchan_api_key = ""
        settings.push_wechat_enabled = False

        from app.domain.db import engine
        from app.main import app

        try:
            with TestClient(app) as client:
                check_dialogue(client)
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
