# Langfuse 全链路追踪性能与 Token 分析报告

- **生成日期**：2026-12-08
- **环境**：本地 docker-compose（Langfuse v4 / ClickHouse 25.12 / PostgreSQL 16 + pgvector）
- **分析入口**：`GET /api/v1/chat` 返回的 `trace_id`
- **本次 trace**：`77d24849e72c88c5c3c9cf7085a1de75`
- **测试请求**：
  - `user_id`：`perf_demo_user`
  - `thread_id`：`perf_demo_20261208`
  - `message`：`帮我查一下 rag-pipeline 的健康状态`
- **配套 SQL 文件**：`analysis/langfuse_trace_analysis.sql`

---

## 1. 查询的数据库与表

### ClickHouse（容器 `agent_langfuse_clickhouse`，库 `default`）

| 表 | 实际状态 | 用途 |
|---|---|---|
| `events_full` | 46 行（本次 trace 14 行） | 完整 `input/output`，明细下钻 |
| `events_core` | 46 行 | `input/output` 截断约 200 字符，聚合统计 |
| `traces` | 0 行 | v3 legacy 兼容表，当前未回填 |
| `observations` | 0 行 | v3 legacy 兼容表，当前未回填 |

### PostgreSQL（容器 `agent_postgres`，库 `agent_db`）

| 表 | 用途 |
|---|---|
| `checkpoints` | 短期记忆：检查点索引/元数据 |
| `checkpoint_blobs` | 短期记忆：channel 实际值（msgpack） |
| `checkpoint_writes` | 短期记忆：待写 channel |
| `store` | 长期记忆：正文（`prefix = memories.<user_id>`） |
| `store_vectors` | 长期记忆：向量（pgvector，1024 维） |

> 注意：在 Langfuse v4 中，`traces` / `observations` 是兼容表，worker 日志显示 dual-write 尚未处理分区，因此当前分析应以 `events_full` / `events_core` 为准。

---

## 2. 写入说明

本次只发起了一次正常聊天请求，没有手工执行 `INSERT/UPDATE/DELETE`，也没有修改代码或配置文件。

应用自然产生的写入：

| 写入位置 | 数量 |
|---|---:|
| ClickHouse `events_full`（本次 trace） | 14 个 span |
| PostgreSQL `checkpoints`（thread `perf_demo_20261208`） | 7 条 |
| PostgreSQL `store`（用户 `perf_demo_user`） | 0 条 |

`store` 中现有 1 条长期记忆属于 `u_1001`，是本次测试之前已有数据，不是本次请求写入的。

---

## 3. 结论摘要

1. **冷态首请求的性能瓶颈是 embedding 冷启动**：`recall` 耗时 2253 ms，占整条 trace 的 42.9%；热态下同样操作只需 141 ms。本机 Ollama 的 `bge-m3` 在空闲后会被卸载，重新加载约 2 秒。
2. **热态下瓶颈回到 LLM**：3 次 LLM 调用合计 2934 ms，占 56%；工具执行只有 5 ms，checkpoint 写库等根节点剩余开销只有 23 ms。
3. **token 开销最大的节点是 `memorize`**：它只调用 1 次，却消耗 453 个新鲜输入 token（占新鲜输入的 53.3%）和 499 个总 token（占 34.7%），且没有缓存命中。对简单工具查询来说，这是一次额外且性价比很低的 LLM 调用。
4. **`agent` 的工具回环产生了 2 次 LLM 调用**：第二次带工具结果，缓存命中 256 token，说明 DeepSeek 上下文缓存生效。

---

## 4. Trace 级 KPI

| 指标 | 值 |
|---|---:|
| 总耗时 `wall_ms` | 5248 ms |
| span 数量 | 14 |
| LLM 调用次数 | 3 |
| 新鲜输入 token (`input`) | 850 |
| 缓存命中 token (`input_cache_read`) | 384 |
| 输出 token (`output`) | 158 |
| 推理 token (`output_reasoning`) | 48 |
| `usage_details['total']` 合计 | 1440 |
| 成本 | 0（`deepseek-flash` 未配置价格） |

> token 口径：`total = input + input_cache_read + output + output_reasoning`。只统计 `input` 会漏掉缓存命中和推理 token。

### 3 次 LLM 调用明细

| 所属节点 | 新鲜输入 | 输出 | 缓存读 | 推理 | total | 耗时 |
|---|---:|---:|---:|---:|---:|---:|
| `agent` 第 1 次 | 218 | 43 | 128 | 21 | 410 | 933 ms |
| `agent` 第 2 次 | 179 | 96 | 256 | 0 | 531 | 1172 ms |
| `memorize` | 453 | 19 | 0 | 27 | 499 | 829 ms |

模型均为 `deepseek-flash`，`model_parameters = {"temperature": 0.2}`，`completion_start_time` 为空（非流式调用）。

---

## 5. 耗时归因（自身耗时）

父节点的耗时包含子节点，因此用 `self_ms = total_ms - 子节点耗时之和` 判断真正的瓶颈。

| 节点 | 自身耗时 | 占比 | 说明 |
|---|---:|---:|---|
| `recall` | 2253 ms | 42.9% | 向量检索 + Ollama embedding，无子 span |
| `agent` 第 2 次 LLM | 1172 ms | 22.3% | 带工具结果后的第二轮推理 |
| `agent` 第 1 次 LLM | 933 ms | 17.8% | 决定调用工具 |
| `memorize` LLM | 829 ms | 15.8% | 结构化记忆提取 |
| `tools` | 5 ms | 0.1% | LangGraph ToolNode |
| `query_service_health` | 3 ms | 0.1% | 工具函数本身 |
| 根节点剩余耗时 | 23 ms | 0.4% | checkpoint 写库、编排等未追踪开销 |

---

## 6. Token 归因（按业务节点）

| 节点 | 调用次数 | 新鲜输入 | 输出 | 缓存读 | 推理 | 总 token | 总 token 占比 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `agent` | 2 | 397 | 139 | 384 | 21 | 941 | 65.3% |
| `memorize` | 1 | 453 | 19 | 0 | 27 | 499 | 34.7% |

按新鲜输入 token 看：

- `memorize`：453 / 850 = **53.3%**
- `agent`：397 / 850 = **46.7%**

`memorize` 的输入甚至高于任何一次 `agent` 调用，但输出只有一个很小的结构化 JSON。

---

## 7. `recall` 冷启动验证

同一条 trace 中 `recall` 为 2253 ms；直接调用本地 Ollama embedding 接口，热态耗时：

| 调用 | 耗时 |
|---|---:|
| 第 1 次（进程内热态） | 112.7 ms |
| 第 2 次 | 56.2 ms |

再看已有的 4 条 trace：

| 时间 | `recall` 耗时 | 状态推断 |
|---|---:|---|
| 07:52 | 1975 ms | 冷启动 |
| 07:55 | 141 ms | 热态 |
| 08:22 | 2203 ms | 空闲 27 分钟后冷启动 |
| 10:30（本次） | 2253 ms | 空闲约 2 小时后冷启动 |

这与 Ollama 默认 `keep_alive=5m`（空闲 5 分钟卸载模型）的行为一致，说明瓶颈主要是模型加载，而不是 pgvector 检索本身。

### 跨 trace 节点 p50 / p95（`events_core`，仅 4 条 trace）

| 节点 | 类型 | 调用次数 | p50 | p95 | 总 token |
|---|---|---:|---:|---:|---:|
| `ChatOpenAI` | GENERATION | 10 | 1192 ms | 6000 ms | 6828 |
| `recall` | CHAIN | 4 | 2089 ms | 2246 ms | 0 |
| `memorize` | CHAIN | 4 | 1128 ms | 1392 ms | 0 |
| `agent` | AGENT | 6 | 1819 ms | 6880 ms | 0 |

> 样本量太小，p95 目前仅用于演示方法，不具备统计意义。

---

## 8. 诊断与优化建议

| 优先级 | 问题 | 证据 | 建议 |
|---|---|---|---|
| P0 | 冷态 embedding 加载慢 | `recall` 冷态 2.0–2.3 s，热态 0.14 s | 应用启动时主动 warm-up（embed 一次空串）；或调大 Ollama `keep_alive`；或加 embedding 缓存 |
| P1 | `memorize` token 成本高 | 1 次调用占 34.7% 总 token、53.3% 新鲜输入 | 规则预筛、每 N 轮抽样、换小模型，或将提取并入主 `agent` 调用 |
| P2 | 工具回环放大 LLM 调用 | 一次工具调用导致 `agent` 执行 2 次 | 限制循环次数；裁剪工具返回内容；保持 system prompt 稳定以提高缓存命中 |
| — | checkpoint 写库 | 根节点自身耗时 23 ms | 当前不是瓶颈，无需处理 |

成本分析注意：当前 `cost_details` 为空、`total_cost = 0`，说明 Langfuse 没有 `deepseek-flash` 的价格配置。若要比较金额，需要配置模型单价，或按 token 数自行换算。

---

## 9. 口径与限制

1. `events_core` 的 `input/output` 会被截断到约 200 字符；查看 prompt/output 原文应查 `events_full`。
2. `traces` / `observations` 当前为 0 行，是 v3 legacy 兼容表，不要用于本次分析。
3. 根 span 用 `is_app_root = true` 判断，不能依赖 `parent_span_id IS NULL`。
4. 本次只有 4 条历史 trace，横向统计仅用于验证方法。
5. `completion_start_time` 为空，因为应用使用 `ainvoke` 非流式调用，无法计算 TTFT。

---

## 附录：记忆库现状（PostgreSQL `agent_db`）

| 表 | 当前数据 |
|---|---|
| `store` | 1 行，属于 `memories.u_1001`，内容为技术栈偏好 |
| `store_vectors` | 1 行，与 `store` 对应 |
| `checkpoints` | 24 行（其中 `perf_demo_20261208` 7 行） |
| `checkpoint_blobs` | 保存 `messages` / `recalled_memories` 等 channel 的 msgpack 值 |
| `checkpoint_writes` | 待写 channel；本次无异常 |

`perf_demo_user` 本次没有新增长期记忆，说明 `memorize` 节点判定该轮对话没有值得跨会话保存的信息，但仍付出了一次完整 LLM 调用的成本。
