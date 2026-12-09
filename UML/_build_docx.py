# -*- coding: utf-8 -*-
"""重建第4课作业 Word 文档：统一字体、规范图片与表格、加页码。
字体方案：正文/表格 宋体+Times New Roman；标题 黑体；图题 宋体(灰)。"""
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
import os

UML = r"D:\知识学习智能体\UML"
DIAG = os.path.join(UML, "diagrams")
OUT = os.path.join(UML, "第4课_对象模型与Spec驱动_作业.docx")

CN_BODY = "宋体"
CN_HEAD = "黑体"
EN_FONT = "Times New Roman"
BODY_SIZE = 10.5
TBL_SIZE = 9.5
CAP_SIZE = 9.0
HEAD_FILL = "E8EEF7"   # 表头底纹
CAP_GRAY = RGBColor(0x59, 0x59, 0x59)

doc = Document()

# ---------- 字体工具 ----------
def set_run_font(run, cn=CN_BODY, en=EN_FONT, size=None, bold=None, color=None, italic=None):
    run.font.name = en
    rpr = run._element.get_or_add_rPr()
    rf = rpr.get_or_add_rFonts()
    rf.set(qn('w:ascii'), en)
    rf.set(qn('w:hAnsi'), en)
    rf.set(qn('w:eastAsia'), cn)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if italic is not None:
        run.font.italic = italic
    if color is not None:
        run.font.color.rgb = color

def style_font(style, cn=CN_BODY, en=EN_FONT, size=None, bold=None):
    style.font.name = en
    rpr = style.element.get_or_add_rPr()
    rf = rpr.get_or_add_rFonts()
    rf.set(qn('w:ascii'), en)
    rf.set(qn('w:hAnsi'), en)
    rf.set(qn('w:eastAsia'), cn)
    if size is not None:
        style.font.size = Pt(size)
    if bold is not None:
        style.font.bold = bold

# ---------- 页面设置（A4 + 页边距） ----------
sec = doc.sections[0]
sec.page_width = Cm(21.0)
sec.page_height = Cm(29.7)
sec.left_margin = sec.right_margin = Cm(2.5)
sec.top_margin = sec.bottom_margin = Cm(2.5)

# ---------- 全局样式 ----------
style_font(doc.styles["Normal"], CN_BODY, EN_FONT, BODY_SIZE)
npf = doc.styles["Normal"].paragraph_format
npf.line_spacing = 1.5
npf.space_after = Pt(6)

for lvl, sz in ((1, 15), (2, 13), (3, 11.5)):
    st = doc.styles["Heading %d" % lvl]
    style_font(st, CN_HEAD, EN_FONT, sz, bold=True)
    st.font.color.rgb = RGBColor(0, 0, 0)
    st.paragraph_format.space_before = Pt(12 if lvl == 1 else 10)
    st.paragraph_format.space_after = Pt(8 if lvl == 1 else 5)

style_font(doc.styles["List Bullet"], CN_BODY, EN_FONT, BODY_SIZE)

# ---------- 页码（页脚居中） ----------
def add_page_number(paragraph):
    run = paragraph.add_run()
    set_run_font(run, CN_BODY, EN_FONT, 9)
    f1 = OxmlElement('w:fldChar'); f1.set(qn('w:fldCharType'), 'begin')
    it = OxmlElement('w:instrText'); it.set(qn('xml:space'), 'preserve'); it.text = 'PAGE'
    f2 = OxmlElement('w:fldChar'); f2.set(qn('w:fldCharType'), 'end')
    run._r.append(f1); run._r.append(it); run._r.append(f2)

footer_p = sec.footer.paragraphs[0]
footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
add_page_number(footer_p)

# ---------- 内容工具 ----------
def heading(text, level=1):
    p = doc.add_heading(text, level=level)
    for r in p.runs:
        set_run_font(r, CN_HEAD, EN_FONT, None, bold=True, color=RGBColor(0, 0, 0))
    return p

def para(text, bold=False, italic=False, size=None, align=None, indent=False):
    p = doc.add_paragraph()
    r = p.add_run(text)
    set_run_font(r, CN_BODY, EN_FONT, size or BODY_SIZE, bold=bold, italic=italic)
    if align is not None:
        p.alignment = align
    if indent:
        p.paragraph_format.first_line_indent = Pt(BODY_SIZE * 2)
    return p

def bullet(text):
    p = doc.add_paragraph(style="List Bullet")
    r = p.add_run(text)
    set_run_font(r, CN_BODY, EN_FONT, BODY_SIZE)
    return p

def shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear'); shd.set(qn('w:color'), 'auto'); shd.set(qn('w:fill'), fill)
    tcPr.append(shd)

def repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    th = OxmlElement('w:tblHeader'); th.set(qn('w:val'), 'true'); trPr.append(th)

def table(headers, rows, widths):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    hdr = t.rows[0].cells
    for i, htext in enumerate(headers):
        hdr[i].text = ""
        p = hdr[i].paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.line_spacing = 1.15
        p.paragraph_format.space_after = Pt(0)
        set_run_font(p.add_run(htext), CN_HEAD, EN_FONT, TBL_SIZE, bold=True)
        shade(hdr[i], HEAD_FILL)
    repeat_header(t.rows[0])
    for row in rows:
        cells = t.add_row().cells
        for i, val in enumerate(row):
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            p.paragraph_format.line_spacing = 1.15
            p.paragraph_format.space_after = Pt(0)
            set_run_font(p.add_run(str(val)), CN_BODY, EN_FONT, TBL_SIZE)
    for i, w in enumerate(widths):
        for row in t.rows:
            row.cells[i].width = Cm(w)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t

def figure(path, caption, width_cm=15.5):
    if os.path.exists(path):
        doc.add_picture(path, width=Cm(width_cm))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.paragraphs[-1].paragraph_format.space_before = Pt(6)
        doc.paragraphs[-1].paragraph_format.space_after = Pt(2)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(10)
    set_run_font(p.add_run(caption), CN_BODY, EN_FONT, CAP_SIZE, color=CAP_GRAY)

# ================= 封面 =================
for _ in range(3):
    doc.add_paragraph()
t = doc.add_paragraph(); t.alignment = WD_ALIGN_PARAGRAPH.CENTER
set_run_font(t.add_run("面向对象分析与设计 · 第4课作业"), CN_HEAD, EN_FONT, 24, bold=True)
t2 = doc.add_paragraph(); t2.alignment = WD_ALIGN_PARAGRAPH.CENTER
set_run_font(t2.add_run("对象模型与 Spec 驱动的 AI 建模"), CN_HEAD, EN_FONT, 16)
for _ in range(4):
    doc.add_paragraph()
m = doc.add_paragraph(); m.alignment = WD_ALIGN_PARAGRAPH.CENTER
m.paragraph_format.line_spacing = 1.6
set_run_font(m.add_run("项目：认知副驾（Cognitive Copilot）—— 个人知识学习 AI 智能体\n"
                       "选题：基于第3课作业（L2 隐性冲突检测）的 Spec 与用例模型\n"
                       "组别 / 成员：【待填】\n"
                       "日期：2026-09-24（星期三）"), CN_BODY, EN_FONT, 12)
doc.add_page_break()

# ================= 目录 =================
heading("目录", 1)
_toc = [
    "一、流程与方法论定位",
    "二、本次建模的证据基线（复用第3课 Spec）",
    "三、步骤1：第一次手工对象建模（R1·手工初稿）",
    "四、步骤2：按 Spec 分析第一次模型（结构化问题描述）",
    "五、步骤3：AI 第二次对象建模（R2）",
    "六、步骤4：验收判定（追踪与验收）",
    "七、步骤4 循环：回到 2/3 修订（R2.1）",
    "八、步骤5：最终对象建模图及说明",
    "九、交付物与原始文件清单",
    "十、附：第4课方法论课件页码对照",
]
for item in _toc:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(3)
    set_run_font(p.add_run(item), CN_BODY, EN_FONT, 11)
doc.add_page_break()

# ================= 一 =================
heading("一、流程与方法论定位", 1)
para("第4课（课件 P04–P06、P46–P54）给出的人机协作对象是：R1（AI 生成待审查初稿）→ H1（人工按 Spec 审查出 E 编号问题）→ R2（AI 只按审查单修订）→ 追踪与验收（每个类/属性/操作/关系必须有 REQ/BR 依据，无依据则删除或待确认；图要能解释正例与反例）。", indent=True)
para("本次作业按用户要求，把协作顺序调整为五步，并用第3课作业沉淀的 Spec 作为唯一证据来源：")
bullet("① 手工对选题做第一次对象建模（对应“人必须确认”的建模责任，课件 P06/07）。")
bullet("② 以①为输入，调用第3课 Spec 的需求、范围、规则做结构化分析，列出问题（人工审查 H1）。")
bullet("③ 把问题交 AI 做第二次对象建模（对应 R2，只按问题清单修订）。")
bullet("④ 再次调用验收规则判定；有问题回到 ②/③，符合则进入 ⑤。")
bullet("⑤ 输出最终对象建模图及说明。")
para("纪律（沿用第3课 P48、第4课 P07）：无需求依据的类、属性、操作、关系只能删除或列为“待确认”，AI 不得自行补成事实；业务规则的最终批准权在人，不在 AI。", italic=True, indent=True)

# ================= 二 =================
heading("二、本次建模的证据基线（复用第3课 Spec）", 1)
para("以下证据全部来自第3课作业（已提交 git），本次不做任何新增业务假设；带 ⚠ 者为第3课“待确认”项，沿用其状态。", indent=True)
table(
    ["编号", "类型", "内容（摘要）", "真实来源"],
    [
        ["IN-01", "范围", "L2 隐性冲突检测：对本人知识库条目提取主张→候选配对→LLM 判定，产出带置信度的冲突记录；用户可标 unseen/ignored/accepted", "《认知副驾.md》L2 层；端点 POST /api/v1/l2/scan、GET /api/v1/l2/conflicts"],
        ["OUT-01", "非范围", "L2 不自动修改/删除用户知识条目或笔记原文——只提醒、给建议，内容变更由用户人工完成", "组内 H0 决策；l2.py 仅扫描/列表/状态三端点，无写知识条目接口"],
        ["角色", "权限", "学习者：仅可触发扫描、查看、反馈本人 user_id 产生的冲突与条目；不可访问/修改他人", "JWT 解 user_id 并按其过滤（app/api/deps.py）；l2.py 全端点要求登录"],
        ["BR-L2-01", "规则", "冲突置信度 <0.5 丢弃（不入库不推送）；≥0.5 保留（l2_min_confidence=0.5）", "config.py 初值（⚠ 待冻结）"],
        ["BR-L2-02", "规则", "同一用户对同类型冲突累计“忽略”≥3 次后收敛（不再主动推荐）（l2_ignore_suppress_threshold=3）", "config.py 初值（⚠ 待冻结）"],
        ["TABLE 8", "失败例", "乙持本人 JWT 改甲的 conflict.state → 拒绝(404/403)，甲数据不变", "越权失败验收例，与课件 P47 同构"],
    ],
    widths=[2.0, 1.8, 8.2, 4.0],
)

# ================= 三 =================
heading("三、步骤1：第一次手工对象建模（R1·手工初稿）", 1)
para("我以“人”的身份，从用例证据里筛选候选对象并分配职责，产出初稿类图（图1）。作为第一稿，它带有新手常见的几类问题，留待步骤2按 Spec 审查。", indent=True)
heading("3.1 候选对象登记表（初稿）", 2)
table(["候选（名词/术语）", "初稿决定", "依据 / 备注"],
      [["学习者 / 用户", "Learner 实体", "角色证据：范围与角色表"],
       ["知识条目 / 笔记", "KnowledgeItem 实体", "IN-01“本人知识库条目”"],
       ["主张", "Claim 实体", "IN-01“提取主张”"],
       ["冲突记录", "Conflict 实体", "IN-01“产出带置信度的冲突记录”"],
       ["扫描 / 检测", "L2Service（含全部逻辑）", "⚠ 初稿误建成万能服务（见 E01）"],
       ["LLM 判定", "LLMJudge", "IN-01“LLM 判定”"],
       ["系统 / 页面 / 数据库", "移出领域对象模型", "课件 P29：非领域对象"]],
      widths=[4.2, 3.5, 8.3])
heading("3.2 CRC 简表（初稿）", 2)
table(["类", "责任", "协作者"],
      [["Learner", "触发扫描、查看冲突、反馈状态", "Conflict、ConflictScan"],
       ["KnowledgeItem", "保存内容、抽取主张", "Claim"],
       ["Conflict", "持有置信度/状态（⚠ 初稿用 setter，规则裸奔）", "Claim"],
       ["L2Service", "（⚠ 初稿）承担扫描/判定/保存/推送全部逻辑", "全部类"]],
      widths=[3.0, 6.5, 6.5])
heading("3.3 第一次手工对象模型图", 2)
figure(os.path.join(DIAG, "m1_first_object_model.png"),
       "图1　第一次手工对象模型（R1·手工初稿，含 E01–E06 问题标记）")
para("图1 说明：初稿把规则行为全塞进 L2Service，Conflict 用 ownerId/itemAId/itemBId 外键式字符串替代对象关联，type/userState 用 String，并暴露 setConfidence/setUserState 通用 setter 与 autoFix/notify/pushNotification 等臆造操作。图中红字标出 E01–E06 及缺失的归属关联。", italic=True, indent=True)

# ================= 四 =================
heading("四、步骤2：按 Spec 分析第一次模型（结构化问题描述）", 1)
para("以初稿为输入，调用第3课 Spec 的范围、角色、规则、失败例逐条核对，形成结构化问题清单（对应课件 H1 审查单，P48–P49）。每一项都给出证据编号、问题、修正方向。", indent=True)
table(["ID", "证据（Spec）", "问题（初稿违反了什么）", "修正方向"],
      [["E01", "BR-L2-01 / BR-L2-02", "L2Service 万能服务导致贫血对象：置信度阈值、收敛等规则本应由实体保护，却集中在一个服务里", "把规则行为归还 Conflict 等实体；服务只做编排"],
       ["E02", "角色权限“仅可操作本人资源”；IN-01", "Conflict 用 ownerId / itemAId / itemBId 外键式 String 替代对象关联，无法表达“仅本人”归属与条目配对", "改对象关联：Learner 1↔0..* Conflict、Conflict 2↔Claim"],
       ["E03", "BR-L2-01 / BR-L2-02", "type、userState 用 String，规则需判别却无类型约束", "改枚举/值对象：ConflictType、UserState"],
       ["E04", "BR-L2-01 / BR-L2-02", "setConfidence / setUserState 通用 setter 可绕过 <0.5 丢弃与收敛规则", "改受保护操作 evaluate(confidence)、mark(state)；不变量内置于实体"],
       ["E05", "OUT-01（非范围）", "autoFix() / notify() / pushNotification() 臆造“自动修改用户条目”“推送”等范围外业务", "删除；L2 只提醒、不写知识条目，推送不在范围"],
       ["E06", "课件 P48 E05；无需求依据", "L2Service «singleton» 是无需求依据的技术设计，难测试", "移出分析对象模型"],
       ["E07*", "角色权限；IN-01；TABLE 8", "缺 Learner—Conflict 归属关联与“扫描仅作用于本人、产出归属本人”的约束，越权防护（乙改甲→拒绝、数据不变）在图上不可见", "补归属关联 + 不变量（步骤4发现，R2.1 补回）"]],
      widths=[1.4, 3.4, 6.0, 5.2])
para("* E07 在步骤4 验收时才被正式判定为残留问题，此处先占位说明其来源。", italic=True)
para("结论：初稿 7 处均需修订，无一处可判真假的规则被实体保护。进入步骤3。", bold=True, indent=True)

# ================= 五 =================
heading("五、步骤3：AI 第二次对象建模（R2）", 1)
para("把 E01–E06 问题清单交给 AI，要求“只按审查单修订、保持 IN/OUT/BR/角色/TABLE8 编号不变、缺口列为待确认”。AI 产出修订后类图（图2）。", indent=True)
heading("5.1 修订逐项说明（修改前 → 修改后）", 2)
table(["ID", "修改前（R1）", "修改后（R2）", "依据", "影响"],
      [["E01", "L2Service 含 scan/judge/save", "规则归还实体；新建 ConflictScan 只编排提取/配对/调用判定", "BR-L2-01/02", "实体不再贫血，规则可测"],
       ["E02", "Conflict.ownerId 等外键", "Learner 1↔0..* Conflict；Conflict 2↔Claim", "角色权限；IN-01", "归属可见，支持越权防护"],
       ["E03", "type:String / userState:String", "枚举 ConflictType / UserState", "BR-L2-01/02", "规则判别有类型约束"],
       ["E04", "setConfidence/setUserState", "evaluate(confidence) / mark(state)，内置不变量", "BR-L2-01/02", "绕过规则不可能"],
       ["E05", "autoFix/notify/push", "全部删除", "OUT-01", "严守非范围"],
       ["E06", "L2Service «singleton»", "移出分析模型", "无需求依据", "分析模型更纯净"]],
      widths=[1.3, 3.6, 4.1, 2.4, 4.6])
heading("5.2 第二次对象模型图", 2)
figure(os.path.join(DIAG, "m2_second_object_model.png"),
       "图2　第二次对象模型（R2·AI 按 E01–E06 审查单修订）")
para("图2 说明：Learner 拥有 0..* KnowledgeItem 与 0..* Conflict；KnowledgeItem 组合 1..* Claim；Conflict 关联 2 条 Claim 并分类到 1 个 ConflictType；ConflictScan 由 1 名 Learner 发起、产出 0..* Conflict、依赖 LLMJudge 接口。冲突规则由 Conflict.evaluate/isConverged 保护。", italic=True, indent=True)
heading("5.3 候选对象最终表（R2）", 2)
table(["类", "决定", "依据"],
      [["Learner", "实体/角色对象", "角色；IN-01"],
       ["KnowledgeItem", "实体（无修改操作）", "IN-01；OUT-01"],
       ["Claim", "值对象/实体", "IN-01"],
       ["Conflict", "核心实体（规则保护）", "IN-01；BR-L2-01；BR-L2-02"],
       ["ConflictType / UserState", "枚举（值对象）", "BR-L2-01/02；IN-01"],
       ["ConflictScan", "实体（编排）", "IN-01"],
       ["LLMJudge", "外部依赖（接口）", "IN-01“LLM判定”"],
       ["Notification/自动修改", "删除", "OUT-01 / 非范围"]],
      widths=[4.2, 4.5, 7.3])

# ================= 六 =================
heading("六、步骤4：验收判定（追踪与验收）", 1)
para("调用验收规则做两件事：① 反向检查——图中每个类/属性/操作/关系是否有 REQ/BR/IN/OUT 依据（课件 P52）；② 能否解释正例与失败例（TABLE 8）。", indent=True)
heading("6.1 追踪矩阵（类/操作 → 规则依据）", 2)
table(["元素", "对应职责/规则", "依据"],
      [["Learner.viewConflicts / giveFeedback", "仅本人范围操作", "角色权限；IN-01"],
       ["KnowledgeItem.extractClaims", "抽取主张（只读）", "IN-01"],
       ["Conflict.evaluate", "<0.5 丢弃 / ≥0.5 保留", "BR-L2-01"],
       ["Conflict.isConverged", "忽略≥3 收敛", "BR-L2-02"],
       ["Conflict.belongsTo", "归属校验（越权防护）", "角色权限；TABLE 8"],
       ["ConflictScan.run", "编排扫描，调用 LLM 判定", "IN-01"],
       ["LLMJudge.judge", "外部判定，返回置信度", "IN-01（依赖）"],
       ["（无）自动修改/推送", "已删除", "OUT-01"]],
      widths=[5.0, 5.0, 6.0])
heading("6.2 验收例解释", 2)
table(["验收例", "条件", "预期", "模型能否解释"],
      [["AT-L2-01", "置信度=0.50", "入库并可查询", "能：evaluate() 保留（≥0.5）"],
       ["AT-L2-02", "置信度=0.49", "不入库/不出现", "能：evaluate() 丢弃（<0.5）"],
       ["AT-L2-03", "同类型第3次忽略", "不再主动推荐", "能：isConverged() 返回 true"],
       ["AT-L2-04（TABLE 8）", "乙改甲的 conflict.state", "拒绝(404/403)，甲数据不变", "⚠ 见 E07：需补不变量后方能完全解释"]],
      widths=[2.6, 3.6, 3.8, 6.0])
heading("6.3 验收结论与残留问题", 2)
para("AT-L2-01/02/03 可被 R2 直接解释；但 AT-L2-04（越权失败例）暴露 E07：R2 虽已建 Learner—Conflict 归属关联，却未显式表达“扫描只作用于请求者本人条目、产出的冲突必归属请求者”这一不变量，导致“乙发起扫描却改动甲冲突”的路径在模型上未被禁止。按课件 P52“无依据则删/待确认”与 P44“先变更Spec再改模型”的精神，此处属模型约束缺失，需回到步骤2/3 修订。", indent=True)

# ================= 七 =================
heading("七、步骤4 循环：回到 2/3 修订（R2.1）", 1)
para("按流程回到步骤2 重述 E07，再回到步骤3 让 AI 补回不变量，得到 R2.1。", indent=True)
bullet("E07 重述（步骤2）：缺“ConflictScan.run() 只扫描 requester 本人的 KnowledgeItem，且产出的每条 Conflict.owner == this.requester”的不变量——由角色权限与 IN-01 推得，可杜绝乙产出/改动甲的冲突（TABLE 8）。")
bullet("AI 修订（步骤3）：在 ConflictScan 上显式标注该不变量（图3 右侧红字）；KnowledgeItem 已有关联 owner:Learner，约束闭环完成。")
para("再次验收：AT-L2-04 现可由 belongsTo + “scan.requester==conflict.owner” 双重保证——乙既不能作为 requester 产出甲的冲突，也不能对甲的冲突 mark，拒绝且甲数据不变。四项验收例全部可解释，追踪矩阵每项均有依据。循环结束，进入步骤5。", bold=True, indent=True)

# ================= 八 =================
heading("八、步骤5：最终对象建模图及说明", 1)
heading("8.1 最终对象模型图", 2)
figure(os.path.join(DIAG, "m3_final_object_model.png"),
       "图3　最终对象模型（R2.1·补回 E07 不变量，验收通过）")
para("图3 说明（最终）：在 R2 基础上补回 E07 不变量——ConflictScan 仅扫描本人条目、产出冲突必归属请求者。至此每个类、属性、操作、关系都有 IN/OUT/BR/角色 依据，四项验收例全部可解释。LLMJudge 作为外部依赖接口，不进入领域实体。", italic=True, indent=True)
heading("8.2 对象图验证", 2)
figure(os.path.join(DIAG, "obj_verify.png"),
       "图4　对象图验证（正例 AT-L2-01 与越权反例 AT-L2-04）")
para("图4 说明：左侧为正例——u1 拥有 i1（含主张 c1、c2），由 u1 发起的扫描 s1 产出冲突 x（owner=u1，confidence=0.70≥0.5 保留，符合 AT-L2-01）。右侧为越权反例——u2 尝试对 x.mark(ACCEPTED)，belongsTo(u2)=false → 拒绝，x.userState 仍为 UNSEEN、ignoreCount 仍为 0，甲数据不变，符合 TABLE 8 / AT-L2-04。", italic=True, indent=True)
heading("8.3 最终模型要点", 2)
bullet("分析类图聚焦领域概念与职责，不混入边界/控制/实体（OOD）层（课件 P53）。")
bullet("属性不放外键式 ID 替代关系；type/userState 用枚举；规则由实体操作保护，不用通用 setter。")
bullet("非范围（OUT-01）与无依据项（Notification、autoFix、singleton）一律删除，未自行补成事实。")
bullet("LLM 判定建模为外部依赖接口，不充当领域实体。")

# ================= 九 =================
heading("九、交付物与原始文件清单", 1)
para("全部产物位于 D:\\知识学习智能体\\UML\\ ，未触碰其他目录。", indent=True)
table(["文件", "类型", "说明"],
      [["第4课_对象模型与Spec驱动_作业.docx", "文档（本文件）", "覆盖 1→5 全流程，含图/表/描述"],
       ["diagrams/m1_first_object_model.puml", "图原始文件", "第一次手工模型（PlantUML 源）"],
       ["diagrams/m2_second_object_model.puml", "图原始文件", "第二次 AI 修订模型"],
       ["diagrams/m3_final_object_model.puml", "图原始文件", "最终定稿（R2.1）"],
       ["diagrams/obj_verify.puml", "图原始文件", "对象图验证（正例+越权反例）"],
       ["diagrams/*.svg", "矢量图", "四张图的可缩放原始渲染"],
       ["diagrams/*.png", "位图", "内嵌于本文档的渲染图（200 DPI）"],
       ["plantuml.jar", "工具", "UML 渲染器（Java）"]],
      widths=[6.0, 2.8, 7.2])
para("“图的原始文件”指四份 .puml（PlantUML 源，可二次编辑重渲染）；.svg 为矢量原始渲染，.png 为文档内嵌位图（200 DPI）。", indent=True)

# ================= 十 =================
heading("十、附：第4课方法论课件页码对照", 1)
table(["页脚", "内容"],
      [["P03–P04", "目标：理解类与对象、建立分析对象模型、正确用类图关系、审查AI模型"],
       ["P05–P07", "用例模型 vs 对象模型；人机责任（人确认术语/职责/关系/变更）"],
       ["P08–P26", "类/对象/对象图/类图三区域/属性·操作·作用域语法"],
       ["P27–P33", "从 Spec 识别类（术语/事件流/规则/验收）；候选筛选；CRC"],
       ["P34–P39", "关联/多重性/聚合组合/泛化依赖（业务含义优先）"],
       ["P40–P45", "实验室预约 Spec 基线（范围/REQ/BR/AT）"],
       ["P46–P52", "R1 初稿 → H1 审查单(E01–E09) → R2 修订 → 追踪与验收"],
       ["P53–P54", "OOA→OOD（不反向污染分析类图）；课堂实践项目任务"]],
      widths=[2.8, 13.2])

import time
tmp = OUT.replace(".docx", "_tmp.docx")
if os.path.exists(tmp):
    try:
        os.remove(tmp)
    except OSError:
        pass
doc.save(tmp)
ok = False
for _ in range(6):
    try:
        os.replace(tmp, OUT)
        ok = True
        break
    except PermissionError:
        time.sleep(2)
if ok:
    print("saved:", OUT, os.path.getsize(OUT), "bytes")
else:
    alt = OUT.replace(".docx", "_排版版.docx")
    if os.path.exists(alt):
        try:
            os.remove(alt)
        except OSError:
            pass
    os.replace(tmp, alt)
    print("TARGET_LOCKED saved_to:", alt, os.path.getsize(alt), "bytes")
