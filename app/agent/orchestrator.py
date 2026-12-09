"""最小对话 orchestrator：会话 → 检索知识上下文 → 网关 → 回写。

P0 的聊天流（不接 L1~L5 的卡片式能力，那些走对话入口 copilot）。
这里负责让「闲聊 / 提问」也带上认知副驾的人设与用户已存的知识上下文，
而不是一个对自己知识库一无所知的裸 LLM。
"""
from __future__ import annotations

import logging
import re

from sqlalchemy.orm import Session

from app.domain.models.conversation import Conversation
from app.domain.repositories.conversation_repository import ConversationRepository
from app.domain.repositories.knowledge_repository import KnowledgeRepository
from app.llm.completion import Completion
from app.llm.exceptions import LLMError
from app.llm.gateway import ModelGateway
from app.llm.prompts import COPILOT_PERSONA
from app.retrieval.embedding import build_embedding
from app.retrieval.retriever import Retriever

logger = logging.getLogger(__name__)

# 闲聊时注入知识库上下文的最多条目数：够让模型「懂你」，又不至于把整库倒进上下文
_CHAT_CONTEXT_TOP_K = 3
# 每条注入上下文的正文截断长度（字符）
_CHAT_CONTEXT_SNIPPET = 160
# 按 UTF-8 字节限制聊天历史，给提示词、知识摘要和模型回复预留空间。
_CHAT_HISTORY_BYTES = 48 * 1024
_SENTENCE_COUNT = re.compile(r"(?<![不别勿])(?:用|只说|只写)\s*([一二两三123])\s*句")
_CHAR_LIMIT = re.compile(r"(?:不超过|最多)\s*(\d{1,4})\s*个?字|(\d{1,4})\s*个?字以内")
_RESTATEMENT = re.compile(r"(?:^|[，,。！？；;])\s*(?:请|你)?\s*(?:先|只)(?:帮我)?复述")
_SENTENCE_END = re.compile(r"[。！？!?]+|\.(?=\s|$)")
_SENTENCE_NUMBERS = {"一": 1, "二": 2, "两": 2, "三": 3, "1": 1, "2": 2, "3": 3}


class Orchestrator:
    def __init__(
        self,
        gateway: ModelGateway,
        session: Session,
        retriever: Retriever | None = None,
    ) -> None:
        self._gateway = gateway
        self._session = session
        self._retriever = retriever  # 惰性构建，测试可注入假件

    def chat(self, *, user_id: str, conversation_id: str | None, message: str) -> tuple[Conversation, Completion]:
        """执行一轮对话：取/建会话 → 追加用户输入 → 注入人设与知识上下文 → 调网关 → 追加助手回复。

        返回 (会话, 完成结果)。会话需由调用方统一 commit 事务。
        """
        repo = ConversationRepository(self._session, user_id=user_id)
        conversation = repo.get(conversation_id) if conversation_id else None
        if conversation is None:
            conversation = repo.create(user_id=user_id, state="idle")

        repo.append_message(conversation, "user", message)
        history = conversation.messages or []

        messages = self._build_messages(user_id, message, history)
        completion = self._gateway.chat(
            task_type="multi_turn_dialogue",
            messages=messages,
            user_id=user_id,
            session=self._session,
        )
        correction = self._format_correction(message, completion.text)
        if correction:
            try:
                revised = self._gateway.chat(
                    task_type="multi_turn_dialogue",
                    messages=[
                        *messages,
                        {"role": "assistant", "content": completion.text},
                        {"role": "user", "content": f"重写上一条，仅给正文。{correction}"},
                    ],
                    user_id=user_id,
                    session=self._session,
                )
                if revised.text.strip() and not self._format_correction(message, revised.text):
                    completion = revised
            except LLMError:
                logger.info("chat format correction unavailable")
        repo.append_message(conversation, "assistant", completion.text)
        return conversation, completion

    # ---- 内部 ------------------------------------------------------------

    @staticmethod
    def _format_correction(message: str, reply: str) -> str:
        """仅在用户明确指定格式且初稿不符时，提出一次修改指令。"""
        text = reply.strip()
        corrections = []
        if match := _SENTENCE_COUNT.search(message):
            expected = _SENTENCE_NUMBERS[match[1]]
            count = sum(bool(part.strip()) for part in _SENTENCE_END.split(text))
            if count != expected or (expected == 1 and "\n" in text):
                corrections.append(f"恰好写{expected}个完整句子，每句单独以句号结尾。")
        if match := _CHAR_LIMIT.search(message):
            limit = int(match[1] or match[2])
            if len(text) > limit:
                corrections.append(f"全部回复不超过{limit}字，标点也计入。")
        if _RESTATEMENT.search(message) and ("？" in text or "?" in text):
            corrections.append("只复述当前请求指定的内容，去掉问题、旧话题及额外说明。")
        return "".join(corrections)

    @staticmethod
    def _clean_history(history: list[dict]) -> list[dict]:
        """只发送 role/content，超出预算时从最近的完整轮次开始。"""
        remaining = _CHAT_HISTORY_BYTES
        newest_first = []
        complete = 0
        for message in reversed(history or []):
            role = message.get("role", "user")
            content = message.get("content", "") or ""
            size = len(content.encode("utf-8")) + 16  # 为每条消息的角色和边界留余量
            if newest_first and size > remaining:
                return newest_first[:complete][::-1]
            newest_first.append({"role": role, "content": content})
            remaining -= size
            if role == "user":
                complete = len(newest_first)
        return newest_first[::-1]

    def _knowledge_context(self, user_id: str, message: str) -> str:
        """检索用户知识库中与当前话题相关的条目，拼成一段简短上下文。

        任何异常（无条目 / 向量不可用 / 检索抛错）都静默降级为空串：
        闲聊不该因为检索挂掉而整轮失败。
        """
        try:
            krepo = KnowledgeRepository(self._session, user_id=user_id)
            items = {i.id: i for i in krepo.list_active(user_id)}
            if not items:
                return ""
            retriever = self._retriever or Retriever(build_embedding())
            top = retriever.retrieve(message, user_id=user_id, top_k=_CHAT_CONTEXT_TOP_K)
        except Exception as exc:  # pragma: no cover - 防御性兜底
            logger.warning("chat knowledge context skipped: %s", exc)
            return ""

        lines: list[str] = []
        for hit in top:
            item = items.get(hit.item_id)
            if item is None:
                continue
            snippet = (item.raw_content or "").replace("\n", " ").strip()[:_CHAT_CONTEXT_SNIPPET]
            lines.append(f"- {item.title}：{snippet}")
        if not lines:
            return ""
        return (
            "以下是你知识库里与当前话题可能相关的内容，供参考（不要逐字复述，"
            "除非用户问起）：\n" + "\n".join(lines)
        )

    def _build_messages(self, user_id: str, message: str, history: list[dict]) -> list[dict]:
        """组装发往模型的完整消息：人设 + 知识上下文 + 干净历史。"""
        persona = COPILOT_PERSONA.text
        if _RESTATEMENT.search(message):
            persona += "当前回合只复述用户指定的条件；如果这条消息已给出条件，直接复述，不夹带前文的题目或安排。"
        head: list[dict] = [{"role": "system", "content": persona}]
        context = self._knowledge_context(user_id, message)
        if context:
            head.append({"role": "system", "content": context})
        return [*head, *self._clean_history(history)]
