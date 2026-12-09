# 核心用例分析与设计 · 认知副驾

面向对象分析与设计的完整交付：挑两个核心用例，从用例模型一路做到代码与运行。

## 先看什么

| 文件 | 用途 |
|---|---|
| **核心用例分析与设计.docx** | **交付文档（31 页）**：用例模型 → 概念类图 → 包图 → 设计类图 → 交互模型 → 代码与运行，14 张图全部内嵌 |
| 核心用例分析与设计.pdf | 同上，投屏/打印版 |
| 核心用例分析与设计.md | 正文源，改内容先改这里 |
| code/关键代码摘录.md | 与图元素对应的真实代码（按行号从仓库抽取，未改写） |
| code/代码地图.md | 图元素 ↔ 文件 ↔ 行号，改完代码用它回查 |

## 两个用例

| 用例 | 为什么选它 | 覆盖的设计含量 |
|---|---|---|
| **UC-L2 观点冲突检测与裁定** | 系统唯一「主动否定用户」的能力 | 批量循环 + 两级判断闸门 + 置信度校准 + 冲突状态机 + 旁路推送 |
| **UC-CHAT 对话即入口** | 产品唯一的入口形态 | 意图判定（模型 + 本地先验）+ 同步/异步双路分发 + 卡片回写 + 事务收口 |

避开了登录注册、列表查询这类不产生设计决策的 CRUD 用例。

## 目录结构

```
核心用例分析与设计/
├─ 核心用例分析与设计.docx / .pdf   交付文档
├─ 核心用例分析与设计.md            正文源
├─ README.md                        本文件
├─ diagrams/                        12 张图的源与产物
│   ├─ _style.puml                  PlantUML 统一风格（改配色只改这一处）
│   ├─ uc1_l2.png / uc2_chat.png    用例图（matplotlib 自绘）
│   ├─ c1_concept_l2 / c2_concept_chat      概念类图
│   ├─ p1_package                           包图
│   ├─ d1_design_l2 / d2_design_l2_domain / d3_design_chat   设计类图
│   ├─ s1_seq_l2 / s2_seq_chat              顺序图
│   └─ comm_l2 / comm_chat                  通信图（matplotlib 自绘）
├─ screenshots/                     真实运行界面截图
│   ├─ chat.png                     对话工作台（UC-CHAT）
│   └─ conflicts.png                冲突检测页（UC-L2）
├─ code/                            代码地图与摘录
└─ tools/
    ├─ draw_usecase.py              用例图绘制（坐标写死，可精确避让）
    ├─ draw_comm.py                 通信图绘制
    ├─ capture.py                   注入令牌后截真实页面（只读）
    ├─ build_docx.py                md → docx 排版
    └─ render_pdf.ps1               PDF 逐页转 PNG（排版自查用）
```

## 图的对应关系

| 图号 | 文件 | 内容 |
|---|---|---|
| 图 1-1 | uc1_l2.png | UC-L2 用例图 |
| 图 1-2 | uc2_chat.png | UC-CHAT 用例图 |
| 图 2-1 | c1_concept_l2.png | 冲突域概念类图 |
| 图 2-2 | c2_concept_chat.png | 对话域概念类图 |
| 图 3-1 | p1_package.png | 包图（分层与依赖） |
| 图 4-1 | d1_design_l2.png | L2 控制类与模型端口 |
| 图 4-2 | d2_design_l2_domain.png | 仓储接口与领域实体 |
| 图 4-3 | d3_design_chat.png | 对话入口设计类 |
| 图 5-1 | s1_seq_l2.png | L2 扫描顺序图（31 条消息） |
| 图 5-2 | comm_l2.png | L2 扫描通信图 |
| 图 5-3 | s2_seq_chat.png | 一轮对话顺序图（32 条消息） |
| 图 5-4 | comm_chat.png | 一轮对话通信图 |
| 图 6-1 | screenshots/chat.png | 对话工作台（真实运行） |
| 图 6-2 | screenshots/conflicts.png | 冲突检测页（真实运行） |

## 重新生成

```bash
cd D:/知识学习智能体/UML课程/核心用例分析与设计

# 1. 自绘图（用例图 / 通信图）
D:/Users/Curtain/anaconda3/python.exe tools/draw_usecase.py
D:/Users/Curtain/anaconda3/python.exe tools/draw_comm.py

# 2. PlantUML 图（概念 / 包 / 设计 / 顺序）
#    注意：必须逐个列文件，_style.puml 不是一张图
cd diagrams
for f in c1_concept_l2 c2_concept_chat p1_package d1_design_l2 \
         d2_design_l2_domain d3_design_chat s1_seq_l2 s2_seq_chat; do
  "D:/Java/jdk-21.0.10/bin/java.exe" -DPLANTUML_LIMIT_SIZE=8192 \
      -jar ../../tools/plantuml.jar -charset UTF-8 -tpng $f.puml
done
cd ..

# 3. 截图（需要服务在 127.0.0.1:8010 上跑着）
D:/Users/Curtain/anaconda3/python.exe tools/capture.py

# 4. 文档
D:/Users/Curtain/anaconda3/python.exe tools/build_docx.py
```

## 几条画图规矩（改图前先看）

| 规矩 | 为什么 |
|---|---|
| **所有关系线一律正交**（横平竖直），端点落在元素边界上 | 斜线穿图是「看起来不专业」的第一来源；正交走线是类图/用例图/包图的通行规范（`_style.puml` 的 `linetype ortho` 是默认，任何单图都不要覆盖成 `polyline`） |
| 用例图、通信图用 matplotlib 自绘 | PlantUML 的自动布局会把 extend/include 标签叠在一起、把参与者连线绕成长弧；自绘可以写死坐标并用 L 形折线（`dep(..., mode="hv"/"vh")`） |
| **不用 PlantUML 的 `note`** | note 的引线永远是斜的（从元素边缘直连 note 角），与「线要直」冲突；说明写进正文 |
| 类图上**不画关联名与多重性** | ortho 走线下标签只能落在两个类框之间的窄缝里，必然压住框内文字；短横边的 `1` 与 `0..*` 还会叠成「10..*」。基数、角色、导航方向全部写进文档表格 |
| 顺序图消息文字 ≤ 15 字，参数细节放正文清单 | 消息文字一长就换行，图幅会从 26 cm 涨到 40 cm，缩进版面后字全糊 |
| 类名不加 `\n` 换行 | 换行后的名字与箭头引用名不一致，PlantUML 会凭空造出第二个空类框 |
| 通信图把对象按上/下/左/右对齐 | 通信图的链是对象间直线（自由布局所决定），但对齐后多数链能成为水平/竖直线，只剩少量斜链 |
| `-tpng` 与 `-tsvg` 不能同时给 | 同时给会静默失败（退出码 0 但不产出文件） |
| 导出后统一裁白边（`tools/` 里的裁剪脚本） | 白边浪费版面宽度，裁掉后同样 15.5 cm 宽度里字能大一圈 |
