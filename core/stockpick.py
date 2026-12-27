# -*- coding: utf-8 -*-
"""选股工具：全 A 股两阶段因子筛选 + 社保/保险"新进"手动扫描

阶段一（初筛，走 pickdata.market_snapshot 一次全市场快照）：市值>下限、非ST(强制)、
PE(TTM)<上限、ROE>下限、资产负债率(按类型取阈值)；soe_on 开启时要求国央企背景。
阶段二（存活候选逐只精筛，复用 core/selldata.py）：
  2 估值分位  非金融 PE-TTM 5年分位<阈值 / 银行 PB 10年分位 / 保险 PB(代理PEV) 5年分位 /
              周期 PB 10年分位 + 附加 (PE分位−PB分位)>gap
  3 股息      连续 div_years 年分红 且 股息率>dy_min
  4 现金流    OCF/净利润 连续 ocf_years 年 >ocf_ratio_min；FCF 连续 fcf_years 年为正
只给清单与依据，不算收益、不给仓位金额、不接管下单。缺数据记 'na'（未核验），不静默剔除。
"""
import datetime
import json
import os

import pandas as pd

from . import config, data as mkt_data, pickdata, selldata, sellscan

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PICK_DIR = os.path.join(BASE_DIR, 'data')
LAST_PATH = os.path.join(PICK_DIR, 'pick_last.json')
INST_LAST_PATH = os.path.join(PICK_DIR, 'pick_inst_last.json')
LOG_PATH = os.path.join(PICK_DIR, 'pick_log.jsonl')

TYPE_CN = {'value': '非金融', 'bank': '银行', 'insurance': '保险',
           'cycle': '周期', 'financial': '金融(其他)'}
PASS = 'pass'
FAIL = 'fail'
NA = 'na'

# 精筛上限的兜底值（正常走配置项 pick.enrich_max）：以前写死 300 且不可调，
# 初筛存活一多就有一批标的默默不参与精筛，“放宽因子看不出效果”就是这么来的
ENRICH_MAX_DEFAULT = 500

# 因子中文名（页面提示“改了哪些参数还没重跑”用）
PK_LABEL = {
    'mcap_min': '总市值下限', 'roe_min': 'ROE 下限', 'pe_max': 'PE 上限',
    'debt_max': '负债率上限', 'debt_max_bank': '负债率上限(银行)',
    'debt_max_ins': '负债率上限(保险)', 'bank_npl_max': '银行不良率上限',
    'bank_prov_min': '银行拨备率下限', 'require_non_st': '非ST', 'soe_on': '仅国央企',
    'pe_pct_max': 'PE 分位上限', 'pe_pct_years': 'PE 回看年数',
    'pb_pct_max_bank': '银行 PB 分位上限', 'pb_pct_years_bank': '银行 PB 回看年数',
    'pev_pct_max_ins': '保险 PEV 分位上限', 'pev_pct_years_ins': '保险 PEV 回看年数',
    'pb_pct_max_cycle': '周期 PB 分位上限', 'pb_pct_years_cycle': '周期 PB 回看年数',
    'cycle_gap_min': '周期 PE-PB 差下限', 'div_years': '连续分红年数',
    'dy_min': '股息率下限', 'ocf_years': 'OCF 连续年数', 'ocf_ratio_min': 'OCF/净利下限',
    'fcf_years': 'FCF 连续年数', 'enrich_max': '精筛上限',
}
# 推送排期不影响筛选结果，比对“参数已改”时跳过
DRIFT_SKIP = ('enabled', 'auto_enabled', 'auto_time', 'auto_weekday')


def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _years_ago(date_str, years):
    d = datetime.date.fromisoformat(str(date_str)[:10])
    return (d - datetime.timedelta(days=int(years * 365.25))).isoformat()


def _ck(name, status, detail):
    return {'name': name, 'status': status, 'detail': detail}


def debt_threshold(pk, stype):
    """按类型取资产负债率上限：银行/保险有单独配置，其余用通用值"""
    if stype == 'bank':
        return _num(pk.get('debt_max_bank'))
    if stype == 'insurance':
        return _num(pk.get('debt_max_ins'))
    return _num(pk.get('debt_max'))


def basic_checks(snaprow, pk, stype):
    """阶段一基础过滤：返回 (checks, 是否硬失败)"""
    checks = []
    hard_fail = False
    mcap = _num(snaprow.get('total_mcap'))
    mcap_min = _num(pk.get('mcap_min')) or 0
    if mcap is None:
        checks.append(_ck('市值', NA, '总市值缺数据'))
    elif mcap > mcap_min:
        checks.append(_ck('市值', PASS, '总市值 %.1f 亿 > %.0f 亿' % (mcap, mcap_min)))
    else:
        checks.append(_ck('市值', FAIL, '总市值 %.1f 亿 ≤ %.0f 亿' % (mcap, mcap_min)))
        hard_fail = True
    # 非ST（强制）
    if pk.get('require_non_st', True) and pickdata.is_st(snaprow.get('name')):
        checks.append(_ck('非ST', FAIL, '名称含 ST/退（强制剔除）'))
        hard_fail = True
    # PE(TTM) < 上限
    pe = _num(snaprow.get('pe_ttm'))
    pe_max = _num(pk.get('pe_max'))
    if pe is None:
        checks.append(_ck('PE', NA, 'PE-TTM 缺数据'))
    elif pe <= 0:
        checks.append(_ck('PE', FAIL, 'PE-TTM %.2f（亏损或异常）' % pe))
        hard_fail = True
    elif pe_max is not None and pe < pe_max:
        checks.append(_ck('PE', PASS, 'PE-TTM %.2f < %.0f' % (pe, pe_max)))
    elif pe_max is not None:
        checks.append(_ck('PE', FAIL, 'PE-TTM %.2f ≥ %.0f' % (pe, pe_max)))
        hard_fail = True
    # ROE > 下限
    roe = _num(snaprow.get('roe'))
    roe_min = _num(pk.get('roe_min'))
    if roe is None:
        checks.append(_ck('ROE', NA, 'ROE 缺数据'))
    elif roe_min is not None and roe > roe_min:
        checks.append(_ck('ROE', PASS, 'ROE %.2f%% > %.0f%%' % (roe, roe_min)))
    elif roe_min is not None:
        checks.append(_ck('ROE', FAIL, 'ROE %.2f%% ≤ %.0f%%' % (roe, roe_min)))
        hard_fail = True
    # 资产负债率（按类型）
    debt = _num(snaprow.get('debt'))
    dthr = debt_threshold(pk, stype)
    if debt is None:
        checks.append(_ck('负债率', NA, '资产负债率缺数据'))
    elif dthr is not None and debt < dthr:
        checks.append(_ck('负债率', PASS, '资产负债率 %.1f%% < %.0f%%' % (debt, dthr)))
    elif dthr is not None:
        checks.append(_ck('负债率', FAIL, '资产负债率 %.1f%% ≥ %.0f%%' % (debt, dthr)))
        hard_fail = True
    return checks, hard_fail


def valuation_check(code, stype, pk, vdf):
    """估值分位口径：按类型选估值列与回看年数；分位数据不足记 NA（未核验）"""
    if stype == 'bank':
        col, yrs, thr, label = 'PB_MRQ', int(pk.get('pb_pct_years_bank') or 10), pk.get('pb_pct_max_bank'), 'PB'
    elif stype == 'insurance':
        col, yrs, thr, label = 'PB_MRQ', int(pk.get('pev_pct_years_ins') or 5), pk.get('pev_pct_max_ins'), 'PB(代理PEV)'
    elif stype == 'cycle':
        col, yrs, thr, label = 'PB_MRQ', int(pk.get('pb_pct_years_cycle') or 10), pk.get('pb_pct_max_cycle'), 'PB'
    else:   # value / financial：非金融 PE-TTM
        col, yrs, thr, label = 'PE_TTM', int(pk.get('pe_pct_years') or 5), pk.get('pe_pct_max'), 'PE-TTM'
    thr = _num(thr)
    pct, val = _percentile(vdf, col, yrs)
    pe_pct, _ = _percentile(vdf, 'PE_TTM', int(pk.get('pe_pct_years') or 5))
    pb_pct, _ = _percentile(vdf, 'PB_MRQ', int(pk.get('pb_pct_years_cycle') or 10))
    out = {'pe_pct': pe_pct, 'pb_pct': pb_pct}
    if pct is None or thr is None:
        out['check'] = _ck('估值分位', NA, '%s 分位数据不足' % label)
        return out
    if pct < thr:
        out['check'] = _ck('估值分位', PASS, '%s 位于近 %d 年 %.1f%% 分位 < %.0f%%' % (label, yrs, pct, thr))
    else:
        out['check'] = _ck('估值分位', FAIL, '%s 位于近 %d 年 %.1f%% 分位 ≥ %.0f%%' % (label, yrs, pct, thr))
        return out
    # 周期附加：(PE分位 − PB分位) > gap
    if stype == 'cycle':
        gap = _num(pk.get('cycle_gap_min'))
        if pe_pct is not None and pb_pct is not None and gap is not None:
            diff = pe_pct - pb_pct
            if diff > gap:
                out['check2'] = _ck('周期PE-PB差', PASS, 'PE分位−PB分位 = %.1f > %.0f' % (diff, gap))
            else:
                out['check'] = _ck('周期PE-PB差', FAIL, 'PE分位−PB分位 = %.1f ≤ %.0f' % (diff, gap))
    return out


def _percentile(df, col, years):
    """某估值列：末值 + 近 years 年窗口内分位（不足 60 根不给分位）"""
    if df is None or df.empty or col not in df.columns:
        return None, None
    dates = df[df.columns[0]].astype(str).str[:10] if 'TRADE_DATE' not in df.columns else df['TRADE_DATE'].astype(str).str[:10]
    if 'TRADE_DATE' in df.columns:
        dates = df['TRADE_DATE'].astype(str).str[:10]
    pairs = [(d, _num(v)) for d, v in zip(dates, df[col]) if _num(v) is not None]
    if len(pairs) < 60:
        return None, None
    last_date, last_val = pairs[-1]
    cutoff = _years_ago(last_date, years)
    win = [v for d, v in pairs if d >= cutoff]
    if len(win) < 60:
        return None, None
    return round(sellscan.percentile_of(win, last_val), 1), round(last_val, 3)


def dividend_check(div_df, price, pk):
    """连续 div_years 年分红 且 股息率 > dy_min"""
    years = int(pk.get('div_years') or 3)
    dy_min = _num(pk.get('dy_min'))
    dy = sellscan.dividend_yield_ttm(div_df, price)
    out = {'dy': dy}
    if div_df is None or div_df.empty or 'REPORT_DATE' not in div_df.columns:
        out['check'] = _ck('股息', NA, '分红数据缺失')
        return out
    yrs = set()
    for rec in div_df.to_dict('records'):
        per10 = _num(rec.get('PRETAX_BONUS_RMB'))
        y = str(rec.get('REPORT_DATE') or '')[:4]
        if per10 and per10 > 0 and y.isdigit():
            yrs.add(int(y))
    if not yrs:
        out['check'] = _ck('股息', FAIL, '近年无分红记录')
        return out
    latest = max(yrs)
    consec = all((latest - k) in yrs for k in range(years))
    if not consec:
        out['check'] = _ck('股息', FAIL, '未连续 %d 年分红（近年分红年份不足）' % years)
        return out
    if dy is None:
        out['check'] = _ck('股息', NA, '连续 %d 年分红，但股息率缺数据' % years)
        return out
    if dy_min is not None and dy > dy_min:
        out['check'] = _ck('股息', PASS, '连续 %d 年分红，股息率 %.2f%% > %.1f%%' % (years, dy, dy_min))
    else:
        out['check'] = _ck('股息', FAIL, '连续 %d 年分红，股息率 %.2f%% ≤ %.1f%%' % (years, dy, dy_min))
    return out


def cashflow_check(fina_map, cf_map, pk):
    """OCF/净利润 连续 ocf_years 年 > ocf_ratio_min；FCF 连续 fcf_years 年为正（按年报口径）"""
    ocf_years = int(pk.get('ocf_years') or 3)
    ocf_min = _num(pk.get('ocf_ratio_min'))
    fcf_years = int(pk.get('fcf_years') or 3)
    ann = sorted(d for d in cf_map if str(d)[5:] == '12-31')
    out = {}
    # OCF/净利润
    ocf_ratios = []
    for d in ann[-ocf_years:]:
        np_ = _num((fina_map.get(d) or {}).get('PARENT_NETPROFIT'))
        ocf = _num((cf_map.get(d) or {}).get('NETCASH_OPERATE'))
        ocf_ratios.append(ocf / np_ if (np_ and np_ > 0 and ocf is not None) else None)
    if len(ocf_ratios) < ocf_years:
        out['ocf_ok'] = None
        out['check_ocf'] = _ck('经营现金流', NA, '年报不足 %d 期，OCF/净利未核验' % ocf_years)
    elif all(v is not None and v > ocf_min for v in ocf_ratios):
        out['ocf_ok'] = True
        out['check_ocf'] = _ck('经营现金流', PASS, 'OCF/净利润 连续 %d 年 > %.1f（%s）' % (
            ocf_years, ocf_min, '/'.join('%.2f' % v for v in ocf_ratios)))
    else:
        out['ocf_ok'] = False
        out['check_ocf'] = _ck('经营现金流', FAIL, 'OCF/净利润 连续 %d 年 > %.1f 未成立（%s）' % (
            ocf_years, ocf_min, '/'.join('%.2f' % v if v is not None else '-' for v in ocf_ratios)))
    # FCF = 经营现金流净额 - 购建长期资产支付现金
    fcf_vals = []
    for d in ann[-fcf_years:]:
        ocf = _num((cf_map.get(d) or {}).get('NETCASH_OPERATE'))
        capex = _num((cf_map.get(d) or {}).get('CONSTRUCT_LONG_ASSET'))
        fcf_vals.append(None if ocf is None else ocf - (capex or 0.0))
    if len(fcf_vals) < fcf_years:
        out['fcf_ok'] = None
        out['check_fcf'] = _ck('自由现金流', NA, '年报不足 %d 期，FCF 未核验' % fcf_years)
    elif all(v is not None and v > 0 for v in fcf_vals):
        out['fcf_ok'] = True
        out['check_fcf'] = _ck('自由现金流', PASS, 'FCF 连续 %d 年为正' % fcf_years)
    else:
        out['fcf_ok'] = False
        out['check_fcf'] = _ck('自由现金流', FAIL, 'FCF 连续 %d 年为正 未成立' % fcf_years)
    return out


def bank_quality_check(code, pk, stype, metrics=None):
    """银行专项：不良率≤、拨备覆盖率>（尽力补全，无数据记 NA 不强制剔除）"""
    if stype != 'bank':
        return None
    m = metrics if metrics is not None else _bank_metrics(code)
    if not m:
        return _ck('银行资产质量', NA, '不良率/拨备覆盖率缺数据（未核验）')
    npl, prov = _num(m.get('npl')), _num(m.get('prov'))
    npl_max = _num(pk.get('bank_npl_max'))
    prov_min = _num(pk.get('bank_prov_min'))
    if npl is not None and prov is not None and npl_max is not None and prov_min is not None:
        if npl <= npl_max and prov > prov_min:
            return _ck('银行资产质量', PASS, '不良率 %.2f%% ≤ %.1f%%，拨备覆盖率 %.0f%% > %.0f%%' % (
                npl, npl_max, prov, prov_min))
        return _ck('银行资产质量', FAIL, '不良率 %.2f%% / 拨备覆盖率 %.0f%%（阈值 ≤%.1f%% / >%.0f%%）' % (
            npl, prov, npl_max, prov_min))
    return _ck('银行资产质量', NA, '不良率/拨备覆盖率缺数据（未核验）')


def _bank_metrics(code):
    """尽力取银行不良率/拨备覆盖率（暂无稳定免费结构化源，取不到返回 None）"""
    return None


def eval_stock(snaprow, pk, frames, stype=None):
    """单只票完整因子评估（frames 注入 {value,dividend,cashflow,fina}，可离线跑）"""
    code = str(snaprow.get('code'))
    name = str(snaprow.get('name') or code)
    stype = stype or pickdata.classify_type(snaprow.get('industry'))
    checks = []
    bchecks, hard_fail = basic_checks(snaprow, pk, stype)
    checks += bchecks
    passed_basic = not hard_fail
    val = pe_pct = pb_pct = dy = None
    ocf_ok = fcf_ok = None
    if passed_basic:
        # 国央企（可选）
        if pk.get('soe_on'):
            sf = frames.get('soe')
            checks.append(_ck('国央企', PASS if sf else (NA if sf is None else FAIL),
                              '国央企背景' + ('' if sf else '（未核验）' if sf is None else '：非国央企')))
        vres = valuation_check(code, stype, pk, frames.get('value'))
        checks.append(vres['check'])
        if vres.get('check2'):
            checks.append(vres['check2'])
        val = vres['check']
        pe_pct, pb_pct = vres.get('pe_pct'), vres.get('pb_pct')
        bq = bank_quality_check(code, pk, stype, frames.get('bank'))
        if bq:
            checks.append(bq)
        dres = dividend_check(frames.get('dividend'), _num(snaprow.get('price')), pk)
        checks.append(dres['check'])
        dy = dres.get('dy')
        cres = cashflow_check(frames.get('fina') or {}, frames.get('cf') or {}, pk)
        checks += [cres['check_ocf'], cres['check_fcf']]
        ocf_ok, fcf_ok = cres.get('ocf_ok'), cres.get('fcf_ok')
    passed = passed_basic and all(c['status'] != FAIL for c in checks)
    return {
        'code': code, 'name': name, 'type': stype, 'type_cn': TYPE_CN.get(stype, '非金融'),
        'industry': snaprow.get('industry') or '', 'price': _num(snaprow.get('price')),
        'mcap': _num(snaprow.get('total_mcap')), 'pe_ttm': _num(snaprow.get('pe_ttm')),
        'pb': _num(snaprow.get('pb')), 'roe': _num(snaprow.get('roe')),
        'debt': _num(snaprow.get('debt')), 'pe_pct': pe_pct, 'pb_pct': pb_pct,
        'dy': dy, 'ocf_ok': ocf_ok, 'fcf_ok': fcf_ok, 'passed': passed, 'checks': checks,
    }


def _load_frames(code, refresh):
    f = {}
    for key, getter in (('value', lambda: selldata.get_value(code, years=11, refresh=refresh)),
                        ('dividend', lambda: selldata.get_dividend(code, refresh=refresh)),
                        ('cashflow', lambda: selldata.get_cashflow(code, refresh=refresh)),
                        ('fina', lambda: selldata.get_fina(code, refresh=refresh))):
        try:
            f[key] = getter()
        except Exception:
            f[key] = None
    if f.get('fina') is not None and not f['fina'].empty and 'REPORTDATE' in f['fina'].columns:
        f['fina'] = sellscan._rows_by_date(f['fina'], 'REPORTDATE')
    if f.get('cashflow') is not None and not f['cashflow'].empty and 'REPORT_DATE' in f['cashflow'].columns:
        f['cf'] = sellscan._rows_by_date(f['cashflow'], 'REPORT_DATE')
    else:
        f['cf'] = {}
    return f


def _latest_num(df, col, date_col=None):
    """取 DataFrame 某列的最新报告期有效数值（不依赖行序；缺给 None）"""
    if df is None or getattr(df, 'empty', True) or col not in df.columns:
        return None
    if date_col and date_col in df.columns:
        df = df.sort_values(date_col)
    for v in df[col].tolist()[::-1]:
        n = _num(v)
        if n is not None:
            return n
    return None


def _enrich_basic_metrics(r, refresh):
    """备用快照无 ROE/负债率：从财报(WEIGHTAVG_ROE)/资产负债表(DEBT_ASSET_RATIO)最新报告期补齐"""
    code = str(r.get('code'))
    if _num(r.get('roe')) is None:
        try:
            r['roe'] = _latest_num(selldata.get_fina(code, refresh=refresh),
                                   'WEIGHTAVG_ROE', 'REPORTDATE')
        except Exception:
            pass
    if _num(r.get('debt')) is None:
        try:
            r['debt'] = _latest_num(selldata.get_balance(code, refresh=refresh),
                                    'DEBT_ASSET_RATIO', 'REPORT_DATE')
        except Exception:
            pass


def scan_pick(cfg=None, refresh=False, snapshot=None, frames_of=None, max_enrich=None):
    """全 A 股两阶段因子筛选：初筛存活者逐只精筛，返回按代码排序的行与汇总

    每次调用都重新按当前 `pick` 因子算（不读上次结果、不缓存报告）；
    数据层按日缓存：快照 `pickdata.market_snapshot` 当日已拉就不重拉，逐只财报走
    `selldata`（`data/sell/` + `.stamp`），所以同日重跑默认用的是当日早些时候拉的那份数据，
    要重拉需 `refresh=True`。`max_enrich` 不传则取配置 `pick.enrich_max`。
    """
    cfg = cfg or config.load_config()
    pk = cfg.get('pick') or {}
    if max_enrich is None:
        max_enrich = int(_num(pk.get('enrich_max')) or ENRICH_MAX_DEFAULT)
    report = {'date': '', 'rows': [], 'passed': [], 'cfg': cfg, 'pk': pk,
              'n_pool': 0, 'n_basic': 0, 'n_enriched': 0, 'n_cut': 0,
              'enrich_max': max_enrich, 'snap_src': '',
              'disabled': not pk.get('enabled', True)}
    if report['disabled']:
        return report
    snap = snapshot if snapshot is not None else pickdata.market_snapshot(refresh=refresh)
    report['snap_src'] = pickdata.snapshot_source()
    if snap is None or snap.empty:
        return report
    report['n_pool'] = len(snap)
    recs = snap.to_dict('records')
    # 阶段一：基础过滤（无副作用，快速）
    survivors = []
    for r in recs:
        stype = pickdata.classify_type(r.get('industry'))
        _c, hard_fail = basic_checks(r, pk, stype)
        if not hard_fail:
            survivors.append(r)
    report['n_basic'] = len(survivors)
    survivors = survivors[:max_enrich]
    report['n_cut'] = max(0, report['n_basic'] - len(survivors))
    if report.get('snap_src') == 'datacenter':
        # 降级源为收盘后日报：ROE/负债率初筛时无数据，改由精筛阶段从财报补齐
        report['snap_note'] = ('行情快照降级为数据中心估值日报（push2 不可达）：'
                              '价格为上一交易日收盘价而非实时，ROE/负债率改取最新财报值')
    # 阶段二：逐只精筛
    rows = []
    for r in survivors:
        code = str(r.get('code'))
        # 备用快照降级：ROE/负债率从财报/资产负债表补齐后再评估
        if _num(r.get('roe')) is None or _num(r.get('debt')) is None:
            _enrich_basic_metrics(r, refresh)
        frames = (frames_of or {}).get(code)
        if frames is None:
            frames = _load_frames(code, refresh)
        rows.append(eval_stock(r, pk, frames))
    report['n_enriched'] = len(rows)
    report['date'] = datetime.date.today().strftime('%Y-%m-%d')
    report['rows'] = sorted(rows, key=lambda x: x['code'])
    report['passed'] = [x for x in report['rows'] if x['passed']]
    return report


SORT_KEYS = ('mcap', 'pe_ttm', 'pb', 'roe', 'debt', 'dy', 'pe_pct', 'pb_pct', 'price', 'code')


def sort_rows(rows, key=None, order='desc'):
    """按维度排序（缺值沉底）；key 限白名单，默认按代码"""
    if not rows:
        return rows
    if key not in SORT_KEYS:
        return sorted(rows, key=lambda x: x['code'])
    def sk(x):
        v = x.get(key)
        return v is not None
    desc = (order == 'desc')
    vals = [x for x in rows if x.get(key) is not None]
    nans = [x for x in rows if x.get(key) is None]
    vals.sort(key=lambda x: x.get(key), reverse=desc)
    return vals + nans


# ---------------- 社保/保险"新进"扫描（仅手动触发，条件不可改） ----------------

def scan_institution(cfg=None, refresh=False, price_of=None):
    """全市场社保/保险"新进"清单：估算持仓成本，只保留成本高于现价的标的

    即现价已跌破机构建仓成本（gap_pct 为负）；原“成本低于现价”那一侧不再入列。"""
    cfg = cfg or config.load_config()
    date = selldata.latest_org_hold_date()
    report = {'date': date, 'rows': [], 'n_total': 0, 'n_kept': 0}
    if not date:
        return report
    price_map = {}
    try:
        snap = pickdata.market_snapshot(refresh=refresh)
        price_map = {str(r['code']): _num(r['price']) for r in snap.to_dict('records')}
    except Exception:
        pass
    if price_of:
        price_map.update(price_of)
    rows = []
    for kind in ('社保', '保险'):
        try:
            df = selldata.get_org_hold(kind, date, refresh=refresh)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        for rec in df[df['HOLDCHA'] == '新进'].to_dict('records'):
            code = str(rec.get('SECURITY_CODE') or '')
            shares, value = _num(rec.get('TOTAL_SHARES')), _num(rec.get('HOLD_VALUE'))
            implied = round(value / shares, 3) if shares and value else None
            price = price_map.get(code) or _quote_price(code)
            rows.append({
                'code': code, 'name': rec.get('SECURITY_NAME_ABBR') or code, 'kind': kind,
                'shares': shares, 'value': value, 'hold_pct': _num(rec.get('FREESHARES_RATIO')),
                'cost_lo': None, 'cost_hi': None,
                'implied': implied, 'price': price,
                'gap_pct': round((price / implied - 1) * 100, 2) if (implied and price) else None,
                'keep': bool(implied and price and implied > price),
            })
    kept = [x for x in rows if x['keep']]
    # 跌破最浅（现价最贴近机构成本）的排在前，缺值沉底
    kept.sort(key=lambda x: (x['gap_pct'] if x['gap_pct'] is not None else -1e9), reverse=True)
    for x in kept:      # 季度区间要逐只取日K，只给入列标的算
        lo, hi = _quarter_band(x['code'], date)
        if lo and hi and x['implied']:
            band = [v for v in (lo, hi, x['implied']) if v]
            x['cost_lo'], x['cost_hi'] = round(min(band), 3), round(max(band), 3)
    report.update(rows=kept, n_total=len(rows), n_kept=len(kept))
    return report


def _quote_price(code):
    try:
        df = mkt_data.get_kline(code, (datetime.date.today() - datetime.timedelta(days=20)
                                        ).strftime('%Y-%m-%d'), refresh=False)
        return _num(df['close'].iloc[-1]) if len(df) else None
    except Exception:
        return None


def _quarter_band(code, report_date):
    """报告期季度内的日收盘 [最低, 最高] 作为持仓成本区间参考。

    本地缓存往往只有 _quote_price 拉的 20 天短线（get_kline 不会向前补历史），
    覆盖不足时按季度区间直接取数；仍拿不到就返回 (None, None)——
    宁缺勿假，绝不退化成 implied~implied 的零宽假区间。"""
    try:
        y, m = int(report_date[:4]), int(report_date[5:7])
        qstart = '%04d-%02d-01' % (y, m - 2)
        df = mkt_data.get_kline(code, qstart, refresh=False)
        df = _in_quarter(df, qstart, report_date)
        if len(df) < 20:
            fresh, _name = mkt_data.fetch_kline(code, qstart, report_date)
            df = _in_quarter(fresh, qstart, report_date)
        if len(df) >= 20:
            lo, hi = _num(df['close'].min()), _num(df['close'].max())
            if lo and hi:
                return round(lo, 3), round(hi, 3)
    except Exception:
        pass
    return None, None


def _in_quarter(df, qstart, report_date):
    if df is None or getattr(df, 'empty', True) or 'date' not in df.columns:
        return pd.DataFrame(columns=['date', 'close'])
    return df[(df['date'] >= qstart) & (df['date'] <= report_date)]


# ---------------- 结果与发送日志持久化 ----------------

def save_last(report):
    try:
        os.makedirs(PICK_DIR, exist_ok=True)
        slim = {k: report.get(k) for k in ('date', 'n_pool', 'n_basic', 'n_enriched',
                                           'n_cut', 'enrich_max',
                                           'snap_src', 'snap_note')}
        slim['rows'] = report.get('rows') or []
        slim['passed'] = [r for r in (report.get('rows') or []) if r.get('passed')]
        slim['disabled'] = report.get('disabled', False)
        # 存下这次用的是哪套因子，页面才能判断“改完参数还没重跑”
        slim['pk'] = dict(report.get('pk') or {})
        with open(LAST_PATH, 'w', encoding='utf-8') as f:
            json.dump(slim, f, ensure_ascii=False)
    except Exception:
        pass
    return report


def load_last():
    try:
        with open(LAST_PATH, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def factor_drift(rep_pk, cur_pk):
    """上次结果用的因子 vs 当前配置：返回 [{'key','label','old','new'}]，按改动的键排序

    保存因子后页面不会自动重算（重算要打几百只的财报），所以靠这个比对把
    “当前列表仍是旧参数跑出来的”显式告知用户。旧版 pick_last.json 里没 pk 时返回空，
    不拿默认值冒充“上次用的参数”。
    """
    if not rep_pk:
        return []
    out = []
    for k, cur in sorted((cur_pk or {}).items()):
        if k in DRIFT_SKIP or k not in rep_pk:
            continue
        old = rep_pk[k]
        no, nc = _num(old), _num(cur)
        if no is not None and nc is not None:
            same = abs(no - nc) < 1e-9
        else:
            same = old == cur
        if not same:
            out.append({'key': k, 'label': PK_LABEL.get(k, k), 'old': old, 'new': cur})
    return out


def save_inst_last(report):
    try:
        os.makedirs(PICK_DIR, exist_ok=True)
        with open(INST_LAST_PATH, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False)
    except Exception:
        pass
    return report


def load_inst_last():
    try:
        with open(INST_LAST_PATH, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def append_log(entry):
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except Exception:
        pass
    return entry


def read_log(n=5):
    if not os.path.exists(LOG_PATH):
        return []
    try:
        with open(LOG_PATH, encoding='utf-8') as f:
            lines = [x for x in f.read().splitlines() if x.strip()]
    except Exception:
        return []
    out = []
    for x in lines[-n:][::-1]:
        try:
            out.append(json.loads(x))
        except Exception:
            continue
    return out
