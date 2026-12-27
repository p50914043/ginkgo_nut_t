# -*- coding: utf-8 -*-
"""产业指标/电价取数层（core/proddata）的离线用例

不触网：xlsx 用内存里拼的 zip 造，公告正文用合成文本；
顺手护住能繁母猪的解析口径（季度末行 + 脚注里的正常保有量与调控区间）
和安徽电价点的解析/去重/成线规则。
"""
import io
import sys
import zipfile
sys.path.insert(0, 'libs')
sys.path.insert(0, '.')

import pytest

from core import proddata

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
HOG_LABEL = '2026年2季度末能繁母猪存栏（万头）'
FOOTNOTE = ('2.按照《生猪产能综合调控实施方案（2026年修订）》，设定全国能繁母猪'
            '正常保有量稳定在3750万头左右，能繁母猪月度存栏量处于正常保有量的'
            '92%~103%区间（含92%和103%两个临界值）为绿色区域')
STRINGS = ['指标分类', '序号', '指标', '数值', '环比', '同比', '生产',
            HOG_LABEL, '3780（相当于调控目标的100.8%）', FOOTNOTE]
SHARE_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<sst xmlns="%s" count="%d" uniqueCount="%d">%s</sst>' % (
        NS, len(STRINGS), len(STRINGS),
        ''.join('<si><t>%s</t></si>' % s for s in STRINGS)))
SHEET_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<worksheet xmlns="%s"><sheetData>'
    '<row r="1">'
    '<c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
    '<c r="C1" t="s"><v>2</v></c><c r="D1" t="s"><v>3</v></c>'
    '<c r="E1" t="s"><v>4</v></c><c r="F1" t="s"><v>5</v></c></row>'
    '<row r="2">'
    '<c r="A2" t="s"><v>6</v></c><c r="B2"><v>1</v></c>'
    '<c r="C2" t="s"><v>7</v></c><c r="D2" t="s"><v>8</v></c>'
    '<c r="E2"><v>-0.032</v></c><c r="F2"><v>-0.065</v></c></row>'
    '<row r="9"><c r="A9" t="s"><v>9</v></c></row>'
    '</sheetData></worksheet>' % NS)


@pytest.fixture
def xlsx_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('xl/sharedStrings.xml', SHARE_XML)
        zf.writestr('xl/worksheets/sheet1.xml', SHEET_XML)
    return buf.getvalue()


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """缓存目录换到 tmp_path，测试不碰 data/cmdty/"""
    monkeypatch.setattr(proddata, 'CMDTY_DIR', str(tmp_path))
    return tmp_path


def page_html(with_file=True):
    if not with_file:
        return '<html><body>本月只有价格表</body></html>'
    return '<html><body><a href="./202607/P020260723.xlsx">表格下载</a></body></html>'


# ---------------- 栏目目录与 xlsx 解析 ----------------

def test_month_dirs_back_covers_quarter_ends():
    import datetime
    dirs = proddata._month_dirs_back(6, today=datetime.date(2026, 10, 25))
    assert dirs[0] == '2026/202610/'
    assert '2026/202606/' in dirs                  # 2 季度末那期
    assert '2025/202512/' not in dirs              # 6 个月内够不到上一年的 12 月


def test_xlsx_rows_reads_shared_strings_and_numbers(xlsx_bytes):
    rows = proddata._xlsx_rows(xlsx_bytes)
    assert rows[0][0] == ('A', '指标分类')
    assert ('D', '3780（相当于调控目标的100.8%）') in rows[1]


def test_parse_hog_rows_strips_year_and_percent_noise(xlsx_bytes):
    got = proddata._parse_hog_rows(proddata._xlsx_rows(xlsx_bytes))
    assert got['date'] == '2026-06-30'              # 季度末 = 3 个月 × 期末
    assert got['value'] == pytest.approx(3780.0)    # 不是 2026、也不是 100.8
    assert got['ratio'] == pytest.approx(100.8)
    assert got['label'] == '2026年2季度末'


def test_parse_target_and_scheme(xlsx_bytes):
    rows = proddata._xlsx_rows(xlsx_bytes)
    assert proddata._parse_target(rows) == (3750.0, [92.0, 103.0])
    assert '2026年修订' in proddata._parse_scheme('', rows)


def test_moa_breeding_sow_skips_months_without_the_row(monkeypatch, cache, xlsx_bytes):
    seen = []

    def fake_get(url, referer='', **kw):
        seen.append(url)
        return page_html('202606' in url)          # 10 月那期没有能繁行

    monkeypatch.setattr(proddata, '_get', fake_get)
    got = proddata.moa_breeding_sow(
        refresh=True, fetcher=lambda u: xlsx_bytes,
        month_dirs=['2026/202610/', '2026/202606/'])
    assert got['value'] == pytest.approx(3780.0)
    assert got['target'] == pytest.approx(3750.0)
    assert got['band'] == [92.0, 103.0]
    assert got['source'].endswith('P020260723.xlsx')
    assert len(seen) == 2                           # 往前找了一期


def test_moa_breeding_sow_falls_back_to_stale_cache(monkeypatch, cache, xlsx_bytes):
    monkeypatch.setattr(proddata, '_get', lambda url, referer='', **kw: page_html())
    proddata.moa_breeding_sow(refresh=True, fetcher=lambda u: xlsx_bytes,
                              month_dirs=['2026/202606/'])

    def boom(url, referer='', **kw):
        raise RuntimeError('站点不通')

    monkeypatch.setattr(proddata, '_get', boom)
    stale = proddata.moa_breeding_sow(refresh=True, month_dirs=['2026/202610/'])
    assert stale['stale'] is True and stale['value'] == pytest.approx(3780.0)


def test_moa_breeding_sow_uses_today_cache(monkeypatch, cache, xlsx_bytes):
    monkeypatch.setattr(proddata, '_get', lambda url, referer='', **kw: page_html())
    proddata.moa_breeding_sow(refresh=True, fetcher=lambda u: xlsx_bytes,
                              month_dirs=['2026/202606/'])

    def boom(url, referer='', **kw):
        raise AssertionError('当日已有缓存不该再请求')

    monkeypatch.setattr(proddata, '_get', boom)
    assert proddata.moa_breeding_sow()['value'] == pytest.approx(3780.0)


# ---------------- 安徽电价：公告正文与手填 ----------------

ARTICLE = (
    '<html><body><p>安徽2025年度交易成交量价情况</p>'
    '<p>2025年，全省共成交直接交易电量1312.01亿千瓦时，成交均价0.40928元/千瓦时。'
    '其中：年度双边交易成交电量1200亿千瓦时，成交均价0.41297元/千瓦时；'
    '月度集中交易成交电量为12.62亿千瓦时，出清均价为0.41098元/千瓦时。</p>'
    '<p>2026年1月，月度集中交易出清均价为0.40120元/千瓦时。</p>'
    '<p>现货：2026年，日前市场出清均价为 369.86 元/兆瓦时。</p>'
    '<p>另外成交电量531.33亿千瓦时，同比增长3%。</p></body></html>')


def test_parse_price_text_kind_value_and_unit():
    pts = proddata.parse_price_text(ARTICLE, year_hint=2025)
    got = {(p['date'], p['kind']): p['value'] for p in pts}
    assert got[('2025-12-31', '直接交易')] == pytest.approx(0.40928)
    assert got[('2025-12-31', '年度双边')] == pytest.approx(0.41297)
    assert got[('2025-12-31', '月度集中')] == pytest.approx(0.41098)
    # 句子里有「2026年1月」就记到当月末，而不是笼统归到年末
    assert got[('2026-01-31', '月度集中')] == pytest.approx(0.40120)
    # 元/兆瓦时按 1/1000 折算
    assert any(p['kind'] == '日前' and abs(p['value'] - 0.36986) < 1e-6 for p in pts)
    # 电量与涨幅不会被当成价格
    assert all(0.05 < p['value'] < 2.0 for p in pts)


def test_title_year_reads_data_year_not_publish_year():
    assert proddata._title_year('<title>安徽2025年度交易成交量价情况-北极星</title>') == 2025.0
    assert proddata._title_year('<p>无年度信息的页面</p>') is None


def test_year_at_looks_back_past_the_clause():
    """「2025 年……。其中：年度双边…；月度集中…；月内滚动撮合…」这种长句串，
    分句后当句没有年度，要往前看过旧 240 字窗口才能找到 2025。"""
    filler = '电量若干亿千瓦时，' * 34          # ≈306 字
    art = ('<html><body><p>2025年全省交易公示。</p>' + filler
           + '<p>月内滚动撮合交易出清均价为0.36986元/千瓦时</p></body></html>')
    pts = proddata.parse_price_text(art, year_hint=2026)
    assert [(p['date'], p['kind']) for p in pts] == [('2025-12-31', '月内滚动撮合')]


@pytest.mark.parametrize('tok,want', [
    ('2026-09', '2026-09-30'), ('2026年9月', '2026-09-30'), ('2026/9', '2026-09-30'),
    ('202609', '2026-09-30'), ('2026-02', '2026-02-28'), ('2024-02', '2024-02-29'),
    ('2026-09-15', '2026-09-15'), ('2026-13-01', None), ('2026-13', None), ('x', None),
])
def test_point_date_accepts_common_spellings(tok, want):
    assert proddata._point_date(tok) == want


def test_parse_manual_points():
    pts = proddata.parse_manual_points(
        '2026-09, 0.4012, 月度集中\n2026年10月 0.39786\n2026-11-15, 0.4元/千瓦时\n'
        '\n垃圾行\n2026-11, 9.9, x')
    assert [(p['date'], p['value'], p['kind']) for p in pts] == [
        ('2026-09-30', 0.4012, '月度集中'), ('2026-10-31', 0.39786, '手填'),
        ('2026-11-15', 0.4, '手填')]


def test_merge_points_prefers_first_and_sorts():
    merged = proddata.merge_points([
        {'date': '2026-10-31', 'value': 0.39, 'kind': '手填'},
        {'date': '2025-12-31', 'value': 0.41, 'kind': '年度双边'},
        {'date': '2026-10-31', 'value': 0.99, 'kind': '手填'},      # 同键后来者丢弃
        {'date': '', 'value': 0.4, 'kind': 'x'}, {'value': 0.4, 'kind': 'y'}])
    assert [(p['date'], p['value']) for p in merged] == [
        ('2025-12-31', 0.41), ('2026-10-31', 0.39)]


def test_pick_series_prefers_long_term_contract():
    pts = [{'date': '2024-12-31', 'value': 0.43, 'kind': '年度双边'},
           {'date': '2025-12-31', 'value': 0.41, 'kind': '年度双边'},
           {'date': '2025-12-31', 'value': 0.41098, 'kind': '月度集中'},
           {'date': '2026-01-31', 'value': 0.401, 'kind': '月度集中'},
           {'date': '2026-02-28', 'value': 0.398, 'kind': '月度集中'}]
    s = proddata.pick_series(pts)
    assert s['kind'] == '月度集中'                  # 点数多的口径优先
    assert s['dates'] == ['2025-12-31', '2026-01-31', '2026-02-28']
    assert proddata.pick_series(pts[:2])['kind'] == '年度双边'


def test_latest_point():
    pts = [{'date': '2025-12-31', 'value': 0.41, 'kind': '年度双边'},
           {'date': '2026-01-31', 'value': 0.401, 'kind': '月度集中'}]
    assert proddata.latest_point(pts)['date'] == '2026-01-31'
    assert proddata.latest_point(pts, kind='年度双边')['value'] == 0.41
    assert proddata.latest_point([]) is None


def test_fetch_price_pages_dedupes_and_caches(monkeypatch, cache):
    calls = []

    def fake_get(url):
        calls.append(url)
        return ARTICLE

    urls = ['https://x.example/news/20260910/a.shtml']
    pts = proddata.fetch_price_pages(urls, refresh=True, fetcher=fake_get)
    assert pts and calls == urls
    again = proddata.fetch_price_pages(urls, fetcher=fake_get)   # 当日命中缓存
    assert len(calls) == 1 and len(again) == len(pts)
    assert proddata.fetch_price_pages([], fetcher=fake_get) == []   # 没配链接不请求
