# 只读 MCP 出口 · 方案稿（2026-11-18）

> 状态：**方案，未写码**。按 `AGENTS.md` §2「先写一条会失败的检查，再让它通过」，
> 第一步是登记与红测试，不是实现。

## 一句话

知识现在只能在自家 13 个页面里用；接一个只读 MCP server，即可被 Claude Desktop / Cursor /
Codex 这类外部 agent 直接查询——这是投入产出比最高的一步，也是唯一**不需要改业务代码**的一步。

---

## 一、先界定一件现有 harness 没管过的事

`app/llm/policy.py` 回答的是「**自家的模型**能碰什么」：工具、文件、出网、密钥四个方向。

MCP 出口是**反方向**：**别人的模型**能碰我们什么。

主体变了，所以不能沿用 `ALLOWED_TOOLS`（那是给自家模型发 function calling 用的）。
需要一个新维度，我建议叫 `MCP_READ_SURFACE`：

```
工具名 → 允许返回的字段集合
```

理由：MCP 出口的风险不是「模型乱调工具」，而是「哪天顺手把条目全文、微信读书原文、
用户想法统统返回出去」。按字段登记，才能在代码审阅时看出「这次多返回了 `content`」。

---

## 二、选型：stdio 独立进程，不挂 HTTP

| | A. stdio 进程（推荐） | B. 挂 FastAPI 的 streamable-http |
|---|---|---|
| 启动 | MCP client 自己拉起 `python -m app.mcp.server` | 随 uvicorn 一起跑，占端口 |
| 鉴权 | 进程级信任（本地用户自己拉起） | 需要长期 token；现有 JWT 2h 过期，外部 agent 用不住 |
| 新攻击面 | **无**（不监听端口，不出网） | 新端口 + 新凭据 + 吊销策略 |
| 与现有接口的关系 | 直连 service/repository，显式传 `user_id` | 走 HTTP，多一层网络与错误码 |
| harness 影响 | 无 URL 字面量，`harness_check` 不会红 | 需要登记端口与凭据 |

选 A。代价是 **MCP 进程与 uvicorn 不共享内存**：BGE 嵌入模型会在 MCP 进程里再加载一次
（约 23MB 模型 + ONNX runtime），首次 `search_notes` 多几秒延迟。可接受。

数据归属：单用户本地部署，`user_id` 从环境变量 `COGNITIVE_MCP_USER_EMAIL` 解析；
缺省时取库中唯一用户，多于一个用户则**直接报错退出**（不猜）。这条要写进 README。

---

## 三、第一版只给三个只读工具

| 工具 | 入参 | 出参（字段即白名单） | 复用 |
|---|---|---|---|
| `search_notes` | `query: str`、`limit: int = 8` | `item_id / title / snippet / score / source / updated_at` | `Retriever.retrieve(query, user_id=…, top_k=limit)` |
| `list_conflicts` | `state: unseen\|ignored\|accepted\|all = unseen`、`limit: int = 20` | `conflict_id / severity / summary / side_a{title,excerpt} / side_b{title,excerpt} / judgment` | `ConflictRepository` |
| `knowledge_overview` | 无 | `total / by_source / embedded_pct / last_weread_sync / open_conflicts` | `KnowledgeRepository` + `ConflictRepository` |

**零 LLM 调用**是硬约束：三个工具都不碰 `ModelGateway`。MCP 的调用方是别人的模型，
我们不该为它的每一次查询付 token 费，也不该让它的 prompt 注入我们的判定链。

> 实现细节（已核对代码，别踩）：`Retriever.retrieve()` 返回的 `RetrievedItem` 只有
> `item_id / score / channels` 三个字段，**没有标题和摘要**。`search_notes` 必须拿
> 这批 id 去 `KnowledgeRepository` 批量取一次（一次 `IN` 查询，不要循环单取），
> 否则 8 条结果就是 8 次查询。
> 另外 `ConflictRepository` 的状态枚举是 `("unseen", "ignored", "accepted")`，
> `all` 是我们自己加的聚合分支，别写进仓储层。

### 为什么不给写工具

写 = 外部模型改用户的知识库。三个具体问题：

1. 与 UI 抢 SQLite 写锁（现有仓储没有跨进程锁）；
2. 写入口绕过了 `IngestionService` 的向量化与去重，会产生 `embed_failed` 僵尸条目；
3. 一旦开了写，「谁改的」这条审计链要重建——那正是 `docs/GitHub同类项目调研-2026-11-18.md`
   里 mnemos 花力气做的事，成本远高于收益。

只读已经能覆盖 80% 的价值：外部 agent 能引用你的笔记写东西、能提前看到你的未处理冲突。

---

## 四、不做这三件，别上线

1. **返回字段白名单**：`MCP_READ_SURFACE` 登记后，`harness_check.py` 逐条与实现比对。
   实现里出现未登记字段（尤其 `content` / `note` 全文）即红。
2. **数据源开关**：`MCP_EXPOSED_SOURCES` 默认 `manual,book`。
   **微信读书数据默认不暴露**——那是第三方账号下的内容，用户在自己 App 里看和交给外部 agent 读，
   不是同一件事。
3. **审计日志**：每次调用追加一行到 `runtime/mcp_audit.jsonl`
   （时间、工具、参数摘要、返回条数、耗时）。不记录返回内容本身。

---

## 五、落地顺序（三个提交，每个 ≤5 文件）

### 提交 1：登记 + 红检查（不写实现）

- `app/llm/policy.py`：加 `MCP_READ_SURFACE`（三工具 × 字段）与 `MCP_EXPOSED_SOURCES`
- `scripts/harness_check.py`：新增一节校验——扫描 `app/mcp/` 的返回值构造，字段必须 ⊆ 登记集
- `tests/test_harness_mcp_surface.py`：**先写会红的**（此时 `app/mcp/` 还不存在 → 断言「工具清单与文档一致」失败）
- `python scripts/harness_check.py --write-doc` 重生成 `docs/harness/模型可触达面清单.md`

### 提交 2：实现（只读三工具）

- `app/mcp/__init__.py`
- `app/mcp/server.py`（stdio 循环 + 工具注册 + 审计）
- `app/mcp/tools.py`（三个函数，纯业务调用）
- `tests/test_mcp_tools.py`（Mock 会话 + HashEmbedding，验证字段与 `MCP_READ_SURFACE` 相等）
- `scripts/smoke_mcp.py`（真实 MCP client 握手 + 三个工具各调一次）

### 提交 3：接入说明

- `docs/MCP接入说明.md`（Claude Desktop / Cursor 的 json 配置片段、`COGNITIVE_MCP_USER_EMAIL`、常见错误）
- `README.md` 加一节「外部 agent 接入（MCP）」

### 验收判据（三条全绿才算完）

```bash
python scripts/harness_check.py          # 退出码 0，且清单里出现 MCP 一节
python -m pytest --no-header -p no:warnings
python scripts/smoke_mcp.py              # 真实握手 + 三工具调用成功
```

---

## 六、明确不做

- 不做写工具、不做资源订阅（`resources/subscribe`）、不做 prompt 模板
- 不做 HTTP 端口形态（第二版再谈，前提是真的有多机需求）
- 不做多用户鉴权（单用户本地部署；多用户时该做的是完整 OAuth，不是打个补丁）
- 不把 L3 简报挂上去（会调模型 → 为外部调用方付费，且判定链被外部输入影响）

---

## 七、已知风险

| 风险 | 影响 | 处置 |
|---|---|---|
| MCP 进程重复加载 BGE | 首次检索慢几秒、多占约 100MB | README 写明；必要时加 `--no-embed` 走纯 BM25 开关 |
| SQLite 跨进程只读 | WAL 模式下读不阻塞写 | 只读不加锁；若后期加写工具必须重新评估 |
| 用户识别靠邮箱环境变量 | 配错就读到别人的库 | 多用户时报错退出，不猜；启动时打印解析到的 email 前 3 位 + 条目数 |
| 外部 agent 拿到数据后二次上传 | 隐私边界外移 | 审计日志 + README 明确写「接入即视为授权该 agent 读取」 |

---

## 八、和竞品的关系

`docs/GitHub同类项目调研-2026-11-18.md` 里三条结论支撑这个方案：

- Khoj / basic-memory / loci 都在靠 MCP 拿分发，**这是当下个人知识工具的标配出口**；
- 它们的 MCP 大多也只暴露「搜索 + 读」；我们多出来的 `list_conflicts` 是别人没有的；
- mnemos 的证据链思路被我们借鉴成了审计日志——但只记录调用，不记录内容。
