# -*- coding: utf-8 -*-
"""商品监控的数据层：注册仓单 + 期货日K + 逐合约报价

只用本轮实测可达的接口（东财 push2 / push2his 集群被网络侧
选择性拦截，这里不依赖它们）：
  - 注册仓单：datacenter-web 报表 RPT_FUTU_STOCKDATA，
    filter=(SECURITY_CODE="CU")，字段 ON_WARRANT_NUM（仓单量）+
    ADDCHANGE（较前一日增减）+ UNIT，日更。品种码沿用东财写法
    （大写 CU/AL/RB/LH/JM/FG，小写 lc 等）；INE 原油 SC 不在这张表
    里 → 无仓单。
  - 品种与合约清单：报表 RPT_FUTU_POSITIONCODE，
    filter=(IS_MAINCODE="1") 取 73 个品种；
    filter=(TRADE_CODE="CU") 取该品种在交易合约（含 DELIVERY_MONTH
    与主力标记），期限结构靠它挑主力合约与远月合约。
  - 日K：新浪 InnerFuturesNewService.getDailyKLine?symbol=CU0
    （连续合约，全历史），字段 d/o/h/l/c/v/p/s，p=持仓量、s=结算价。
  - 逐合约报价：hq.sinajs.cn/list=nf_CU2611（GBK，必须带
    finance.sina.com.cn 的 Referer）。
  - 非期货品种（如电力：没有场内期货合约）：腾讯
    web.ifzq.gtimg.cn 指数/ETF 日K（东财 push2his 被拦截时的同源
    兜底通道），只供价格走势，仓单/期限结构天然不适用。

缓存目录 data/cmdty/：每品种一份 CSV/JSON + 同名 .stamp（当日命中
就不再请求），与 selldata 的口径一致。本模块只取数与校验，不判定；
打分与分级在 core/cmdty.py。
"""
import datetime
import json
import os
import re
import time
import urllib.parse
import urllib.request

import pandas as pd

from . import selldata

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CMDTY_DIR = os.path.join(BASE_DIR, 'data', 'cmdty')

DC_POSICODE = 'RPT_FUTU_POSITIONCODE'
DC_WARRANT = 'RPT_FUTU_STOCKDATA'
WARRANT_PAGES = 3              # 500 行/页，够 6 年日更
WARRANT_PAGE_SIZE = 500
KLINE_MAX_ROWS = 1200          # 只留最近 N 个交易日
SINA_KLINE_URL = (
    'https://stock2.finance.sina.com.cn/futures/api/jsonp.php'
    '/var%20t_{sym}=/InnerFuturesNewService.getDailyKLine?symbol={sym}'
)
SINA_HQ_URL = 'https://hq.sinajs.cn/list={list}'
SINA_REFERER = 'https://finance.sina.com.cn/'
IDX_KLINE_URL = ('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get'
                 '?param={sym},day,,,{rows},qfq')
# 新浪期货实时串的下标（与 akshare futures_zh_spot 的 CF 口径一致）
Q_NAME, Q_TIME, Q_OPEN, Q_HIGH, Q_LOW, Q_PRECLOSE = 0, 1, 2, 3, 4, 5
Q_CURRENT, Q_AVG, Q_PRESETTLE, Q_HOLD, Q_VOLUME = 8, 9, 10, 13, 14
Q_DATE = 17


def _today():
    return datetime.date.today().strftime('%Y-%m-%d')


def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def sina_symbol(code):
    """东财品种码 → 新浪连续合约代码：统一大写并补尾 0（lc→LC0）"""
    c = str(code or '').strip().upper()
    return (c + '0') if c else ''


def norm_index_symbol(spec):
    """指数/ETF 写法归一：'sh561560'/'561560'/'399976'/'000300' → sh/sz 前缀 6 位

    中证系列指数（000xxx）在沪市行情源；深市/国证（399xxx）与 ETF（159xxx）
    在深市；5/6/9 开头归沪市。已带前缀的原样保留。"""
    s = str(spec or '').strip().lower().replace('.ss', '.sh')
    if re.fullmatch(r'[01]\.\d{6}', s):          # 东财 secid 写法：1.000300 / 0.399976
        return ('sh' if s[0] == '1' else 'sz') + s[2:]
    s = s.replace('.', '')
    if re.fullmatch(r'(sh|sz)\d{6}', s):
        return s
    num = ''.join(c for c in s if c.isdigit())
    if len(num) != 6:
        raise ValueError('无法识别的指数/ETF代码: %s' % spec)
    if num.startswith('399') or num[0] in ('1', '2', '3'):
        return 'sz' + num
    return 'sh' + num


def index_kline_frame(spec, refresh=False, max_rows=KLINE_MAX_ROWS):
    """指数/ETF 日K DataFrame(date,open,high,low,close,volume,position,settle)

    腾讯前复权日线（与 selldata 的指数兜底同源）；列名与期货日K对齐，
    position/settle 留空。电力这类非期货品种走这里，只有价格序列。
    """
    sym = norm_index_symbol(spec)
    name = 'IDX_%s_kline' % sym.upper()
    if _hit(name, refresh):
        try:
            df = pd.read_csv(_path(name + '.csv'), dtype={'date': str})
            if not df.empty:
                return df
        except Exception:
            pass
    url = IDX_KLINE_URL.format(sym=sym, rows=max_rows)
    txt = _http_text(url, 'https://gu.qq.com/')
    try:
        obj = ((json.loads(txt).get('data') or {}).get(sym)) or {}
    except Exception:
        raise RuntimeError('腾讯日K返回无法解析（%s）' % sym)
    days = obj.get('day') or obj.get('qfqday') or []
    recs = []
    for r in days:
        d = str(r[0])[:10]
        o, c, h, l = _num(r[1]), _num(r[2]), _num(r[3]), _num(r[4])
        if not d or c is None:
            continue
        recs.append({'date': d, 'open': o, 'high': h, 'low': l, 'close': c,
                     'volume': _num(r[5]) if len(r) > 5 else None,
                     'position': None, 'settle': None})
    df = pd.DataFrame(recs)
    if df.empty:
        raise RuntimeError('腾讯日K无数据（%s）' % sym)
    df = df.sort_values('date').tail(max_rows).reset_index(drop=True)
    try:
        os.makedirs(CMDTY_DIR, exist_ok=True)
        df.to_csv(_path(name + '.csv'), index=False)
        _touch(name)
    except Exception:
        pass
    return df


def _path(name):
    return os.path.join(CMDTY_DIR, name)


def _stamp(name):
    try:
        with open(_path(name + '.stamp'), encoding='utf-8') as f:
            return f.read().strip()
    except Exception:
        return ''


def _hit(name, refresh):
    """当日缓存是否可直接使用"""
    return ((not refresh) and _stamp(name) == _today()
            and os.path.exists(_path(name)))


def _touch(name):
    try:
        os.makedirs(CMDTY_DIR, exist_ok=True)
        with open(_path(name + '.stamp'), 'w', encoding='utf-8') as f:
            f.write(_today())
    except Exception:
        pass


def _dump_json(name, data):
    try:
        os.makedirs(CMDTY_DIR, exist_ok=True)
        with open(_path(name + '.json'), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        _touch(name)
    except Exception:
        pass


def _load_json(name, refresh):
    if not _hit(name, refresh):
        return None
    try:
        with open(_path(name + '.json'), encoding='utf-8') as f:
            return json.load(f) or None
    except Exception:
        return None


def _dc_rows(report, columns, flt, sort_columns=None, sort_types=None,
             page_size=WARRANT_PAGE_SIZE, max_pages=1):
    """东财数据中心分页取数；任一页失败即抛错（调用方按品种记未核验）"""
    rows, page = [], 1
    while page <= max_pages:
        params = {'reportName': report, 'columns': columns, 'filter': flt,
                  'pagesize': page_size, 'pageNumber': page,
                  'source': 'WEB', 'client': 'WEB'}
        if sort_columns:
            params['sortColumns'] = sort_columns
            params['sortTypes'] = sort_types or '-1'
        d = selldata._dc_get(params)
        res = (d or {}).get('result') or {}
        chunk = res.get('data') or []
        rows.extend(chunk)
        if len(chunk) < page_size or page >= int(res.get('pages') or 1):
            break
        page += 1
    return rows


# ---------------- 品种与合约清单 ----------------

def varieties(refresh=False):
    """东财期货品种清单 [{'symbol','name'}]（IS_MAINCODE=1 那批）；失败 []"""
    name = 'varieties'
    cached = _load_json(name, refresh)
    if cached:
        return cached
    try:
        rows = _dc_rows(DC_POSICODE, 'TRADE_MARKET_CODE,TRADE_CODE,TRADE_TYPE',
                        '(IS_MAINCODE="1")', page_size=200)
    except Exception:
        return []
    out = [{'symbol': str(r.get('TRADE_CODE') or '').strip(),
            'name': str(r.get('TRADE_TYPE') or '').strip()} for r in rows]
    out = [x for x in out if x['symbol']]
    out.sort(key=lambda x: x['symbol'].lower())
    if out:
        _dump_json(name, out)
    return out


def contracts(symbol, refresh=False):
    """该品种在交易合约 [{'code','month','main'}]，按交割月升序；无数据 []"""
    sym = str(symbol or '').strip()
    if not sym:
        return []
    name = 'contracts_%s' % sym
    cached = _load_json(name, refresh)
    if cached is not None:
        return cached
    try:
        rows = _dc_rows(DC_POSICODE,
                        'SECURITY_CODE,DELIVERY_MONTH,IS_MAINCODE',
                        '(TRADE_CODE="%s")' % sym,
                        sort_columns='DELIVERY_MONTH', sort_types='1',
                        page_size=100)
    except Exception:
        return []
    out = []
    for r in rows:
        code = str(r.get('SECURITY_CODE') or '').strip()
        if not code:
            continue
        out.append({'code': code,
                    'month': _num(r.get('DELIVERY_MONTH')),
                    'main': str(r.get('IS_MAINCODE') or '') == '1'})
    _dump_json(name, out)
    return out


# ---------------- 注册仓单 ----------------

def warrant_frame(symbol, refresh=False):
    """注册仓单日序列 DataFrame(date, warrant, chg)，日期升序；当日缓存

    symbol 用东财品种码原样（大小写敏感：CU / lc）。原油 SC 这类不在
    表内的品种返回空表——空表不等于 0，调用方要按「无仓单」处理。
    """
    empty = pd.DataFrame(columns=['date', 'warrant', 'chg'])
    sym = str(symbol or '').strip()
    if not sym:
        return empty
    name = '%s_warrant' % sym
    if _hit(name, refresh):
        try:
            df = pd.read_csv(_path(name + '.csv'), dtype={'date': str})
            if not df.empty:
                return df
        except Exception:
            pass
    rows = _dc_rows(DC_WARRANT,
                    'SECURITY_CODE,TRADE_DATE,ON_WARRANT_NUM,ADDCHANGE',
                    '(SECURITY_CODE="%s")' % sym,
                    sort_columns='TRADE_DATE', sort_types='-1',
                    max_pages=WARRANT_PAGES)
    recs = []
    for r in rows:
        d = str(r.get('TRADE_DATE') or '')[:10]
        w = _num(r.get('ON_WARRANT_NUM'))
        if not d or w is None:
            continue
        recs.append({'date': d, 'warrant': w, 'chg': _num(r.get('ADDCHANGE'))})
    df = pd.DataFrame(recs)
    if df.empty:
        return empty
    df = df.sort_values('date').reset_index(drop=True)
    try:
        os.makedirs(CMDTY_DIR, exist_ok=True)
        df.to_csv(_path(name + '.csv'), index=False)
        _touch(name)
    except Exception:
        pass
    return df


# ---------------- 日K（连续合约） ----------------

def _http_text(url, referer, encoding='utf-8', timeout=20, retries=2):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36',
                'Referer': referer,
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode(encoding, 'ignore')
        except Exception as e:  # noqa
            last = e
            time.sleep(0.5 + i * 0.5)
    raise RuntimeError('请求失败 %s: %s' % (url.split('?')[0], last))


def kline_frame(symbol_code, refresh=False, max_rows=KLINE_MAX_ROWS):
    """新浪连续合约日K DataFrame(date,open,high,low,close,volume,position,settle)

    symbol_code 传新浪写法（CU0/LH0/SC0）；只保留最近 max_rows 个交易日，
    够算 N 日涨跌与 MA20，也够画半年多的价格线。
    """
    cols = ['date', 'open', 'high', 'low', 'close', 'volume', 'position', 'settle']
    sym = str(symbol_code or '').strip().upper()
    if not sym:
        return pd.DataFrame(columns=cols)
    name = '%s_kline' % sym
    if _hit(name, refresh):
        try:
            df = pd.read_csv(_path(name + '.csv'), dtype={'date': str})
            if not df.empty:
                return df
        except Exception:
            pass
    txt = _http_text(SINA_KLINE_URL.format(sym=sym), SINA_REFERER)
    i, j = txt.find('['), txt.rfind(']')
    if i < 0 or j <= i:
        raise RuntimeError('新浪日K返回无法解析（%s）' % sym)
    raw = json.loads(txt[i:j + 1])
    recs = []
    for r in raw:
        d = str(r.get('d') or '')[:10]
        c = _num(r.get('c'))
        if not d or c is None:
            continue
        recs.append({'date': d, 'open': _num(r.get('o')), 'high': _num(r.get('h')),
                     'low': _num(r.get('l')), 'close': c,
                     'volume': _num(r.get('v')), 'position': _num(r.get('p')),
                     'settle': _num(r.get('s'))})
    df = pd.DataFrame(recs)
    if df.empty:
        raise RuntimeError('新浪日K无数据（%s）' % sym)
    df = df.tail(max_rows).reset_index(drop=True)
    try:
        os.makedirs(CMDTY_DIR, exist_ok=True)
        df.to_csv(_path(name + '.csv'), index=False)
        _touch(name)
    except Exception:
        pass
    return df


# ---------------- 逐合约实时报价 ----------------

def _parse_quote(line):
    """一行新浪期货串 → dict；字段序按 Q_* 下标常量"""
    body = line.split('=', 1)[1] if '=' in line else ''
    f = body.strip().strip('";').split(',')
    if len(f) <= Q_DATE:
        return None
    price = _num(f[Q_CURRENT]) or _num(f[Q_PRECLOSE])
    if not price or price <= 0:
        return None
    return {'name': f[Q_NAME], 'price': price, 'open': _num(f[Q_OPEN]),
            'high': _num(f[Q_HIGH]), 'low': _num(f[Q_LOW]),
            'pre_close': _num(f[Q_PRECLOSE]), 'avg': _num(f[Q_AVG]),
            'pre_settle': _num(f[Q_PRESETTLE]), 'hold': _num(f[Q_HOLD]),
            'volume': _num(f[Q_VOLUME]), 'date': f[Q_DATE], 'time': f[Q_TIME]}


def quotes(codes):
    """批量取逐合约最新价 {'合约名(大写)': {...}}；取不到的合约不进结果

    codes 可用交易所原生写法（lc2701）或大写（CU2611）：新浪只认大写，
    所以请求与结果键都统一转大写，调用方也要按大写取。
    """
    out = {}
    codes = [str(c).strip().upper() for c in (codes or []) if str(c).strip()]
    for k in range(0, len(codes), 50):
        chunk = codes[k:k + 50]
        url = SINA_HQ_URL.format(list=','.join('nf_%s' % c for c in chunk))
        try:
            txt = _http_text(url, SINA_REFERER, encoding='gbk')
        except RuntimeError:
            continue
        for line in txt.strip().splitlines():
            if 'hq_str_nf_' not in line:
                continue
            key = line.split('hq_str_nf_', 1)[1].split('=', 1)[0].strip().upper()
            q = _parse_quote(line)
            if q:
                out[key] = q
    return out
