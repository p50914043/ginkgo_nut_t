# -*- coding: utf-8 -*-
"""商品监控的判定层：库存(注册仓单) + 价格 → 紧缺 / 平衡 / 过剩 标注

评分口径沿用参考页面的五因子加权（权重全部可配，见 config.CMDTY_DEFAULT）：
  仓单趋势 35% + 基差 25% + 期限结构 25% + 价格动量 15% + 特有属性 10%
每个因子先各自打 -100~100（正分指向“紧缺”，负分指向“过剩”），再按权重加权：
  总分 ≥ tight_min(默认 +20) → 紧缺；≤ loose_max(默认 -20) → 过剩；之间 → 平衡

缺数据的因子不猜、不补 0，而是记 status='na'（未核验），并把权重在已核验因子
上归一化重排——与本项目 tips/stockpick 的缺数据口径一致。所以：
  - 原油这类不在东财仓单表里的品种，只有价格动量可核验，结论会明显偏“平衡”，
    页面上会把未核验因子中列出来；
  - 基差要现货价，行情接口拿不到（生意社有反爬），在配置里手填现货价即计入；
  - 生猪的特有属性 = 能繁母猪存栏，默认自动取数（农业农村部季度末监测表，
    连正常保有量一并取到），拉不到时回退手填；
  - 电力没有场内期货，配了 index（指数/ETF 代码）的品种走腾讯日K：仓单与
    期限结构按“非期货品种”记未核验，价格走势由动量因子承担；特有属性可用
    安徽电价（长协/市场化交易均价，公告解析 + 月度手填），电价高于基准→正分。

数据走 core/cmdtydata.py（行情）与 core/proddata.py（产业指标/电价）；
测试可注入 loaders 桩，不触网。
"""
import datetime
import json
import os

import pandas as pd

from . import cmdtydata
from . import proddata

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CMDTY_DIR = os.path.join(BASE_DIR, 'data')
LAST_PATH = os.path.join(CMDTY_DIR, 'cmdty_last.json')
LOG_PATH = os.path.join(CMDTY_DIR, 'cmdty_log.jsonl')

GRADE_TIGHT = '紧缺'
GRADE_BAL = '平衡'
GRADE_LOOSE = '过剩'
GRADE_NA = '未核验'

FACTORS = ('warrant', 'basis', 'term', 'momentum', 'own')
FACTOR_NAME = {'warrant': '仓单趋势', 'basis': '基差', 'term': '期限结构',
               'momentum': '价格动量', 'own': '特有属性'}
TREND_WORDS = ((-1e9, -15, '大幅去库'), (-15, -5, '去库'), (-5, 0, '小幅去库'),
               (0, 5, '小幅累库'), (5, 15, '累库'), (15, 1e9, '大幅累库'))


def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _ck(key, score, detail, weight):
    """组一个因子项：score 为 None 即未核验（不补 0，不参与加权）"""
    return {'key': key, 'name': FACTOR_NAME.get(key, key), 'weight': weight,
            'score': None if score is None else round(score, 1),
            'status': 'ok' if score is not None else 'na',
            'detail': detail or ('未核验' if score is None else '')}


def _ramp(v, full, invert=False):
    """线性映射到 -100~100：|v| ≥ full 打满，符号按 invert 决定方向"""
    v = _num(v)
    full = abs(_num(full) or 0)
    if v is None or full <= 0:
        return None
    s = max(-100.0, min(100.0, v / full * 100.0))
    return -s if invert else s


def _trend_word(chg_pct):
    for lo, hi, word in TREND_WORDS:
        if lo < chg_pct <= hi or (lo == -1e9 and chg_pct <= hi):
            return word
    return ''


def _pct(a, b):
    """a 相对 b 的变化 %（b 为基准）"""
    a, b = _num(a), _num(b)
    if a is None or b is None or b == 0:
        return None
    return (a / b - 1) * 100.0


def _chg_pct(series, days):
    """最近 N 期的变化 %（数据不足 N+1 期返回 None，不拿可用长度凑）"""
    days = int(days or 0)
    if days <= 0 or len(series) <= days:
        return None
    return _pct(series[-1], series[-1 - days])


def _pctile(series, value):
    """value 在 series 里的分位（%）；样本少于 20 期不判分位"""
    s = [v for v in (series or []) if v is not None]
    if len(s) < 20 or value is None:
        return None
    return sum(1 for v in s if v <= value) * 100.0 / len(s)


# ---------------- 行情汇总：把一只品种的原始终端数据压成指标 ----------------

def build_item(variety, frames, cd):
    """variety 配置 + frames 取数结果 → 指标字典（frames 里缺的就是 None）"""
    sym = str(variety.get('symbol') or variety.get('code') or '').strip().upper()
    it = {'symbol': sym, 'code': str(variety.get('code') or variety.get('symbol') or '').strip(),
          'name': variety.get('name') or sym,
          'unit': variety.get('unit') or '吨',
          'spot_price': _num(variety.get('spot_price')),
          'spot_date': str(variety.get('spot_date') or '').strip(),
          'own_kind': str(variety.get('own_kind') or '').strip(),
          'own_unit': str(variety.get('own_unit') or '').strip(),
          'own_value': _num(variety.get('own_value')),
          'own_target': _num(variety.get('own_target')),
          'own_date': str(variety.get('own_date') or '').strip(),
          'own_dir': -1.0 if (_num(variety.get('own_dir')) or 1) < 0 else 1.0,
          'own_dir_given': _num(variety.get('own_dir')) is not None,
          'own_auto': bool(variety.get('own_auto')),
          'index': str(variety.get('index') or '').strip().lower(),
          'warrant_ok': bool(variety.get('warrant', True))
          and not str(variety.get('index') or '').strip()}
    days = int(cd.get('mom_days') or 20)
    kdf = frames.get('kline')
    if isinstance(kdf, pd.DataFrame) and not kdf.empty:
        closes = [float(x) for x in kdf['close'].tolist()]
        it['kline_date'] = str(kdf['date'].iloc[-1])
        it['close'] = closes[-1]
        it['chg_days_pct'] = _chg_pct(closes, days)
        if it['chg_days_pct'] is not None:
            it['chg_days_pct'] = round(it['chg_days_pct'], 2)
        ma_n = closes[-days:] if len(closes) >= days else None
        it['ma'] = round(sum(ma_n) / len(ma_n), 3) if ma_n else None
        it['above_ma'] = (it['close'] > it['ma']) if (it['ma'] and it['close']) else None
        it['prev_close'] = closes[-2] if len(closes) > 1 else None
    q = frames.get('quote') or {}
    if q.get('price'):
        it['price'] = q['price']
        it['price_date'] = q.get('date') or ''
        base = _num(q.get('pre_settle')) or _num(q.get('pre_close')) \
            or _num(q.get('open'))
        it['day_chg_pct'] = _pct(q['price'], base) if base else None
    else:
        it['price'] = it.get('close')
        it['price_date'] = it.get('kline_date') or ''
        it['day_chg_pct'] = _pct(it.get('close'), it.get('prev_close')) \
            if it.get('prev_close') else None
    if it.get('day_chg_pct') is not None:
        it['day_chg_pct'] = round(it['day_chg_pct'], 2)
    wdf = frames.get('warrant')
    if it['warrant_ok'] and isinstance(wdf, pd.DataFrame) and not wdf.empty:
        ws = [float(x) for x in wdf['warrant'].tolist()]
        it['warrant'] = ws[-1]
        it['warrant_date'] = str(wdf['date'].iloc[-1])
        it['warrant_chg'] = _num(wdf['chg'].iloc[-1])
        it['warrant_days_pct'] = _chg_pct(ws, int(cd.get('warrant_days') or 20))
        if it['warrant_days_pct'] is not None:
            it['warrant_days_pct'] = round(it['warrant_days_pct'], 2)
        it['warrant_pctile'] = _pctile(ws, ws[-1])
        if it['warrant_pctile'] is not None:
            it['warrant_pctile'] = round(it['warrant_pctile'], 1)
        it['warrant_bars'] = len(ws)
    term = frames.get('term') or {}
    it.update({'near': term.get('near'), 'near_code': term.get('near_code'),
               'far': term.get('far'), 'far_code': term.get('far_code'),
               'spread_pct': term.get('spread_pct')})
    it['series'] = frames.get('series') or {}
    _apply_auto(it, frames)
    return it


def _apply_auto(it, frames):
    """把自动取到的产业指标/电价点写进特有属性（手填值只在不冲突时保留）

    能繁母猪：农业农村部季度末表，存栏与正常保有量一起拿到（目标也是自动的）；
    安徽电价：公告解析 + 月度手填的点，取最新点作为特有属性，并给页面留一条
    电价序列（price_series）。两边都没取到就保持原样（特有属性记未核验）。"""
    hog = frames.get('hog')
    if hog and _num(hog.get('value')):
        it['own_kind'] = it['own_kind'] or hog.get('kind') or '能繁母猪存栏'
        it['own_unit'] = it['own_unit'] or hog.get('unit') or '万头'
        it['own_value'] = _num(hog['value'])
        it['own_target'] = _num(hog.get('target')) or it['own_target']
        it['own_date'] = str(hog.get('date') or '') or it['own_date']
        it['own_band'] = hog.get('band')
        it['own_note'] = hog.get('label') or ''
        it['own_src'] = hog.get('scheme') or '农业农村部'
        it['own_auto_ok'] = True
        if hog.get('stale'):
            it['own_src'] += '（上次取数缓存）'
    px = frames.get('price') or {}
    points = px.get('points') or []
    if points:
        series = px.get('series') or proddata.pick_series(points)
        vals = [v for v in (series.get('values') or []) if v is not None]
        if vals:
            lp = {'date': series['dates'][-1], 'value': vals[-1],
                  'kind': series.get('kind')}
        else:
            lp = proddata.latest_point(points) or {}
        it['own_kind'] = it['own_kind'] or '安徽电价'
        it['own_unit'] = it['own_unit'] or '元/千瓦时'
        if not it.get('own_dir_given'):
            it['own_dir'] = -1.0            # 电价是价格：高于基准算紧缺
        it['own_value'] = _num(lp.get('value')) or it['own_value']
        it['own_date'] = str(lp.get('date') or '') or it['own_date']
        it['own_note'] = series.get('kind') or ''
        it['own_src'] = '公告解析' if px.get('n_fetch') else '月度手填'
        it['own_auto_ok'] = True
        it['price_points'] = points
        it['price_series'] = series
        it['price_kinds'] = sorted({str(p.get('kind') or '') for p in points})
    return it


# ---------------- 五个因子：各自打 -100~100（正=紧缺） ----------------

def warrant_factor(it, cd):
    """仓单趋势：N 日变化率(70%) + 当前值在自身历史的分位(30%)，去库→正分"""
    wt = _num(cd.get('w_warrant')) or 0
    w = _num(it.get('warrant'))
    if w is None:
        if it.get('index'):
            note = '仓单不适用（非期货品种，价格取自 %s）' % it['index']
            return _ck('warrant', None, '%s；仓单只对应期货交割库，不计入' % note, wt)
        note = '该品种无注册仓单数据' if it.get('warrant_ok') else '仓单不适用（品种不在表内）'
        return _ck('warrant', None, '%s；仓单按 0 手理解会误判，故不计入' % note, wt)
    days = int(cd.get('warrant_days') or 20)
    chg, pct = it.get('warrant_days_pct'), it.get('warrant_pctile')
    parts, wts = [], []
    if chg is not None:
        parts.append(_ramp(chg, cd.get('warrant_full_pct'), invert=True))
        wts.append(0.7)
    if pct is not None:
        parts.append(_ramp(50.0 - pct, 50.0))
        wts.append(0.3)
    score = None
    if parts:
        score = sum(p * x for p, x in zip(parts, wts)) / sum(wts)
    bits = ['仓单%.0f%s，当日%+.0f' % (
        w, ('(%s)' % it['unit']) if it.get('unit') else '',
        _num(it.get('warrant_chg')) or 0)]
    if chg is not None:
        bits.append('%d日%+.0f%%(%s)' % (days, chg, _trend_word(chg)))
    else:
        bits.append('仓单史仅%d日，不足%d日不判趋势' % (
            int(it.get('warrant_bars') or 0), days))
    if pct is not None:
        bits.append('处%d日%d分位' % (int(it.get('warrant_bars') or 0), pct))
    else:
        bits.append('分位样本不足，未判')
    return _ck('warrant', score, '；'.join(bits), wt)


def basis_factor(it, cd):
    """基差：现货价（配置手填）− 期货价，现货升水→正分"""
    wt = _num(cd.get('w_basis')) or 0
    spot, price = _num(it.get('spot_price')), _num(it.get('price'))
    if not spot or not price:
        return _ck('basis', None, '未核验：无现货价接口（生意社反爬），'
                                  '在品种配置里手填现货价即计入', wt)
    basis = spot - price
    rate = basis / price * 100.0
    word = '现货升水' if basis > 0 else ('现货贴水' if basis < 0 else '平水')
    detail = '基差%+.0f(%s，%+.2f%%)' % (basis, word, rate)
    if it.get('spot_date'):
        detail += '·现货日期 %s' % it['spot_date']
    return _ck('basis', _ramp(rate, cd.get('basis_full_pct')), detail, wt)


def term_factor(it, cd):
    """期限结构：主力合约 vs 远月合约价差，backwardation(近月升水)→正分"""
    wt = _num(cd.get('w_term')) or 0
    spread = _num(it.get('spread_pct'))
    if spread is None:
        if it.get('index'):
            return _ck('term', None, '未核验：非期货品种（价格取自 %s），'
                                     '没有逐合约期限结构' % it['index'], wt)
        return _ck('term', None, '未核验：拿不到两个以上合约的报价'
                                 '（INE 原油等不在东财合约表内）', wt)
    if spread > 0.05:
        word = 'backwardation(近月升水)'
    elif spread < -0.05:
        word = 'contango(近月贴水)'
    else:
        word = '近平价'
    detail = '期限结构%s(%s %s vs %s %s，差%+.1f%%)' % (
        word, it.get('near_code') or '-', ('%.0f' % it['near']) if it.get('near') else '-',
        it.get('far_code') or '-', ('%.0f' % it['far']) if it.get('far') else '-',
        spread)
    return _ck('term', _ramp(spread, cd.get('term_full_pct')), detail, wt)


def momentum_factor(it, cd):
    """价格动量：N 日涨跌(80%) + 均线上下方(20%)，上涨→正分（紧缺侧）"""
    wt = _num(cd.get('w_mom')) or 0
    days = int(cd.get('mom_days') or 20)
    chg, above = it.get('chg_days_pct'), it.get('above_ma')
    main = _ramp(chg, cd.get('mom_full_pct')) if chg is not None else None
    pos = (100.0 if above else -100.0) if above is not None else None
    if main is None and pos is None:
        return _ck('momentum', None, '未核验：无连续合约日K', wt)
    if main is None:
        score, note = pos, 'N日涨跌数据不足'
    elif pos is None:
        score, note = main, '均线数据不足'
    else:
        score, note = 0.8 * main + 0.2 * pos, None
    detail = '%d日涨跌%s(MA%d%s)' % (
        days, ('%+.1f%%' % chg) if chg is not None else '-',
        days, '上方' if above else ('下方' if above is not None else '未判'))
    if note:
        detail += '·%s' % note
    return _ck('momentum', score, detail, wt)


def _hog_band(ratio, band=None):
    """能繁母猪存栏占正常保有量的分带：优先用脚注里的调控区间（2026 修订版 92%~103%）"""
    if band and len(band) == 2 and _num(band[0]) and _num(band[1]):
        lo, hi = _num(band[0]), _num(band[1])
        if lo <= ratio <= hi:
            return '绿色区间(%.0f%%~%.0f%%)' % (lo, hi)
        if ratio < lo:
            return '低于调控区间下限(%.0f%%)' % lo
        return '高于调控区间上限(%.0f%%)' % hi
    if ratio < 90:
        return '红色预警区(<90%)'
    if ratio < 95:
        return '黄色区域(90~95%)'
    if ratio <= 105:
        return '绿色区域(95~105%)'
    if ratio <= 110:
        return '黄色区域(105~110%)'
    return '红色预警区(>110%)'


def _own_val(v):
    """特有属性数值展示精度：电价这类小数价格留 3~5 位，存栏量取整"""
    v = _num(v) or 0.0
    return ('%.3f' % v).rstrip('0').rstrip('.') if abs(v) < 10 else '%.0f' % v


def own_factor(it, cd):
    """特有属性：生猪用能繁母猪存栏（低于目标→紧缺），电力用安徽电价

    own_dir>0 是量（存栏少=紧缺），own_dir<0 是价格（电价高=紧缺）。"""
    wt = _num(cd.get('w_own')) or 0
    kind = (it.get('own_kind') or '').strip()
    val, target = _num(it.get('own_value')), _num(it.get('own_target'))
    if not kind or not val or not target:
        return _ck('own', None,
                   '未核验：没有产业指标（生猪可勾自动取数，电力可填电价点/公告链接）', wt)
    ratio = val / target * 100.0
    ramp = _ramp(ratio - 100.0, cd.get('own_full_pct')) or 0.0
    price = _num(it.get('own_dir')) is not None and _num(it.get('own_dir')) < 0
    unit = it.get('own_unit') or ''
    detail = '%s %s%s' % (kind, _own_val(val), unit)
    if it.get('own_note'):
        detail += '（%s）' % it['own_note']
    if price:
        score = ramp
        word = '高于基准→偏紧' if ratio >= 100 else '低于基准→偏松'
        detail += '，为长协基准 %s%s 的 %.1f%%（%s）' % (
            _own_val(target), unit, ratio, word)
    else:
        score = -ramp
        detail += '，为正常保有量 %s%s 的 %.1f%%（%s）' % (
            _own_val(target), unit, ratio, _hog_band(ratio, it.get('own_band')))
    if it.get('own_date'):
        detail += '·数据期 %s' % it['own_date']
    if it.get('own_src'):
        detail += '·%s' % it['own_src']
    return _ck('own', score, detail, wt)


FACTOR_FUNCS = {'warrant': warrant_factor, 'basis': basis_factor,
                'term': term_factor, 'momentum': momentum_factor,
                'own': own_factor}


def score_item(it, cd):
    """加权总分 + 分级；未核验因子不补 0，权重在可核验因子间归一化"""
    fs = [FACTOR_FUNCS[k](it, cd) for k in FACTORS]
    avail = [f for f in fs if f['status'] == 'ok']
    tot_w = sum(_num(f['weight']) or 0 for f in avail)
    for f in fs:
        f['weight_eff'] = (round((_num(f['weight']) or 0) / tot_w * 100.0, 1)
                           if (tot_w and f in avail) else 0.0)
    it['factors'] = fs
    it['n_na'] = len(fs) - len(avail)
    if not avail:
        it['score'], it['grade'] = None, GRADE_NA
        return it
    score = sum(f['score'] * (_num(f['weight']) or 0) for f in avail) / tot_w
    it['score'] = round(score, 1)
    tight = _num(cd.get('tight_min'))
    loose = _num(cd.get('loose_max'))
    if tight is not None and score >= tight:
        it['grade'] = GRADE_TIGHT
    elif loose is not None and score <= loose:
        it['grade'] = GRADE_LOOSE
    else:
        it['grade'] = GRADE_BAL
    return it


# ---------------- 取数编排（可注入 data 桩，测试不触网） ----------------

SERIES_BARS = 250            # 页面双轴图最多画多少个交易日


def _series(kdf, wdf, bars=SERIES_BARS):
    """压成画图用的紧凑序列：价格按日K日期，仓单带自己的日期（页面阶梯连线）"""
    out = {'dates': [], 'price': [], 'warrant_dates': [], 'warrant': []}
    if isinstance(kdf, pd.DataFrame) and not kdf.empty:
        tail = kdf.tail(bars)
        out['dates'] = [str(x) for x in tail['date'].tolist()]
        out['price'] = [_num(x) for x in tail['close'].tolist()]
    if isinstance(wdf, pd.DataFrame) and not wdf.empty:
        tail = wdf.tail(bars)
        out['warrant_dates'] = [str(x) for x in tail['date'].tolist()]
        out['warrant'] = [_num(x) for x in tail['warrant'].tolist()]
    return out


def _term(data, code, refresh):
    """主力合约 vs 最远月合约的价差 %（正=近月升水 backwardation）"""
    cs = data.contracts(code, refresh=refresh) or []
    near = None
    for c in cs:
        if c.get('main'):
            near = c
            break
    if near is None and cs:
        near = cs[0]
    far = cs[-1] if len(cs) > 1 else None
    if not near or not far or near['code'] == far['code']:
        return {}
    qmap = data.quotes([near['code'], far['code']]) or {}
    # 新浪只认大写（东财给的是 lc2701），所以按大写取、保留原写法展示
    nq = qmap.get(str(near['code']).upper())
    fq = qmap.get(str(far['code']).upper())
    if not nq or not fq or not fq.get('price'):
        return {}
    return {'near': nq['price'], 'near_code': near['code'],
            'far': fq['price'], 'far_code': far['code'],
            'spread_pct': round((nq['price'] / fq['price'] - 1.0) * 100.0, 3)}


def _attach_auto(variety, frames, notes, refresh, prod):
    """特有属性的自动取数：能繁母猪存栏（季度末）/ 安徽电价（公告解析 + 月度手填）

    拉不到只记 note，手填值继续生效——自动是加法，不是替代。"""
    if variety.get('own_auto'):
        try:
            hog = prod.moa_breeding_sow(refresh=refresh)
        except Exception as e:  # noqa
            hog = None
            notes.append('能繁母猪：%s' % str(e)[:70])
        if hog and _num(hog.get('value')):
            frames['hog'] = hog
    urls = [str(u).strip() for u in (variety.get('price_pages') or [])
            if str(u).strip()]
    raw = variety.get('price_points')
    manual = (prod.parse_manual_points(raw) if isinstance(raw, str)
              else prod.merge_points(raw or []))
    if not urls and not manual:
        return
    fetched, errs = [], []
    if urls:
        try:
            fetched = prod.fetch_price_pages(urls, refresh=refresh) or []
        except Exception as e:  # noqa
            errs.append(str(e)[:70])
        if not fetched:
            errs.append('公告里没有解析出电价点')
    points = prod.merge_points(list(manual) + list(fetched))   # 手填覆盖同口径解析值
    frames['price'] = {'points': points, 'series': prod.pick_series(points),
                       'n_fetch': len(fetched), 'errors': errs}
    if errs:
        notes.append('电价：%s' % ('；'.join(errs))[:90])


def load_frames(variety, refresh=False, data=None, prod=None):
    """取一只品种的日K/仓单/合约报价/实时价 + 自动产业指标；单项失败只记 note，不整体崩

    配了 index（指数/ETF 代码）的非期货品种只取腾讯日K：没有仓单、
    逐合约与实时报价可取，对应因子在打分时记未核验。"""
    data = data or cmdtydata
    prod = prod or proddata
    code = str(variety.get('code') or variety.get('symbol') or '').strip()
    sym = data.sina_symbol(code)
    frames, notes = {}, []
    idx = str(variety.get('index') or '').strip()
    if idx:
        try:
            frames['kline'] = data.index_kline_frame(idx, refresh=refresh)
        except Exception as e:  # noqa
            notes.append('指数日K：%s' % str(e)[:70])
        frames['series'] = _series(frames.get('kline'), None)
        _attach_auto(variety, frames, notes, refresh, prod)
        frames['notes'] = notes
        return frames
    try:
        frames['kline'] = data.kline_frame(sym, refresh=refresh)
    except Exception as e:  # noqa
        notes.append('日K：%s' % str(e)[:70])
    if variety.get('warrant', True):
        try:
            frames['warrant'] = data.warrant_frame(code, refresh=refresh)
        except Exception as e:  # noqa
            notes.append('仓单：%s' % str(e)[:70])
    try:
        frames['term'] = _term(data, code, refresh)
    except Exception as e:  # noqa
        notes.append('合约：%s' % str(e)[:70])
    try:
        qmap = data.quotes([sym]) or {}
        frames['quote'] = qmap.get(sym) or {}
    except Exception as e:  # noqa
        notes.append('实时价：%s' % str(e)[:40])
    frames['series'] = _series(frames.get('kline'), frames.get('warrant'))
    _attach_auto(variety, frames, notes, refresh, prod)
    frames['notes'] = notes
    return frames


def grade_counts(items):
    c = {GRADE_TIGHT: 0, GRADE_BAL: 0, GRADE_LOOSE: 0, GRADE_NA: 0}
    for x in items or []:
        if x.get('grade') in c:
            c[x['grade']] += 1
    return c


def latest_date(items):
    """报告数据日：取各品种「仓单日 / 行情日」里最新的那个"""
    ds = []
    for x in items or []:
        for k in ('warrant_date', 'price_date', 'kline_date'):
            if x.get(k):
                ds.append(str(x[k]))
    return max(ds) if ds else datetime.date.today().strftime('%Y-%m-%d')


def scan_cmdty(cfg=None, refresh=False, data=None, prod=None):
    """按配置里的品种清单逐只取数→打分→分级，返回报告（不落盘）"""
    from . import config
    cfg = cfg or config.load_config()
    cd = dict(cfg.get('cmdty') or {})
    started = datetime.datetime.now()
    items, errors = [], []
    for v in (cd.get('varieties') or []):
        if not str(v.get('code') or v.get('symbol') or '').strip():
            continue
        frames = load_frames(v, refresh=refresh, data=data, prod=prod)
        it = build_item(v, frames, cd)
        it['notes'] = frames.get('notes') or []
        score_item(it, cd)
        if it['notes']:
            errors.append({'symbol': it['symbol'], 'name': it['name'],
                           'error': '；'.join(it['notes'])})
        items.append(it)
    cnt = grade_counts(items)
    return {
        'date': latest_date(items),
        'generated': started.strftime('%Y-%m-%d %H:%M:%S'),
        'items': items,
        'n_items': len(items),
        'n_tight': cnt[GRADE_TIGHT], 'n_bal': cnt[GRADE_BAL],
        'n_loose': cnt[GRADE_LOOSE], 'n_na': cnt[GRADE_NA],
        'disabled': not cd.get('enabled', True),
        'weights': {'warrant': cd.get('w_warrant'), 'basis': cd.get('w_basis'),
                    'term': cd.get('w_term'), 'momentum': cd.get('w_mom'),
                    'own': cd.get('w_own')},
        'thresholds': {'tight': cd.get('tight_min'), 'loose': cd.get('loose_max')},
        'errors': errors,
    }


def changed_grades(prev, items):
    """与上次报告对比状态变化：[{'symbol','name','from','to'}]（自动推送去重用）"""
    old = {}
    for x in ((prev or {}).get('items') or []):
        if x.get('symbol'):
            old[x['symbol']] = x.get('grade')
    out = []
    for x in items or []:
        p = old.get(x.get('symbol'))
        if p and p != x.get('grade'):
            out.append({'symbol': x['symbol'], 'name': x.get('name') or x['symbol'],
                        'from': p, 'to': x.get('grade')})
    return out


# ---------------- 结果与发送日志持久化 ----------------

def save_last(report):
    try:
        os.makedirs(CMDTY_DIR, exist_ok=True)
        with open(LAST_PATH, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False)
    except Exception:
        pass
    return report


def load_last():
    try:
        with open(LAST_PATH, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def append_log(entry):
    try:
        os.makedirs(CMDTY_DIR, exist_ok=True)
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
