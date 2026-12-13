"""
setup_pricing - 为 DeepSeek 模型配置 Langfuse 价格表

Langfuse 用「每 token 的美元单价」计算成本。DeepSeek 官方价格是
「每百万 token 的人民币价格」，因此需要两步换算：

    美元单价 = 人民币价格 / 1_000_000 / 汇率

本脚本按 DeepSeek 官方定价页（2026-12）配置以下模型：

    deepseek-flash   （DeepSeek-V4.1-Flash）
    deepseek-v4-pro  （DeepSeek-V4-Pro）

官方价格（人民币 / 百万 tokens）：

                    空闲时段    高峰时段
    flash  输入(命中)    0.02       0.04
    flash  输入(未命中)  1          2
    flash  输出          4          8

    pro    输入(命中)    0.15       0.30
    pro    输入(未命中)  4.5        9
    pro    输出          13.5       27

高峰时段 = 北京时间周一至周五 9:00-12:00、14:00-18:00（不含法定节假日）。

重要限制：
    Langfuse 的 pricing tier 只支持按「usage 数量」或「model_parameters / metadata」
    分档，**不支持按时间段自动切换**。因此本脚本：
      - 默认 tier（is_default=true）使用「高峰时段价格」，成本估算偏保守；
      - 另建一个名为「Off-Peak（空闲时段）」的非默认 tier，
        若请求的 metadata 带 `peak_period=off_peak`，则按空闲价计算。

用法：
    uv run python scripts/setup_pricing.py
    uv run python scripts/setup_pricing.py --list
    uv run python scripts/setup_pricing.py --delete
    uv run python scripts/setup_pricing.py --rate 7.1   # 手动指定汇率
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid

if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

PG_CONTAINER = "agent_postgres"
PG_DB = "langfuse_v4"
PG_USER = "postgres"

# 2026-12-13 汇率（1 USD ≈ 6.70 CNY），可通过 --rate 覆盖
DEFAULT_USD_CNY = 6.70
MILLION = 1_000_000

# DeepSeek 官方价格（人民币 / 百万 tokens）
# usage_type 对应 Langfuse 的 token 分类：
#   input             = 输入（缓存未命中）
#   input_cache_read  = 输入（缓存命中）
#   output            = 输出
#   output_reasoning  = 推理 token（按输出价计费）
DEEPSEEK_PRICING = {
    "deepseek-flash": {
        "match_pattern": r"(?i)^(deepseek/)?(deepseek-flash)$",
        "peak": {
            "input": 2.0,
            "input_cache_read": 0.04,
            "output": 8.0,
            "output_reasoning": 8.0,
        },
        "off_peak": {
            "input": 1.0,
            "input_cache_read": 0.02,
            "output": 4.0,
            "output_reasoning": 4.0,
        },
    },
    "deepseek-v4-pro": {
        "match_pattern": r"(?i)^(deepseek/)?(deepseek-v4-pro)$",
        "peak": {
            "input": 9.0,
            "input_cache_read": 0.30,
            "output": 27.0,
            "output_reasoning": 27.0,
        },
        "off_peak": {
            "input": 4.5,
            "input_cache_read": 0.15,
            "output": 13.5,
            "output_reasoning": 13.5,
        },
    },
}


def _run_sql(sql: str, single: bool = False) -> str:
    cmd = [
        "docker", "exec", "-i", PG_CONTAINER,
        "psql", "-U", PG_USER, "-d", PG_DB,
        "-v", "ON_ERROR_STOP=1",
        "-tA" if single else "-A",
        "-F", "\t", "-c", sql,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"SQL 执行失败：{proc.stderr.strip()[:500]}")
    return proc.stdout.strip()


def _lit(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _to_usd(cny_per_million: float, rate: float) -> float:
    """人民币/百万token → 美元/token。"""
    return round(cny_per_million / MILLION / rate, 12)


REDIS_CONTAINER = "agent_langfuse_redis"
REDIS_PASSWORD = "redis_local_secret"


def _clear_model_match_cache() -> int:
    """清除 Langfuse 的模型匹配缓存。

    Langfuse 会把「模型匹配结果」缓存到 Redis（含 NOT_FOUND 标记），
    因此新增价格后必须清缓存，否则仍会按「未找到模型」处理，成本一直为 0。
    """
    try:
        # 先找到匹配的 key
        list_cmd = [
            "docker", "exec", REDIS_CONTAINER, "redis-cli",
            "-a", REDIS_PASSWORD, "--no-auth-warning", "KEYS", "model-price-tiers:*",
        ]
        proc = subprocess.run(list_cmd, capture_output=True, text=True, encoding="utf-8")
        keys = [k for k in proc.stdout.splitlines() if k.strip() and "epoch" not in k]
        if not keys:
            return 0
        del_cmd = [
            "docker", "exec", REDIS_CONTAINER, "redis-cli",
            "-a", REDIS_PASSWORD, "--no-auth-warning", "DEL", *keys,
        ]
        subprocess.run(del_cmd, capture_output=True, text=True, encoding="utf-8")
        return len(keys)
    except Exception:
        return 0


def upsert_model(model_name: str, spec: dict, rate: float) -> str:
    """创建或更新一个模型及其价格。"""
    pattern = spec["match_pattern"]

    # 先清理同名模型（含 tier 与 price），保证幂等且不会出现重复档位
    existing = _run_sql(
        f"SELECT id FROM models WHERE model_name = {_lit(model_name)} AND project_id IS NULL",
        single=True,
    )
    for model_id in [x for x in existing.splitlines() if x.strip()]:
        _run_sql(f"DELETE FROM prices WHERE pricing_tier_id IN "
                 f"(SELECT id FROM pricing_tiers WHERE model_id = {_lit(model_id)})")
        _run_sql(f"DELETE FROM pricing_tiers WHERE model_id = {_lit(model_id)}")
        _run_sql(f"DELETE FROM models WHERE id = {_lit(model_id)}")

    model_id = "mdl_" + uuid.uuid4().hex[:24]
    peak_input = _to_usd(spec["peak"]["input"], rate)
    peak_output = _to_usd(spec["peak"]["output"], rate)

    _run_sql(f"""
        INSERT INTO models (
            id, created_at, updated_at, project_id, model_name, match_pattern,
            start_date, input_price, output_price, total_price, unit,
            tokenizer_config, tokenizer_id, scope, organization_id
        ) VALUES (
            {_lit(model_id)}, now(), now(), NULL, {_lit(model_name)}, {_lit(pattern)},
            now() - INTERVAL '1 year', {peak_input}, {peak_output}, NULL, 'TOKENS',
            {_lit(json.dumps({"tokenizerModel": model_name, "tokensPerMessage": 3, "tokensPerName": 1}))}::jsonb,
            'openai', 'LANGFUSE', NULL
        )
    """)

    # 两个档位：高峰（默认）与空闲（按 metadata 切换）
    tiers = [
        ("Peak（高峰时段）", True, 0, [], spec["peak"]),
        (
            "Off-Peak（空闲时段）", False, 1,
            [{"source": "metadata", "key": "peak_period",
              "operator": "in", "values": ["off_peak"]}],
            spec["off_peak"],
        ),
    ]
    for name, is_default, priority, conditions, prices in tiers:
        tier_id = "tier_" + uuid.uuid4().hex[:24]
        _run_sql(f"""
            INSERT INTO pricing_tiers (
                id, created_at, updated_at, model_id, name, is_default, priority, conditions
            ) VALUES (
                {_lit(tier_id)}, now(), now(), {_lit(model_id)},
                {_lit(name)}, {'true' if is_default else 'false'}, {priority},
                {_lit(json.dumps(conditions))}::jsonb
            )
        """)
        for usage_type, cny in prices.items():
            _run_sql(f"""
                INSERT INTO prices (
                    id, created_at, updated_at, model_id, usage_type, price,
                    project_id, pricing_tier_id
                ) VALUES (
                    {_lit('prc_' + uuid.uuid4().hex[:24])}, now(), now(),
                    {_lit(model_id)}, {_lit(usage_type)}, {_to_usd(cny, rate)},
                    NULL, {_lit(tier_id)}
                )
            """)
    return model_id


def list_models() -> None:
    out = _run_sql("""
        SELECT m.model_name, t.name, t.is_default, p.usage_type,
               round(p.price * 1000000, 6) AS usd_per_million
          FROM models m
          JOIN pricing_tiers t ON t.model_id = m.id
          JOIN prices p ON p.pricing_tier_id = t.id
         WHERE m.project_id IS NULL AND m.model_name ILIKE 'deepseek%'
         ORDER BY m.model_name, t.priority, p.usage_type
    """)
    if not out:
        print("（未找到 DeepSeek 价格配置）")
        return
    print(f"{'模型':<18} {'档位':<20} {'默认':<5} {'usage_type':<20} {'$/百万token':>12}")
    print("-" * 82)
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 5:
            print(f"{parts[0]:<18} {parts[1]:<20} {parts[2]:<5} {parts[3]:<20} {parts[4]:>12}")


def delete_models() -> None:
    for model_name in DEEPSEEK_PRICING:
        ids = _run_sql(
            f"SELECT id FROM models WHERE model_name = {_lit(model_name)} AND project_id IS NULL",
            single=True,
        )
        for model_id in [x for x in ids.splitlines() if x.strip()]:
            _run_sql(f"DELETE FROM prices WHERE pricing_tier_id IN "
                     f"(SELECT id FROM pricing_tiers WHERE model_id = {_lit(model_id)})")
            _run_sql(f"DELETE FROM pricing_tiers WHERE model_id = {_lit(model_id)}")
            _run_sql(f"DELETE FROM models WHERE id = {_lit(model_id)}")
    print("已删除 DeepSeek 价格配置。")


def main() -> int:
    parser = argparse.ArgumentParser(description="配置 DeepSeek 模型价格")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--delete", action="store_true")
    parser.add_argument("--rate", type=float, default=DEFAULT_USD_CNY,
                        help=f"USD/CNY 汇率（默认 {DEFAULT_USD_CNY}）")
    args = parser.parse_args()

    try:
        if args.list:
            list_models()
            return 0
        if args.delete:
            delete_models()
            return 0

        print(f"汇率：1 USD = {args.rate} CNY")
        print("官方价格（CNY/百万token）→ 换算为 USD/token\n")
        for model_name, spec in DEEPSEEK_PRICING.items():
            model_id = upsert_model(model_name, spec, args.rate)
            print(f"  ✓ {model_name}  →  {model_id}")

        cleared = _clear_model_match_cache()
        if cleared:
            print(f"\n已清除 {cleared} 条模型匹配缓存（否则成本仍会显示 0）。")

        print("\n当前配置：")
        list_models()
        print("\n说明：")
        print("  · 默认档位（Peak）用于日常估算，价格偏保守。")
        print("  · 若想按空闲时段计价，在请求 metadata 里加 "
              "peak_period=off_peak。")
        print("  · Langfuse 不支持按时间段自动切换档位，这是其 schema 限制。")
        return 0
    except Exception as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
