"""统一对话编排：一句话进来，出去的是「一句回复 + 一张卡片」。

这是「对话即入口」的落点，它本身**不实现任何能力**，只做三件事：

1. **承接**：上一轮 L1 还在等澄清时，把这句话优先当成对追问的回答（见 router 的说明）。
2. **分发**：按 `CapabilityRoute` 把话交给对应的编排器 / 服务，或交给 `turns` 异步跑。
3. **收口**：把结果整理成统一卡片写回会话，前端只认卡片、不认能力细节。

模块分工（改之前先看清楚，免得把逻辑放错地方）：

- `router`   —— 一句话 → 一条 `CapabilityRoute`（意图判定）
- `turns`    —— 异步回合、结果写回、卡片内操作回流（耗时能力与可变状态）
- `cards`    —— 卡片协议与配套回复文案（前后端唯一契约）
- 本模块     —— 把上面三样拼起来，并决定「同步跑还是异步跑」

---

**谁负责追加消息？** 这里有一条容易踩的约定：

- 各能力**自己追加自己的消息**。`Orchestrator.chat` 会写 user+assistant；
  `L1Orchestrator.mine` 会写 user（以及在 clarify 时写追问）。它们先于本层落地，
  本层再补一条就会重复。
- 本层只负责**能力没写的那一条**：L1 命中/空库的结果消息、重能力的结果、
  知识录入、以及未接入能力的引导（统一走 `_append_exchange`）。

**同步还是异步？** `l2/l3/l5` 量级在十几秒到几分钟，交给 `turns` 入队后台跑
（前端先拿到一张 pending 卡）。但异步**依赖 worker**：`worker_enabled=False`
（测试、或某些只读部署）时后台没人干活，那样 pending 卡会永远转圈——
所以此时自动退回同步执行，慢，但一定有结果。

这些结果消息还有一个**结构性副作用**：它把 `source` 从 `l1` 换成了 `agent`，
于是下一轮挖掘的「连续澄清轮」计数会归零（见 `L1Orchestrator._l1_turn_count`）。
一条长会话里反复挖掘，追问预算才是各自独立的。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy.orm import Session

from app.domain.models.conversation import AgentSendReceipt

from app.agent import intake, linkgrab, turns
from app.agent.cards import (
    CHANNEL_TAG_CHAT,
    guide_card,
    knowledge_created_card,
    l1_clarify_card,
    l1_empty_card,
    l1_located_card,
    located_reply,
    note_empty_card,
    notice_card,
)
from app.agent.greeting import opening_for
from app.agent.l1_orchestrator import L1Orchestrator
from app.agent.orchestrator import Orchestrator
from app.agent.router import (
    FALLBACK_CAPABILITY,
    HISTORY_MAX_TURNS,
    CapabilityRoute,
    CapabilityRouter,
    is_note_command,
    is_suggestion_command,
    parse_note,
    strip_suggestion_lead,
)
from app.agent.turns import SOURCE
from app.core.config import settings
from app.domain.repositories.conversation_repository import (
    ConversationRepository,
    has_user_message,
)
from app.feedback import events
from app.ingestion.service import SOURCE_MANUAL, IngestionService
from app.llm.exceptions import LLMError
from app.llm.gateway import ModelGateway
from app.retrieval.embedding import build_embedding

# 一次最多抓几个链接。这不是「能识别几个」的限制，而是防呆上限：模型若把整段
# 消息里的网址都当成「要存的」，一轮就会连抓十几次、把对话拖住。超过的部分
# 不静默丢弃——回复里会说清还有几个没处理。
_MAX_LINKS_PER_TURN = 3


def _declared_links(route: CapabilityRoute, message: str) -> list[str]:
    """路由结论里「用户要我把这些网页存下来」的网址；空表示这次不抓正文。

    **判断权在模型**（`AGENT_ROUTE` 的 `args.url`）：整句是「存这个链接」还是
    「问你关于这个链接的看法」，只有读懂语义才分得清，字数、关键词都分不清
    （「你觉得这篇怎么样」比「存一下」还长）。

    **但一定要回原文核对。** 模型有时会把网址补全、改写，甚至凭印象给一个
    用户没发过的地址。抓一个他没给过的链接比不抓更糟：他以为自己存的是 A，
    库里却是 B。核对失败就当它没说过，退回按原文录入——用户写的话不会丢。
    """
    raw = (route.args or {}).get("url")
    candidates = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, list) else []
    urls: list[str] = []
    for item in candidates:
        url = str(item).strip()
        if url and url in message and url not in urls:
            urls.append(url)
    return urls[:_MAX_LINKS_PER_TURN]


# 录入渠道标记：写在 tags 里而不是 source 里，常量定义在 `cards`（两处共用，
# 且 copilot 已依赖 cards，不会成环）。
def _with_channel_tag(tags: list[str] | None) -> list[str]:
    """给对话录入口的条目补渠道标记，保留用户自己的标签。"""
    out = [t for t in (tags or []) if t]
    if CHANNEL_TAG_CHAT not in out:
        out.append(CHANNEL_TAG_CHAT)
    return out


# 纠正上一轮理解的说法。与 router 的 `_CORRECTION_WORDS` 同一套判断，
# 这里只负责把标记词后面的内容剥出来当新的 question。
_CORRECTION_MARKERS = ("我说的是", "不是这个意思", "你理解错", "不是这样")

# 确认期不接管的能力：这些是**对外部世界的明确动作**，跟「你读这本书是为了什么、
# 什么水平」没有关系。被接管就会答非所问——现场那次是把「我想读《三体》，能下吗」
# 答成了一张需求确认卡，因为它把「想读」当成了「阅读目标」这项答案。
#
# 为什么在这里按能力排除、而不是把 `_intake_wants` 的判据改严：
# 判据本身是对的（抽到了槽位才接管），问题在于「抽到槽位」不足以说明这句话
# 是在回答确认卡——用户完全可以一边在确认流程里，一边说「顺便帮我找本书」。
INTAKE_BYPASS = frozenset({"book_find", "research"})

_LEAVE_FLOW = re.compile(
    r"^(?:算了|换个话题|(?:先)?不聊(?:读书|这本(?:书)?)?(?:了)?|"
    r"(?:先)?不(?:用)?(?:找|做|测|继续)(?:了)?)(?=[，,。.!！；;\s]|$)"
)
_TEXT_REQUEST = re.compile(
    r"(?:^|[，,。！？；;])\s*(?:请|你|帮我|请你|请帮我|就)?\s*"
    r"(?:先(?:给我)?(?:复述|总结|解释|说一下|让我看看)|"
    r"(?:直接|只)(?:帮我)?(?:解释|复述|回答)|"
    r"(?:先)?(?:出(?:一|两|个|道)\S{0,4}题|举(?:一|个|两)\S{0,6}(?:例子|反例))|"
    r"(?:现在)?换(?:成|个)[^，,。！？；;]{0,24}(?:场景|例子)|"
    r"(?:我说错了|我记错了)[，,]|沿用[^，,。！？；;]{0,24}(?:场景|例子))"
)
_MORE_ACTIONS = re.compile(r"(?:然后|接着|再)\s*(?:帮我|请)?(?:记|存|搜|找|生成|同步|扫描|执行)")
_NOTE_EXAMPLE = re.compile(
    r"[，,。；;]\s*(?:(?:同时|然后|顺便|再)\s*)?(?:(?:给|帮)我\s*)?"
    r"(?P<request>举[^，,。！？；;]{0,40}(?:例子|反例|实例|一例)[^，,。！？；;]*)"
)
_EXAMPLE_REQUEST = re.compile(r"^(?:(?:再|同时|顺便|帮我|给我)[，,\s]*)*举")


def _strip_correction(text: str) -> str:
    """从「不对，我说的是 Y」里剥出 Y。

    找不到标记词就返回整句——用户可能只说了「不是这个意思」，
    那没有可用的新内容，调用方会按空串处理（保留旧槽位）。
    """
    body = (text or "").strip()
    for marker in _CORRECTION_MARKERS:
        if marker in body:
            body = body.split(marker, 1)[1]
            break
    else:
        return ""
    return body.lstrip("：:，,。. 、了").strip()

logger = logging.getLogger(__name__)

_TITLE_MAX = 256
_CLARIFICATION_SOURCE = "agent_clarification"
_OPTION_LABEL = re.compile(
    r"^(?:我\s*)?(?:就\s*)?(?:选择|选|要|用)?\s*(?:(?:方案|选项)\s*)?"
    r"(?P<label>[A-Z])(?=[，,:：、.。！？!?）)\s]|吧|$)[，,:：、.。！？!?）)\s]*",
    re.I,
)
_LISTED_OPTION = re.compile(
    r"(?:方案|选项)\s*(?P<named>[A-Z])(?![A-Za-z0-9])|"
    r"(?:^|[\n；;])\s*(?P<listed>[A-Z])\s*[、.．:：）)]",
    re.I,
)


@dataclass
class CopilotTurn:
    """一轮对话的结果。`card` 为空表示这是纯文本回合（闲聊、追问）。"""

    conversation_id: str
    capability: str
    reply: str
    card: dict | None = None
    state: str = "idle"
    decided_by: str = ""  # local | model | fallback

    def as_dict(self) -> dict:
        return {
            "conversation_id": self.conversation_id,
            "capability": self.capability,
            "reply": self.reply,
            "card": self.card,
            "state": self.state,
            "decided_by": self.decided_by,
        }


class Copilot:
    """对话入口的统一编排。`gateway` / `router` / `embedding` 均可注入（测试用假件）。"""

    def __init__(
        self,
        gateway: ModelGateway,
        session: Session,
        *,
        router: CapabilityRouter | None = None,
        embedding=None,
    ) -> None:
        self._gateway = gateway
        self._session = session
        self._router = router or CapabilityRouter(gateway, session)
        self._embedding = embedding

    # ---- 对外 ------------------------------------------------------------

    def start(self, *, user_id: str, conversation_id: str | None, fresh: bool = False) -> str:
        """开启或恢复一个会话，返回会话 id。

        **新会话由副驾先开口**（见 `greeting`）——用户还没说话就先接上话题，
        而不是对着一个空白输入框等人下指令。

        已经有消息的会话原样返回：刷新一次页面就多问候一句，是最容易被一眼看穿的
        「假智能」。判断「是不是新会话」用「有没有消息」而不是「有没有 id」——
        前端拿的 id 可能是过期或越权的，`_load_or_create` 会把它降级成新会话，
        那种情况同样是新会话、同样该开场。
        """
        repo = ConversationRepository(self._session, user_id=user_id)
        # 已有未发送草稿时保留其会话，单独为新输入分配会话。
        conversation = (
            repo.create(user_id) if fresh and not conversation_id
            else self._load_or_create(repo, user_id, conversation_id)
        )
        if not has_user_message(conversation):
            # 空会话（新建的，或 `_load_or_create` 复用来的）都要开场。复用来的先
            # 清掉旧开场白再重新生成——开场白读的是**当前**状态（在读哪本书、几处
            # 冲突），复用旧开场白会过时。判断用「有没有用户说过话」而不是「有没有
            # 消息」：只有开场白的会话也算空会话，同样该刷新。
            conversation.messages = []
            text, card = opening_for(
                self._session, user_id=user_id, conversation=conversation
            )
            repo.append_message(conversation, "assistant", text, source=SOURCE, card=card)
            self._session.commit()
        return conversation.id

    def handle(
        self, *, user_id: str, conversation_id: str | None, message: str,
        receipt: AgentSendReceipt | None = None,
    ) -> CopilotTurn:
        repo = ConversationRepository(self._session, user_id=user_id)
        conversation = self._load_or_create(repo, user_id, conversation_id)
        text = message.strip()
        leave_flow = _LEAVE_FLOW.match(text)
        text_request = bool(_TEXT_REQUEST.search(text)) and not _MORE_ACTIONS.search(text)
        if leave_flow:
            context = intake.IntakeContext.from_dict(conversation.reading_context)
            if context.awaiting:
                context.awaiting = False
                intake.save(self._session, conversation=conversation, ctx=context)
            if conversation.state in {"clarifying", "probing"}:
                repo.set_state(conversation, "idle")

        # 澄清态下不调模型分流：用户这句话极可能就是对追问的回答，
        # 再花一次调用猜意图既费钱又可能把澄清打断（命令式规则仍然生效）。
        clarifying = (conversation.state or "") == "clarifying"
        pending = self._pending_prompt(conversation)
        resume = turns.research_plan_resume(self._session, conversation=conversation, message=message)
        selection = (
            turns.plan_goal_selection(self._session, conversation=conversation, message=message)
            if resume is None else None
        )
        choice = resume if resume is not None else selection
        if choice is None:
            route = self._router.route(
                message, user_id=user_id, allow_model=not clarifying or text_request,
                history=self._recent_dialogue(conversation),
                pending=pending,
            )
            internal_args = {"_research_resume", "_selected_goal_id"}
            if internal_args.intersection(route.args):
                route = route.model_copy(update={"args": {
                    key: value for key, value in route.args.items() if key not in internal_args
                }})
        else:
            args, clarification = choice
            route = CapabilityRoute(
                capability="research" if resume is not None else "l4_plan",
                confidence=1.0, source="local",
                args=args, clarification=clarification, answers_pending=False,
            )
        if (
            route.capability == "l4_goal" and not route.clarification
            and route.args.get("intent") == "create" and route.args.get("goal")
            and turns.plan_delegated(message, route.args.get("plan_request"))
        ):
            route = route.model_copy(update={"capability": "l4_plan"})
        note_example = _NOTE_EXAMPLE.search(text) if route.capability == "knowledge_add" else None
        if note_example and not _TEXT_REQUEST.search(text[:note_example.start()]):
            text_request = False
        only_leaving = leave_flow and not text[leave_flow.end():].strip(" ，,。.!！；;\t\n")
        if choice is None and (only_leaving or (text_request and not route.clarification)):
            route = CapabilityRoute(
                capability=FALLBACK_CAPABILITY, confidence=1.0,
                reason="用户要求先给文字回复或退出当前流程", source="local",
            )

        # 用户提了、这次接不住的诉求：**说一句**，而不是让它在执行分支里静默消失。
        # 静默丢掉是这类误解最难查的形态——系统每一步都对，只有用户说的第三件事不见了。
        # 在结果消息写入后，再合并未处理的事项或插入一条独立说明。
        before = len(conversation.messages or [])

        # 阅读建议的**确认门禁**：缺项 / 用户在纠正 → 直接回一张确认卡，不开回合。
        # 放在这里而不是 preflight，是因为它不是「前提不满足」（那是失败），
        # 而是流程的下一步——用户答完这几项，自然就往下走了。
        early = None
        if route.clarification:
            early = (route.clarification, None)
        elif (text_request or leave_flow) and route.capability == FALLBACK_CAPABILITY:
            pass
        elif route.capability == "suggestion":
            early = self._suggestion_gate(
                conversation, user_id=user_id, message=message, route=route
            )
        elif conversation.state == "probing" and route.answers_pending is not False:
            # 等复述态：用户这句话就是对"用一句话说说它是什么"的回答。
            # 复述只能靠说话（卡片里的文本框要另开一套提交交互），
            # 所以这条路必须由对话入口接住，否则用户说完会被当成普通聊天。
            early = self._probe_recall(conversation, user_id=user_id, message=message)
        elif (
            route.source != "local"
            and route.capability not in INTAKE_BYPASS
            and route.answers_pending is not False
            and self._intake_wants(message, conversation)
        ):
            # 确认期接管：用户大概率是在回答「想解决什么 / 目标 / 水平」，而不是闲聊。
            # 判据见 `_intake_wants`——必须是"抽到了具体项"或"正缺那一项"，
            # 否则「今天天气不错」也会被当成答案塞进槽位，聊天就断了。
            #
            # 为什么是 `source != "local"` 而不是 `capability == "chat"`：
            # 本地规则命中的都是明确命令（记一条 / 同步 / 对比 / 通读…），必须放行；
            # 而模型分流可能把「怎么把它用到周会上」这种自由文本回答误判成
            # book_discuss / book_digest 之类的能力——若不接管，确认流程被跳过，
            # 用户等来的是一句「没确定要聊哪本书」，答非所问，看起来像系统没听懂。
            #
            # 为什么还要排除 `INTAKE_BYPASS`：找书 / 找资料是「去外面拿东西」的明确动作，
            # 与确认卡的三个槽位无关。接管它们会把「我想读《三体》，能下吗」
            # 答成一张「读这个主要是为了什么」的确认卡（现场就是这个现象）。
            early = self._suggestion_gate(
                conversation, user_id=user_id, message=message, route=route
            )

        queued = False
        if early is not None:
            reply, card = early
            if route.clarification:
                repo.append_message(conversation, "user", message, source=SOURCE)
                repo.append_message(conversation, "assistant", reply, source=_CLARIFICATION_SOURCE)
            else:
                self._append_exchange(repo, conversation, message, reply, card)
        elif self._runs_async(route.capability):
            # 开跑前先确认这事现在做得成：前提不满足就同步回提示卡，
            # 别先发 pending 卡、让后台跑一趟才发现做不了（用户会白等一个轮询周期）
            ready = turns.preflight(
                route.capability, user_id=user_id, session=self._session, args=route.args
            )
            if ready is not None:
                reply, card = ready
                self._append_exchange(repo, conversation, message, reply, card)
            else:
                reply, card = turns.start_turn(
                    self._session, user_id=user_id, conversation=conversation,
                    capability=route.capability, message=message, args=route.args,
                )
                queued = True
        else:
            method = self._handlers().get(route.capability)
            if method is None:
                reply, card = self._guide(
                    repo, conversation, user_id=user_id, message=message, route=route
                )
            else:
                reply, card = method(
                    repo, conversation, user_id=user_id, message=message, route=route
                )

        if note_example and (card or {}).get("kind") == "knowledge_created":
            reply = self._add_note_example(
                conversation, user_id=user_id, route=route, reply=reply,
                note=text[:note_example.start()], request=note_example.group("request"),
            )
        reply = self._report_unhandled(conversation, route, before, reply, card)
        turn = CopilotTurn(
            conversation_id=conversation.id,
            capability=route.capability,
            reply=reply,
            card=card,
            state=conversation.state or "idle",
            decided_by=route.source,
        )
        if receipt is not None:
            receipt.conversation_id = conversation.id
            receipt.response = turn.as_dict()
        self._session.commit()
        if queued:
            from app.workers import runner

            runner.nudge()
        self._emit_turn(user_id, route, card)
        return turn

    # ---- 分发 ------------------------------------------------------------

    @staticmethod
    def _runs_async(capability: str) -> bool:
        """重能力走后台。**必须有 worker 才敢异步**——没有 worker 的话 pending 卡永远不落地。"""
        return capability in turns.ASYNC_CAPABILITIES and settings.worker_enabled

    def _handlers(self) -> dict[str, object]:
        """已接入的能力。未登记的能力一律走引导卡。

        除了 `l1` / `knowledge_add` / `chat`（它们要写自己的消息），其余能力都走
        `_execute`：执行逻辑统一在 `turns.execute_capability`，本层只负责把结果落成消息。
        `l2/l3/l5/l4_plan/l4_deviation` 正常路径会被 `_runs_async` 拦到后台去，
        这里只在没有 worker 时兜底同步跑。
        """
        return {
            "l1": self._l1,
            "l2": self._execute,
            "l3": self._execute,
            "l4_deviation": self._execute,
            "l4_goal": self._execute,
            "l4_plan": self._execute,
            "l5": self._execute,
            "books": self._execute,
            "knowledge_add": self._knowledge_add,
            "weread_sync": self._execute,
            # 通读/推荐走 turns.execute_capability；讨论需要用户那句话原文当问题，
            # 单独一个 handler（execute_capability 的 args 契约装不下它）
            "book_digest": self._execute,
            "book_recommend": self._execute,
            "book_compare": self._execute,
            "book_find": self._execute,
            "book_discuss": self._book_discuss,
            "research": self._execute,
            "suggestion": self._execute,
            "chat": self._chat,
        }

    # ---- 能力实现 --------------------------------------------------------

    def _add_note_example(self, conversation, *, user_id, route, reply, note, request):
        """在录入回执里追加用户要求的例子，更新同一条历史消息。"""
        try:
            completion = self._gateway.chat(
                task_type="multi_turn_dialogue",
                messages=[
                    {"role": "system", "content": "围绕已记录的笔记，直接给用户要求的简短例子。只写例子，遵守字数和场景要求。"},
                    {"role": "user", "content": f"笔记：{note}\n要求：{request}"},
                ],
                user_id=user_id,
                session=self._session,
            )
            example = completion.text.strip()
        except LLMError:
            logger.info("note follow-up example unavailable")
            example = ""
        if not example:
            example = "例子暂时生成失败，可以单独再问一次。"
        reply = f"{reply}\n\n{example}"
        messages = list(conversation.messages)
        messages[-1] = {**messages[-1], "content": reply}
        conversation.messages = messages
        route.unhandled = [item for item in route.unhandled if not _EXAMPLE_REQUEST.match(item)]
        return reply

    def _chat(self, repo, conversation, *, user_id, message, route):
        """通用对话：消息由 Orchestrator 自己追加，本层不重复写。"""
        _conv, completion = Orchestrator(self._gateway, self._session).chat(
            user_id=user_id, conversation_id=conversation.id, message=message
        )
        return completion.text, None

    def _l1(self, repo, conversation, *, user_id, message, route):
        result = L1Orchestrator(self._gateway, self._session).mine(
            user_id=user_id, conversation_id=conversation.id, message=message
        )

        if result.state == "located":
            card = l1_located_card(result)
            reply = located_reply(result)
            # 结果消息由本层追加：L1 命中时自己只置状态、不写消息
            repo.append_message(conversation, "assistant", reply, source=SOURCE, card=card)
            return reply, card

        if result.state == "clarifying":
            # 追问由 L1 自己追加（source=l1），重复写会出现两条同样的提问。
            # 卡片只用于本轮即时渲染，不进历史——候选是瞬时的，结论才值得留。
            return result.question, l1_clarify_card(result)

        card = l1_empty_card()
        reply = result.question or card["note"]
        repo.append_message(conversation, "assistant", reply, source=SOURCE, card=card)
        return reply, card

    def _execute(self, repo, conversation, *, user_id, message, route):
        """执行能力并落消息。异步能力只在没有 worker 时走到这里（否则已被 `_runs_async` 拦下）。"""
        reply, card = turns.execute_capability(
            route.capability,
            user_id=user_id,
            session=self._session,
            gateway=self._gateway,
            key=str(uuid4()),
            args=route.args,
            # suggestion 要读会话里的确认结果；research 要拿用户原话当检索问题
            conversation_id=conversation.id,
            message=message,
        )
        self._append_exchange(repo, conversation, message, reply, card)
        return reply, card

    # ---- 阅读建议的确认门禁 ----------------------------------------------

    def _suggestion_gate(self, conversation, *, user_id, message, route):
        """确认门禁。返回 `(文案, 卡)` 表示还没到生成的时候；返回 `None` 表示可以生成。

        三种情况：

        1. **用户在纠正**（"不对，我说的是 X"）→ 覆盖 question，重出确认卡；
        2. 用户在这句话里顺带说清了某几项 → 补进槽位；
        3. 还缺项 → 重出确认卡。

        第 2 条有个坑必须挡住：**指令不是内容**。"确认，给我建议"如果被当成
        "想解决的问题"抽进槽位，后面所有建议都会围着这句空话打转。
        """
        from app.agent import intake

        ctx = intake.load(self._session, conversation=conversation, user_id=user_id)
        args = route.args or {}

        if args.get("correct"):
            corrected = _strip_correction(message)
            if corrected:
                intake.apply_answer(ctx, "question", corrected)
                intake.save(self._session, conversation=conversation, ctx=ctx)
                return self._intake_reply(ctx, prefix=f"好，改过来：{corrected}。")
            return None

        if args.get("skipped"):
            # 「别问了直接给建议」：只保留 question 一项必需，其余按默认处理。
            # 为什么不能全跳：没有「想解决什么」就没有检索 query，依据一定为空，
            # 那生成出来的只能是空话。所以跳过的边界是"枚举项可跳，问题本身不可跳"。
            ctx.skipped = True
            ctx.reduced_mode = True
            ctx.refresh_missing()

        slots = intake.extract_slots(message)
        if is_suggestion_command(message):
            # 指令不是内容。但「给我建议，怎么运用」里的后半句是内容——
            # 剥掉指令词，剩下的才该进 question，而不是整句丢弃（否则用户白说一遍）。
            stripped = strip_suggestion_lead(message)
            if stripped:
                slots["question"] = stripped
            else:
                slots.pop("question", None)
        if slots:
            intake.merge_slots(ctx, slots)

        if ctx.is_ready:
            # 槽位齐了：前置条件已满足，**直接生成**，不再让用户点「生成建议」。
            # 之前这里按路由分两支——suggestion 路由直接生成、chat 路由给确认卡，
            # 结果用户点完框框、打完字，还得再点一下「生成」才出结果，体验上像
            # 「系统明明懂了却不动手」。生成逻辑与 suggestion 路由共用
            # turns.execute_capability，避免两处各写一份。
            intake.save(self._session, conversation=conversation, ctx=ctx)
            reply, card = turns.execute_capability(
                "suggestion",
                user_id=user_id,
                session=self._session,
                gateway=self._gateway,
                key=str(uuid4()),
                args=route.args or {},
                conversation_id=conversation.id,
            )
            return reply, card
        reply, card = self._intake_reply(ctx)
        intake.save(self._session, conversation=conversation, ctx=ctx)
        return reply, card

    @staticmethod
    def _pending_prompt(conversation) -> str:
        if conversation.state == "probing":
            return "理解度小题，等用户用自己的话复述当前材料"
        context = intake.IntakeContext.from_dict(conversation.reading_context)
        if context.awaiting:
            labels = "、".join(intake.SLOT_LABELS.get(slot, slot) for slot in context.missing)
            return f"阅读确认，等用户补充{labels}"
        return ""

    def _intake_wants(self, message: str, conversation) -> bool:
        """这句话该不该当成「确认回答」而不是闲聊。

        两个条件同时满足才接管：

        1. 会话确实处在等作答状态（`awaiting`，只由"发过确认卡"置 True）；
        2. 这句话**要么抽到了具体确认项**（目标 / 水平 / 帮助类型 / 书名进度），
           **要么恰好缺「想解决的问题」**（自由文本，只能靠用户说）。

        只满足 1 不满足 2 的，就是闲聊——不能因为"正在确认"就把每句话都当答案。
        """
        try:
            from app.agent import intake

            ctx = intake.IntakeContext.from_dict(getattr(conversation, "reading_context", None))
            if not ctx.awaiting:
                return False
            if is_suggestion_command(message):
                return False  # 指令交给 suggestion 分支处理
            slots = intake.extract_slots(message)
            explicit = {k for k in slots if k != "question"}
            return bool(explicit) or "question" in ctx.missing
        except Exception:  # pragma: no cover - 读不出来就当没有进行中的确认
            return False

    def _probe_recall(self, conversation, *, user_id: str, message: str):
        """接住复述。返回 (文案, 卡)；返回 None 表示这句话不该当复述处理。"""
        from app.agent import probe

        record = probe.latest(self._session, user_id=user_id)
        if record is None or record.verdict:
            # 状态残留（比如记录已过期）：清掉标记，交回普通对话
            conversation.state = "idle"
            self._session.commit()
            return None

        answered = probe.answer_recall(
            self._session, user_id=user_id, probe_id=record.id, recall_text=message
        )
        if answered is None:
            conversation.state = "idle"
            self._session.commit()
            return None

        conversation.state = "idle"
        self._session.commit()
        card = turns.probe_verdict_card(answered)
        label = probe.VERDICT_LABELS.get(answered.verdict, "记下了。")
        return label, card

    def _intake_reply(self, ctx, *, prefix: str = ""):
        """构造确认卡与一句引导。**不调模型**——确认阶段不该花钱。

        卡片结构复用 `turns.intake_card`：同一张卡在两处各拼一遍，
        迟早会出现「开场那张有两个问题、追问那张只有一个」这种分叉。
        """
        from app.agent import intake

        card = turns.intake_card(ctx)
        labels = "、".join(intake.SLOT_LABELS.get(m, m) for m in ctx.missing)
        tail = f"还差{labels}——选一下就好。"
        return (f"{prefix}{tail}" if prefix else tail), card

    def _book_discuss(self, repo, conversation, *, user_id, message, route):
        """就通读过的书讨论一轮。消息由本层追加（执行体不写消息，与 `_execute` 同一分工）。"""
        reply, card = turns.execute_book_discuss(
            user_id=user_id,
            session=self._session,
            gateway=self._gateway,
            message=message,
            args=route.args,
        )
        self._append_exchange(repo, conversation, message, reply, card)
        return reply, card

    def _knowledge_add(self, repo, conversation, *, user_id, message, route):
        example = _NOTE_EXAMPLE.search(message)
        note = self._note_args(message[:example.start()] if example else message, route)
        history = conversation.messages or []
        if history and history[-1].get("source") == _CLARIFICATION_SOURCE and not is_note_command(message):
            content = self._resolve_note_selection(message, route.args.get("content"), history[-6:-1])
            if not content:
                reply = "我没对上要保存的内容。可以回选项字母，或用「记一下：…」发原文。"
                repo.append_message(conversation, "user", message, source=SOURCE)
                repo.append_message(conversation, "assistant", reply, source=_CLARIFICATION_SOURCE)
                return reply, None
            note["content"] = content
            note["title"] = content.splitlines()[0][:_TITLE_MAX]
        if not note["content"]:
            card = note_empty_card()
            self._append_exchange(repo, conversation, message, card["note"], card)
            return card["note"], card

        # **要不要抓正文是语义判断，结论在路由层。** 模型看完整句后给 `args.url`
        # 表示「用户要我把这个网页存下来」；只是引用了链接（问他怎么看、让你去那儿
        # 找东西）时它不给 url。这里不自己再判一次——用字数或关键词猜，
        # 就会出现「你觉得这篇怎么样（附链接）」被当成存链接、把用户的问题丢掉的错。
        links = _declared_links(route, message)
        if links:
            return self._add_from_links(
                repo, conversation, user_id=user_id, message=message, note=note, urls=links
            )

        service = IngestionService(self._session, self._embedding or build_embedding())
        item = service.add_knowledge(
            user_id=user_id,
            title=note["title"],
            content=note["content"],
            # 来源只表达「内容从哪来」，不表达「从哪个入口录进来」。
            # 口述记一条的内容来源就是 manual；来源是枚举（A 模块 6.1 白名单），
            # 多一个 "agent" 会让 stats.by_source 出现设计外的分类，
            # 也会让 grounding 的跳转分派多一个与 manual 完全相同的分支。
            # 「从对话录的」是**渠道**信息，放 tags，与「书籍摘录 / 微信读书」等同构。
            source=SOURCE_MANUAL,
            tags=_with_channel_tag(note["tags"]),
        )
        card = knowledge_created_card(item)
        reply = f"已记下：{item.title}"
        self._append_exchange(repo, conversation, message, reply, card)
        return reply, card

    def _add_from_links(self, repo, conversation, *, user_id: str, message: str, note: dict,
                        urls: list[str]):
        """把**用户要求存下来的**那些网址抓成正文入库。

        为什么值得单独一条路：**存一个网址本身没有意义**。库里躺着一个
        `https://…` 字符串，含义是「这条以后一条都检索不到」——看起来存了，
        用的时候什么都没存。抓成正文之后，它才真的进了知识库。

        抓不到就**不入库**并说明原因：宁可这次没存成，也不要塞一条空条目
        让用户以为已经收好了。
        """
        results = [
            linkgrab.save_url(
                session=self._session,
                user_id=user_id,
                url=url,
                tags=_with_channel_tag(note["tags"]),
                # 只存一个链接时把用户那句话一起存进去（他自己写了东西才有意义）。
                # 多个链接时一句话说不清属于哪条，各存各的正文。
                note=message if len(urls) == 1 else "",
            )
            for url in urls
        ]
        saved = [r for r in results if r["ok"]]

        if not saved:
            reason = (results[0]["error"] if results else "没认出网址")
            card = notice_card(
                title="这个链接没存下来",
                note=f"抓正文失败：{reason}。没有入库——只存一个网址以后检索不到。",
            )
            self._append_exchange(repo, conversation, message, card["note"], card)
            return card["note"], card

        if len(saved) == 1 and len(results) == 1:
            reply = f"已存下这篇：{saved[0]['title']}（正文约 {saved[0]['chars']} 字）"
        else:
            titles = "、".join(r["title"] for r in saved)
            reply = f"已存 {len(saved)} 条：{titles}"
        failed = len(results) - len(saved)
        if failed:
            reply += f"。另有 {failed} 个链接没抓到正文，没存"

        # 句子里还提到别的链接、但没算进「要存的」里（比如「存这个 A，顺便看看 B 讲了啥」）
        # → 说清没处理。静默跳过等于让用户以为都存好了。
        others = [u for u in linkgrab.extract_urls(message) if u not in urls]
        if others:
            reply += f"。另外还提到 {len(others)} 个链接，这次没存"

        # 多个链接时卡片只挂第一条：卡片是「去库里看」的入口，
        # 条数与标题已经在回复里说清了，再堆几张卡反而把消息流刷乱。
        card = knowledge_created_card(saved[0]["item"])
        self._append_exchange(repo, conversation, message, reply, card)
        return reply, card

    def _guide(self, repo, conversation, *, user_id, message, route):
        card = guide_card(route.capability)
        self._append_exchange(repo, conversation, message, card["note"], card)
        return card["note"], card

    # ---- 内部 ------------------------------------------------------------

    @staticmethod
    def _recent_dialogue(conversation, *, turns: int = HISTORY_MAX_TURNS) -> list[dict]:
        """取最近几轮对话，**只给分流用**。

        为什么只给分流：能力需要的是结构化上下文（槽位、卡片、库里的条目），
        把原始聊天记录塞给它们，等于让每个能力各自再实现一遍截断与取舍。
        分流需要的恰恰相反——它只要知道「刚才在说哪件事」，好把
        「再来一次」「那个呢」接住。

        消息条数由分流预算决定，单条文本由 `router._history_block` 裁剪。
        """
        picked: list[dict] = []
        for raw in reversed(conversation.messages or []):
            role = raw.get("role")
            content = str(raw.get("content") or "").strip()
            if role not in ("user", "assistant") or not content:
                continue
            picked.append({"role": role, "content": content})
            if len(picked) >= turns * 2:
                break
        return list(reversed(picked))

    @staticmethod
    def _append_exchange(repo: ConversationRepository, conversation, message: str,
                         reply: str, card: dict | None = None) -> None:
        """给「自己什么都不写」的能力补上 user + assistant 两条消息。

        与 `_l1` / `_chat` 的分工是互补的：那两个能力自己写了消息，本层就不插手；
        这里的能力（L2/L3/L5、知识录入、引导卡）什么都没写，两条都得本层补。
        写重了历史里会冒出两条一样的回复，写漏了历史就断片——两个方向都有测试锁着。
        """
        repo.append_message(conversation, "user", message, source=SOURCE)
        repo.append_message(conversation, "assistant", reply, source=SOURCE, card=card)

    @staticmethod
    def _load_or_create(repo: ConversationRepository, user_id: str, conversation_id: str | None):
        """取会话，取不到就新建。

        两种「取不到」都要当新建处理，且**不能抛错**：

        - 空 id：第一次说话。
        - 越权 id：仓储的 `_guard` 会抛 PermissionError。会话入口把它降级成「开新会话」——
          浏览器里留着一个别的账号（或已注销账号）的会话 id 是很正常的过期状态，
          为此回 500 说不过去；而静默开新会话也不会泄漏任何数据（拿到的是一张空会话）。
        """
        if conversation_id:
            try:
                found = repo.get(conversation_id)
            except PermissionError:
                logger.warning("conversation id 越权或已失效，改为复用空会话或新开会话")
                found = None
            if found is not None:
                return found
        # 空 id / 越权 id：优先复用最近的空会话（副驾开了场、用户还没说话），
        # 否则每次进工作台 / 点「新会话」都新建一条，空会话在历史列表里无限堆积。
        empty = repo.latest_empty(user_id)
        if empty is not None:
            return empty
        return repo.create(user_id=user_id)

    @staticmethod
    def _unhandled_note(route: CapabilityRoute, card: dict | None = None) -> str:
        """把「没接住的诉求」说成一句人话；没有就返回空串。

        不解释原因、不道歉：原因取决于具体能力，一句通用解释只会变成套话；
        用户真想知道会追问，那一轮通用对话会好好回答。

        **已被能力承接的诉求要先摘掉**：比如 l4_plan 拆完计划会顺手联网找资料，
        用户在同一句里说的「帮我收集材料」其实已经被做了，再回一句「这件事我暂时
        做不了」是自相矛盾。判断交给 `turns.absorbs_unhandled`——只有它知道这次
        到底收没收（同步路径有结果卡，异步路径按能力保守判）。
        """
        items = [str(s).strip().rstrip("。.；;，, ") for s in (route.unhandled or [])]
        items = [s for s in items if s]
        items = [s for s in items if not turns.absorbs_unhandled(route.capability, s, card=card)]
        if not items or route.capability == FALLBACK_CAPABILITY:
            return ""
        quoted = "、".join(f"「{s}」" for s in items)
        what = "这件事" if len(items) == 1 else "这两件事"
        return f"另外，{quoted}{what}我暂时做不了。"

    @staticmethod
    def _report_unhandled(
        conversation, route: CapabilityRoute, before: int, reply: str, card: dict | None = None
    ) -> str:
        """实时说明未处理的要求，也让说明在异步结果覆盖占位卡后仍然可见。"""
        note = Copilot._unhandled_note(route, card=card)
        if not note:
            return reply
        visible_reply = f"{reply}\n\n{note}" if reply else note
        messages = list(conversation.messages or [])
        if (
            (card or {}).get("kind") != "pending"
            and len(messages) > before
            and messages[-1].get("role") == "assistant"
        ):
            messages[-1] = {**messages[-1], "content": visible_reply}
            conversation.messages = messages
            return visible_reply
        at = len(messages)
        for index in range(max(0, before), len(messages)):
            if messages[index].get("role") == "user":
                at = index + 1
                break
        messages.insert(at, {"role": "assistant", "content": note, "source": SOURCE})
        conversation.messages = messages
        return visible_reply

    @staticmethod
    def _resolve_note_selection(message: str, candidate: object, history: list[dict]) -> str:
        """确认选项时，从提问之前的对话核对待保存原文。"""
        selection = message.strip()
        choice = _OPTION_LABEL.match(selection)
        candidate = candidate.strip() if isinstance(candidate, str) else ""
        texts = [str(item.get("content") or "") for item in history
                 if item.get("source") != _CLARIFICATION_SOURCE]
        if choice is None:
            if selection and selection == candidate and any(selection in text for text in texts):
                return selection
            return ""

        label = choice["label"].upper()
        content = selection[choice.end():].strip(" 。！？!?")
        if content in ("", "吧"):
            candidate_label = _OPTION_LABEL.match(candidate)
            if candidate_label and candidate_label["label"].upper() != label:
                return ""
            content = candidate[candidate_label.end():] if candidate_label else candidate
            content = content.strip(" 。！？!?")
        if not content:
            return ""
        for text in reversed(texts):
            options = list(_LISTED_OPTION.finditer(text))
            if not options:
                continue
            for index, option in enumerate(options):
                end = options[index + 1].start() if index + 1 < len(options) else len(text)
                if (option["named"] or option["listed"]).upper() == label and content in text[option.end():end]:
                    return content
            break
        return ""

    @staticmethod
    def _note_args(message: str, route: CapabilityRoute) -> dict:
        """取出要录入的 title / content / tags。

        **正文永远以用户原句为准**：`parse_note` 剥出来的那段是原文，
        模型给的 `args.content` 只在剥不出来时（用户没用引导词，但意图确实是记一条）
        兜底。顺序不能反——模型很擅长「顺手润色」，而记一条的全部价值就在于
        存下来的是他自己写的那句话，不是被改写过的版本。
        """
        args = route.args or {}
        parsed = parse_note(message)

        content = parsed["content"] or str(args.get("content") or "").strip()
        title = parsed["title"] or str(args.get("title") or "").strip()
        # 标签两处都要：原句里的 #标签 是用户显式写的，模型抽的标签是补充判断。
        # 合并去重，保留先出现的（用户的在前）。
        tags: list[str] = []
        raw_tags = args.get("tags")
        for item in [*parsed["tags"], *(raw_tags if isinstance(raw_tags, list) else [])]:
            text = str(item).strip()
            if text and text not in tags:
                tags.append(text)

        fallback_title = (content or "").strip().splitlines()[0] if content else ""
        return {
            "title": (title or fallback_title)[:_TITLE_MAX],
            "content": content,
            "tags": tags,
        }

    def _emit_turn(self, user_id: str, route: CapabilityRoute, card: dict | None) -> None:
        """埋点只记元数据：能力名、判定来源、置信度、卡片类型——正文与用户输入一律不进事件表。"""
        payload = {
            "capability": route.capability,
            "decided_by": route.source,
            "confidence": route.confidence,
            "card_kind": (card or {}).get("kind", ""),
        }
        events.record(self._session, user_id=user_id, event_type=events.AGENT_TURN, payload=payload)
        if route.source == "fallback":
            # 分流失败的样本留给规则调优：看到它对不上的那类说法，再补本地规则
            events.record(
                self._session,
                user_id=user_id,
                event_type=events.AGENT_ROUTE_MISSED,
                payload=payload,
            )
