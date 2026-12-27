#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据层缓存口径：缓存文件必须始终代表“完整历史”

回归的是首页“中国建筑（数据不足）”那类问题：选股/卖出预警只看最近 20~40 天，
以前会按调用方的窗口起点建档，缓存被写成一小段，而缓存只向未来增量、从不回填
历史，于是需要长历史的三态判定永远拿不到足够日线。全部走临时目录与桩，不触网。
"""
import os
import sys
sys.path.insert(0, 'libs')
sys.path.insert(0, '.')
import pandas as pd
import pytest

from core import data

COLS = ['date', 'open', 'close', 'high', 'low', 'volume', 'amount',
        'amplitude', 'pct_chg', 'change', 'turnover']


def _frame(start, end, listing='2015-01-05'):
    """按请求窗口造工作日日线（不早于 listing，模拟真实上市日）"""
    s = max(str(start), listing)
    days = pd.date_range(s, str(end), freq='B')
    closes = [10.0 + 0.01 * i for i in range(len(days))]
    return pd.DataFrame({
        'date': [d.strftime('%Y-%m-%d') for d in days],
        'open': closes, 'close': closes, 'high': closes, 'low': closes,
        'volume': [1000.0] * len(days), 'amount': [10000.0] * len(days),
        'amplitude': [1.0] * len(days), 'pct_chg': [0.1] * len(days),
        'change': [0.01] * len(days), 'turnover': [0.5] * len(days)})


class FakeFetch:
    """记录每次请求的 (start,end)，用来断言“建档与回填都拉到最早”"""

    def __init__(self, fail_before=None, fail_after=None):
        self.calls, self.fail_before, self.fail_after = [], fail_before, fail_after

    def __call__(self, code, start_date='1990-01-01', end_date=None):
        self.calls.append((str(start_date), str(end_date)))
        if self.fail_before and str(start_date) <= self.fail_before:
            raise RuntimeError('历史回填失败')
        if self.fail_after and str(start_date) > self.fail_after:
            raise RuntimeError('增量失败')
        return _frame(start_date, end_date), '测试股'


def _write_cache(dirpath, code, df):
    df[COLS].to_csv(os.path.join(str(dirpath), code + '.csv'), index=False)


@pytest.fixture()
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(data, 'DATA_DIR', str(tmp_path))
    return tmp_path


def test_long_window_call_creates_full_history_cache(cache, monkeypatch):
    """建档按调用方窗口来，长窗口读法负责把截断的库回填全：返回仍按窗口切"""
    fake = FakeFetch()
    monkeypatch.setattr(data, 'fetch_kline', fake)
    short = data.get_kline('600000', '2026-10-01', end_date='2026-10-23')
    assert fake.calls[0][0] == '2026-10-01'          # 短窗口只拉自己那段
    stored = pd.read_csv(cache / '600000.csv', dtype={'date': str})
    assert stored['date'].min() == '2026-10-01'      # 起点即请求起点（10-01 是交易日）
    out = data.get_kline('600000', '2015-01-01', end_date='2026-10-23')
    assert fake.calls[-1][0] == data.HIST_START      # 长窗口碰到截断缓存→回填
    stored = pd.read_csv(cache / '600000.csv', dtype={'date': str})
    assert stored['date'].min() == '2015-01-05' and len(out) > len(short)
    assert out['date'].min() == '2015-01-05'         # 长窗口拿到补全后的历史
    assert (cache / '600000.meta').read_text() == '测试股'


def test_short_window_reader_does_not_touch_network(cache, monkeypatch):
    """选股只看最近 20 天：不应被“建全库”责任拖去拉历史（也不会把缓存改短）"""
    _write_cache(cache, '600000', _frame('2026-10-08', '2026-10-23'))
    fake = FakeFetch()
    monkeypatch.setattr(data, 'fetch_kline', fake)
    out = data.get_kline('600000', '2026-10-05', end_date='2026-10-23', refresh=False)
    assert fake.calls == [] and len(out) == 12


def test_truncated_cache_gets_backfilled_once(cache, monkeypatch):
    """历史遗留的截断缓存：被长窗口读到就补一次，补够之后不再重复白拉"""
    _write_cache(cache, '600000', _frame('2026-10-08', '2026-10-23'))
    fake = FakeFetch()
    monkeypatch.setattr(data, 'fetch_kline', fake)
    out = data.get_kline('600000', '2015-01-01', end_date='2026-10-23')
    assert (data.HIST_START, '2026-10-08') in fake.calls          # 往历史回填
    assert len(out) > 60 and out['date'].min() == '2015-01-05'
    n = len(fake.calls)
    data.get_kline('600000', '2015-01-01', end_date='2026-10-23', refresh=False)
    assert len(fake.calls) == n                                    # 已完整，不再请求


def test_full_cache_without_gap_does_not_touch_network(cache, monkeypatch):
    _write_cache(cache, '600000', _frame('2015-01-05', '2026-10-23'))
    fake = FakeFetch()
    monkeypatch.setattr(data, 'fetch_kline', fake)
    out = data.get_kline('600000', '2015-01-01', end_date='2026-10-23', refresh=False)
    assert fake.calls == [] and len(out) > 100


def test_long_listing_after_data_start_is_not_pulled_repeatedly(cache, monkeypatch):
    """根数已经够用的次新股不算“被截断”，长窗口读法也不去重复白拉历史"""
    _write_cache(cache, '600000', _frame('2022-01-06', '2026-10-23', listing='2022-01-06'))
    fake = FakeFetch()
    monkeypatch.setattr(data, 'fetch_kline', fake)
    out = data.get_kline('600000', '2015-01-01', end_date='2026-10-23')
    assert len(out) > data.BACKFILL_MIN_BARS and fake.calls == []


def test_forward_increment_failure_still_raises(cache, monkeypatch):
    """向前增量失败要照旧上抛，让扫描把这只标成“数据失败”而不是静默用旧数据"""
    _write_cache(cache, '600000', _frame('2015-01-05', '2026-10-20'))
    monkeypatch.setattr(data, 'fetch_kline', FakeFetch(fail_after='2020-01-01'))
    with pytest.raises(RuntimeError):
        data.get_kline('600000', '2015-01-01', end_date='2026-10-23')


def test_backfill_failure_does_not_break_current_window(cache, monkeypatch):
    """回填拿不到只当没有历史可补，本窗口数据照给（自动补是加法，不是替代）"""
    _write_cache(cache, '600000', _frame('2026-10-08', '2026-10-20'))
    monkeypatch.setattr(data, 'fetch_kline', FakeFetch(fail_before=data.HIST_START))
    out = data.get_kline('600000', '2015-01-01', end_date='2026-10-23')
    assert out['date'].min() >= '2026-10-08' and len(out) >= 10


def test_empty_cache_file_is_treated_as_no_cache(cache, monkeypatch):
    """只剩表头的 .csv（历史上取数失败留下的）应重建全量，而不是当成有缓存"""
    pd.DataFrame(columns=COLS).to_csv(cache / '600003.csv', index=False)
    fake = FakeFetch()
    monkeypatch.setattr(data, 'fetch_kline', fake)
    out = data.get_kline('600003', '2015-01-01', end_date='2026-10-23')
    assert fake.calls[0][0] == data.HIST_START and len(out) > 60
