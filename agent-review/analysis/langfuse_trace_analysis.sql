-- =====================================================================
-- Langfuse v4 全链路追踪 + LangGraph 记忆库 分析 SQL
-- 生成日期: 2026-12-08
-- 项目: agent-review (docker-compose 本地环境)
--
-- =====================================================================
-- 一、数据库与表
-- =====================================================================
-- ClickHouse: 库 `default`（容器 agent_langfuse_clickhouse）
--   events_full   : 完整 input/output（ZSTD 压缩），字段最全，用于明细下钻
--   events_core   : input/output 截断约 200 字符，用于聚合、p50/p95 统计
--   traces        : v3 legacy 兼容表，当前 0 行，不使用
--   observations  : v3 legacy 兼容表，当前 0 行，不使用
--
-- PostgreSQL: 库 `agent_db`（容器 agent_postgres）
--   checkpoints          : 短期记忆（检查点索引/元数据）
--   checkpoint_blobs     : 短期记忆（channel 实际值，msgpack）
--   checkpoint_writes    : 短期记忆（未合并的待写 channel）
--   store                : 长期记忆正文（prefix = memories.<user_id>）
--   store_vectors        : 长期记忆向量（pgvector, 1024 维）
--
-- =====================================================================
-- 二、连接方式
-- =====================================================================
-- ClickHouse:
--   docker exec -it agent_langfuse_clickhouse clickhouse-client \
--     --user clickhouse --password clickhouse_local
--
-- PostgreSQL:
--   docker exec -it agent_postgres psql -U postgres -d agent_db
--
-- 本文件的 ClickHouse 部分使用 {trace_id:String} 参数。执行时只取第一部分的语句，
-- 不要直接把整个文件喂给 clickhouse-client（末尾有 psql 专用语句）。可以这样做：
--   sed '/^-- \[POSTGRES_SECTION_START\]/,$d' analysis/langfuse_trace_analysis.sql > /tmp/ch.sql
--   docker exec -i agent_langfuse_clickhouse clickhouse-client \
--     --user clickhouse --password clickhouse_local \
--     --param_trace_id='77d24849e72c88c5c3c9cf7085a1de75' \
--     --multiquery < /tmp/ch.sql
--
-- PostgreSQL 段落请复制到：
--   docker exec -it agent_postgres psql -U postgres -d agent_db
--
-- =====================================================================
-- 三、字段口径与注意事项
-- =====================================================================
-- 1. observation type 为大写: CHAIN / AGENT / GENERATION / TOOL
-- 2. 根 span 用 is_app_root = true 识别（根 span 的 parent_span_id 不为空）
-- 3. usage_details 是可加的 token 分类:
--       total = input + input_cache_read + output + output_reasoning
--       prompt tokens     = input + input_cache_read
--       completion tokens = output + output_reasoning
--    只加 input 会少算缓存命中和推理 token。
-- 4. total_cost 依赖 Langfuse 的模型价格表；deepseek-flash 未配置价格时为 0，
--    此时只能比较 token，不能直接比较金额。
-- 5. completion_start_time 为空是因为应用使用 ainvoke 非流式调用，
--    不能用它计算 TTFT。
-- 6. events_core 中的 input/output 被截断到约 200 字符；
--    需要看原文时查 events_full。
-- =====================================================================


-- =====================================================================
-- 第一部分：ClickHouse（default 库）
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. 最近 trace 列表：耗时 / LLM 调用次数 / token / 成本
--    按 wall_ms 或 total_tokens 排序，用于定位最慢、最贵的请求
-- ---------------------------------------------------------------------
SELECT
    trace_id,
    any(user_id)    AS user_id,
    any(session_id) AS session_id,
    min(start_time) AS started_at,
    max(coalesce(end_time, now())) AS ended_at,
    dateDiff('millisecond', min(start_time),
             max(coalesce(end_time, now()))) AS wall_ms,
    countIf(type = 'GENERATION') AS llm_calls,
    sumIf(usage_details['total'], type = 'GENERATION')             AS total_tokens,
    sumIf(usage_details['input'], type = 'GENERATION')             AS fresh_input,
    sumIf(usage_details['input_cache_read'], type = 'GENERATION')  AS cache_read,
    sumIf(usage_details['output'], type = 'GENERATION')            AS output_tokens,
    sumIf(usage_details['output_reasoning'], type = 'GENERATION')  AS reasoning_tokens,
    sumIf(total_cost, type = 'GENERATION')                         AS cost
FROM default.events_full
WHERE is_deleted = 0
  AND start_time >= now() - INTERVAL 7 DAY
GROUP BY trace_id
ORDER BY wall_ms DESC        -- 找性能瓶颈；找 token 热点改成 total_tokens DESC
LIMIT 20;


-- ---------------------------------------------------------------------
-- 2. 单条 trace 的 KPI（总耗时、LLM 次数、token 组成）
-- ---------------------------------------------------------------------
SELECT
    count() AS spans,
    countIf(type = 'GENERATION') AS llm_calls,
    sumIf(usage_details['input'], type = 'GENERATION')             AS fresh_input,
    sumIf(usage_details['input_cache_read'], type = 'GENERATION')  AS cache_read,
    sumIf(usage_details['output'], type = 'GENERATION')            AS output_tokens,
    sumIf(usage_details['output_reasoning'], type = 'GENERATION')  AS reasoning_tokens,
    sumIf(usage_details['total'], type = 'GENERATION')             AS total_tokens,
    sumIf(total_cost, type = 'GENERATION')                          AS cost,
    dateDiff('millisecond', min(start_time),
             max(coalesce(end_time, now()))) AS wall_ms
FROM default.events_full
WHERE trace_id = {trace_id:String}
  AND is_deleted = 0;


-- ---------------------------------------------------------------------
-- 3. 单条 trace 的耗时归因：每个 span 的自身耗时（排除子节点）
--    父节点 total_ms 包含子节点，self_ms 才是它自己真正花掉的时间
-- ---------------------------------------------------------------------
WITH s AS (
    SELECT
        span_id, parent_span_id, name, type, is_app_root,
        start_time, end_time,
        dateDiff('millisecond', start_time, coalesce(end_time, now())) AS total_ms,
        usage_details
    FROM default.events_full
    WHERE trace_id = {trace_id:String} AND is_deleted = 0
),
c AS (
    SELECT parent_span_id AS pid, sum(total_ms) AS child_ms
    FROM s
    WHERE parent_span_id IN (SELECT span_id FROM s)
    GROUP BY pid
),
w AS (
    SELECT max(total_ms) AS wall_ms
    FROM s
    WHERE is_app_root
)
SELECT
    s.name,
    s.type,
    s.total_ms,
    s.total_ms - coalesce(c.child_ms, 0) AS self_ms,
    round(100 * (s.total_ms - coalesce(c.child_ms, 0)) / w.wall_ms, 1) AS self_pct,
    s.usage_details['input']            AS in_tok,
    s.usage_details['output']           AS out_tok,
    s.usage_details['input_cache_read'] AS cache_read,
    s.usage_details['output_reasoning'] AS reasoning,
    s.usage_details['total']            AS total_tok
FROM s
LEFT JOIN c ON c.pid = s.span_id
CROSS JOIN w
ORDER BY self_ms DESC;


-- ---------------------------------------------------------------------
-- 4. token 归因：把每个 GENERATION 归到最近的 LangGraph 业务节点
--    因为所有 LLM 调用的 name 都可能是 ChatOpenAI，
--    直接按 name 分组会把 agent / memorize 混在一起。
--    这里递归向上走，跳过 RunnableSequence / RunnableLambda / LangGraph 包装层。
-- ---------------------------------------------------------------------
WITH RECURSIVE
spans AS (
    SELECT span_id, parent_span_id, name, type, usage_details, total_cost
    FROM default.events_full
    WHERE trace_id = {trace_id:String} AND is_deleted = 0
),
walk AS (
    SELECT span_id AS leaf, span_id AS cur, parent_span_id, name, type, 0 AS depth
    FROM spans
    UNION ALL
    SELECT w.leaf, s.span_id, s.parent_span_id, s.name, s.type, w.depth + 1
    FROM walk w
    JOIN spans s ON s.span_id = w.parent_span_id
    WHERE w.depth < 10
),
gen AS (
    SELECT * FROM spans WHERE type = 'GENERATION'
),
node_of AS (
    SELECT w.leaf, argMin(w.name, w.depth) AS node
    FROM walk w
    WHERE w.depth > 0
      AND w.name NOT IN ('RunnableSequence', 'RunnableLambda', 'LangGraph')
    GROUP BY w.leaf
)
SELECT
    n.node,
    count() AS calls,
    sum(g.usage_details['input'])             AS fresh_input,
    sum(g.usage_details['output'])            AS output_tokens,
    sum(g.usage_details['input_cache_read'])  AS cache_read,
    sum(g.usage_details['output_reasoning'])  AS reasoning,
    sum(g.usage_details['total'])             AS total_tokens,
    sum(g.total_cost)                          AS cost
FROM gen g
JOIN node_of n ON n.leaf = g.span_id
GROUP BY n.node
ORDER BY total_tokens DESC;


-- ---------------------------------------------------------------------
-- 5. 每次 LLM 调用明细：模型、参数、usage、输入输出体积
-- ---------------------------------------------------------------------
SELECT
    span_id,
    parent_span_id,
    name,
    provided_model_name,
    completion_start_time,
    start_time,
    end_time,
    dateDiff('millisecond', start_time, coalesce(end_time, now())) AS dur_ms,
    provided_usage_details,
    usage_details,
    provided_cost_details,
    cost_details,
    model_parameters,
    tool_call_names,
    length(input)  AS input_bytes,
    length(output) AS output_bytes
FROM default.events_full
WHERE trace_id = {trace_id:String}
  AND type = 'GENERATION'
  AND is_deleted = 0
ORDER BY start_time;


-- ---------------------------------------------------------------------
-- 6. 跨 trace 的节点 p50 / p95（数据量大时用 events_core，查询更轻）
-- ---------------------------------------------------------------------
SELECT
    name,
    type,
    count() AS calls,
    round(quantile(0.5)(dur_ms))  AS p50_ms,
    round(quantile(0.95)(dur_ms)) AS p95_ms,
    round(avg(dur_ms))            AS avg_ms,
    sum(usage_details['total'])   AS total_tokens
FROM (
    SELECT
        name,
        type,
        dateDiff('millisecond', start_time, coalesce(end_time, now())) AS dur_ms,
        usage_details
    FROM default.events_core
    WHERE is_deleted = 0
      AND start_time >= now() - INTERVAL 7 DAY
)
GROUP BY name, type
ORDER BY total_tokens DESC;   -- 看耗时热点改成 p95_ms DESC


-- ---------------------------------------------------------------------
-- 7. 排查 token 口径：usage_details / cost_details 里到底有哪些 key
-- ---------------------------------------------------------------------
SELECT
    arrayJoin(mapKeys(usage_details)) AS usage_key,
    count() AS n
FROM default.events_full
WHERE type = 'GENERATION'
  AND is_deleted = 0
  AND start_time >= now() - INTERVAL 7 DAY
GROUP BY usage_key
ORDER BY n DESC;

SELECT
    arrayJoin(mapKeys(cost_details)) AS cost_key,
    count() AS n
FROM default.events_full
WHERE type = 'GENERATION'
  AND is_deleted = 0
  AND start_time >= now() - INTERVAL 7 DAY
GROUP BY cost_key
ORDER BY n DESC;


-- ---------------------------------------------------------------------
-- 8. 检查 v3 legacy 表是否已回填（当前预期为 0）
-- ---------------------------------------------------------------------
SELECT 'traces' AS table_name, count() AS rows FROM default.traces
UNION ALL
SELECT 'observations', count() FROM default.observations;


-- ---------------------------------------------------------------------
-- 9. 查看某条 trace 的完整调用树（按时间顺序）
--    想直接看 input/output 原文时，把 substring 长度调大或直接查 input 字段
-- ---------------------------------------------------------------------
SELECT
    o.name,
    o.type,
    p.name AS parent,
    o.span_id,
    o.parent_span_id,
    o.start_time,
    dateDiff('millisecond', o.start_time, coalesce(o.end_time, now())) AS dur_ms,
    o.usage_details,
    substring(o.input, 1, 300)  AS input_head,
    substring(o.output, 1, 300) AS output_head
FROM default.events_full o
LEFT JOIN default.events_full p
       ON p.span_id = o.parent_span_id
      AND p.trace_id = o.trace_id
WHERE o.trace_id = {trace_id:String}
  AND o.is_deleted = 0
ORDER BY o.start_time;


-- =====================================================================
-- [POSTGRES_SECTION_START]
-- 第二部分：PostgreSQL（agent_db 库）
-- 以下语句在 psql 中执行，不要和上面的 ClickHouse 语句混跑
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. 查看所有记忆相关表
-- ---------------------------------------------------------------------
\dt

-- ---------------------------------------------------------------------
-- 2. 短期记忆：某个 thread 最近的检查点（会话状态索引）
-- ---------------------------------------------------------------------
SELECT
    thread_id,
    checkpoint_id,
    checkpoint->>'ts' AS ts,
    metadata->>'step' AS step,
    metadata->>'source' AS source,
    metadata->>'user_id' AS user_id
FROM checkpoints
WHERE thread_id = 'perf_demo_20261208'
ORDER BY (checkpoint->>'ts')::timestamptz DESC;

-- ---------------------------------------------------------------------
-- 3. 短期记忆：读取某个 thread 最新的 messages channel 原始值
--    blob 是 LangGraph 的 msgpack 序列化数据；
--    需要解码时用 langgraph.checkpoint.serde.jsonplus.JsonPlusSerializer，
--    或直接通过 agent.aget_state({"configurable": {"thread_id": "..."}}) 读取。
-- ---------------------------------------------------------------------
SELECT
    cb.channel,
    cb.type,
    cb.version,
    cb.blob
FROM checkpoints c
JOIN checkpoint_blobs cb
  ON cb.thread_id = c.thread_id
 AND cb.channel   = 'messages'
 AND cb.version   = c.checkpoint->'channel_versions'->>'messages'
WHERE c.thread_id = 'perf_demo_20261208'
ORDER BY (c.checkpoint->>'ts')::timestamptz DESC
LIMIT 1;

-- 查看当轮召回的长期记忆列表（channel = recalled_memories）
SELECT
    cb.channel,
    cb.type,
    cb.blob
FROM checkpoints c
JOIN checkpoint_blobs cb
  ON cb.thread_id = c.thread_id
 AND cb.channel   = 'recalled_memories'
 AND cb.version   = c.checkpoint->'channel_versions'->>'recalled_memories'
WHERE c.thread_id = 'perf_demo_20261208'
ORDER BY (c.checkpoint->>'ts')::timestamptz DESC
LIMIT 1;

-- ---------------------------------------------------------------------
-- 4. 短期记忆：未合并的待写 channel（通常用于中断/恢复排查）
-- ---------------------------------------------------------------------
SELECT
    thread_id,
    checkpoint_id,
    task_id,
    idx,
    channel,
    task_path,
    octet_length(blob) AS bytes
FROM checkpoint_writes
WHERE thread_id = 'perf_demo_20261208'
ORDER BY checkpoint_id DESC, task_id, idx;

-- ---------------------------------------------------------------------
-- 5. 长期记忆：某个用户沉淀的全部记忆
--    prefix 固定格式为 memories.<user_id>
--    value 中的业务字段: content / category / updated_at
-- ---------------------------------------------------------------------
SELECT
    prefix,
    key,
    value->>'content'  AS content,
    value->>'category' AS category,
    value->>'updated_at' AS memory_updated_at,
    created_at,
    updated_at
FROM store
WHERE prefix = 'memories.u_1001'
ORDER BY updated_at DESC;

-- ---------------------------------------------------------------------
-- 6. 长期记忆：各用户记忆条数
-- ---------------------------------------------------------------------
SELECT prefix, count(*) AS memories
FROM store
GROUP BY prefix
ORDER BY memories DESC;

-- ---------------------------------------------------------------------
-- 7. 长期记忆：向量索引检查（bge-m3 为 1024 维）
-- ---------------------------------------------------------------------
SELECT
    prefix,
    key,
    field_name,
    vector_dims(embedding) AS dims,
    updated_at
FROM store_vectors
WHERE prefix = 'memories.u_1001'
ORDER BY updated_at DESC;
