# -*- coding: utf-8 -*-
"""商品监控判定层：非期货品种（电力走指数/ETF 日K）的离线用例

不触网：取数全部用桩；顺手护住 norm_index_symbol 的归一化口径。
"""
import sys
sys.path.insert(0, 'libs')
sys.path.insert(0, '.')

import pandas as pd
import pytest

from core import cmdty, cmdtydata, proddata
from core.config import CMDTY_DEFAULT
from core.notifier import format_cmdty_message


# ---------------- 指数/ETF 代码归一化 ----------------

@pytest.mark.parametrize('spec,want', [
    ('sh561560', 'sh561560'),
    ('SH561560', 'sh561560'),
    ('561560', 'sh561560'),        # 5 开头沪市 ETF
    ('159611', 'sz159611'),        # 1 开头深市 ETF
    ('000300', 'sh000300'),        # 中证系列在沪市行情源
    ('399976', 'sz399976'),        # 国证在深市
    ('1.000300', 'sh000300'),
])
def test_norm_index_symbol(spec, want):
    assert cmdtydata.norm_index_symbol(spec) == want


def test_norm_index_symbol_bad():
    with pytest.raises(ValueError):
        cmdtydata.norm_index_symbol('CU')


# ---------------- 非期货品种的扫描链路 ----------------

class StubData:
    """只提供指数日K：其余方法故意缺失，走错分支会 AttributeError 记进 notes"""

    def sina_symbol(self, code):
        return str(code or '').strip().upper() + '0'

    def index_kline_frame(self, spec, refresh=False, max_rows=1200):
        n = 40
        closes = [1.0 + 0.01 * i for i in range(n)]     # 20 日 +25% 一路上行
        return pd.DataFrame({
            'date': pd.date_range('2026-09-01', periods=n).strftime('%Y-%m-%d'),
            'open': closes, 'high': [c * 1.01 for c in closes],
            'low': [c * 0.99 for c in closes], 'close': closes,
            'volume': [1000] * n, 'position': [None] * n, 'settle': [None] * n})


def _scan_one(variety):
    cfg = {'cmdty': dict(CMDTY_DEFAULT, varieties=[variety])}
    return cmdty.scan_cmdty(cfg, data=StubData())


DL = {'code': 'DL', 'name': '电力', 'unit': '份', 'warrant': False,
      'index': 'sh561560', 'spot_price': None, 'spot_date': ''}


def test_index_item_only_momentum_checked():
    rep = _scan_one(DL)
    assert rep['errors'] == []                       # 没有误取仓单/合约/实时价
    it = rep['items'][0]
    assert it['index'] == 'sh561560' and it['warrant_ok'] is False
    fs = {f['key']: f for f in it['factors']}
    assert fs['momentum']['status'] == 'ok'
    for k in ('warrant', 'term', 'basis', 'own'):
        assert fs[k]['status'] == 'na'
    assert '非期货品种' in fs['warrant']['detail']
    assert '非期货品种' in fs['term']['detail']
    # 只剩动量一个因子：评分即动量分（上涨打满 +100）→ 紧缺
    assert it['n_na'] == 4 and it['score'] == pytest.approx(100.0)
    assert it['grade'] == cmdty.GRADE_TIGHT
    # 价格直接取日K收盘，并给出画图序列
    assert it['price'] == pytest.approx(1.39)
    assert it['series']['price'] and not it['series']['warrant']


def test_index_item_downtrend_loose():
    class Down(StubData):
        def index_kline_frame(self, spec, refresh=False, max_rows=1200):
            df = StubData.index_kline_frame(self, spec)
            df['close'] = df['close'][::-1].reset_index(drop=True)
            return df

    rep = cmdty.scan_cmdty({'cmdty': dict(CMDTY_DEFAULT, varieties=[DL])},
                           data=Down())
    it = rep['items'][0]
    assert it['grade'] == cmdty.GRADE_LOOSE


def test_futures_item_unaffected_by_index_branch():
    """没配 index 的品种仍走期货链路：桩里没有 kline_frame 等 → 记取数提示、整体未核验"""
    class Bare:
        def sina_symbol(self, code):
            return str(code or '').upper() + '0'

    rep = cmdty.scan_cmdty(
        {'cmdty': dict(CMDTY_DEFAULT,
                       varieties=[{'code': 'CU', 'name': '沪铜', 'warrant': True}])},
        data=Bare())
    it = rep['items'][0]
    assert it['grade'] == cmdty.GRADE_NA and it['notes']
    assert any('日K' in n for n in it['notes'])


# ---------------- 推送文本里的判定规则 ----------------

def test_message_carries_rule_line():
    rep = _scan_one(DL)
    lines = format_cmdty_message(rep.get('date'), rep)
    rule = [x for x in lines if x.startswith('规则：')]
    assert len(rule) == 1
    # 权重按当前配置写出来，并说清“缺数据不补 0 / 权重摊派”
    assert '仓单35' in rule[0] and '基差25' in rule[0] and '特有10' in rule[0]
    assert '不补 0' in rule[0] and '归一化摊派' in rule[0]
    assert lines[0] != rule[0]                        # 规则行在汇总行之后


def test_message_marks_non_futures_item():
    lines = format_cmdty_message('2026-10-24', _scan_one(DL))
    assert any('非期货品种，价格取自 sh561560' in x for x in lines)
    assert any('电力ETF' in x for x in lines)         # 页脚声明代理口径
    # 只剩动量一个因子时要明写“单因子生效”，避免被当成库存面结论
    assert any('单因子生效' in x for x in lines)


# ---------------- 特有属性：量与价两个方向 ----------------

def test_own_factor_quantity_below_target_is_tight():
    it = {'own_kind': '能繁母猪存栏', 'own_unit': '万头', 'own_value': 3600.0,
          'own_target': 3750.0, 'own_dir': 1.0, 'own_date': '2026-06-30'}
    f = cmdty.own_factor(it, CMDTY_DEFAULT)
    assert f['status'] == 'ok' and f['score'] > 0      # 存栏低于目标 = 紧缺
    assert '为正常保有量 3750万头' in f['detail']


def test_own_factor_price_above_base_is_tight():
    it = {'own_kind': '安徽电价', 'own_unit': '元/千瓦时', 'own_value': 0.42,
          'own_target': 0.41, 'own_dir': -1.0, 'own_note': '年度双边',
          'own_date': '2025-12-31', 'own_src': '公告解析'}
    f = cmdty.own_factor(it, CMDTY_DEFAULT)
    assert f['status'] == 'ok' and f['score'] > 0      # 电价高于基准 = 紧缺
    assert '安徽电价 0.42元/千瓦时（年度双边）' in f['detail']
    assert '高于基准→偏紧' in f['detail'] and '公告解析' in f['detail']


def test_hog_band_prefers_regulation_range():
    assert cmdty._hog_band(100.8, [92.0, 103.0]) == '绿色区间(92%~103%)'
    assert cmdty._hog_band(91.0, [92.0, 103.0]).startswith('低于调控区间下限')
    assert cmdty._hog_band(104.0, [92.0, 103.0]).startswith('高于调控区间上限')
    # 没有脚注区间时用旧版固定分带兜底
    assert cmdty._hog_band(96.0) == '绿色区域(95~105%)'
    assert cmdty._hog_band(89.0) == '红色预警区(<90%)'


# ---------------- 自动取数接进扫描链路（不触网） ----------------

class Bare:
    """只会算新浪代码：期货链路的取数方法全缺失，对应因子记未核验"""

    def sina_symbol(self, code):
        return str(code or '').upper() + '0'


class StubProd:
    """产业指标/电价的桩：能繁母猪给季度末值，公告给两个月度电价点"""

    HOG = {'kind': '能繁母猪存栏', 'unit': '万头', 'value': 3600.0,
           'target': 3750.0, 'date': '2026-06-30', 'band': [92.0, 103.0],
           'label': '2026年2季度末', 'scheme': '《生猪产能综合调控实施方案（2026年修订）》'}

    def moa_breeding_sow(self, refresh=False):
        return dict(self.HOG)

    # 纯函数直接复用真实现，保证接线与解析口径一起被测到
    parse_manual_points = staticmethod(proddata.parse_manual_points)
    merge_points = staticmethod(proddata.merge_points)
    pick_series = staticmethod(proddata.pick_series)

    def fetch_price_pages(self, urls, refresh=False):
        return [{'date': '2026-01-31', 'value': 0.42, 'kind': '月度集中'},
                {'date': '2026-02-28', 'value': 0.44, 'kind': '月度集中'}]


def _scan_prod(variety, data=None):
    cfg = {'cmdty': dict(CMDTY_DEFAULT, varieties=[variety])}
    return cmdty.scan_cmdty(cfg, data=data or Bare(), prod=StubProd())


def test_auto_hog_overrides_manual_values():
    rep = _scan_prod({'code': 'LH', 'name': '生猪', 'warrant': False,
                      'own_auto': True, 'own_kind': '能繁母猪存栏',
                      'own_unit': '万头', 'own_value': 5000.0, 'own_target': 9999.0,
                      'own_date': ''})
    it = rep['items'][0]
    assert it['own_value'] == 3600.0 and it['own_target'] == 3750.0   # 自动值覆盖手填
    assert it['own_auto_ok'] is True and it['own_date'] == '2026-06-30'
    fs = {f['key']: f for f in it['factors']}
    assert fs['own']['status'] == 'ok' and fs['own']['score'] > 0
    assert '绿色区间(92%~103%)' in fs['own']['detail']
    assert '2026年修订' in fs['own']['detail']            # 方案名随脚注带上


def test_auto_price_points_become_own_factor():
    rep = _scan_prod({'code': 'DL', 'name': '电力', 'warrant': False,
                      'index': 'sh561560', 'own_kind': '安徽电价',
                      'own_unit': '元/千瓦时', 'own_target': 0.41, 'own_dir': -1,
                      'price_pages': ['https://a.example/x.shtml'],
                      'price_points': '2026-02-28, 0.45, 月度集中'},
                     data=StubData())      # ETF 日K有序列：动量也生效
    it = rep['items'][0]
    assert it['price_series']['kind'] == '月度集中'
    assert it['own_value'] == pytest.approx(0.45)         # 手填覆盖同日解析值
    assert len(it['price_points']) == 2
    fs = {f['key']: f for f in it['factors']}
    assert fs['own']['status'] == 'ok' and fs['own']['score'] > 0
    assert not any('单因子生效' in x for x in format_cmdty_message('2026-10-24', rep))
    assert any('特有属性取安徽电价（月度集中，2 个点）' in x for x in
               format_cmdty_message('2026-10-24', rep))


def test_auto_fetch_failure_keeps_manual_value(monkeypatch):
    class DeadProd:
        def moa_breeding_sow(self, refresh=False):
            raise RuntimeError('农业农村部站点不通')

        parse_manual_points = staticmethod(proddata.parse_manual_points)
        merge_points = staticmethod(proddata.merge_points)
        pick_series = staticmethod(proddata.pick_series)

    cfg = {'cmdty': dict(CMDTY_DEFAULT, varieties=[
        {'code': 'LH', 'name': '生猪', 'warrant': False, 'own_auto': True,
         'own_kind': '能繁母猪存栏', 'own_unit': '万头',
         'own_value': 3900.0, 'own_target': 3750.0, 'own_date': '2026-03-31'}])}
    rep = cmdty.scan_cmdty(cfg, data=Bare(), prod=DeadProd())
    it = rep['items'][0]
    assert any('能繁母猪' in n for n in it['notes'])       # 失败只记提示
    assert it['own_value'] == 3900.0                      # 手填值继续生效
    assert it.get('own_auto_ok') is not True
    fs = {f['key']: f for f in it['factors']}
    assert fs['own']['status'] == 'ok'
