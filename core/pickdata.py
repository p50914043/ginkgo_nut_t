# -*- coding: utf-8 -*-
"""选股工具的数据层：全市场实时快照（东财 push2 clist）+ 类型分类 + 国央企背景尽力项

两阶段筛选的第一阶段靠这里的一次性全市场快照（代码/名称/现价/总市值/PE-TTM/PB/ROE/
资产负债率/行业）完成基础过滤；第二阶段（估值分位、连续分红、连续现金流）复用
core/selldata.py 逐只拉取存活候选。
  - market_snapshot 走 push2.eastmoney.com/api/qt/clist/get，分页取全 A 股，当日缓存 data/pick_snapshot.csv；
    主机做编号轮转（0~99.push2）+ 重试，与浏览器请求同构，减少单点断连。
    push2 集群整体不可达时（部分网络对其 API 路径直接断连）降级 datacenter-web 估值日报
    RPT_VALUEANALYSIS_DET（同为东财源，可分页取全市场）；该源无 ROE/资产负债率，置 None 记未核验，
    由 stockpick 精筛阶段从财报/资产负债表补齐。
  - classify_type 按行业名关键词把标的归到 value/bank/insurance/financial/cycle，与 sellscan 估值口径一致。
  - soe_flag 尽力判断国央企背景（东财 F10 企业性质/实控人），拿不到返回 None（未核验），不静默剔除。
"""
import datetime
import json
import os
import time
import urllib.parse
import urllib.request

import pandas as pd

from . import data as mkt_data

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PICK_DIR = os.path.join(BASE_DIR, 'data')
SNAP_PATH = os.path.join(PICK_DIR, 'pick_snapshot.csv')
SNAP_STAMP = os.path.join(PICK_DIR, 'pick_snapshot.stamp')
SNAP_SRC = os.path.join(PICK_DIR, 'pick_snapshot.src')

CLIST_URL = 'https://%s.eastmoney.com/api/qt/clist/get'
DC_URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
DC_REPORT = 'RPT_VALUEANALYSIS_DET'
DC_PAGE_SIZE = 500
CLIST_HOSTS = ['push2'] + ['%d.push2' % i for i in (97, 98, 82, 83, 44, 33, 21, 10, 5, 1)]
# 沪深京 A 股板块（与行情中心"沪深京A股"一致）
FS_A = 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
SNAP_FIELDS = ('f12,f14,f2,f20,f21,f115,f9,f23,f37,f57,f100')
# f12 代码 / f14 名称 / f2 现价 / f20 总市值(元) / f21 流通市值(元) /
# f115 市盈率TTM / f9 市盈率(动) / f23 市净率 / f37 ROE(加权%) / f57 资产负债率(%) / f100 行业
PAGE_SIZE = 200
COL_MAP = {'f12': 'code', 'f14': 'name', 'f2': 'price', 'f20': 'total_mcap',
           'f21': 'float_mcap', 'f115': 'pe_ttm', 'f9': 'pe_dyn', 'f23': 'pb',
           'f37': 'roe', 'f57': 'debt', 'f100': 'industry'}


def _today():
    return datetime.date.today().strftime('%Y-%m-%d')


def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _get_json(params, timeout=20):
    last = None
    for host in CLIST_HOSTS:
        url = (CLIST_URL % host) + '?' + urllib.parse.urlencode(params)
        try:
            req = urllib.request.Request(url, headers={
                'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36',
                'Referer': 'https://quote.eastmoney.com/',
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except Exception as e:  # noqa
            last = e
            time.sleep(0.4)
    raise RuntimeError('全市场快照请求失败: %s' % (last,))


def _fetch_clist_all():
    rows, page = [], 1
    total = None
    while True:
        d = _get_json({'pn': page, 'pz': PAGE_SIZE, 'po': 1, 'np': 1,
                       'fltt': 2, 'invt': 2, 'fid': 'f20', 'fs': FS_A,
                       'fields': SNAP_FIELDS})
        obj = (d or {}).get('data') or {}
        diff = obj.get('diff') or []
        if total is None:
            total = obj.get('total') or 0
        if not diff:
            break
        rows.extend(diff)
        if len(rows) >= int(total or 0) or len(diff) < PAGE_SIZE:
            break
        page += 1
        if page > 40:
            break
    return rows


def market_snapshot(refresh=False):
    """全 A 股实时快照 DataFrame（当日缓存）：缺数据列转 None，剔除无代码行；
    push2 失败自动降级 datacenter-web 估值日报（roe/debt 缺，由精筛阶段补齐）"""
    if (not refresh) and os.path.exists(SNAP_PATH) and _snap_stamp() == _today():
        try:
            df = pd.read_csv(SNAP_PATH, dtype={'code': str})
            if len(df):
                return df
        except Exception:
            pass
    try:
        raw = _fetch_clist_all()
        src = 'push2'
    except RuntimeError:
        raw = None
        src = 'datacenter'
    if raw:
        recs = []
        for r in raw:
            code = str(r.get('f12') or '').strip()
            if len(code) != 6:
                continue
            recs.append({
                'code': code,
                'name': str(r.get('f14') or '').strip(),
                'price': _num(r.get('f2')),
                'total_mcap': (_num(r.get('f20')) or 0) / 1e8,   # 亿元
                'float_mcap': (_num(r.get('f21')) or 0) / 1e8,
                'pe_ttm': _num(r.get('f115')),
                'pe_dyn': _num(r.get('f9')),
                'pb': _num(r.get('f23')),
                'roe': _num(r.get('f37')),
                'debt': _num(r.get('f57')),
                'industry': str(r.get('f100') or '').strip(),
            })
    else:
        recs = _dc_snapshot_recs()
    df = pd.DataFrame(recs)
    if df.empty:
        raise RuntimeError('全市场快照为空（接口异常或非出网环境）')
    try:
        df.to_csv(SNAP_PATH, index=False)
        with open(SNAP_STAMP, 'w') as f:
            f.write(_today())
        with open(SNAP_SRC, 'w') as f:
            f.write(src)
    except Exception:
        pass
    return df


def snapshot_source():
    """当日快照所用数据源：push2（实时列表）/ datacenter（降级日报）/ '' （无缓存或未标记）"""
    if _snap_stamp() != _today():
        return ''
    try:
        with open(SNAP_SRC) as f:
            return f.read().strip()
    except Exception:
        return ''          # 旧缓存无来源标记：不猜，宁缺勿假


def _snap_stamp():
    try:
        with open(SNAP_STAMP) as f:
            return f.read().strip()
    except Exception:
        return ''


def _dc_get_json(params, retries=3, timeout=20):
    """数据中心通用查询：失败重试（分页任一页失败会使整个快照降级失败）"""
    url = DC_URL + '?' + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36',
                'Referer': 'https://data.eastmoney.com/',
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except Exception as e:  # noqa
            last = e
            time.sleep(1.0 + i)
    raise RuntimeError('数据中心估值日报请求失败: %s' % (last,))


def _dc_latest_trade_date():
    """估值日报最新交易日（不带 filter，按日期倒序取首行）"""
    try:
        d = _dc_get_json({'reportName': DC_REPORT, 'columns': 'TRADE_DATE',
                          'sortColumns': 'TRADE_DATE', 'sortTypes': '-1',
                          'pagesize': 1, 'page': 1, 'source': 'WEB', 'client': 'WEB'})
    except RuntimeError:
        return ''
    rows = ((d or {}).get('result') or {}).get('data') or []
    return str(rows[0].get('TRADE_DATE') or '')[:10] if rows else ''


def _dc_snapshot_recs():
    """备用快照：datacenter-web 估值日报最新交易日全市场（无 ROE/负债率，置 None）"""
    date = _dc_latest_trade_date()
    if not date:
        raise RuntimeError('全市场快照失败：push2 与数据中心估值日报均不可用')
    flt = "(TRADE_DATE='%s')" % date
    rows, page = [], 1
    while page <= 20:
        d = _dc_get_json({'reportName': DC_REPORT, 'columns': 'ALL', 'filter': flt,
                          'sortColumns': 'TOTAL_MARKET_CAP', 'sortTypes': '-1',
                          'pagesize': DC_PAGE_SIZE, 'page': page, 'source': 'WEB', 'client': 'WEB'})
        res = (d or {}).get('result') or {}
        chunk = res.get('data') or []
        rows.extend(chunk)
        if len(chunk) < DC_PAGE_SIZE or page >= int(res.get('pages') or 1):
            break
        page += 1
    recs = []
    for r in rows:
        code = str(r.get('SECURITY_CODE') or '').strip()
        if len(code) != 6:
            continue
        recs.append({
            'code': code,
            'name': str(r.get('SECURITY_NAME_ABBR') or '').strip(),
            'price': _num(r.get('CLOSE_PRICE')),
            'total_mcap': (_num(r.get('TOTAL_MARKET_CAP')) or 0) / 1e8,   # 亿元
            'float_mcap': (_num(r.get('NOTLIMITED_MARKETCAP_A')) or 0) / 1e8,
            'pe_ttm': _num(r.get('PE_TTM')),
            'pe_dyn': None,
            'pb': _num(r.get('PB_MRQ')),
            'roe': None,      # 估值日报无 ROE/负债率，精筛阶段从财报补齐
            'debt': None,
            'industry': str(r.get('BOARD_NAME') or '').strip(),
        })
    return recs


def is_st(name):
    """ST/*ST/退市风险警示判定：名称含 ST 或 退"""
    n = str(name or '').upper()
    return ('ST' in n) or ('退' in n)


# 行业关键词 → 类型（与 sellscan 估值口径一致；顺序敏感：先判银行/保险/金融）
BANK_WORDS = ('银行',)
INS_WORDS = ('保险',)
FIN_WORDS = ('证券', '信托', '多元金融', '期货', '资产管理', '互联网金融')
CYCLE_WORDS = ('钢铁', '有色', '金属', '煤炭', '石油', '化工', '建材', '水泥',
               '航运', '采掘', '采矿', '有色', '贵金属', '小金属', '能源金属',
               '玻璃玻纤', '房地产开发', '水泥制造', '普钢', '特钢', '工业金属')


def classify_type(industry):
    """按东财行业名归类：bank/insurance/financial/cycle/value（周期用于 PB 分位口径）"""
    s = str(industry or '')
    if any(w in s for w in BANK_WORDS):
        return 'bank'
    if any(w in s for w in INS_WORDS):
        return 'insurance'
    if any(w in s for w in FIN_WORDS):
        return 'financial'
    if any(w in s for w in CYCLE_WORDS):
        return 'cycle'
    return 'value'


SOE_WORDS = ('央企', '国企', '国有', '国家', '中央', '财政', '国资委',
             '人民政府', '国资', '中国中', '投资集团', '控股集团')


def soe_flag(code, basic=None):
    """国央企背景尽力判断：东财 F10 企业性质/实际控制人文本命中国资关键词返回 True，
    明确为民营/自然返回 False，取不到数据返回 None（未核验，不强制剔除）。"""
    try:
        from . import selldata
        text = basic if basic is not None else _soe_text(selldata, code)
    except Exception:
        return None
    if not text:
        return None
    if any(w in text for w in SOE_WORDS):
        return True
    if '自然人' in text or '民营' in text:
        return False
    return None


def _soe_text(selldata, code):
    """尽力取企业性质/实控人文本：走 F10 公司概况报表；拿不到返回 ''"""
    params = {'reportName': 'RPT_F10_ORG_BASICINFO', 'columns': 'ALL',
              'filter': '(SECURITY_CODE="%s")' % mkt_data.pure_code(code),
              'pagesize': 1, 'page': 1, 'source': 'WEB', 'client': 'WEB'}
    try:
        d = selldata._dc_get(params, retries=1)
        rows = ((d or {}).get('result') or {}).get('data') or []
    except Exception:
        return ''
    if not rows:
        return ''
    r = rows[0]
    parts = [str(r.get(k) or '') for k in
             ('ORG_PROPERTY', 'CONTROLER', 'CONTROLER_PROPERTY', 'FINAL_CONTROLLER',
              'COMPANY_ABBR', 'MAIN_BUSINESS')]
    return ' '.join(parts)
