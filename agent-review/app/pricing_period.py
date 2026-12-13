"""pricing_period - DeepSeek 高峰/空闲时段判定

DeepSeek 的计价分为两档（空闲时段价格约为高峰的一半）：

    高峰时段：北京时间 周一至周五 9:00-12:00、14:00-18:00
    空闲时段：其余时间，包括周末与法定节假日

判定结果会写入 Langfuse 请求 metadata 的 `peak_period` 字段
（`peak` / `off_peak`），由 pricing tier 的 conditions 自动匹配对应价格。

注意：法定节假日无法仅凭日期推断，这里只区分工作日与周末。
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

BEIJING_TZ = timezone(timedelta(hours=8))
PEAK_WINDOWS = ((time(9, 0), time(12, 0)), (time(14, 0), time(18, 0)))

PEAK = "peak"
OFF_PEAK = "off_peak"

# 与 scripts/setup_pricing.py 中的 tier 名称保持一致
TIER_LABELS = {
    PEAK: "Peak（高峰时段）",
    OFF_PEAK: "Off-Peak（空闲时段）",
}


def current_peak_period(now: datetime | None = None) -> str:
    """返回 PEAK 或 OFF_PEAK（按北京时间判断）。"""
    local = (now or datetime.now(timezone.utc)).astimezone(BEIJING_TZ)
    if local.weekday() >= 5:          # 周六 / 周日
        return OFF_PEAK
    current = local.time()
    for start, end in PEAK_WINDOWS:
        if start <= current < end:
            return PEAK
    return OFF_PEAK


def pricing_tier_label(period: str) -> str:
    """把时段标识翻译成 Langfuse 里的档位名称。"""
    return TIER_LABELS.get(period, TIER_LABELS[OFF_PEAK])
