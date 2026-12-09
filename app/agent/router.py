"""统一对话入口的能力路由（「对话即入口」的分流层）。

用户只用说话，这一层负责把这句话分派到某个已有能力上。两条路径：

1. **模型判定（主路径）**：每次都由模型看整句判断意图并抽参数。本地规则
   （`_match_local`）只作为一条**先验线索**随 prompt 送出，不是结论。
2. **本地兜底**：两种情况下本地规则才成为结论——会话处于澄清态（这句话就是
   对追问的回答，不是新意图），或模型不可用（调用失败 / 输出无法解析）。

**为什么不再让关键词独占。** 规则只看得见它认识的那几个词，看不见句子里剩下的
部分，也无法表达「我可能漏了」。把「命中」当成「看懂」，在「生成周计划」这种整句
只有一条命令的说法上没问题；一旦句子夹带内容（「我想学人工智能，帮我收集整理
材料，制定一个学习计划」），它就会把用户说出的目标整句丢掉。代价也不对等：
多问一次模型是几十毫秒加一点点钱，判错能力却是去做一件用户没要求的事
（甚至往知识库里写东西）。

这与 L1/L4/L5 的既有约定一致：判不准就退到最保守的分支。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.llm.exceptions import LLMError
from app.llm.gateway import ModelGateway
from app.llm.prompts import AGENT_ROUTE
from app.llm.structure import JsonParseError, parse_structured

logger = logging.getLogger(__name__)

Capability = Literal[
    "l1", "l2", "l3",
    "l4_goal", "l4_plan", "l4_deviation",
    "l5", "knowledge_add", "weread_sync", "books",
    "book_digest", "book_discuss", "book_recommend", "book_compare", "book_find", "research",
    "suggestion", "chat",
]

KNOWN_CAPABILITIES: tuple[str, ...] = (
    "l1", "l2", "l3",
    "l4_goal", "l4_plan", "l4_deviation",
    "l5", "knowledge_add", "weread_sync", "books",
    "book_digest", "book_discuss", "book_recommend", "book_compare", "book_find", "research",
    "suggestion", "chat",
)

# 未识别 / 判定不明确时的归宿。**所有兜底都落到这里**。
FALLBACK_CAPABILITY = "chat"

# 模型分流的置信度门禁：低于这个值的判定不执行能力、回落通用对话。
# 判错一个能力的代价远大于多聊一轮——尤其 knowledge_add（往库里写）、
# research / book_find（联网检索）这类有副作用的动作，做错了就是往用户数据里塞噪音。
# 落回 chat 不丢信息（通用对话自带知识库上下文），只是把「没听懂」显式交给下一轮。
# 这是「判不准就退到最保守分支」的落地。阈值依赖真实模型的 confidence 分布，
# 真机验证后可按需再调（Mock 测不出真实 confidence 的取值习惯）。
MIN_MODEL_CONFIDENCE = 0.5

# 目前已经真正接进对话的能力。其余能力路由层认得、但由 copilot 回一张「去哪儿」的引导卡，
# 而不是假装做完了——「路由认得」与「能力已接入」必须分开，否则用户会以为功能坏了。
WIRED_CAPABILITIES: frozenset[str] = frozenset({
    "l1", "l2", "l3", "l4_goal", "l4_plan", "l4_deviation", "l5",
    "knowledge_add", "weread_sync", "books",
    "book_digest", "book_discuss", "book_recommend", "book_compare", "book_find", "research",
    "suggestion", "chat",
})


@dataclass(frozen=True)
class CapabilitySpec:
    """能力目录项：对话入口要怎么向用户呈现这个能力。

    `example` 不只是文案——它是快捷入口发出的原文，**必须能被本地规则命中**，
    否则「点一下按钮」会退化成一次模型调用，结果还不确定。新增能力时先补规则，
    再把示例写进来（`tests/test_agent_router.py` 会逐条验证这件事）。

    `href` 是该能力的**原页面**：未接入对话时它就是引导卡的落点；
    已接入对话后仍留着，用作卡片上的「在原页面查看」深链（完整视图比卡片更全）。
    """

    capability: str
    label: str
    example: str
    href: str = ""


CAPABILITY_CATALOG: tuple[CapabilitySpec, ...] = (
    CapabilitySpec("l1", "按线索找回", "之前存的那段讲查询优化的内容"),
    CapabilitySpec("knowledge_add", "记一条", "记一下：B+树更适合范围查询 #数据库"),
    CapabilitySpec("l2", "冲突检测", "扫描知识冲突", "conflicts.html"),
    CapabilitySpec("l3", "认知简报", "生成认知简报", "brief.html"),
    CapabilitySpec("l4_goal", "学习目标", "帮我定一个学习目标：三个月掌握数据分析", "l4.html"),
    CapabilitySpec("l4_plan", "拆周计划", "生成周计划", "l4.html"),
    CapabilitySpec("l4_deviation", "偏离检查", "检查我有没有偏离计划", "l4.html"),
    CapabilitySpec("l5", "健康诊断", "诊断我的学习状态", "l5.html"),
    CapabilitySpec("weread_sync", "同步微信读书", "同步微信读书", "books.html"),
    CapabilitySpec("books", "书架", "我的书架里有什么", "books.html"),
    CapabilitySpec("book_digest", "通读一本书", "通读《三体》"),
    CapabilitySpec("book_discuss", "聊书", "聊聊这本书"),
    CapabilitySpec("book_recommend", "推荐书籍", "推荐几本书"),
    # 全网找书：用户要的是**库外**那本书本身（含资源在哪），不是库里的条目。
    # example 必须被本地规则命中（test_agent_router 会逐条验证）。注意这只是
    # **hint 覆盖率**，不是判据：`route()` 默认 allow_model=True，hint 只塞进 prompt
    # 供模型参考，模型可以推翻。「找本」命中 _FIND_BOOK_VERBS，且「书」是书籍词。
    CapabilitySpec("book_find", "全网找书", "帮我找本心理学的书"),
    # 示例必须被本地规则命中（test_agent_router 会逐条验证）：
    # "材料" + "找" 命中 _RESEARCH_WORDS / _RESEARCH_VERBS
    CapabilitySpec("research", "找学习材料", "帮我找一些学人工智能的材料"),
    # example 命中 _COMPARE_WORDS 的「对比」且含「书」
    CapabilitySpec("book_compare", "对比两本书", "对比这两本书"),
    # example 必须被本地规则命中（test_agent_router 会逐条验证）：
    # "确认，给我建议" 命中 _SUGGEST_WORDS 里的「给我建议」
    CapabilitySpec("suggestion", "按依据给建议", "确认，给我建议"),
)


def capability_spec(name: str) -> CapabilitySpec | None:
    """按能力名取目录项（引导卡与快捷入口共用，避免两处各写一份文案）。"""
    for spec in CAPABILITY_CATALOG:
        if spec.capability == name:
            return spec
    return None


class CapabilityRoute(BaseModel):
    """一次分流的结论。

    `source` 由路由层填写，不属于模型输出契约；模型若漏给或乱给都会被 `_coerce` 收拾干净。

    `unhandled` 是**用户提了、但这次接不住的诉求**，每条是一句可以直接给用户看的话
    （不是内部标签）。它的存在理由很实际：路由的产物只有一个能力名，天生装不下
    第二件事；装不下如果就静默丢掉，用户看到的是「我说了收集材料，它只回我拆好了计划」。
    让模型把没接住的那半句**说成一句人话**带回，比另开一次调用去组织语言便宜得多。
    """

    capability: Capability = FALLBACK_CAPABILITY
    args: dict = Field(default_factory=dict)
    confidence: float = 0.0
    reason: str = ""
    unhandled: list[str] = Field(default_factory=list)
    clarification: str = ""
    answers_pending: bool | None = None
    source: str = "model"  # local | model | fallback

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data):
        """把模型的自由输出收敛成合法路由。

        分流是「每次都跑」的链路，模型偶尔给个 `confidence: "高"`、`args: []` 或者
        编一个不存在的能力名，都不该让整轮对话失败——这里一律就地修正，
        修不动就退到通用对话（`source` 保持 model，由调用方决定怎么记日志）。
        """
        if not isinstance(data, dict):
            return {"capability": FALLBACK_CAPABILITY, "confidence": 0.0}
        fixed = dict(data)
        if not isinstance(fixed.get("args"), dict):
            fixed["args"] = {}
        try:
            fixed["confidence"] = min(1.0, max(0.0, float(fixed.get("confidence") or 0.0)))
        except (TypeError, ValueError):
            fixed["confidence"] = 0.0
        name = str(fixed.get("capability") or "").strip()
        fixed["capability"] = name if name in KNOWN_CAPABILITIES else FALLBACK_CAPABILITY
        if not isinstance(fixed.get("reason"), str):
            fixed["reason"] = ""
        fixed["unhandled"] = _clean_unhandled(fixed.get("unhandled"))
        question = fixed.get("clarification")
        question = question.strip()[:180] if isinstance(question, str) else ""
        fixed["clarification"] = re.sub(r"[？?](?=[^？?]*[？?])", "，", question)
        if not isinstance(fixed.get("answers_pending"), bool):
            fixed["answers_pending"] = None
        return fixed


_UNHANDLED_MAX_ITEMS = 2
_UNHANDLED_MAX_CHARS = 80


def _clean_unhandled(raw) -> list[str]:
    """收拾「没接住的诉求」。

    三种脏数据都会出现：单个字符串（模型偷懒没包成数组）、超长（它把整段解释塞进来）、
    重复（两句话说同一件事）。除了收拾，还要**限条数**——一次对话里冒出一堆
    「这件事我也做不了」，比不说更像推卸。

    单个字符串直接丢：`reason` 已经是一句话了，再收一条只会让回复重复。
    """
    if not isinstance(raw, list):
        return []
    items: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()[:_UNHANDLED_MAX_CHARS]
        if text and text not in items:
            items.append(text)
    return items[:_UNHANDLED_MAX_ITEMS]


# ---- 本地命令式规则 --------------------------------------------------------
#
# 只认「下达式」说法，不做语义理解——语义交给模型。刻意写窄：宁可漏判（落到模型），
# 也不要误判（把闲聊当成「扫描冲突」执行）。

# 「记一条内容」的引导词。命中后会剥掉，剩下的部分才是正文。# 按长度倒序匹配：否则「帮我记录一下」会被更短的「帮我记」截走，正文里剩个「录一下」。
_NOTE_VERBS = tuple(sorted((
    "帮我记录一下", "帮我记一下", "帮我记一条", "帮我记录", "帮我记",
    "记录下来", "记录一下", "记录一条",
    "记一下", "记一条", "记一记", "记下", "存一下", "收录一条",
), key=len, reverse=True))

_SCAN_WORDS = ("扫描", "扫一下", "扫一遍", "检测", "检查", "查一下", "看看", "有没有", "找找")
_CONFLICT_WORDS = ("冲突", "矛盾", "打架", "不一致")

# L4 拆成三个能力（而不是一个 l4 + 子参数），因为**异步是按能力名判定的**，
# 而这三件事的速度差了一个数量级：定目标是本地写库、拆计划调一次模型、
# 偏离检查在 reasoning=on 上跑。合成一个能力就没法给它们各自选同步还是异步。
_GOAL_VERBS = ("定", "设", "立", "制定", "换一个", "我想学", "我要学", "帮我规划")
_PLAN_WORDS = ("周计划", "学习计划", "计划")
_PLAN_VERBS = ("生成", "拆", "重排", "重新排", "安排", "规划", "制定")
# 偏离检查要「偏离类词」或「计划 + 检查类动词」；后者刻意不含「生成/拆」，
# 否则「生成周计划」会被抢走
_DEVIATION_WORDS = ("偏离", "跑偏", "没按计划", "没跟上", "进度落后", "执行情况")
_DEVIATION_VERBS = ("检查", "看看", "有没有按", "怎么样", "如何")
# 纯查看（不产生副作用）也归 l4_goal：它和「定目标」都是同步、不调模型、围绕同一份数据，
# 为一次本地查询单开一个能力不值得
_PLAN_VIEW_WORDS = ("我的计划", "计划进展", "计划是什么", "计划怎么样", "目标有哪些", "我的目标")

# 「定目标」的引导词：剥掉之后剩下的才是目标描述。按长度倒序，避免长词被短词截断。
_GOAL_TRIGGERS = tuple(sorted((
    "帮我定一个学习目标", "帮我定个学习目标", "帮我制定学习目标", "帮我设定学习目标",
    "帮我定一个目标", "帮我定个目标", "帮我规划一下", "帮我规划",
    "定一个学习目标", "定个学习目标", "设置学习目标", "设定学习目标",
    "定一个目标", "定个目标", "我想学", "我想学习", "我要学", "换一个目标",
), key=len, reverse=True))

_RECALL_PREFIXES = ("帮我找", "找一下", "找找", "找回", "搜一下", "之前存", "之前记", "记得我")
_RECALL_MARKERS = ("那条", "那本", "那段", "那篇", "记得我存", "记得我记")

_BOOK_WORDS = ("书架", "阅读记录", "阅读日志", "读了什么", "读了哪些")
_SYNC_WORDS = ("微信读书", "微信阅读", "weread")
# 找外部材料（research）。与 L1 的分界是**有没有指向外部**：
# 「找材料 / 找课程 / 找论文」是去网上找；「找回我以前存的那条」是在库里找。
# 所以这里要求出现研究类名词，而不是只凭「找」这个动词——否则所有 L1 都会被它抢走。
_RESEARCH_WORDS = (
    "材料", "资料", "课程", "教材", "论文", "书单", "公开课", "网课", "学习资源", "文献",
)
_RESEARCH_VERBS = ("找", "收集", "整理", "推荐", "查", "搜", "有哪些", "有什么", "列一下")
# 两本书对比（C 模块）：只认明确的比较说法，避免把「这本书和那本有什么区别」
# 这类闲聊式提问也拉进来——那种时候用户往往还没让我读过其中一本。
_COMPARE_WORDS = ("对比", "比较", "比一比", "差异", "区别")

# 全网找书（book_find）：用户要的是**库外**那本书本身，不是库里的条目。
# 与三个邻居的分界各有一条硬条件：
# - 与 L1：库内 vs 库外。出现「书架 / 库里 / 我存的」一律判 L1——那是在找回自己的东西。
# - 与 research：要的是**某一本书**，不是一个主题的材料，所以书籍词是硬条件。
# - 与 book_recommend：推荐是在他自己的书架里挑，出现「推荐 / 书单」就不抢。
_FIND_BOOK_VERBS = (
    "找本", "找一本", "找几本", "找些书", "找书", "搜书", "想读",
    # 用「哪里」而不是「哪有」：「哪里有《X》」里「哪」和「有」中间隔着「里」，
    # 「哪有」是匹配不上的（真机踩过一次）。「哪里」把「哪里能下 / 哪里有 / 哪里可以下」全覆盖。
    "哪里", "在哪下", "下载", "电子版", "资源",
)
# 「只记得情节 / 不记得书名」是最典型的找书场景：连书名都没有。
# 它和「按书名查资源」是同一件事的前后两步，归同一个能力。
_FIND_BOOK_CLUES = ("不记得书名", "记不清书名", "忘记书名", "想不起书名", "记得情节", "只记得")
_FIND_BOOK_INNER = ("书架", "库里", "知识库", "我存", "之前存", "我记", "笔记里")
_FIND_BOOK_EXCLUDE = ("推荐", "书单")

# 阅读建议（B 模块）。三条规则都刻意写窄：
# - 只认「明确要建议」的说法。宽泛的「怎么办 / 我该做啥」不在此列——那可能只是闲聊，
#   误判会白花一次模型调用，而且会绕过"先确认"的门禁。
# - 「确认」只在短句里认（≤12 字）：长句里的"确认"多半是在确认别的事。
_SUGGEST_WORDS = ("给我建议", "给点建议", "给个建议", "出个建议", "帮我建议", "按这些给建议")
_SUGGEST_CONFIRM = ("确认", "就这样", "可以了", "开始吧", "没问题")
# 跳过确认：允许，但结果必须挂「未确认」标识（置信度上限 0.6，见 grounding）
_SKIP_CONFIRM_WORDS = ("别问了", "不用问了", "直接给", "跳过确认")
# 纠正上一轮的理解：只认明确短语。「不对」单独出现不认——它可能是对任何事的否定。
_CORRECTION_WORDS = ("我说的是", "不是这个意思", "你理解错", "不是这样")

_TAG_PATTERN = re.compile(r"#([^\s#]{1,16})")
# 书名只认《》形式：自然语言里的裸书名没法可靠切出来，宁缺毋滥
_BOOK_TITLE_PATTERN = re.compile(r"《([^《》]{1,80})》")
_TITLE_MAX = 40
_GOAL_MAX = 256

# ---- 本地规则的定位：先验，不是判官 -----------------------------------------
#
# 这些规则现在只做两件事：
#
# 1. 给模型一条**先验**（「按字面词看像是 X」），让它有据可依地推翻或采纳；
# 2. 模型不可用时兜底，避免一次调用失败就让整轮对话变成「看不懂」。
#
# 曾经这里还有一条 `_is_bare_command`：整句只有一条命令时让本地规则独占，
# 零模型调用。它省下的是几十毫秒，代价是「命中」被当成「看懂」——
# 句子一长，规则看不见的部分就被静默丢掉。现在这条独占规则已经移除，
# 但那几条**豁免**的洞见保留下来，因为它们仍然成立：
#
#   「记一下：…」的引导词后面是正文，「给我建议，怎么用到周会上」后面是问题本身。
#   这类句式的边界很清楚，交给模型重新组织反而会**改写原文**。
#
# 对应的做法不是让规则独占，而是让正文永远从原句里剥（`parse_note`），
# 模型的 args 只在剥不出来时兜底（见 `copilot._note_args`）。


def _has_any(text: str, words: tuple[str, ...]) -> bool:
    return any(word in text for word in words)


def _looks_like_book_find(text: str) -> bool:
    """是不是「去外面找那本书」。只做先验，判得窄——模型可以推翻。

    判窄的代价是有些说法会落到 chat / research，收益是不会把「找回我自己那条笔记」
    误判成「去网上找一本书」。后者更贵：它会绕过库内检索、白花一次联网检索。
    """
    if _has_any(text, _FIND_BOOK_INNER) or _has_any(text, _FIND_BOOK_EXCLUDE):
        return False
    if _has_any(text, _FIND_BOOK_CLUES):
        return True
    # 书名号本身就是「在说某本书」的强信号：「我想读《三体》」里没有「书」字。
    has_book = ("书" in text) or ("《" in text) or ("epub" in text.lower())
    if not has_book:
        return False
    return _has_any(text, _FIND_BOOK_VERBS)


def _link_args(text: str) -> dict:
    """整句基本就是链接时，给出「要存的网址」；否则空 dict。

    这个 args 只在两种场合生效：给模型的**先验参考**，以及模型不可用时的
    兜底执行（`_match_local` 的产物直接成为结论）。**主路径上它不是判官**——
    模型看到整句会自己判断这是「存链接」还是「问看法」，可以推翻它。

    判得窄（`linkgrab.is_url_only`）是故意的：误判成「存链接」会把用户
    真正说的话丢掉，而漏判最多是多问一次模型。
    """
    from app.agent import linkgrab

    if not linkgrab.is_url_only(text):
        return {}
    urls = linkgrab.extract_urls(text)
    if not urls:
        return {}
    return {"url": urls[0] if len(urls) == 1 else urls}


def is_suggestion_command(text: str) -> bool:
    """这句话是「要建议 / 确认 / 跳过」的指令，而不是他的问题本身。

    为什么要在 `copilot` 里判断：确认阶段用户会说"确认，给我建议"，
    如果把这句当内容去抽「想解决的问题」，槽位里就会躺着一句"确认，给我建议"，
    后续建议全会围着这句空话打转。**指令不是内容**，必须分开。
    """
    t = (text or "").strip()
    if not t:
        return False
    if _has_any(t, _SUGGEST_WORDS) or _has_any(t, _SKIP_CONFIRM_WORDS):
        return True
    return len(t) <= 12 and _has_any(t, _SUGGEST_CONFIRM)


def strip_suggestion_lead(text: str) -> str:
    """从「给我建议，怎么运用」里剥掉指令词，返回剩余内容；纯指令返回空串。

    用户常把指令和内容说在一句话里——「给我建议，怎么把它用到周会上」。
    若整句当指令、把「想解决的问题」一并丢弃，用户等于白说了一遍问题，
    系统还得回头再问一遍。剥掉指令词，剩下的才该进 question。

    只剥明确的指令短语（`_SUGGEST_WORDS` / `_SKIP_CONFIRM_WORDS`），
    不剥「确认 / 就这样」这类普通词——「确认一下这个概念」里的「确认」是内容。
    """
    body = (text or "").strip()
    for word in sorted(_SUGGEST_WORDS + _SKIP_CONFIRM_WORDS, key=len, reverse=True):
        body = body.replace(word, " ")
    body = re.sub(r"[，,：:。.、；;！!？?\s]+", " ", body).strip()
    # 剥完只剩纯确认词（或几乎没剩）→ 说明用户只是确认，没有新内容
    if body in _SUGGEST_CONFIRM or len(body) < 2:
        return ""
    return body


def is_note_command(text: str) -> bool:
    """判断用户是否用了明确的笔记录入引导词。"""
    return text.strip().startswith(_NOTE_VERBS)


def parse_note(text: str) -> dict:
    """把「记一下：XXX #标签」拆成录入知识库需要的 title / content / tags。

    触发词只剥掉一次且必须在开头；`#标签` 从正文里剔除后去重保序。
    正文为空说明用户其实没说记什么，调用方应据此拒绝写入，别落一条空条目。
    """
    body = (text or "").strip()
    for verb in _NOTE_VERBS:
        if body.startswith(verb):
            body = body[len(verb):].lstrip("：:，,。.、 ")
            break

    tags: list[str] = []
    for found in _TAG_PATTERN.findall(body):
        if found not in tags:
            tags.append(found)
    body = _TAG_PATTERN.sub("", body).strip()

    if not body:
        return {"title": "", "content": "", "tags": tags}

    first_line = next((line.strip() for line in body.splitlines() if line.strip()), body)
    return {"title": first_line[:_TITLE_MAX], "content": body, "tags": tags}


def parse_goal(text: str) -> str:
    """从「帮我定一个学习目标：三个月掌握数据分析」里剥出目标描述。

    和 `parse_note` 同一套路：剥掉开头的引导词与紧随的分隔符，剩下的就是正文。
    剥空了说明用户没说清要定什么目标，调用方据此反问一句，而不是建一个空目标。
    """
    body = (text or "").strip()
    for trigger in _GOAL_TRIGGERS:
        if body.startswith(trigger):
            body = body[len(trigger):]
            break
    return body.lstrip("：:，,。.、 ").strip()[:_GOAL_MAX]


def parse_book_title(text: str) -> str:
    """从「通读《三体》」里剥出书名；没有《》就返回空串，由执行层出选择卡。

    和 `parse_goal` 同一套路：书名只在《》里认，裸书名没法可靠切出来。

    这不算「用关键词猜语义」：书名号是确定性的语法标记，`《》` 之间就是书名本身，
    不存在歧义。而「找本心理学的书」里的「心理学」是自由文本，切出来是猜，所以那类
    抽取一律交给模型（见 `AGENT_ROUTE` 的 `book_find.args.tags`）。
    """
    found = _BOOK_TITLE_PATTERN.findall(text or "")
    return found[0].strip() if found else ""


def _match_local(text: str) -> CapabilityRoute | None:
    """命令式快路径。命中返回路由，未命中返回 None（交给模型）。"""
    def hit(capability: str, reason: str, **args) -> CapabilityRoute:
        return CapabilityRoute(
            capability=capability, args=args, confidence=1.0, reason=reason, source="local"
        )

    # 1. 记一条内容 —— 优先级最高：它带副作用，且开头词就是强信号
    if is_note_command(text):
        return hit("knowledge_add", "以「记一条」类引导词开头", **_link_args(text))

    # 1.1 整句基本就是一个网址 —— **先验**判「用户要存这个链接」。
    #     为什么必须在这里：裸链接里常带英文词，会撞上后面的能力
    #     （`/course/…` 撞 research 的「课程」，`/papers/…` 撞「论文」），
    #     被判成「去找资料」就完全做反了——用户已经把资料给到眼前了。
    #     为什么只是先验、且判得很窄：要分辨「存这个链接」和「问你关于这个链接的
    #     看法」，只能靠读懂语义，字数和关键词都分不清（「你觉得这篇怎么样」比
    #     「存一下」还长）。所以这里只在整句几乎只有网址时出手，其余交给模型。
    link_args = _link_args(text)
    if link_args:
        return hit("knowledge_add", "整句基本就是一个链接，初判为「存这个链接」", **link_args)

    # 1.5 阅读建议（B 模块）—— 排在其它能力之前：用户明确要建议 / 确认 / 纠正时，
    #     若被"计划""冲突"之类的词抢走，系统就会去做一件他没要求的事。
    if _has_any(text, _CORRECTION_WORDS):
        return hit("suggestion", "识别到纠正上一轮的理解", correct=True)
    if _has_any(text, _SUGGEST_WORDS):
        return hit(
            "suggestion", "识别到请求阅读建议",
            skipped=_has_any(text, _SKIP_CONFIRM_WORDS),
        )
    if _has_any(text, _SKIP_CONFIRM_WORDS) and "建议" in text:
        return hit("suggestion", "识别到跳过确认直接要建议", skipped=True)
    if len(text) <= 12 and _has_any(text, _SUGGEST_CONFIRM):
        return hit("suggestion", "识别到确认并请求建议")

    # 2. 同步微信读书
    if _has_any(text, _SYNC_WORDS) and ("同步" in text or "拉取" in text):
        return hit("weread_sync", "识别到同步微信读书")

    # 2.4 全网找书（book_find）—— 排在 research 与 L1 之前。
    #     排在 research 前：像「找几本书单」这种说法两边都够得着，但用户要的是书本身，
    #     不是一份材料清单。
    #     排在 L1 前：L1 的条件是 `text.startswith("找")`，会直接把「找本心理学的书」截走。
    if _looks_like_book_find(text):
        return hit("book_find", "识别到要找库外的书")

    # 2.5 找外部学习材料（research）—— 必须排在 L1 与书籍之前：
    #     「帮我找一些学人工智能的材料」开头是「帮我找」，会被 L1 的召回前缀截走；
    #     而 L1 的语义是库里已有内容，两者方向相反。
    #     研究类名词是这里的硬条件，光有「找」不算。
    if _has_any(text, _RESEARCH_WORDS) and _has_any(text, _RESEARCH_VERBS):
        return hit("research", "识别到找外部的学习材料")

    # 3. L2 冲突 —— 要求「扫描类动词 + 冲突类名词」同时出现，
    #    避免误伤「记一下：冲突检测的心得」这类只是提到冲突一词的说法
    if _has_any(text, _CONFLICT_WORDS) and _has_any(text, _SCAN_WORDS):
        return hit("l2", "识别到扫描冲突")

    # 4. L3 认知简报
    if "简报" in text:
        return hit("l3", "识别到生成简报")

    # 5. L5 健康诊断
    if _has_any(text, ("诊断", "偏误", "健康报告", "学得怎么样", "学习怎么样")):
        return hit("l5", "识别到健康诊断")

    # 6. L4-偏离检查 —— 放在「拆计划」之前：两者都含「计划」，
    #    但「检查我有没有偏离计划」里的动作词是「检查」而不是「生成/拆」
    if _has_any(text, _DEVIATION_WORDS) or (
        "计划" in text and _has_any(text, ("检查", "有没有按"))
    ):
        return hit("l4_deviation", "识别到检查计划执行偏离")

    # 7. L4-拆周计划
    if _has_any(text, _PLAN_WORDS) and _has_any(text, _PLAN_VERBS):
        return hit("l4_plan", "识别到生成或重排周计划")

    # 8. L4-定目标 / 查看目标与计划（同步入口）
    if "目标" in text and _has_any(text, _GOAL_VERBS):
        return hit("l4_goal", "识别到设定学习目标", intent="create", goal=parse_goal(text))
    if _has_any(text, _PLAN_VIEW_WORDS):
        return hit("l4_goal", "识别到查看当前目标与计划", intent="view")

    # 9. 书籍 —— 放在 L1 之前：词形更具体，且「聊聊那本书」里的「那本」
    #    会撞 L1 的澄清标记词；「通读」这类说法没有歧义，直接快路径
    #
    #    **两本书对比必须排在最前**：「对比这两本书」含「书」，
    #    放在通读/讨论/推荐后面会被它们先抢走，用户永远到不了对比。
    if _has_any(text, _COMPARE_WORDS) and ("书" in text or "《" in text):
        from app.agent.book_compare import parse_titles

        book_a, book_b = parse_titles(text)
        return hit("book_compare", "识别到对比两本书", book_a=book_a, book_b=book_b)
    if "通读" in text:
        return hit(
            "book_digest", "识别到通读一本书",
            title=parse_book_title(text), force="重新" in text,
        )
    if _has_any(text, ("聊聊", "讨论")) and _has_any(text, ("这本书", "那本书", "《")):
        return hit("book_discuss", "识别到就书讨论", title=parse_book_title(text))
    if "推荐" in text and _has_any(text, ("书", "读物", "书单")):
        return hit("book_recommend", "识别到推荐书籍")

    # 10. L1 按线索找回 —— 放在 books 之前：
    #    「帮我找书架里那本讲索引的书」的意图是 L1，不该被「书架」抢走
    if text.startswith(("找", "搜")) or _has_any(text, _RECALL_PREFIXES + _RECALL_MARKERS):
        return hit("l1", "识别到按线索找回")

    # 11. 书架 / 阅读记录
    if _has_any(text, _BOOK_WORDS):
        return hit("books", "识别到查看书架")

    return None


# 分流理解指代用的上下文预算。两个数字都是成本阀：分流是**每次对话都会跑**的链路，
# 历史直接决定固定成本；给多了既慢又贵，给少了「那个呢」还是看不懂。
#
# 没有「总字数上限」这一层：条数（≤4）与单条长度（≤120）相乘已经把上界钉死在
# 480 字左右，再写一个总预算只会得到一条**永远不会触发**的分支——那种代码看着有保护，
# 实际没有，还让后来的人以为它在生效。
HISTORY_MAX_TURNS = 6
HISTORY_ITEM_CHARS = 180


def _history_block(history: list[dict] | None) -> str:
    """把最近几轮对话压成一小段文字，供分流理解指代。

    只保留 user / assistant 且有内容的消息：卡片、系统提示这些对「指什么」没有帮助，
    塞进去只会稀释信号。条数超了从旧的那头丢——最近一句才是关键的。
    """
    if not history:
        return ""

    kept: list[tuple[str, str]] = []
    for item in history[-(HISTORY_MAX_TURNS * 2):]:
        role = str(item.get("role") or "")
        content = str(item.get("content") or "").strip().replace("\n", " ")
        if role not in ("user", "assistant") or not content:
            continue
        clipped = content
        if len(content) > HISTORY_ITEM_CHARS:
            tail = HISTORY_ITEM_CHARS // 3
            clipped = f"{content[:HISTORY_ITEM_CHARS - tail]}…{content[-tail:]}"
        kept.append(("用户" if role == "user" else "你", clipped))

    if not kept:
        return ""
    lines = [f"{speaker}：{text}" for speaker, text in kept]
    return (
        "最近几轮对话（从旧到新，用于理解「再来一次 / 那个呢」这类指代）：\n"
        + "\n".join(lines)
    )


class CapabilityRouter:
    """把一句话变成一条 `CapabilityRoute`。`gateway` 可注入（测试用假件）。"""

    def __init__(self, gateway: ModelGateway, session: Session | None = None) -> None:
        self._gateway = gateway
        self._session = session

    def route(
        self,
        message: str,
        *,
        user_id: str = "anonymous",
        allow_model: bool = True,
        history: list[dict] | None = None,
        pending: str = "",
    ) -> CapabilityRoute:
        """分流一次。**唯一的判官是模型**，本地规则只提供先验线索。

        `allow_model=False` 用于「上一轮 L1 还在等补充」这种状态：此时用户的话极可能
        就是对追问的回答，不是新意图。这时由本地规则来判（命令式指令仍然生效），
        判不出来就按补充回答处理。

        `history` 是最近几轮对话（`[{role, content}]`，从旧到新），用于理解
        「再来一次」「那个呢」这类指代——分流只看当前句，根本不知道上一轮在干什么。

        **为什么本地规则不再独占。** 关键词规则只看得见它认识的那几个词，看不见
        句子里剩下的部分，也无法表达「我可能漏了」。把「命中」当成「看懂」，
        在「生成周计划」这种整句只有一条命令的说法上没问题；一旦句子夹带内容
        （「我想学人工智能，帮我收集整理材料，制定一个学习计划」），它就会把
        用户说出的目标整句丢掉。而代价不对等：多问一次模型是几十毫秒加一点点钱，
        判错能力却是去做一件用户没要求的事。
        """
        text = (message or "").strip()
        if not text:
            return CapabilityRoute(
                capability=FALLBACK_CAPABILITY, confidence=0.0,
                reason="空输入", source="local",
            )

        local = _match_local(text)

        if not allow_model:
            if local is not None:
                return local
            return CapabilityRoute(
                capability=FALLBACK_CAPABILITY, confidence=0.0,
                reason="会话处于澄清态且未命中命令式规则，按补充回答处理", source="local",
            )

        try:
            return self._model_route(
                text, user_id=user_id, history=history, hint=local, pending=pending
            )
        except LLMError as exc:
            # 模型挂了不等于整轮对话该失败。这时本地先验是唯一还能用的判断，
            # 用它比退成「看不懂」对用户更有利；但必须标 fallback，
            # 好让事件表统计到「这次其实没问成模型」。
            logger.warning("capability routing unavailable, using local prior: %s", exc)
            if local is not None:
                local.source = "fallback"
                local.reason = f"{local.reason}（模型不可用，按命令式先验执行）"
                return local
            return CapabilityRoute(
                capability=FALLBACK_CAPABILITY, confidence=0.0,
                reason="模型不可用，回落通用对话", source="fallback",
            )

    def _model_route(
        self, text: str, *, user_id: str, history: list[dict] | None = None,
        hint: CapabilityRoute | None = None, pending: str = "",
    ) -> CapabilityRoute:
        """让模型判意图。`hint` 是本地规则的初判——只作参考，不预设结论。"""
        messages = [{"role": "system", "content": AGENT_ROUTE.text}]
        context = _history_block(history)
        parts: list[str] = []
        if context:
            # 历史与当前句放进**同一条** user 消息：分成两条时，模型会把前一条
            # 当成「上一条用户输入」答掉，而不是当成上下文来理解指代。
            parts.append(context)
        if hint is not None:
            # 先验而不是结论：说清「这是按字面词匹配的初判」，模型才敢推翻它。
            # 不说「可能不对」这类空话——它需要的是判断依据，不是免责声明。
            parts.append(
                f"按字面词的初判是 {hint.capability}（{hint.reason}），"
                f"依据只是句子里出现了相关词。请按整句的真实意图判断，"
                f"整句主意图是别的就覆盖它；没命中也不代表该归到 chat。"
            )
        if pending:
            parts.append(f"仍在等待的问答：{pending}。判断本轮是否在回答它。")
        parts.append(f"用户这句话是：\n{text}\n\n请输出路由 JSON。")
        messages.append({"role": "user", "content": "\n\n".join(parts)})

        completion = self._gateway.chat(
            task_type="capability_routing",
            messages=messages,
            user_id=user_id,
            session=self._session,
            prompt_version=AGENT_ROUTE.version,
            json_model=CapabilityRoute,
        )
        try:
            route = parse_structured(completion.text, validator=lambda d: CapabilityRoute(**d))
        except JsonParseError as exc:
            logger.warning("capability routing parse failed: %s", exc)
            if hint is not None:
                # 有明确命令式先验时，按它执行比退成闲聊更贴近用户意图；
                # source 仍标 fallback，事件表能看出这次模型没给出可用输出。
                hint.source = "fallback"
                hint.reason = f"{hint.reason}（分流输出无法解析，按命令式先验执行）"
                return hint
            return CapabilityRoute(
                capability=FALLBACK_CAPABILITY, confidence=0.0,
                reason="分流输出无法解析，回落通用对话", source="fallback",
            )
        route.source = "model"
        if route.clarification:
            return route.model_copy(update={"capability": FALLBACK_CAPABILITY, "args": {}, "unhandled": []})
        # 低置信度门禁：模型自己都没把握的判定，不执行任何能力，回落通用对话。
        # 只看 model 路径——local（命令式规则，confidence=1.0 且判得窄）与 fallback
        # （模型挂了才走的兜底）都不该被这道门拦。
        if route.capability != FALLBACK_CAPABILITY and route.confidence < MIN_MODEL_CONFIDENCE:
            logger.info(
                "capability routing low-confidence: %s -> chat (confidence=%.2f)",
                route.capability, route.confidence,
            )
            return CapabilityRoute(
                capability=FALLBACK_CAPABILITY,
                confidence=route.confidence,
                reason=f"模型置信度过低（{route.confidence:.2f}），回落通用对话",
                source="model",
                answers_pending=route.answers_pending,
            )
        return route
