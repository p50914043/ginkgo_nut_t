# -*- coding: utf-8 -*-
"""Web 层测试：K线波段数据包(_chart_bundle) / 路由与模板渲染 / 参数落盘 / 口径护栏

两层结构都要护住：判定层（三态 + 分级）与提示层（震荡段做T / 多头回踩）。
页面可以写“买入提示/卖出提示/硬止损”这些纪律用词，但不允许回到交易口径（模式B/C、网格、仓位金额、盈亏）。
"""
import sys
sys.path.insert(0, 'libs')
sys.path.insert(0, '.')

import os

import numpy as np
import pandas as pd
import pytest
import yaml

import app as web
from core import config as cfg_mod
from core import indicators as ind
from core import regime
from core import scan as scan_mod

STOCK = [{'code': '000001', 'name': '测试股'}]

# 界面禁止出现的交易口径用词（需求 v3.2：提示层只给纪律提醒，不回到交易层）
FORBIDDEN = ('模式B', '模式C', '网格', '止盈', '低吸', '高抛', '做多', '做空',
             '盈亏', '买入点', '卖出点', '目标价', '加仓', '减仓', '满仓', '下单指令')
# 提示层必须把需求里的纪律写到页面上（护栏往回加：旧口径“只说三态”不能回归）
TIP_WORDS = ('买入提示', '卖出提示', '硬止损', '最长持', '止损回避', '趋势段停手')

# 页面统一的规则区：那一块是“把判定规则与运行机制标清楚”的披露区，
# 允许引用历史统计与区间定位口径；数据区（逐票行、推送文本）仍然严格禁用。
RULES_HEAD = '判定规则与运行机制'


def strip_rules(html):
    """去掉 RULES-BEGIN/END 区间，只剩下必须严格洁净的数据区"""
    a, b = html.find('<!--RULES-BEGIN-->'), html.find('<!--RULES-END-->')
    assert 0 <= a < b, '规则区缺标记'          # 缺标记时不能默默变成“全部不扫描”
    return html[:a] + html[b + len('<!--RULES-END-->'):]


def strip_nav(html):
    """去掉全局 <nav> 导航：卖出预警是另一功能的入口，不算趋势交易口径泄漏"""
    a, b = html.find('<nav>'), html.find('</nav>')
    assert 0 <= a < b, '导航缺标记'
    return html[:a] + html[b + len('</nav>'):]


def mkdf(n=80, closes=None):
    closes = np.linspace(10, 16, n) if closes is None else np.asarray(closes, dtype=float)
    n = len(closes)
    df = pd.DataFrame({
        'date': pd.date_range('2020-01-01', periods=n).strftime('%Y-%m-%d'),
        'open': closes * 0.999, 'close': closes,
        'high': closes * 1.01, 'low': closes * 0.99,
        'volume': [1000] * n,
    })
    df['turnover'] = 1.0
    df['amount'] = df['close'] * df['volume']
    return ind.compute_factors(df)


DF = mkdf()
D = list(DF['date'])
CFGW = dict(cfg_mod.DEFAULT_CONFIG)     # K线包里的三态背景色块需要 regime 参数
TTW = dict(CFGW['t_trade'])             # 提示层参数（默认 0.10 / 0.90 / 5% / 15 日）


def _tip(**over):
    """core/tips.py 返回字典的形状（手工搭，不拉行情）"""
    t = {'action': 'buy', 'mark': '🟢', 'action_cn': '买入提示｜%B 已到区间下沿',
         'kind': 'range', 'level_cn': '震荡', 'buy_pctb': TTW['buy_pctb'],
         'sell_pctb': TTW['sell_pctb'], 'stop_pct': TTW['stop_pct'],
         'max_hold': TTW['max_hold'], 'pctb': 0.08, 'stop_price': 14.6,
         'entry_date': '2026-10-19', 'entry_close': 15.35, 'hold_days': 1,
         'left_days': 14, 'ma20': None, 'vol_ratio': None,
         'reason': '买入提示｜%B 已到区间下沿', 'risk': '', 'need': []}
    t.update(over)
    return t
# 升→平→跌的长序列：默认三态参数下能切出 多头/震荡/空头 多段（验证图上波段与切换点）
SWING_DF = mkdf(closes=list(np.linspace(10, 16, 120)) + list(np.linspace(16, 15.4, 60)) +
                list(np.linspace(15.4, 10.5, 120)))


@pytest.fixture(autouse=True)
def iso_state(tmp_path, monkeypatch):
    """仪表盘会注入盘后运行状态：把状态文件指向空的临时文件，避免历史残留文本混进页面断言"""
    monkeypatch.setattr(web.autorun, 'STATE_PATH', str(tmp_path / 'state.json'))
    yield


def bundle(df=None, start=None, end=None, cfg=None):
    return web._chart_bundle(STOCK, {'000001': DF if df is None else df},
                             D[0] if start is None else start,
                             D[-1] if end is None else end,
                             CFGW if cfg is None else cfg)


def _flat(n=80, level=13.0, amp=0.15, period=10.0):
    """走平来回的小波：新判据下收盘反复穿越 MA20、斜率不足 → 全段震荡"""
    return mkdf(closes=[level + amp * np.sin(i * 2 * np.pi / period) for i in range(n)])


def test_chart_bundle_paints_regime_segments_and_flip_points():
    """行情图必须把三态波段（背景色块）与分级切换点一并带出，前端才能直接画 markArea/◆"""
    b = bundle(_flat(), D[0], D[-1])[0]
    # 走平来回 → 永远判为震荡：整段一个波段，没得切换
    assert len(b['areas']) == 1
    a = b['areas'][0]
    assert a['label_cn'] == '震荡' and a['desc'] == regime.DESC_CN[regime.RANGE]
    assert b['flips'] == [] and b['n_flips'] == 0
    assert b['dates'][0] <= a['x0'] and b['dates'][-1] == a['x1']
    assert a['days'] == sum(1 for d in b['dates'] if d >= a['x0'])
    assert a['fill'] and a['color']            # 前端直接用这两个字段画背景
    assert b['n_range'] + b['n_unknown'] == b['bars'] and b['n_bull'] == 0
    assert b['n_unknown'] == 59                      # 慢线 MA60 没就绪的前 59 根单列
    # 副图数据齐备：量能/ADX/MACD 三轨 + 三条均线 + 布林 + %B（只定位不判定）
    for key in ('vol', 'adx', 'atr', 'dif', 'dea', 'hist', 'ma5', 'ma20', 'ma60',
                'boll_up', 'boll_mid', 'boll_low', 'pctb', 'k', 'adx_min', 'tip'):
        assert key in b, key
    assert b['adx_min'] == CFGW['regime']['adx_min']    # 前端虚线跟参数走，不写死 25
    assert len(b['k']) == len(b['dates'])
    # 今日提示随图表包带出（前端只画提示价位线，不画任何成交标记）
    assert isinstance(b['tip'], dict)
    assert not ({'buys', 'sells', 'orders', 'positions'} & set(b))
    # 交易类字段一个都不许留（图上不再标买卖点）
    for gone in ('buys', 'sells', 'n_trades', 'pnl', 'marks'):
        assert gone not in b, gone
    # 趋势真实切换时：至少两个波段，且从第二个波段起标出切换点（◆ 自带中文文案）
    trend = bundle(SWING_DF, D[0], '2099-12-31')[0]
    assert len(trend['areas']) >= 2 and trend['flips']
    assert {x['label_cn'] for x in trend['areas']} <= {'多头', '空头', '震荡'}
    assert {x['level_cn'] for x in trend['areas']} <= {
        '多头', '空头', '震荡', '弱多头', '弱空头'}
    assert all('n_strong' in x and 0 <= x['n_strong'] <= x['days'] for x in trend['areas'])
    assert trend['flips'][0]['label_cn'] in ('多头', '空头', '震荡')
    assert '→' in trend['flips'][0]['text']
    assert trend['flips'][0]['prev_cn'] in ('多头', '空头', '震荡')
    assert trend['flips'][0]['mark'] in ('🔴🔴', '🟡', '⚪')      # 分级标记直接给前端
    assert trend['flips'][0]['grade'] in ('strong', 'momentum', 'other')
    assert (trend['n_bull'] + trend['n_bear'] + trend['n_range'] +
            trend['n_unknown']) == trend['bars']
    assert trend['n_segments'] == len(trend['areas'])
    assert 0 <= trend['n_strong'] <= trend['bars']              # 强档天数
    assert trend['n_strong_flips'] <= trend['n_flips']


def test_chart_bundle_draws_full_range_and_skips_missing_data():
    """K 线画满所选 start~end 区间（不再截断到最近 N 根）；没有行情数据的标的不产出图表"""
    long_df = mkdf(closes=list(np.linspace(10, 16, 500)))
    ld = list(long_df['date'])
    b = web._chart_bundle(STOCK, {'000001': long_df}, ld[0], ld[-1], CFGW)[0]
    assert b['bars'] == 500                       # 旧 400 根上限已取消，区间内全部画进图
    assert b['dates'][0] == ld[0] and b['dates'][-1] == ld[-1]   # 图范围与 start/end 一致
    # 指定子区间：只画区间内的交易日（天数 = 该段日历日数）
    sub = web._chart_bundle(STOCK, {'000001': long_df}, ld[100], ld[199], CFGW)[0]
    assert sub['bars'] == 100 and sub['dates'] == ld[100:200]
    got = web._chart_bundle(STOCK, {}, D[0], D[-1], CFGW)
    assert got == []
    # 区间完全没数据也不硬出图
    assert web._chart_bundle(STOCK, {'000001': DF}, '1999-01-01', '1999-12-31', CFGW) == []


def test_kline_payload_windows_and_carries_snapshot():
    """详情页K线：窗口内日期/波段/切换点必须对齐，并带今日三态快照与今日提示"""
    p = web._kline_payload(SWING_DF, CFGW, n=120, code='000001')
    assert len(p['dates']) == 120 and len(p['k']) == 120
    assert p['code'] == '000001' and p['regime']['kind'] == regime.BEAR
    assert isinstance(p['tip'], dict)               # 空头段：提示层给“停手”或空包，绝不出买卖价位
    dates = set(p['dates'])
    for a in p['areas']:
        assert a['x0'] in dates and a['x1'] in dates and a['x0'] <= a['x1']
    for f in p['flips']:
        assert f['date'] in dates
        assert f['value'][0] == f['date']
    # NaN 一律转 null，前端才不会出现断点报错
    assert all(x is None or isinstance(x, float) for x in p['ma60'])


def test_regime_segs_match_chart_window():
    win, codes, flags = web._regime_window(SWING_DF, CFGW, 60)
    assert len(win) == 60 and len(codes) == 60 and len(flags) == 60
    segs = web._regime_segs(SWING_DF, CFGW, 60)
    assert segs and segs[0]['start'] >= list(win['date'])[0]
    assert segs[-1]['current'] is True
    assert all('n_strong' in s and 'level_cn' in s for s in segs)
    assert web._regime_segs(mkdf(n=10), CFGW, 60) == []
    # 毛刺过滤真的在图上生效：开 spike_days 后段数不会比不开多
    no_merge = web._regime_segs(SWING_DF, dict(CFGW, regime=dict(CFGW['regime'],
                                                                spike_days=0)), 250)
    merged = web._regime_segs(SWING_DF, CFGW, 250)
    assert len(merged) <= len(no_merge)
    assert sum(s['days'] for s in merged) == sum(s['days'] for s in no_merge)


def test_cfg_from_form_only_touches_regime_keys():
    """表单里的三态/提示参数覆盖到配置：整数键取整、非法值忽略、其它配置不动"""
    got = web._cfg_from_form({'ma_slow': '50', 'slope_min': '0.35',
                              'confirm_days': '4', 'ma_fast': 'x',
                              'capital': '999'}, CFGW)
    r = got['regime']
    assert r['ma_slow'] == 50 and r['confirm_days'] == 4
    assert abs(r['slope_min'] - 0.35) < 1e-9
    assert r['ma_fast'] == CFGW['regime']['ma_fast']    # 非法值不改
    assert 'capital' not in got                          # 交易参数根本不认
    # 没提交提示区 = 原提示配置（不被三态表单改写）
    assert got['t_trade'] == CFGW['t_trade']
    # 提示区提交：浮点键留小数、max_hold 取整、开关跟随复选框
    t2 = web._cfg_from_form({'buy_pctb': '0.15', 'max_hold': '7.6', 'stop_pct': 'bad',
                             't_trade_enabled': 'on'}, CFGW)['t_trade']
    assert abs(t2['buy_pctb'] - 0.15) < 1e-9 and t2['max_hold'] == 7
    assert t2['stop_pct'] == TTW['stop_pct'] and t2['enabled'] is True
    # 带了提示区但没勾开关 → 本次查询不附提示
    assert web._cfg_from_form({'t_trade_present': '1'}, CFGW)['t_trade']['enabled'] is False
    # 空表单 = 原配置
    assert web._cfg_from_form({}, CFGW)['regime'] == CFGW['regime']


# ---------- 设置页保存 ----------
@pytest.fixture
def iso_cfg(tmp_path, monkeypatch):
    """将 config.yaml 指向临时文件，避免污染真实配置"""
    base = dict(cfg_mod.DEFAULT_CONFIG)      # auto_run_time 不盖：默认就是盘后 15:35
    base.update({'auto_run_enabled': True})
    path = tmp_path / 'config.yaml'
    with open(path, 'w', encoding='utf-8') as f:
        yaml.safe_dump(base, f, allow_unicode=True, sort_keys=False)
    monkeypatch.setattr(cfg_mod, 'CONFIG_PATH', str(path))
    # 避免保存时真的拉起后台线程
    monkeypatch.setattr(web.autorun, 'start', lambda cfg=None: False)
    return path


def _read(path):
    with open(path, encoding='utf-8') as f:
        return yaml.safe_load(f)


def test_webhook_only_save_keeps_other_params(iso_cfg):
    """只保存 Webhook 不能顺手把三态/提示与自动运行参数清空（表单带隐藏字段回传）"""
    c = web.app.test_client()
    r = c.post('/settings', data={'regime_present': '1', 'auto_run_present': '1',
                                  'ma_fast': '5', 'ma_slow': '60', 'slope_min': '0.1',
                                  'adx_min': '22', 'confirm_days': '5', 'spike_days': '4',
                                  'auto_run_enabled': 'on', 'auto_run_time': '16:40',
                                  'feishu_webhook': 'http://hook',
                                  'feishu_webhook_secret': 'sec'})
    assert r.status_code in (200, 302)
    saved = _read(iso_cfg)
    assert saved['auto_run_enabled'] is True
    assert saved['auto_run_time'] == '16:40'      # 时刻可改，默认才是 15:35
    assert saved['feishu_webhook'] == 'http://hook'
    assert saved['regime'] == {'ma_fast': 5, 'ma_slow': 60, 'slope_min': 0.1,
                               'adx_min': 22.0, 'confirm_days': 5, 'spike_days': 4}
    assert saved['t_trade'] == cfg_mod.DEFAULT_CONFIG['t_trade']   # 提示区未提交 → 原值不动


def test_settings_form_persists_regime_params(iso_cfg):
    """三态参数落盘：整数键取整、斜率留小数；交易键即使被旧页面提交回来也必须丢掉"""
    c = web.app.test_client()
    c.post('/settings', data={'regime_present': '1', 'ma_fast': '8', 'ma_slow': '50',
                              'slope_min': '0.35', 'adx_min': '28', 'confirm_days': '4',
                              'spike_days': '6',
                              'capital': '300000', 'sl_atr': '2', 'tp_atr': '0.5',
                              'min_votes': '2', 'levels': '4', 'grid': '1',
                              'fixed_t_amount': '20000', 'enable_base_filter': 'on'})
    saved = _read(iso_cfg)
    r = saved['regime']
    assert r['ma_fast'] == 8 and r['ma_slow'] == 50 and r['confirm_days'] == 4
    assert abs(r['slope_min'] - 0.35) < 1e-9
    assert r['adx_min'] == 28.0 and r['spike_days'] == 6      # 新判据两项也能落盘
    for gone in cfg_mod.OBSOLETE:
        assert gone not in saved, gone
    page = c.get('/settings').get_data(as_text=True)
    assert 'value="50"' in page and 'value="0.35"' in page      # 保存后回显新值
    assert 'name="adx_min"' in page and 'name="spike_days"' in page
    for gone in ('name="sl_atr"', 'name="tp_atr"', 'name="min_votes"',
                 'name="levels"', 'name="capital"', 'name="grid_step_atr"'):
        assert gone not in page, gone


def test_settings_form_persists_t_trade_params(iso_cfg):
    """提示层参数落盘：%B 上下沿/硬止损/最长持有日存得下（它们是纪律参数，不是交易参数），
    未勾开关时 enabled=False；只改提示区不能顺手把三态参数洗掉。"""
    c = web.app.test_client()
    c.post('/settings', data={'regime_present': '1', 't_trade_present': '1',
                              'ma_fast': '5', 'ma_slow': '60', 'slope_min': '0.3',
                              'adx_min': '25', 'confirm_days': '3', 'spike_days': '3',
                              'buy_pctb': '0.15', 'sell_pctb': '0.85', 'stop_pct': '4.5',
                              'max_hold': '10.8', 'pb_touch': '2', 'vol_shrink': '0.75'})
    saved = _read(iso_cfg)
    tt = saved['t_trade']
    assert abs(tt['buy_pctb'] - 0.15) < 1e-9 and abs(tt['sell_pctb'] - 0.85) < 1e-9
    assert abs(tt['stop_pct'] - 4.5) < 1e-9 and tt['max_hold'] == 10    # 天数取整
    assert abs(tt['pb_touch'] - 2.0) < 1e-9 and abs(tt['vol_shrink'] - 0.75) < 1e-9
    assert tt['enabled'] is False                     # 提交了提示区但没勾开关
    assert saved['regime']['ma_slow'] == 60           # 同一次提交里三态参数不丢
    # 提示层表单已去重到股价趋势页折叠区（_settings_judgment.html），直接渲染该 partial 验证回显
    with web.app.test_request_context('/'):
        cfgnow = cfg_mod.load_config()
        page = web.render_template('_settings_judgment.html', cfg=cfgnow,
                                   rg=cfgnow['regime'], tt=cfgnow['t_trade'])
    assert 'value="0.15"' in page and 'value="4.5"' in page and 'value="10"' in page
    assert 'name="buy_pctb"' in page and 'name="t_trade_enabled"' in page
    # 重新勾上开关 → 能存回 True
    c.post('/settings', data={'t_trade_present': '1', 't_trade_enabled': 'on'})
    assert _read(iso_cfg)['t_trade']['enabled'] is True


def test_settings_page_drops_unknown_regime_keys(iso_cfg):
    """嵌套段只认 DEFAULT_CONFIG 已知的键，脏键写不进去"""
    c = web.app.test_client()
    c.post('/settings', data={'regime_present': '1', 'ma_slow': '40'})
    assert set(_read(iso_cfg)['regime']) == set(cfg_mod.DEFAULT_CONFIG['regime'])
    assert set(_read(iso_cfg)['t_trade']) == set(cfg_mod.DEFAULT_CONFIG['t_trade'])


def test_backtest_alias_redirects_to_market():
    r = web.app.test_client().get('/backtest')
    assert r.status_code == 302 and '/market' in r.headers['Location']


def test_market_page_get_has_only_recognition_controls(iso_cfg):
    """行情页护栏：只有日期/标的/三态与提示参数，没有交易控件；数据区只说纪律不说交易口径"""
    page = web.app.test_client().get('/market').get_data(as_text=True)
    assert 'name="codes"' in page and 'name="ma_slow"' in page
    assert 'name="slope_min"' in page and 'name="confirm_days"' in page
    assert 'name="adx_min"' in page and 'name="spike_days"' in page
    assert 'name="refresh_data"' in page
    # 提示层参数区（需求：震荡段做T的四个纪律阈值可现场调）
    assert 'name="t_trade_present"' in page and 'name="t_trade_enabled"' in page
    for k in ('buy_pctb', 'sell_pctb', 'stop_pct', 'max_hold', 'pb_touch', 'vol_shrink'):
        assert 'name="%s"' % k in page, k
    for gone in ('bt_mode', 'fixed_t_amount', 'cost_rate', 'capital', 'sl_atr',
                 'tp_atr', 'min_votes', 'levels', 'grid_step_atr', 'sizing_mode',
                 'enable_base_filter', 'pos_frac'):
        assert gone not in page, gone
    for word in FORBIDDEN:
        assert word not in strip_rules(page), word
    assert page.count('<label title="') >= 12       # 三态 + 提示参数共 12 项可悬停看解释
    for w in TIP_WORDS:
        assert w in strip_rules(page), w            # 纪律原文得在页上写清楚


def test_stocks_page_is_code_and_name_only(iso_cfg, tmp_path, monkeypatch):
    """股票清单为趋势识别与卖出预警共用的唯一清单：除 code/name 外只多 type/index/enabled 三列（供卖出扫描），
    旧交易字段（tier/base_shares 等）不得回归。"""
    path = tmp_path / 'stocklist.yaml'
    with open(path, 'w', encoding='utf-8') as f:
        yaml.safe_dump([{'code': '601318', 'name': '中国平安'},
                        {'code': '600741', 'name': '华域汽车', 'tier': 'mid',
                         'base_shares': 2000}], f, allow_unicode=True, sort_keys=False)
    monkeypatch.setattr(cfg_mod, 'STOCKLIST_PATH', str(path))
    c = web.app.test_client()
    page = c.get('/stocks').get_data(as_text=True)
    for gone in ('tier', 'base_shares', 'base_cost', 'min_votes'):
        assert 'name="%s"' % gone not in page, gone
    assert '买入' not in strip_nav(page)
    # 卖出预警复用主清单：估值口径/行业指数/纳入开关三列与整表提交都在
    assert 'name="type_601318"' in page and 'name="index_601318"' in page
    assert 'name="enabled_601318"' in page and 'value="update_all"' in page
    # 改名与删除都落盘；load_stocks 规整出 type/index/enabled 字段
    c.post('/stocks', data={'action': 'rename', 'code': '601318', 'name': '平安'})
    c.post('/stocks', data={'action': 'del', 'code': '600741'})
    assert cfg_mod.load_stocks() == [{'code': '601318', 'name': '平安', 'type': 'value',
                                      'index': '', 'enabled': True}]


# ---------- 模板渲染（含缺数据兜底） ----------
def _snap(**over):
    s = {'date': '2026-10-19', 'kind': regime.BULL, 'label_cn': '多头',
         'strong': True, 'level_cn': '多头', 'adx': 31.0, 'adx_min': 25.0,
         'desc': regime.DESC_CN[regime.BULL], 'color': regime.COLOR[regime.BULL],
         'fill': regime.FILL[regime.BULL], 'days': 7, 'changed': True,
         'prev': regime.RANGE, 'prev_label_cn': '震荡',
         'grade': regime.flip_grade(regime.RANGE, regime.BULL),
         'pending': regime.BEAR,
         'pending_label_cn': '空头', 'pending_days': 2, 'confirm_days': 5,
         'slope_min': 0.3, 'spike_days': 3, 'ma_fast': 5, 'ma_slow': 60,
         'ma': {'fast': 15.1, 'mid': 15.2, 'slow': 14.6, 'slope5': 0.42},
         'segment': {'start': '2026-10-13', 'end': '2026-10-19', 'days': 7,
                     'chg_pct': 3.2, 'hi': 15.9, 'lo': 14.8, 'kind': regime.BULL,
                     'label_cn': '多头', 'level_cn': '多头', 'n_strong': 5,
                     'weak_days': 2, 'desc': regime.DESC_CN[regime.BULL],
                     'color': regime.COLOR[regime.BULL], 'current': True},
         'n_segments': 3}
    s.update(over)
    return s


def test_index_template_eats_missing_metrics():
    """仪表盘必须能吃下“数据失败 / 指标为 None / 无三态 / 无提示”的行：缺数据显示 '-'，不抛 TypeError"""
    results = [
        {'code': '600741', 'name': '华域汽车', 'status': '正常', 'reason': '',
         'date': '2026-10-19', 'close': 15.5, 'chg_pct': 0.8, 'adx': 28.0,
         'ind': {'ma20': 15.2, 'ma60': 14.6, 'slope5': 0.42, 'adx': 28.0, 'rsi': 55.0,
                 'bb_width': 8.0, 'amp20': 1.8, 'vol_ratio': 1.2, 'turnover': 0.6,
                 'boll_low': 14.4, 'boll_up': 16.0},
         # 多头段：给回踩介入提示（带最高风险）
         'regime': _snap(),
         'tip': _tip(action='watch', mark='🟠', kind='bull', level_cn='多头',
                     action_cn='介入提示｜回踩 MA20 + 缩量止跌',
                     reason='最低 15.02 踩到 MA20 15.20 · 量比 0.70× 缩量 · 收盘站上前收',
                     ma20=15.2, vol_ratio=0.7, stop_price=None, entry_date=None,
                     entry_close=None, hold_days=0, left_days=None,
                     risk='最高风险｜趋势段做区间介入历史有效性最差，破 MA20 当场失效')},
        {'code': '600585', 'name': '海螺水泥', 'status': '正常', 'reason': '',
         'date': '2026-10-19', 'close': 26.0, 'chg_pct': -0.6, 'adx': 16.0,
         'ind': {'ma20': 26.1, 'pctb': 0.08, 'bb_width': 6.0, 'amp20': 1.2,
                 'vol_ratio': 0.9, 'slope5': -0.05, 'boll_low': 25.4, 'boll_up': 26.9},
         # 震荡段：%B 到下沿 → 买入提示 + 硬止损位 + 持有天数
         'regime': _snap(kind=regime.RANGE, label_cn='震荡', level_cn='震荡',
                         strong=False, desc=regime.DESC_CN[regime.RANGE],
                         color=regime.COLOR[regime.RANGE], fill=regime.FILL[regime.RANGE],
                         changed=False, prev=regime.RANGE, prev_label_cn='震荡',
                         grade=None, pending='', pending_label_cn='', pending_days=0),
         'tip': _tip(pctb=0.08, stop_price=14.6, entry_date='2026-10-19',
                     entry_close=15.35, hold_days=1, left_days=14)},
        {'code': '601318', 'name': '中国平安', 'status': '数据失败', 'reason': '下载超时',
         'date': None, 'close': None, 'chg_pct': None, 'adx': None, 'ind': None,
         'regime': None},
        {'code': '600887', 'name': '伊利股份', 'status': '均线未就绪', 'reason': '慢线还没算出来',
         'date': '2026-10-19', 'close': 27.7, 'chg_pct': None, 'adx': None,
         'ind': {'bb_width': None, 'vol_ratio': None, 'slope5': None},
         # 没三态就没提示：提示列退回“—”
         'tip': None,
         'regime': _snap(kind=regime.UNKNOWN, label_cn='数据不足',
                         desc=regime.DESC_CN[regime.UNKNOWN])},
    ]
    trend = {'rows': [], 'changed': [], 'strong_changed': [], 'momentum_changed': [],
             'tips': [], 'holds': [], 'n_tip': 2, 'n_tip_buy': 1, 'n_tip_sell': 0,
             'n_tip_stop': 0, 'n_tip_watch': 1,
             'pending': [], 'quiet': [],
             'n_bull': 1, 'n_bear': 0, 'n_range': 1, 'n_rows': 2, 'n_strong_rows': 1,
             'date': '2026-10-19'}
    with web.app.test_request_context('/'):
        page = web.render_template('index.html', results=results, cfg=CFGW, trend=trend)
    assert '数据失败' in page and '下载超时' in page
    assert '多头' in page and '2026-10-13' in page and '第 <b>7</b> 日' in page
    assert '今日切换：震荡 → 多头' in page and '酝酿空头 2/5 日' in page
    assert 'ADX' in page and '区间位置 %B' in page      # 强档门槛与震荡定位都得上页
    assert '带宽 -%' in page and '-×' in page
    assert page.count('<col style=') == page.count('<th>') == 12   # 12 列：多了“提示”列
    assert RULES_HEAD in page                        # 需求：判定规则与运行机制要在页面标明
    for word in FORBIDDEN:
        assert word not in strip_rules(page), word
    assert '不给仓位金额、不接管下单' in page         # 页面自己把两层边界说清楚
    # 🎯 提示条：只数跟 scan 的汇总一致，没发生的动作不占位
    assert '🎯 今日提示 2 只' in page
    assert '🟢 买入 1' in page and '🟠 多头回踩 1' in page
    data_area = strip_rules(page)          # 页底会把全部动作枚举一遍，这里只查“零计数”的标签
    assert '🔺 卖出 0' not in page and '🛑 止损/回避 0' not in page
    # 提示列内容：动作 + 理由 + %B 阈值 + 硬止损位 + 第几天 + 最高风险
    assert '🟢 买入提示' in page and '🟠 介入提示' in page
    assert '硬止损位' in page and '14.60' in page
    assert '第 <b>1</b>/15 日' in page and '余 14 日' in page
    assert '买 ≤0.1 / 卖 ≥0.9' in page
    assert '⚠️ 最高风险' in page
    assert '趋势段停手' in data_area              # 第一纪律直接写在页面数据区
    assert '提示层已关闭' not in data_area


def test_detail_template_renders_wave_table_without_signals():
    """详情页：今日趋势 + 今日提示 + 图上波段明细 + 因子快照，不含任何信号/网格/漏斗卡片"""
    segs = web._regime_segs(SWING_DF, CFGW, 250)
    ctx = {'st': {'code': '000001', 'name': '测试股'},
           'df': SWING_DF.tail(160).reset_index(drop=True),
           'ind': ind.snapshot(SWING_DF.iloc[-1]),
           'rgsnap': regime.snapshot(SWING_DF, CFGW),
           'rsegs': segs,
           'tip': _tip(t_buy_px=15.05, t_sell_px=16.28),
           'k_json': '{"dates": [], "k": []}'}
    with web.app.test_request_context('/stock/000001'):
        page = web.render_template('detail.html', **ctx)
    assert '三态 ·' in page and '本波段第' in page
    assert '图上波段明细' in page and '今日趋势' in page
    assert '近20日明细' in page and '今日盘面快照' in page
    assert 'renderKChart' in page
    # 今日提示卡：动作 + 理由 + 上下沿价位 + 硬止损位 + 提示买入日 + 纪律原文
    assert '今日提示' in page and '🟢 买入提示' in page
    assert '下沿 / 上沿价位' in page and '15.05 / 16.28' in page
    assert '硬止损位（−5.0%）' in page and '14.60' in page
    assert '提示买入日 / 当日收盘' in page and '2026-10-19' in page
    assert '持有进度' in page and '第 1/15 日' in page
    assert '止损回避' in page and '趋势段停手' in page
    for gone in ('闸门漏斗', '网格档位', '买点提醒', '投票', '明日动作', '适用模式'):
        assert gone not in page, gone
    for word in FORBIDDEN:
        assert word not in strip_rules(page), word
    assert RULES_HEAD in page and '段内强日' in page
    assert 'ADX(14)' in page and '区间位置 %B' in page
    assert '不给仓位金额、不接管下单' in page
    assert page.count('<colgroup>') == 2             # 图上波段表 + 近20日表


def test_detail_template_without_tip_or_with_tips_off():
    """提示卡的两个退路：无三态/无提示时不能编造价位；提示层关掉时要引导去设置页打开"""
    base = {'st': {'code': '000001', 'name': '测试股'},
            'df': SWING_DF.tail(160).reset_index(drop=True),
            'ind': ind.snapshot(SWING_DF.iloc[-1]),
            'rgsnap': regime.snapshot(SWING_DF, CFGW),
            'rsegs': web._regime_segs(SWING_DF, CFGW, 250),
            'k_json': '{}'}
    off = dict(base, tip={})
    with web.app.test_request_context('/stock/000001'):
        page = web.render_template('detail.html', **off)
    assert '今日提示' not in page                       # 没提示就不卡不编价位
    cfg_off = dict(CFGW, t_trade=dict(CFGW['t_trade'], enabled=False))
    with web.app.test_request_context('/stock/000001'):
        gone = web.render_template('detail.html', cfg=cfg_off, **off)
    assert '提示层已在' in gone and '设置页' in gone


def test_market_template_renders_charts_and_stats():
    """行情页渲染：区间天数 + 波段统计 + 每票K线容器 + 明细表"""
    charts = web._chart_bundle(STOCK, {'000001': SWING_DF}, D[0], '2099-12-31', CFGW)
    stats = scan_mod.range_regime_days(STOCK, {'000001': SWING_DF}, CFGW,
                                       D[0], '2099-12-31')
    with web.app.test_request_context('/market', method='POST'):
        page = web.render_template('market.html', stocks=STOCK, form={}, cfg=CFGW,
                                   charts=charts, stats=stats, sel_codes={'000001'},
                                   start=D[0], end='2099-12-31', rg=CFGW['regime'],
                                   tt=CFGW['t_trade'])
    assert 'id="k-000001"' in page and 'mkt-data' in page
    # 图头带今日提示标签（这段历史末端是空头段 → ⛔ 趋势段停手）
    assert '⛔ 趋势段停手' in page
    assert '震荡段做T提示参数' in page and 'name="buy_pctb"' in page
    assert '区间三态构成' in page and '波段性格统计' in page and '波段明细' in page
    assert '多头天' in page and '震荡占比' in page
    assert '强档天' in page and '段内强日' in page      # 强/弱两档在区间统计里可见
    assert RULES_HEAD in page
    for word in FORBIDDEN:
        assert word not in strip_rules(page), word
    assert page.count('<colgroup>') == page.count('<table class="fit">')


def test_rules_block_is_stated_with_current_params(iso_cfg):
    """需求：“判定规则与运行机制”要在页面标明，且写的就是当前生效参数（不能与引擎口径漂移）"""
    c = web.app.test_client()
    for path in ('/market',):        # v3.3.8：/settings 不再重复规则区，判定规则只在仪表盘/详情/行情页标明
        page = c.get(path).get_data(as_text=True)
        assert RULES_HEAD in page, path
        rg = CFGW['regime']
        assert ('ADX(14)' in page and 'MA' + str(rg['ma_slow']) in page and
                str(rg['slope_min']) in page and str(int(rg['adx_min'])) in page), path
        assert ('%d 日' % rg['spike_days']) in page and ('%d 个交易日' % rg['confirm_days']) in page
        assert '🔴🔴' in page and '🟡' in page          # 切换分级两档都列出
        assert '给定' in page and '+4.55%' in page, path     # 需求给定的历史参考也要写明（无行情时走退化分支）
        assert '震荡做T的第一纪律' in page and '趋势段停手' in page
        assert '15:35' in page                      # 盘后自动重跑时刻
        assert 'BOLL(20,2) 不参与三态判定' in page
        # 需求 v3.2：提示层规则也要在页上声明，且用的就是 cfg.t_trade 里的当前值
        tt = CFGW['t_trade']
        assert '四、震荡段做T提示' in page, path
        assert ('%%B ≤ <b>%s</b>' % tt['buy_pctb']) in page, path
        assert ('%%B ≥ <b>%s</b>' % tt['sell_pctb']) in page, path
        assert ('−<b>%s%%</b>' % tt['stop_pct']) in page, path
        assert ('已持满 <b>%s</b> 个交易日' % tt['max_hold']) in page, path
        assert ('最低价距均线 %s%% 内' % tt['pb_touch']) in page, path
        assert ('量比 &lt; %s×' % tt['vol_shrink']) in page, path
        assert '三条缺一不提示' in page and '最高风险' in page, path
        assert '提示层开关' in page and '已开启' in page, path
        for w in TIP_WORDS:
            assert w in page, (path, w)


# ---------- 需求文档渲染 ----------
def test_md_html_renders_doc_blocks():
    h = web._md_html(u"# 标题\n\n## 口径\n- 第一点 **重点**\n- 第二点 `code`\n\n"
                     u"| a | b |\n|---|---|\n| 1 | 2 |\n\n> 提示\n\n```\nx: 1\n```\n\n---\n")
    assert '<h2>标题</h2>' in h                      # 层级下移一级
    assert '<li>第一点 <b>重点</b></li>' in h
    assert '<code>code</code>' in h
    assert '<table class="mdtab">' in h and '<th>a</th>' in h and '<td>1</td>' in h
    assert '<blockquote>提示</blockquote>' in h
    assert '<pre class="mdcode">x: 1</pre>' in h
    assert h.count('<hr>') == 1
    assert '|' not in h.split('<table')[0]           # 表头分隔行不应漏到正文


def test_md_html_escapes_and_survives_real_doc():
    assert web._md_html(u'<script>alert(1)</script>') == \
        '<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>'
    assert web._md_html('') == ''
    c = web.app.test_client()
    page = c.get('/doc').get_data(as_text=True)
    assert '需求文档读取失败' not in page               # 真文件存在
    assert '<table class="mdtab">' in page
    assert web.DOC_PATH.endswith('需求文档.md')
    # 渲染区不允许出现“没被转成 <b> 的星号”：跨行加粗必须能渲染（原文区带 ** 正常）
    rendered = web._md_html(open(web.DOC_PATH, encoding='utf-8').read())
    assert '**' not in rendered


def test_md_html_joins_wrapped_list_items():
    """条目折行不能断成两个 <li>，段落里跨行的 **加粗** 也不能露出星号"""
    got = web._md_html('- **甲**：第一行，\n  第二行接上去\n- 乙')
    assert got.count('<li>') == 2 and '**' not in got and '<b>甲</b>' in got
    assert '第二行接上去' in got.split('<li>')[1]
    # 缩进表格属于块，不能被当成续行吞掉
    got2 = web._md_html('1. 说明：\n\n   | a | b |\n   |---|---|\n   | 1 | 2 |')
    assert '<table class="mdtab">' in got2 and '<b>' not in got2


def test_num_chg_filters():
    """指标过滤器：缺数据/NaN 都给 '-'，模板不会把 nan 印到页面上"""
    assert web.num_filter(None) == '-' and web.num_filter(15.5) == '15.50'
    assert web.num_filter(float('nan')) == '-'
    assert web.num_filter(np.nan, '%.1f') == '-'
    assert web.num_filter(28.3, '%.1f') == '28.3'
    assert web.num_filter('2026-10-19') == '2026-10-19'
    assert web.chg_filter(1.23) == '+1.23%' and web.chg_filter(-0.4) == '-0.40%'
    assert web.chg_filter(None) == '-'
    assert not hasattr(web, 'pf_filter')             # 盈亏比过滤器已随交易层删除


# ---------- 模板可编译 / 各页面可打开 ----------
def _tpl_dir():
    return os.path.join(os.path.dirname(os.path.abspath(web.__file__)), 'templates')


def test_every_template_compiles():
    """模板里少打一个右花括号就整页 500，而单页断言只看得到走过的分支：
    这里把 templates/ 下所有模板逐个编译一遍（不渲染）兜底。"""
    td = _tpl_dir()
    names = sorted(f for f in os.listdir(td) if f.endswith('.html'))
    assert 'backtest.html' not in names and 'optimize.html' not in names
    assert 'market.html' in names
    for n in names:
        with open(os.path.join(td, n), encoding='utf-8') as f:
            web.app.jinja_env.from_string(f.read())


def test_nav_has_no_trading_pages():
    page = web.app.test_client().get('/settings').get_data(as_text=True)
    assert 'href="/market"' in page and 'href="/optimize"' not in page
    assert 'href="/backtest"' not in page
    data_only = page               # v3.3.8：/settings 已无规则区，整页即数据区，直接扫禁用词
    for word in FORBIDDEN:
        assert word not in data_only, word
    # 设置页去重：只剩飞书通知，三态判定/做T提示已移到股价趋势页折叠区（不在 /settings 重复）
    assert '飞书通知' in data_only
    assert '震荡段做T提示' not in data_only and 'name="t_trade_present"' not in page
    # 提示层作为“纪律参数”仍在判定表单上（现只渲染于 _settings_judgment.html）
    with web.app.test_request_context('/'):
        cfgnow = cfg_mod.load_config()
        jpage = web.render_template('_settings_judgment.html', cfg=cfgnow,
                                    rg=cfgnow['regime'], tt=cfgnow['t_trade'])
    assert '震荡段做T提示' in jpage and 'name="t_trade_present"' in jpage
    for w in TIP_WORDS:
        assert w in jpage, w


@pytest.mark.parametrize('path', ['/settings', '/stocks', '/market', '/doc'])
def test_get_pages_render(iso_cfg, path):
    c = web.app.test_client()
    r = c.get(path)
    assert r.status_code == 200, (path, r.get_data(as_text=True)[:300])


def test_pick_page_lists_only_passed_by_default(iso_cfg, monkeypatch):
    """选股页默认只列全通过的标的；未通过的收进 ?all=1，要看逐项依据时再展开"""
    from core import stockpick as sp
    rows = [
        {'code': '600001', 'name': '全通过股', 'type_cn': '非金融', 'industry': '电力',
         'mcap': 200.0, 'roe': 15.0, 'passed': True, 'checks': []},
        {'code': '600002', 'name': '未达标股', 'type_cn': '非金融', 'industry': '电力',
         'mcap': 300.0, 'roe': 5.0, 'passed': False, 'checks': []},
    ]
    monkeypatch.setattr(sp, 'load_last', lambda: {
        'date': '2026-10-24', 'rows': rows, 'passed': [rows[0]], 'n_pool': 5577,
        'n_basic': 468, 'n_enriched': 2})
    monkeypatch.setattr(sp, 'load_inst_last', lambda: {'date': '', 'rows': []})
    monkeypatch.setattr(sp, 'read_log', lambda n=5: [])
    c = web.app.test_client()
    page = c.get('/pick').get_data(as_text=True)
    assert '全通过股' in page and '未达标股' not in page
    assert '只列通过标的' in page and '展开全部 2 只' in page
    full = c.get('/pick?all=1').get_data(as_text=True)
    assert '未达标股' in full and '当前展示精筛全部 2 只' in full
    assert 'sort=mcap&order=desc&all=1' in full   # 排序链接须带 all，否则全部视图点表头会退回只看通过


def test_pick_page_warns_factors_not_rerun(iso_cfg, monkeypatch):
    """改了因子只保存不重算 → 页面必须说清“哪几项待生效、列表仍是旧的”，并把精筛截断显式化"""
    from core import stockpick as sp
    rep_pk = dict(cfg_mod.DEFAULT_CONFIG['pick'])
    rep_pk['mcap_min'] = 88.0                      # 旧结果用的是 88 亿，当前配置已改成 100 亿
    rows = [{'code': '600001', 'name': '样本股', 'type_cn': '非金融', 'industry': '电力',
             'mcap': 200.0, 'roe': 15.0, 'passed': True, 'checks': []}]
    monkeypatch.setattr(sp, 'load_last', lambda: {
        'date': '2026-10-24', 'rows': rows, 'passed': rows, 'n_pool': 5577,
        'n_basic': 468, 'n_enriched': 300, 'n_cut': 168, 'enrich_max': 300, 'pk': rep_pk})
    monkeypatch.setattr(sp, 'load_inst_last', lambda: {'date': '', 'rows': []})
    monkeypatch.setattr(sp, 'read_log', lambda n=5: [])
    page = web.app.test_client().get('/pick').get_data(as_text=True)
    assert '因子已改动 1 项' in page and '总市值下限' in page
    assert '88.0 → 100.0' in page and '按新因子重新运行' in page
    assert '168 只没进精筛' in page and '精筛上限 300' in page
    # 旧版结果文件里没存因子 → 不该误报“已改动”
    monkeypatch.setattr(sp, 'load_last', lambda: {
        'date': '2026-10-24', 'rows': rows, 'passed': rows,
        'n_pool': 1, 'n_basic': 1, 'n_enriched': 1})
    page2 = web.app.test_client().get('/pick').get_data(as_text=True)
    assert '因子已改动' not in page2 and '没进精筛' not in page2

