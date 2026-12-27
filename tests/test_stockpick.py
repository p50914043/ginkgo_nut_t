# -*- coding: utf-8 -*-
"""选股判定层离线测试：分类 / 各阶段门槛 / 估值分位口径 / 连续分红 / OCF·FCF / 周期 gap /
精筛上限与因子待生效比对 / 排序缺值沉底 / 表单键回环 / 周六到点判定 / 备用快照降级（全部注入，不触网）

夹具列名对齐 core/selldata 真实表（TRADE_DATE/REPORT_DATE/EX_DIVIDEND_DATE/PARENT_NETPROFIT/
NETCASH_OPERATE/CONSTRUCT_LONG_ASSET），缺数据一律记 'na' 且不静默剔除。
"""
import sys
sys.path.insert(0, 'libs')
sys.path.insert(0, '.')

import datetime
import os

import pandas as pd

from core import stockpick as sp
from core import pickdata, autorun
from core import data as mkt_data


PK = {'mcap_min': 100.0, 'require_non_st': True, 'soe_on': False,
      'roe_min': 10.0, 'debt_max': 60.0, 'debt_max_bank': 93.0, 'debt_max_ins': 90.0,
      'pe_max': 20.0, 'bank_npl_max': 1.5, 'bank_prov_min': 200.0,
      'pe_pct_max': 30.0, 'pe_pct_years': 5,
      'pb_pct_max_bank': 30.0, 'pb_pct_years_bank': 10,
      'pev_pct_max_ins': 30.0, 'pev_pct_years_ins': 5,
      'pb_pct_max_cycle': 30.0, 'pb_pct_years_cycle': 10,
      'cycle_gap_min': -10.0,
      'div_years': 3, 'dy_min': 3.5,
      'ocf_years': 3, 'ocf_ratio_min': 0.8, 'fcf_years': 3}


def snap(code='600000', name='测试股', industry='银行', mcap=500.0,
         pe=8.0, pb=0.6, roe=12.0, debt=90.0, price=10.0):
    return {'code': code, 'name': name, 'industry': industry, 'total_mcap': mcap,
            'pe_ttm': pe, 'pb': pb, 'roe': roe, 'debt': debt, 'price': price}


def vdf(pe, pb=None, start='2024-01-01'):
    dates = pd.date_range(start, periods=len(pe)).strftime('%Y-%m-%d')
    d = {'TRADE_DATE': dates, 'PE_TTM': pe}
    if pb is not None:
        d['PB_MRQ'] = pb
    return pd.DataFrame(d)


def div_df(years, per10=3.0):
    """构造分红表：给定年份各有一条除息在“近 366 天内”的记录（供 dy 计算）"""
    recent = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    recs = [{'REPORT_DATE': '%d-12-31' % y, 'PRETAX_BONUS_RMB': per10,
             'EX_DIVIDEND_DATE': recent if y >= datetime.date.today().year - 1 else '%d-06-30' % y}
            for y in years]
    return pd.DataFrame(recs)


# ---------------- 分类 ----------------

def test_classify_type_by_industry_keyword():
    assert pickdata.classify_type('银行') == 'bank'
    assert pickdata.classify_type('保险') == 'insurance'
    assert pickdata.classify_type('证券') == 'financial'
    assert pickdata.classify_type('普钢') == 'cycle' or pickdata.classify_type('钢铁行业') == 'cycle'
    assert pickdata.classify_type('软件开发') == 'value'


def test_is_st_detects_st_and_delist():
    assert pickdata.is_st('ST某某') and pickdata.is_st('某某退')
    assert not pickdata.is_st('平安银行')


# ---------------- debt_threshold 按类型 ----------------

def test_debt_threshold_by_type():
    assert sp.debt_threshold(PK, 'bank') == 93.0
    assert sp.debt_threshold(PK, 'insurance') == 90.0
    assert sp.debt_threshold(PK, 'value') == 60.0


# ---------------- 阶段一基础过滤 ----------------

def test_basic_checks_all_pass():
    checks, hard = sp.basic_checks(snap(mcap=500, pe=8, roe=12, debt=50), PK, 'value')
    assert not hard
    assert all(c['status'] == sp.PASS for c in checks)


def test_basic_checks_mcap_fail():
    _c, hard = sp.basic_checks(snap(mcap=50), PK, 'value')
    assert hard


def test_basic_checks_st_forced_fail():
    _c, hard = sp.basic_checks(snap(name='ST杂股'), PK, 'value')
    assert hard


def test_basic_checks_negative_pe_fail():
    _c, hard = sp.basic_checks(snap(pe=-3.0), PK, 'value')
    assert hard


def test_basic_checks_debt_uses_bank_threshold():
    # 负债率 90%：通用 60% 会失败，银行 93% 通过
    _c, hard_val = sp.basic_checks(snap(debt=90), PK, 'value')
    assert hard_val
    _c2, hard_bank = sp.basic_checks(snap(debt=90), PK, 'bank')
    assert not hard_bank


def test_basic_checks_missing_data_is_na_not_fail():
    row = snap(debt=50)   # 负债率合规，只让 ROE 缺数据
    row['roe'] = None
    checks, hard = sp.basic_checks(row, PK, 'value')
    roe_ck = [c for c in checks if c['name'] == 'ROE'][0]
    assert roe_ck['status'] == sp.NA and not hard


# ---------------- 估值分位口径 ----------------

def test_valuation_cheap_pe_pass_for_value():
    # PE 递减，末值最小 → 分位低（<30）通过
    res = sp.valuation_check('600000', 'value', PK, vdf(list(range(300, 10, -1))))
    assert res['check']['status'] == sp.PASS


def test_valuation_expensive_pe_fail():
    res = sp.valuation_check('600000', 'value', PK, vdf(list(range(10, 300))))
    assert res['check']['status'] == sp.FAIL


def test_valuation_insufficient_history_is_na():
    res = sp.valuation_check('600000', 'value', PK, vdf([10, 11, 12]))
    assert res['check']['status'] == sp.NA


def test_valuation_cycle_uses_pb_and_gap():
    # PB 处于低位（末值最小）通过；PE 若处于高位使 (PE分位−PB分位) 过大 → 仍可能失败
    vdf_pb_low = vdf(list(range(300, 10, -1)), pb=list(range(300, 10, -1)))
    res = sp.valuation_check('600585', 'cycle', PK, vdf_pb_low)
    assert res['check']['status'] == sp.PASS
    assert res['pb_pct'] is not None


# ---------------- 股息：连续分红 + 股息率 ----------------

def test_dividend_continuous_and_high_dy_pass():
    dfr = div_df([datetime.date.today().year - 1, datetime.date.today().year - 2,
                  datetime.date.today().year - 3], per10=5.0)
    res = sp.dividend_check(dfr, price=10.0, pk=PK)
    assert res['check']['status'] == sp.PASS


def test_dividend_low_dy_fail():
    dfr = div_df([datetime.date.today().year - 1, datetime.date.today().year - 2,
                  datetime.date.today().year - 3], per10=0.1)
    res = sp.dividend_check(dfr, price=10.0, pk=PK)
    assert res['check']['status'] == sp.FAIL and res['dy'] is not None


def test_dividend_not_continuous_fail():
    # 缺了 year-2 → 不连续
    y = datetime.date.today().year
    dfr = div_df([y - 1, y - 3, y - 4], per10=5.0)
    res = sp.dividend_check(dfr, price=10.0, pk=PK)
    assert res['check']['status'] == sp.FAIL


def test_dividend_missing_data_is_na():
    res = sp.dividend_check(None, price=10.0, pk=PK)
    assert res['check']['status'] == sp.NA


# ---------------- 现金流：OCF/净利连续 + FCF连续为正 ----------------

def _maps(ocf, np_, capex, years=(2021, 2022, 2023)):
    fina, cf = {}, {}
    for i, y in enumerate(years):
        d = '%d-12-31' % y
        fina[d] = {'PARENT_NETPROFIT': np_[i]}
        cf[d] = {'NETCASH_OPERATE': ocf[i], 'CONSTRUCT_LONG_ASSET': capex[i]}
    return fina, cf


def test_cashflow_ocf_and_fcf_pass():
    fina, cf = _maps(ocf=[120, 130, 140], np_=[100, 100, 100], capex=[50, 50, 50])
    res = sp.cashflow_check(fina, cf, PK)
    assert res['ocf_ok'] is True and res['fcf_ok'] is True


def test_cashflow_ocf_low_fail():
    fina, cf = _maps(ocf=[50, 130, 140], np_=[100, 100, 100], capex=[10, 10, 10])
    res = sp.cashflow_check(fina, cf, PK)
    assert res['ocf_ok'] is False


def test_cashflow_fcf_negative_fail():
    # OCF 都够，但最后一年 capex>OCF → FCF 负
    fina, cf = _maps(ocf=[120, 130, 100], np_=[100, 100, 100], capex=[10, 10, 300])
    res = sp.cashflow_check(fina, cf, PK)
    assert res['fcf_ok'] is False


def test_cashflow_insufficient_years_na():
    fina, cf = _maps(ocf=[120], np_=[100], capex=[10], years=(2023,))
    res = sp.cashflow_check(fina, cf, PK)
    assert res['ocf_ok'] is None and res['check_ocf']['status'] == sp.NA


# ---------------- 单只完整评估 eval_stock ----------------

def test_eval_stock_pass_all():
    row = snap(debt=50, pe=8, roe=12, mcap=500)
    frames = {'value': vdf(list(range(300, 10, -1))),
              'dividend': div_df([datetime.date.today().year - 1,
                                  datetime.date.today().year - 2,
                                  datetime.date.today().year - 3], per10=6.0),
              'fina': None, 'cf': None}
    fina, cf = _maps(ocf=[120, 130, 140], np_=[100, 100, 100], capex=[10, 10, 10])
    frames['fina'], frames['cf'] = fina, cf
    res = sp.eval_stock(row, PK, frames, stype='value')
    assert res['passed'] is True


def test_eval_stock_hard_fail_skips_enrich():
    row = snap(mcap=50)   # 市值不足直接硬失败
    res = sp.eval_stock(row, PK, {}, stype='value')
    assert res['passed'] is False
    # 硬失败后不应有估值/股息等精筛项
    assert not any(c['name'] == '估值分位' for c in res['checks'])


# ---------------- scan_pick 两阶段（注入快照 + frames） ----------------

def test_scan_pick_two_stage_with_frames():
    snap_df = pd.DataFrame([
        snap(code='600000', debt=50, pe=8, roe=12, mcap=500),
        snap(code='000001', name='ST杂', mcap=50),        # 初筛淘汰（市值+ST）
    ])
    frames = {'600000': {'value': vdf(list(range(300, 10, -1))),
                         'dividend': div_df([datetime.date.today().year - 1,
                                             datetime.date.today().year - 2,
                                             datetime.date.today().year - 3], per10=6.0),
                         'fina': _maps(ocf=[120, 130, 140], np_=[100, 100, 100], capex=[10, 10, 10])[0],
                         'cf': _maps(ocf=[120, 130, 140], np_=[100, 100, 100], capex=[10, 10, 10])[1]}}
    cfg = {'pick': dict(PK, enabled=True)}
    rep = sp.scan_pick(cfg=cfg, snapshot=snap_df, frames_of=frames)
    assert rep['n_pool'] == 2
    assert rep['n_basic'] == 1          # 仅 600000 过初筛
    assert len(rep['passed']) == 1


def test_scan_pick_disabled():
    rep = sp.scan_pick(cfg={'pick': dict(PK, enabled=False)}, snapshot=pd.DataFrame([snap()]))
    assert rep['disabled'] is True and rep['rows'] == []


def _frames_good():
    """一套能四项全过的精筛数据（注入用，不触网）"""
    fina, cf = _maps(ocf=[120, 130, 140], np_=[100, 100, 100], capex=[10, 10, 10])
    return {'value': vdf(list(range(300, 10, -1))),
            'dividend': div_df([datetime.date.today().year - 1,
                                datetime.date.today().year - 2,
                                datetime.date.today().year - 3], per10=6.0),
            'fina': fina, 'cf': cf}


def test_factor_change_takes_effect_on_rerun():
    """因子改了就重跑：结果跟着变（scan_pick 每次现读配置、不缓存报告）"""
    snap_df = pd.DataFrame([snap(code='600000', debt=50, pe=8, roe=12, mcap=500),
                            snap(code='600001', name='小盘股', debt=50, pe=8, roe=12, mcap=80)])
    frames = {'600000': _frames_good(), '600001': _frames_good()}
    rep = sp.scan_pick(cfg={'pick': dict(PK, enabled=True)}, snapshot=snap_df, frames_of=frames)
    assert rep['n_basic'] == 1 and len(rep['passed']) == 1      # 80 亿被市值下限 100 亿拦住
    loose = sp.scan_pick(cfg={'pick': dict(PK, enabled=True, mcap_min=50.0)},
                         snapshot=snap_df, frames_of=frames)
    assert loose['n_basic'] == 2 and len(loose['passed']) == 2   # 放宽到 50 亿就进来了


def test_enrich_max_from_config_and_cut_recorded():
    """精筛上限走配置项，被截掉的数量要记账（页面据此提示“没进精筛”）"""
    codes = ['60000%d' % i for i in range(3)]
    snap_df = pd.DataFrame([snap(code=c, debt=50, pe=8, roe=12, mcap=500) for c in codes])
    frames = {c: _frames_good() for c in codes}
    rep = sp.scan_pick(cfg={'pick': dict(PK, enabled=True, enrich_max=2)},
                      snapshot=snap_df, frames_of=frames)
    assert rep['n_basic'] == 3 and rep['n_enriched'] == 2 and rep['n_cut'] == 1
    assert rep['enrich_max'] == 2 and len(rep['rows']) == 2
    # 显式传参优先于配置
    rep2 = sp.scan_pick(cfg={'pick': dict(PK, enabled=True, enrich_max=2)}, snapshot=snap_df,
                        frames_of=frames, max_enrich=3)
    assert rep2['n_cut'] == 0 and rep2['n_enriched'] == 3
    # 没配 enrich_max 时用兜底值，不产生截断
    plain = {k: v for k, v in dict(PK, enabled=True).items() if k != 'enrich_max'}
    rep3 = sp.scan_pick(cfg={'pick': plain}, snapshot=snap_df, frames_of=frames)
    assert rep3['enrich_max'] == sp.ENRICH_MAX_DEFAULT and rep3['n_cut'] == 0


def test_save_last_keeps_factors_and_drift_detects_pending_change(tmp_path, monkeypatch):
    """保存因子不重算 = 结果与配置脱节：报告里存住因子，页面才能比对出“待生效”"""
    monkeypatch.setattr(sp, 'PICK_DIR', str(tmp_path))
    monkeypatch.setattr(sp, 'LAST_PATH', str(tmp_path / 'pick_last.json'))
    snap_df = pd.DataFrame([snap(code='600000', debt=50, pe=8, roe=12, mcap=500)])
    rep = sp.save_last(sp.scan_pick(cfg={'pick': dict(PK, enabled=True)}, snapshot=snap_df,
                                   frames_of={'600000': _frames_good()}))
    stored = sp.load_last()
    assert stored['pk']['mcap_min'] == rep['pk']['mcap_min'] == 100.0
    assert stored['enrich_max'] == sp.ENRICH_MAX_DEFAULT and stored['n_cut'] == 0
    # 改了市值下限与推送时间：只有影响筛选结果的键算“待生效”
    drift = sp.factor_drift(stored['pk'], dict(stored['pk'], mcap_min=150.0, auto_time='11:30'))
    assert [d['key'] for d in drift] == ['mcap_min']
    assert drift[0]['label'] == '总市值下限' and drift[0]['new'] == 150.0
    assert sp.factor_drift(stored['pk'], stored['pk']) == []
    # 旧版结果文件里没因子快照 → 不拿当前配置冒充“上次用的参数”，直接不提示
    assert sp.factor_drift({}, stored['pk']) == []


# ---------------- 排序：缺值沉底 ----------------

def test_sort_rows_missing_sink_to_bottom():
    rows = [{'code': '1', 'pe_ttm': 5.0}, {'code': '2', 'pe_ttm': None},
            {'code': '3', 'pe_ttm': 2.0}]
    asc = sp.sort_rows(rows, 'pe_ttm', 'asc')
    assert [r['code'] for r in asc] == ['3', '1', '2']    # None 永远沉底
    desc = sp.sort_rows(rows, 'pe_ttm', 'desc')
    assert [r['code'] for r in desc] == ['1', '3', '2']


def test_sort_rows_unknown_key_falls_back_to_code():
    rows = [{'code': '9'}, {'code': '1'}]
    assert [r['code'] for r in sp.sort_rows(rows, 'nope', 'asc')] == ['1', '9']


# ---------------- 表单键回环 ----------------

def test_pick_cfg_from_form_roundtrip():
    import app
    base = {'pick': dict(PK)}
    form = {'pick_present': '1', 'mcap_min': '150', 'div_years': '5',
            'auto_weekday': '6', 'enabled': 'on', 'enabled_present': '1',
            'soe_on_present': '1', 'auto_time': '09:30', 'auto_time_present': '1'}
    out = app._pick_cfg_from_form(form, base)
    pk = out['pick']
    assert pk['mcap_min'] == 150.0 and pk['div_years'] == 5
    assert pk['auto_weekday'] == 6 and pk['enabled'] is True
    assert pk['soe_on'] is False and pk['auto_time'] == '09:30'


def test_pick_cfg_from_form_empty_value_keeps_original():
    import app
    base = {'pick': dict(PK)}
    out = app._pick_cfg_from_form({'pick_present': '1', 'mcap_min': ''}, base)
    assert out['pick']['mcap_min'] == PK['mcap_min']


# ---------------- 周六到点判定（monkeypatch _now） ----------------

def _mkcfg(**over):
    return {'pick': dict(PK, enabled=True, auto_enabled=True, auto_time='10:00',
                         auto_weekday=5, **over)}


def test_should_run_pick_saturday_after_time(monkeypatch):
    sat_1030 = datetime.datetime(2025, 3, 8, 10, 30)   # 2025-03-08 是周六
    monkeypatch.setattr(autorun, '_now', lambda: sat_1030)
    due, why = autorun.should_run_pick(cfg=_mkcfg(), state={})
    assert due is True, why


def test_should_run_pick_before_time(monkeypatch):
    sat_0930 = datetime.datetime(2025, 3, 8, 9, 30)
    monkeypatch.setattr(autorun, '_now', lambda: sat_0930)
    due, why = autorun.should_run_pick(cfg=_mkcfg(), state={})
    assert due is False and '未到' in why


def test_should_run_pick_wrong_weekday(monkeypatch):
    mon_1030 = datetime.datetime(2025, 3, 10, 10, 30)   # 周一
    monkeypatch.setattr(autorun, '_now', lambda: mon_1030)
    due, _ = autorun.should_run_pick(cfg=_mkcfg(), state={})
    assert due is False


def test_should_run_pick_once_per_week(monkeypatch):
    sat_1030 = datetime.datetime(2025, 3, 8, 10, 30)
    monkeypatch.setattr(autorun, '_now', lambda: sat_1030)
    week = '%d-%02d' % sat_1030.isocalendar()[:2]
    due, _ = autorun.should_run_pick(cfg=_mkcfg(), state={'last_pick_week': week})
    assert due is False


def test_should_run_pick_auto_off(monkeypatch):
    sat_1030 = datetime.datetime(2025, 3, 8, 10, 30)
    monkeypatch.setattr(autorun, '_now', lambda: sat_1030)
    cfg = {'pick': dict(PK, enabled=True, auto_enabled=False)}
    due, _ = autorun.should_run_pick(cfg=cfg, state={})
    assert due is False


# ---------------- 备用快照：push2 断连降级 datacenter-web ----------------

def test_dc_snapshot_recs_maps_columns(monkeypatch):
    """估值日报行 → 快照记录：市值转亿元，ROE/负债率置 None 待补齐"""
    def fake_get_json(params, timeout=20):
        if params.get('columns') == 'TRADE_DATE':
            return {'result': {'data': [{'TRADE_DATE': '2026-10-23 00:00:00'}]}}
        return {'result': {'pages': 1, 'data': [
            {'SECURITY_CODE': '600519', 'SECURITY_NAME_ABBR': '贵州茅台',
             'CLOSE_PRICE': 1335.0, 'TOTAL_MARKET_CAP': 1.67e12,
             'NOTLIMITED_MARKETCAP_A': 1.66e12, 'PE_TTM': 20.5,
             'PB_MRQ': 6.6, 'BOARD_NAME': '白酒Ⅱ'},
            {'SECURITY_CODE': 'BAD', 'SECURITY_NAME_ABBR': '脏数据'},
        ]}}
    monkeypatch.setattr(pickdata, '_dc_get_json', fake_get_json)
    recs = pickdata._dc_snapshot_recs()
    assert len(recs) == 1                       # 非法代码被剔除
    r = recs[0]
    assert r['code'] == '600519' and r['industry'] == '白酒Ⅱ'
    assert abs(r['total_mcap'] - 16700.0) < 1   # 元 → 亿元
    assert r['pe_ttm'] == 20.5 and r['pb'] == 6.6
    assert r['roe'] is None and r['debt'] is None


def test_market_snapshot_falls_back_to_dc(monkeypatch, tmp_path_factory=None):
    """push2 整体不可达 → 降级备用源；缓存路径重定向到临时文件避免污染当日缓存"""
    import tempfile
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr(pickdata, 'SNAP_PATH', os.path.join(tmp, 'snap.csv'))
    monkeypatch.setattr(pickdata, 'SNAP_STAMP', os.path.join(tmp, 'snap.stamp'))
    monkeypatch.setattr(pickdata, 'SNAP_SRC', os.path.join(tmp, 'snap.src'))

    def boom(params, timeout=20):
        raise RuntimeError('全市场快照请求失败: Remote end closed connection without response')
    monkeypatch.setattr(pickdata, '_get_json', boom)
    monkeypatch.setattr(pickdata, '_dc_snapshot_recs',
                        lambda: [dict(snap(code='600000'), roe=None, debt=None, pe_dyn=None, float_mcap=100.0)])
    df = pickdata.market_snapshot(refresh=True)
    assert len(df) == 1 and df.iloc[0]['code'] == '600000'
    assert pickdata.snapshot_source() == 'datacenter'    # 降级标记可被上层读到


def test_snapshot_source_empty_when_no_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(pickdata, 'SNAP_PATH', str(tmp_path / 'snap.csv'))
    monkeypatch.setattr(pickdata, 'SNAP_STAMP', str(tmp_path / 'snap.stamp'))
    monkeypatch.setattr(pickdata, 'SNAP_SRC', str(tmp_path / 'snap.src'))
    assert pickdata.snapshot_source() == ''              # 无当日缓存不给假标记


def test_scan_pick_marks_fallback_mode(monkeypatch):
    """降级快照跑出的报告必须带口径说明，不能让用户误以为是实时行情"""
    from core import selldata
    monkeypatch.setattr(pickdata, 'snapshot_source', lambda: 'datacenter')
    monkeypatch.setattr(selldata, 'get_fina', lambda code, refresh=False: pd.DataFrame(
        [{'REPORTDATE': '2026-06-30', 'WEIGHTAVG_ROE': 12.0}]))
    monkeypatch.setattr(selldata, 'get_balance', lambda code, refresh=False: pd.DataFrame(
        [{'REPORT_DATE': '2026-06-30', 'DEBT_ASSET_RATIO': 40.0}]))
    snap_df = pd.DataFrame([snap(code='600000', roe=None, debt=None)])
    rep = sp.scan_pick(cfg={'pick': dict(PK, enabled=True)}, snapshot=snap_df, frames_of={})
    assert rep['snap_src'] == 'datacenter'
    assert '估值日报' in rep.get('snap_note', '') and '收盘价' in rep['snap_note']


def test_enrich_basic_metrics_from_frames(monkeypatch):
    """降级快照的存活候选：ROE/负债率从财报/资产负债表最新报告期补齐"""
    from core import selldata
    fina = pd.DataFrame([{'REPORTDATE': '2025-12-31', 'WEIGHTAVG_ROE': 11.5},
                         {'REPORTDATE': '2026-06-30', 'WEIGHTAVG_ROE': 13.2}])
    bal = pd.DataFrame([{'REPORT_DATE': '2026-06-30', 'DEBT_ASSET_RATIO': 55.3}])
    monkeypatch.setattr(selldata, 'get_fina', lambda code, refresh=False: fina)
    monkeypatch.setattr(selldata, 'get_balance', lambda code, refresh=False: bal)
    r = snap(roe=None, debt=None)
    sp._enrich_basic_metrics(r, False)
    assert r['roe'] == 13.2 and r['debt'] == 55.3   # 取最新一期


def test_latest_num_not_dependent_on_row_order(monkeypatch):
    """报告期乱序也要取到最新一期，不能拿到表尾旧数据"""
    from core import selldata
    fina = pd.DataFrame([{'REPORTDATE': '2026-06-30', 'WEIGHTAVG_ROE': 13.2},
                         {'REPORTDATE': '2025-12-31', 'WEIGHTAVG_ROE': 11.5}])
    monkeypatch.setattr(selldata, 'get_fina', lambda code, refresh=False: fina)
    monkeypatch.setattr(selldata, 'get_balance', lambda code, refresh=False: None)
    r = snap(roe=None, debt=None)
    sp._enrich_basic_metrics(r, False)
    assert r['roe'] == 13.2 and r['debt'] is None


def test_scan_pick_enriches_then_filters(monkeypatch):
    """两阶段全链路（备用快照口径）：补齐后 ROE 不达标的候选被拦下"""
    from core import selldata
    fina = pd.DataFrame([{'REPORTDATE': '2026-06-30', 'WEIGHTAVG_ROE': 5.0}])    # 低于 roe_min=10
    bal = pd.DataFrame([{'REPORT_DATE': '2026-06-30', 'DEBT_ASSET_RATIO': 40.0}])
    monkeypatch.setattr(selldata, 'get_fina', lambda code, refresh=False: fina)
    monkeypatch.setattr(selldata, 'get_balance', lambda code, refresh=False: bal)
    snap_df = pd.DataFrame([snap(code='600000', roe=None, debt=None)])
    cfg = {'pick': dict(PK, enabled=True)}
    rep = sp.scan_pick(cfg=cfg, snapshot=snap_df, frames_of={})
    assert rep['n_basic'] == 1                     # 初筛时 ROE 缺数据记 NA，不淘汰
    row = rep['rows'][0]
    assert row['roe'] == 5.0 and row['passed'] is False   # 精筛补齐后硬失败


# ---------------- 社保/保险“新进”扫描：只留成本高于现价 ----------------

ORG_ROWS = {
    '社保': [('600001', '成本低于现价股', 1000000, 5000000, '新进'),    # 隐含 5.0
             ('600002', '跌破较深股', 1000000, 8000000, '新进'),        # 隐含 8.0
             ('600005', '跌破较浅股', 1000000, 10000000, '新进')],      # 隐含 10.0
    '保险': [('600003', '成本持平股', 1000000, 6000000, '新进'),        # 隐含 6.0
             ('600004', '非新进股', 1000000, 9000000, '增持')],
}


def _org_env(monkeypatch):
    """只注入机构持仓与现价，不触网（快照故意报错→走 price_of）"""
    from core import selldata
    monkeypatch.setattr(selldata, 'latest_org_hold_date', lambda: '2026-09-30')

    def fake_hold(kind, date, refresh=False):
        return pd.DataFrame([
            {'SECURITY_CODE': c, 'SECURITY_NAME_ABBR': n, 'TOTAL_SHARES': s,
             'HOLD_VALUE': v, 'HOLDCHA': h, 'FREESHARES_RATIO': 1.2}
            for c, n, s, v, h in ORG_ROWS[kind]])
    monkeypatch.setattr(selldata, 'get_org_hold', fake_hold)

    def no_snap(refresh=False):
        raise RuntimeError('快照不可用')
    monkeypatch.setattr(pickdata, 'market_snapshot', no_snap)
    monkeypatch.setattr(sp, '_quarter_band', lambda code, d: (None, None))


def test_scan_institution_keeps_only_cost_above_price(monkeypatch):
    _org_env(monkeypatch)
    rep = sp.scan_institution(cfg={'pick': {}}, price_of={
        '600001': 6.0,    # 成本 5 < 现价 6 → 剔除
        '600002': 7.0,    # 成本 8 > 现价 7 → 保留（-12.5%）
        '600005': 9.5,    # 成本 10 > 现价 9.5 → 保留（-5.0%）
        '600003': 6.0,    # 成本=现价 → 剔除
    })
    assert rep['n_total'] == 4                      # 只统计“新进”，增持不计入
    assert rep['n_kept'] == 2
    assert [x['code'] for x in rep['rows']] == ['600005', '600002']   # 跌破最浅在前
    assert all(x['gap_pct'] < 0 for x in rep['rows'])
    assert rep['rows'][0]['gap_pct'] == -5.0 and rep['rows'][1]['gap_pct'] == -12.5
    # 季度区间拿不到时 cost_* 必须为空，不能退化成 implied~implied 的零宽假区间
    assert all(x['cost_lo'] is None and x['cost_hi'] is None for x in rep['rows'])


def test_quarter_band_needs_real_coverage(monkeypatch):
    """只有 20 天短线缓存时走备用取数；两处都拿不到才给空，不造假区间"""
    import pandas as pd
    shallow = pd.DataFrame({'date': ['2026-10-%02d' % d for d in range(8, 24)],
                            'close': [10.0] * 16})
    monkeypatch.setattr(mkt_data, 'get_kline', lambda code, s, refresh=False: shallow)

    def no_fetch(code, s, e):
        raise RuntimeError('取数不可用')
    monkeypatch.setattr(mkt_data, 'fetch_kline', no_fetch)
    assert sp._quarter_band('002850', '2026-09-30') == (None, None)
    # 缓存不足但季度区间能取到 → 给真区间
    deep = pd.DataFrame({'date': ['2026-07-%02d' % d for d in range(1, 29)],
                         'close': list(range(10, 38))})
    monkeypatch.setattr(mkt_data, 'fetch_kline', lambda code, s, e: (deep, ''))
    assert sp._quarter_band('002850', '2026-09-30') == (10.0, 37.0)
    # 真正覆盖到季度起点且够 20 根时不需要再取数
    monkeypatch.setattr(mkt_data, 'get_kline', lambda code, s, refresh=False: deep)
    monkeypatch.setattr(mkt_data, 'fetch_kline', no_fetch)
    assert sp._quarter_band('600519', '2026-09-30') == (10.0, 37.0)


def test_scan_institution_fills_band_only_for_kept(monkeypatch):
    """成本区间只给入列标的算（剔除的不走取数），且区间与隐含均价取并集"""
    _org_env(monkeypatch)
    called = []

    def band(code, d):
        called.append(code)
        return (7.0, 9.0) if code == '600002' else (None, None)
    monkeypatch.setattr(sp, '_quarter_band', band)
    rep = sp.scan_institution(cfg={'pick': {}}, price_of={
        '600001': 6.0,    # 剔除 → 不该取区间
        '600002': 7.0,    # 隐含 8，区间 7~9 → cost 7~9
        '600005': 9.5,    # 隐含 10，无区间 → 只留隐含均价
    })
    assert called == ['600005', '600002']      # 排序后逐个补，被剔除的 600001 不取数
    assert '600001' not in [x['code'] for x in rep['rows']]
    by_code = {x['code']: x for x in rep['rows']}
    assert (by_code['600002']['cost_lo'], by_code['600002']['cost_hi']) == (7.0, 9.0)
    assert by_code['600005']['cost_lo'] is None and by_code['600005']['cost_hi'] is None


def test_scan_institution_empty_when_all_above_price(monkeypatch):
    _org_env(monkeypatch)
    rep = sp.scan_institution(cfg={'pick': {}}, price_of={
        '600001': 9.0, '600002': 9.0, '600005': 99.0, '600003': 9.0})
    assert rep['n_kept'] == 0 and rep['rows'] == []


def test_inst_message_wording(monkeypatch):
    """推送文案与网页口径必须一致：只留成本高于现价，且幅度带负号"""
    from core import notifier
    _org_env(monkeypatch)
    rep = sp.scan_institution(cfg={'pick': {}}, price_of={
        '600001': 6.0, '600002': 7.0, '600005': 9.5, '600003': 6.0})
    lines = notifier.format_inst_message('2026-10-24', rep)
    assert '只留成本高于现价' in lines[0] and '只留成本低于现价' not in lines[0]
    body = '\n'.join(lines)
    assert '跌破较浅股' in body and '跌破较深股' in body
    assert '成本低于现价股' not in body and '成本持平股' not in body
    assert '较成本 -5.00%' in body
    assert '成本(隐含) 10.00' in body and '成本 10.00~10.00' not in body   # 无区间时不假列


def test_fetch_kline_breaker_skips_dead_source(monkeypatch):
    """东财K线连续失败后本进程内熔断，不再把时间烧在注定失败的重试上"""
    from core import data as mkt
    monkeypatch.setattr(mkt, '_EM_KLINE_FAILS', 0)
    hits = {'em': 0, 'tx': 0}
    empty = pd.DataFrame(columns=['date', 'close'])

    def em(code, s, e):
        hits['em'] += 1
        raise RuntimeError('push2his 不可达')

    def tx(code, s, e):
        hits['tx'] += 1
        return empty, ''
    monkeypatch.setattr(mkt, 'fetch_kline_eastmoney', em)
    monkeypatch.setattr(mkt, 'fetch_kline_tencent', tx)
    for _ in range(5):
        mkt.fetch_kline('002850', '2026-07-01', '2026-09-30')
    assert hits['em'] == mkt._EM_KLINE_LIMIT        # 只试到阈值就不再试
    assert hits['tx'] == 5                          # 备用源每只都走
