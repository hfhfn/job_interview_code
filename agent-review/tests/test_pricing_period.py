"""DeepSeek 高峰/空闲时段判定的单元测试。"""
from datetime import datetime, timedelta, timezone

import pytest

from app.pricing_period import OFF_PEAK, PEAK, current_peak_period, pricing_tier_label

BJ = timezone(timedelta(hours=8))


@pytest.mark.parametrize(
    "dt,expected",
    [
        # 工作日边界
        (datetime(2026, 12, 14, 8, 59, tzinfo=BJ), OFF_PEAK),   # 周一 08:59
        (datetime(2026, 12, 14, 9, 0, tzinfo=BJ), PEAK),        # 周一 09:00
        (datetime(2026, 12, 14, 11, 59, tzinfo=BJ), PEAK),      # 周一 11:59
        (datetime(2026, 12, 14, 12, 0, tzinfo=BJ), OFF_PEAK),   # 周一 12:00 午休
        (datetime(2026, 12, 14, 13, 59, tzinfo=BJ), OFF_PEAK),
        (datetime(2026, 12, 14, 14, 0, tzinfo=BJ), PEAK),       # 周一 14:00
        (datetime(2026, 12, 14, 17, 59, tzinfo=BJ), PEAK),
        (datetime(2026, 12, 14, 18, 0, tzinfo=BJ), OFF_PEAK),   # 周一 18:00
        # 周末全天空闲
        (datetime(2026, 12, 19, 10, 0, tzinfo=BJ), OFF_PEAK),   # 周六
        (datetime(2026, 12, 20, 15, 0, tzinfo=BJ), OFF_PEAK),   # 周日
        # 周五仍算工作日
        (datetime(2026, 12, 18, 10, 0, tzinfo=BJ), PEAK),
        # 时区换算：UTC 01:00 = 北京 09:00
        (datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc), PEAK),
    ],
)
def test_current_peak_period(dt, expected):
    assert current_peak_period(dt) == expected


def test_pricing_tier_label():
    assert pricing_tier_label(PEAK) == "Peak（高峰时段）"
    assert pricing_tier_label(OFF_PEAK) == "Off-Peak（空闲时段）"
    # 未知值回退到空闲档，避免误用高峰价
    assert pricing_tier_label("unknown") == "Off-Peak（空闲时段）"
