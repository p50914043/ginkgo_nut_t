# -*- coding: utf-8 -*-
"""商品监控的"产业指标/电价"取数层（网页与 xlsx，无密钥接口）

与 cmdtydata（期货行情）分开，因为这些源都是政府/行业网页：
  - 能繁母猪存栏：农业农村部生猪专题「月度数据」栏目，**季度末月份**那期的
    「表格下载 xlsx」里有 `2026年2季度末能繁母猪存栏（万头）` 一行；同页脚注
    写明《生猪产能综合调控实施方案》的全国正常保有量（现行 3750 万头），
    所以存栏与目标值都能自动取到，不用再手填。
    （国家统计局 data.stats.gov.cn 本机被 WAF 挡 403，不用它。）
  - 安徽电价（长协/市场化交易均价）：安徽电力交易中心官网在本机不可达
    （sgcc 域名连不通），走行业网公告正文解析：从文章里按"口径 + 均价 +
    元/千瓦时"抽点（年度双边/年度集中/季度双边/月度集中/月内集中/月内滚动
    撮合/电网代理购电挂牌/直接交易/绿电…），配合页面手填月度点补全序列。

缓存与 cmdtydata 同目录 data/cmdty/：json/csv + 同名 .stamp（当日命中不再请求；
拉取失败回退上一次的旧缓存，低频指标允许用隔日缓存）。
"""
import datetime
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CMDTY_DIR = os.path.join(BASE_DIR, 'data', 'cmdty')

MOA_JDSJ = 'https://www.moa.gov.cn/ztzl/szcpxx/jdsj/'
MOA_HOG = 'MOA_hog'                    # 缓存名：MOA_hog.json(.stamp)
MONTHS_BACK = 15                       # 往前找几个月（季度末月份每 3 个月一期）
UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')

NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
TARGET_RE = (r'正常保有量[^0-9]{0,8}([0-9]{3,5})\s*万头',
             r'保有量稳定在\s*([0-9]{3,5})\s*万头')
# 安徽电价：口径词 + 「成交均价/出清均价/均价」+ 数值（元/千瓦时）
PRICE_KINDS = ('年度双边', '年度集中', '季度双边', '月度集中', '月内集中',
               '月内滚动撮合', '代理购电挂牌', '电网代理购电', '直接交易',
               '省内绿电', '省间绿电', '绿电', '日前', '实时')
_PRICE_BODY = r'(%s)[^。；;]{0,40}?(?:成交均价|出清均价|出清电价|均价)\s*为?\s*'\
               r'([0-9]*\.?[0-9]{1,6})\s*元/%s'
PRICE_RE = re.compile(_PRICE_BODY % ('|'.join(PRICE_KINDS), '千瓦时'))
PRICE_MWH_RE = re.compile(_PRICE_BODY % ('|'.join(PRICE_KINDS), '兆瓦时'))
YEAR_RE = re.compile(r'(20[12][0-9])\s*年')
MONTH_LAST = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _last_day(year, month):
    if month == 2 and year % 4 == 0 and (year % 100 != 0 or year % 400 == 0):
        return 29
    return MONTH_LAST[month - 1]


def _month_end(year, month):
    """当月最后一天（闰年的 2 月修正）"""
    return '%04d-%02d-%02d' % (year, month, _last_day(year, month))


def _point_date(tok):
    """手填日期的常见写法归一到当月末/当日：2026-09 / 2026年9月 / 2026/9 / 202609 / 2026-09-30"""
    t = str(tok or '').strip().replace('.', '-').replace('/', '-')
    t = t.replace('年', '-').replace('月', '-')
    t = t.rstrip('-')
    m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})$', t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return '%04d-%02d-%02d' % (y, mo, min(d, _last_day(y, mo)))
        return None
    m = re.match(r'^(\d{4})-(\d{1,2})$', t) or re.match(r'^(\d{4})(\d{2})$', t)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12:
            return _month_end(y, mo)
    return None


def _today():
    return datetime.date.today().strftime('%Y-%m-%d')


def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _path(name):
    return os.path.join(CMDTY_DIR, name)


def _stamp(name):
    try:
        with open(_path(name + '.stamp'), encoding='utf-8') as f:
            return f.read().strip()
    except Exception:
        return ''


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
    if refresh:
        return None
    if _stamp(name) != _today():
        return None
    try:
        with open(_path(name + '.json'), encoding='utf-8') as f:
            return json.load(f) or None
    except Exception:
        return None


def _load_json_any(name):
    """回退用：不看日期，取上一次成功落盘的旧值（低频指标允许隔日缓存）"""
    try:
        with open(_path(name + '.json'), encoding='utf-8') as f:
            return json.load(f) or None
    except Exception:
        return None


def _get(url, referer='', timeout=25, retries=2, binary=False):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                'User-Agent': UA, 'Referer': referer or url})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            return raw if binary else raw.decode('utf-8', 'ignore')
        except Exception as e:  # noqa
            last = e
            time.sleep(0.6 + i * 0.6)
    raise RuntimeError('请求失败 %s: %s' % (url.split('?')[0], str(last)[:90]))


# ---------------- 农业农村部：能繁母猪存栏（季度末） ----------------

def _month_dirs_back(n=MONTHS_BACK, today=None):
    """从当月起往前 n 个月的栏目路径片段：['2026/202610/', '2026/202609/', ...]"""
    d = today or datetime.date.today()
    y, m, out = d.year, d.month, []
    for _ in range(n):
        out.append('%d/%d%02d/' % (y, y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def _xlsx_rows(raw):
    """xlsx 字节 → [[(列字母, 文本或数值), ...], ...]（只读第一张 sheet）"""
    zf = zipfile.ZipFile(io.BytesIO(raw))
    names = zf.namelist()
    shared = []
    if 'xl/sharedStrings.xml' in names:
        root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
        shared = [''.join(t.text or '' for t in si.iter(NS + 't'))
                  for si in root.findall(NS + 'si')]
    sheet = next((n for n in names
                  if re.match(r'xl/worksheets/sheet\d+\.xml$', n)), None)
    if not sheet:
        return []
    root = ET.fromstring(zf.read(sheet))
    rows = []
    for row in root.iter(NS + 'row'):
        cells = []
        for c in row.iter(NS + 'c'):
            v = c.find(NS + 'v')
            val = v.text if v is not None else ''
            if c.get('t') == 's' and val:
                val = shared[int(val)]
            col = re.match(r'([A-Z]+)', c.get('r') or 'A1')
            cells.append((col.group(1) if col else 'A', val or ''))
        if cells:
            rows.append(cells)
    return rows


def _parse_hog_rows(rows):
    """在 xlsx 行里找「…能繁母猪存栏（万头）」行

    数值单元格经常带注记（如 `3780（相当于调控目标的 100.8%）`），所以先抹掉
    年份与百分数，再取 1000~20000 之间的那个千位数作为存栏量。
    """
    for cells in rows:
        text = ' '.join(v for _, v in cells)
        if '能繁母猪存栏' not in text or '季度末' not in text:
            continue
        m = re.search(r'(20[12][0-9])年\s*(\d)\s*季度末', text)
        if not m:
            continue
        clean = re.sub(r'20[12][0-9]\s*年', ' ', text)
        clean = re.sub(r'[\d.]+%', ' ', clean)          # 去掉百分数干扰
        nums = [float(x) for x in re.findall(r'\d+(?:\.\d+)?', clean)
                if 1000.0 <= float(x) <= 20000.0]
        if not nums:
            continue
        y, q = int(m.group(1)), int(m.group(2))
        out = {'date': _month_end(y, q * 3),
               'value': nums[0], 'label': m.group(0)}
        r = re.search(r'相当于[^\d]{0,8}(\d+(?:\.\d+)?)\s*%', text)
        if r:
            out['ratio'] = _num(r.group(1))
        h = re.search(r'环比[^-\d]{0,4}(-?\d+(?:\.\d+)?)', text)
        if h:
            out['mom'] = _num(h.group(1))
        return out
    return None


def _parse_target(rows):
    """脚注里的全国正常保有量（《生猪产能综合调控实施方案》）与绿色区间"""
    target = None
    band = None
    for cells in rows:
        text = ''.join(v for _, v in cells)
        if target is None:
            for pat in TARGET_RE:
                m = re.search(pat, text)
                if m:
                    target = _num(m.group(1))
                    break
        if band is None:
            m = re.search(r'正常保有量的\s*(\d{2,3}(?:\.\d+)?)%\s*[~～-]\s*'
                          r'(\d{2,3}(?:\.\d+)?)%\s*区间', text)
            if m:
                band = [_num(m.group(1)), _num(m.group(2))]
        if target and band:
            break
    return target, band


def _parse_scheme(page_text, rows):
    """脚注里的调控方案名（含修订年份），如《生猪产能综合调控实施方案（2026年修订）》"""
    blob = (page_text or '') + ''.join(''.join(v for _, v in c) for c in rows)
    m = re.search(r'《[^》]*能繁母猪[^》]*》|《生猪产能[^》]*》', blob)
    return m.group(0)[:40] if m else ''


def moa_breeding_sow(refresh=False, fetcher=None, month_dirs=None):
    """农业农村部「季度末能繁母猪存栏」：{'date','value','target','source','kind','unit'}

    季度末月份那期的表里才有这一行，所以从当月起往前逐月找栏目页 → 找 xlsx 附件
    → 解析。fetcher(url)→bytes 可注入（测试不触网）。
    全失败时回退上一次落盘的旧值（标 stale）；没有旧值返回 None。
    """
    cached = _load_json(MOA_HOG, refresh)
    if cached:
        return cached
    get_bin = fetcher or (lambda u: _get(u, MOA_JDSJ, binary=True))
    err = None
    for ym in (month_dirs or _month_dirs_back()):
        page = MOA_JDSJ + ym
        try:
            text = _get(page, MOA_JDSJ)
        except Exception as e:  # noqa
            err = err or str(e)[:80]
            continue
        files = re.findall(r'href="([^"]+\.xlsx?)"', text)[:3]
        for href in files:
            url = urllib.parse.urljoin(page, href)
            try:
                rows = _xlsx_rows(get_bin(url))
            except Exception as e:  # noqa
                err = err or str(e)[:80]
                continue
            hog = _parse_hog_rows(rows)
            if not hog:                     # 非季度末月份的表没有这一行，往下找
                continue
            target, band = _parse_target(rows)
            out = {'kind': '能繁母猪存栏', 'unit': '万头', 'source': url,
                   'target': target, 'band': band,
                   'scheme': _parse_scheme(text, rows), **hog}
            _dump_json(MOA_HOG, out)
            return out
    stale = _load_json_any(MOA_HOG)
    if stale:
        stale = dict(stale)
        stale['stale'] = True
        return stale
    if err:
        raise RuntimeError('能繁母猪存栏取数失败：%s' % err)
    return None


# ---------------- 安徽电价（长协/市场化交易均价，公告正文解析） ----------------

def parse_price_text(text, year_hint=None):
    """公告正文 → [{'date','value','kind'}]（统一折算成元/千瓦时）

    只认「口径词 + 成交均价/出清均价/均价 + 数值」的句式，避免把
    电量、绿证张数、涨跌幅之类误当价格；年份取匹配位置之前最近的那个
    「20XX 年」（正文里常并列多个年度），没有则用 year_hint；
    当月末日期：句子里有「X 月/月份」就记那个月，年度汇总记在 12-31。
    """
    body = re.sub(r'<[^>]+>', ' ', text or '')
    body = re.sub(r'\s+', ' ', body)
    out = []
    for rx, div in ((PRICE_RE, 1.0), (PRICE_MWH_RE, 1000.0)):
        for m in rx.finditer(body):
            kind, val = m.group(1), _num(m.group(2))
            val = val / div if val else None
            if not val or not (0.05 < val < 2.0):
                continue
            year = _year_at(body, m.start()) or _num(year_hint)
            if not year:
                continue
            mon = re.search(r'(\d{1,2})\s*月', body[max(0, m.start() - 30):m.start()])
            month = int(mon.group(1)) if (mon and 1 <= int(mon.group(1)) <= 12) else 12
            out.append({'date': _month_end(int(year), month),
                        'value': round(val, 5), 'kind': kind})
    return merge_points(out)


def _year_at(body, pos, span=400):
    """年份归属：先用当前句子里的「20XX 年」，没有再往前近 400 字里取最近一个

    公告正文常见「2025 年，……。其中：年度双边……；月度集中……；月内滚动撮合……」
    这种长句串，分号断句后单个小句里没有年份，所以要往前够一段才找得到年度。"""
    start = max(body.rfind(ch, 0, pos) for ch in '。；;！!') + 1
    m = YEAR_RE.search(body[start:pos])
    if m:
        return int(m.group(1))
    ys = YEAR_RE.findall(body[max(0, pos - span):pos])
    return int(ys[-1]) if ys else None


def _title_year(text):
    """标题里的数据年度（「安徽2025年度交易成交量价情况」→ 2025）

    发布日所在的年份不能当数据年份：年度汇总公告往往是次年才发。"""
    m = re.search(r'<title>[^<]*?(20[12][0-9])\s*年', text or '', re.I)
    if not m:
        body = re.sub(r'<[^>]+>', ' ', text or '')[:400]
        m = re.search(r'(20[12][0-9])\s*年', body)
    return _num(m.group(1)) if m else None


def _price_year_from_url(url):
    m = re.search(r'20[12][0-9]', url or '')
    return _num(m.group(0)) if m else None


def parse_manual_points(text):
    """手填电价点：每行 `2026-09, 0.4012, 月度集中`（日期也可写全，口径可省）"""
    out = []
    for line in re.split(r'[\n\r;]+', text or ''):
        parts = [p.strip() for p in re.split(r'[,，\t ]+', line) if p.strip()]
        if len(parts) < 2:
            continue
        date = _point_date(parts[0])
        val = _num(parts[1].replace('元/千瓦时', '').replace('元', ''))
        if not date or not val or not (0.05 < val < 2.0):
            continue
        out.append({'date': date, 'value': round(val, 5),
                    'kind': parts[2][:12] if len(parts) > 2 else '手填'})
    return merge_points(out)


def merge_points(points):
    """按 (日期, 口径) 去重并按日期升序（手填与公告解析共用）"""
    seen, out = set(), []
    for p in sorted(points or [], key=lambda x: (str(x.get('date')), str(x.get('kind')))):
        if not p.get('date') or _num(p.get('value')) is None:
            continue
        key = (p['date'], p.get('kind') or '')
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


# 长协口径优先（用户要的「长协电价」），其次才是月度/月内成交与代理购电
KIND_PRIORITY = ('年度双边', '年度集中', '直接交易', '季度双边', '月度集中',
                 '月内集中', '月内滚动撮合', '代理购电挂牌', '电网代理购电',
                 '省内绿电', '省间绿电', '绿电', '日前', '实时', '手填')


def group_by_kind(points):
    g = {}
    for p in (points or []):
        g.setdefault(str(p.get('kind') or ''), []).append(p)
    return g


def pick_series(points, prefer=None):
    """从点集里挑一条走势序列：长协口径优先，并要求 ≥2 个点才能成线

    返回 {'kind','dates','values'}；没有 ≥2 点的口径就取点数最多的（单点也画）。"""
    prefer = prefer or KIND_PRIORITY
    g = group_by_kind(points)
    order = {k: i for i, k in enumerate(prefer)}
    cand = sorted(((len(v), order.get(k, 99), k) for k, v in g.items()),
                  key=lambda x: (-(x[0] if x[0] >= 2 else 0), x[1]))
    if not cand:
        return {'kind': '', 'dates': [], 'values': []}
    kind = cand[0][2]
    pts = sorted(g[kind], key=lambda p: str(p.get('date')))
    return {'kind': kind, 'dates': [p['date'] for p in pts],
            'values': [_num(p['value']) for p in pts]}


def latest_point(points, kind=None):
    """最新一个电价点（可按口径筛）；没有则 None"""
    ps = [p for p in (points or []) if _num(p.get('value')) is not None]
    if kind:
        ps = [p for p in ps if p.get('kind') == kind]
    return max(ps, key=lambda p: str(p.get('date'))) if ps else None


def fetch_price_pages(urls, refresh=False, fetcher=None):
    """逐篇公告解析安徽电价点：{'date','value','kind','source'}（按 date+kind 去重）

    urls 为空返回 []；单篇失败只跳过该篇（调用方按提示记 notes，不整体崩）。
    当日命中缓存就不再请求（缓存文件 AH_price.json）。
    """
    urls = [str(u).strip() for u in (urls or []) if str(u).strip()]
    if not urls:
        return []
    name = 'AH_price'
    cached = _load_json(name, refresh)
    if cached and isinstance(cached, dict) and cached.get('urls') == urls:
        return cached.get('points') or []
    get = fetcher or (lambda u: _get(u))
    points, errs = [], []
    for u in urls:
        try:
            raw = get(u)
            pts = parse_price_text(raw, year_hint=_title_year(raw) or _price_year_from_url(u))
        except Exception as e:  # noqa
            errs.append('%s: %s' % (u.rsplit('/', 1)[-1], str(e)[:60]))
            continue
        for p in pts:
            p['source'] = u
        points.extend(pts)
    seen, uniq = set(), []
    for p in sorted(points, key=lambda x: (x['date'], x['kind'])):
        key = (p['date'], p['kind'])
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    _dump_json(name, {'urls': urls, 'points': uniq, 'errors': errs})
    return uniq
