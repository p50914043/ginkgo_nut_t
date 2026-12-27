# -*- coding: utf-8 -*-
"""/cmdty 商品监控页测试：空态 / 结果渲染 / 手动运行 / 配置回环 / dry-run 历史

全部走临时文件与桩（不触网、不碰真实 config.yaml 与 data/）。
"""
import sys
sys.path.insert(0, 'libs')
sys.path.insert(0, '.')

import json

import pytest
import yaml

import app as web
from core import cmdty
from core import cmdtydata
from core import config as cfg_mod


def _item(sym, name, grade, score, **over):
    it = {'symbol': sym, 'code': sym, 'name': name, 'unit': '吨',
          'price': 1000.0, 'price_date': '2026-10-23', 'day_chg_pct': 1.0,
          'warrant': 500.0, 'warrant_date': '2026-10-23',
          'factors': [
              {'key': 'warrant', 'name': '仓单趋势', 'weight': 35.0, 'score': 60.0,
               'status': 'ok', 'detail': '20日-20%(大幅去库)', 'weight_eff': 46.7},
              {'key': 'basis', 'name': '基差', 'weight': 25.0, 'score': None,
               'status': 'na', 'detail': '未核验：无现货价接口', 'weight_eff': 0.0},
          ],
          'n_na': 1, 'notes': [], 'grade': grade, 'score': score,
          'series': {'dates': ['2026-10-22', '2026-10-23'], 'price': [990.0, 1000.0],
                     'warrant_dates': ['2026-10-23'], 'warrant': [500.0]}}
    it.update(over)
    return it


def _report(items=None):
    items = items if items is not None else [
        _item('CU', '沪铜', cmdty.GRADE_TIGHT, 55.2),
        _item('FG', '玻璃', cmdty.GRADE_LOOSE, -90.4),
        _item('SC', '原油', cmdty.GRADE_BAL, 0.0, warrant=None),
    ]
    cnt = cmdty.grade_counts(items)
    return {'date': '2026-10-23', 'generated': '2026-10-25 17:40:00',
            'items': items, 'n_items': len(items),
            'n_tight': cnt[cmdty.GRADE_TIGHT], 'n_bal': cnt[cmdty.GRADE_BAL],
            'n_loose': cnt[cmdty.GRADE_LOOSE], 'n_na': cnt[cmdty.GRADE_NA],
            'disabled': False,
            'weights': {'warrant': 35.0, 'basis': 25.0, 'term': 25.0,
                        'momentum': 15.0, 'own': 10.0},
            'thresholds': {'tight': 20.0, 'loose': -20.0}, 'errors': []}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """config/结果/日志都指到临时目录；品种清单接口给桩"""
    base = json.loads(json.dumps(cfg_mod.DEFAULT_CONFIG))   # 深拷贝默认段
    path = tmp_path / 'config.yaml'
    with open(path, 'w', encoding='utf-8') as f:
        yaml.safe_dump(base, f, allow_unicode=True, sort_keys=False)
    monkeypatch.setattr(cfg_mod, 'CONFIG_PATH', str(path))
    monkeypatch.setattr(cmdty, 'CMDTY_DIR', str(tmp_path))
    monkeypatch.setattr(cmdty, 'LAST_PATH', str(tmp_path / 'cmdty_last.json'))
    monkeypatch.setattr(cmdty, 'LOG_PATH', str(tmp_path / 'cmdty_log.jsonl'))
    monkeypatch.setattr(cmdtydata, 'varieties',
                        lambda refresh=False: [{'symbol': 'CU', 'name': '铜'},
                                               {'symbol': 'lc', 'name': '碳酸锂'}])
    monkeypatch.setattr(web.autorun, 'start', lambda cfg=None: False)
    return web.app.test_client(), tmp_path


def test_cmdty_page_empty(env):
    c, _ = env
    r = c.get('/cmdty')
    assert r.status_code == 200
    h = r.get_data(as_text=True)
    assert '商品监控工具' in h and '尚无监控结果' in h
    assert '手动运行一轮' in h


def test_cmdty_page_rules(env):
    """判定规则区：即使还没有结果也要把口径写上去，且数字跟当前配置一致"""
    c, _ = env
    h = c.get('/cmdty').get_data(as_text=True)
    for key in ('判定规则与运行机制', '未核验不补', '五个因子与打分',
                '缺数据口径与品种说明', '电力 DL', '电力ETF', '单因子生效',
                '自动取数', '安徽电价', '不构成投资建议'):
        assert key in h, '规则区缺: %s' % key
    assert '总分≥+20 紧缺' in h and '−20 过剩' in h.replace('-20', '−20')


def test_cmdty_page_report_and_charts(env):
    c, _ = env
    cmdty.save_last(_report())
    h = c.get('/cmdty').get_data(as_text=True)
    for key in ('沪铜', '玻璃', '原油', '紧缺', '过剩', '平衡',
                '仓单趋势', '未核验：无现货价接口', 'class="cchart"',
                'CMDTY_CHART'):
        assert key in h, '缺: %s' % key
    assert h.count('class="cchart"') == 3        # 每个品种一格双轴图
    assert '评分 +55' in h or '+55' in h          # 总分要展示出来


def test_cmdty_page_auto_source_and_price_line(env):
    """自动取数要标出来；有电价点的品种给点数/口径徽章，并把紫线数据注入图"""
    c, _ = env
    lh = _item('LH', '生猪', cmdty.GRADE_TIGHT, 33.3, warrant=None,
               own_auto_ok=True,
               factors=[{'key': 'own', 'name': '特有属性', 'weight': 10.0,
                         'score': 33.3, 'status': 'ok', 'weight_eff': 100.0,
                         'detail': '能繁母猪存栏 3780万头（2026年2季度末），'
                                   '为正常保有量 3750万头 的 100.8%（绿色区间(92%~103%)）'
                                   '·数据期 2026-06-30'}])
    dl = _item('DL', '电力', cmdty.GRADE_BAL, -18.4, warrant=None,
               index='sh561560', own_auto_ok=True,
               price_points=[{'date': '2026-01-31', 'value': 0.401, 'kind': '月度集中'},
                             {'date': '2026-02-28', 'value': 0.398, 'kind': '月度集中'},
                             {'date': '2025-12-31', 'value': 0.413, 'kind': '年度双边'}],
               price_series={'kind': '月度集中',
                             'dates': ['2026-01-31', '2026-02-28'],
                             'values': [0.401, 0.398]},
               factors=[{'key': 'momentum', 'name': '价格动量', 'weight': 15.0,
                         'score': -34.6, 'status': 'ok', 'weight_eff': 60.0,
                         'detail': '20日涨跌-1.8%(MA20下方)'},
                        {'key': 'own', 'name': '特有属性', 'weight': 10.0,
                         'score': 6.0, 'status': 'ok', 'weight_eff': 40.0,
                         'detail': '安徽电价 0.398元/千瓦时（月度集中），'
                                    '为长协基准 0.41元/千瓦时的 97.1%（低于基准→偏松）'}])
    cmdty.save_last(_report([lh, dl]))
    h = c.get('/cmdty').get_data(as_text=True)
    for key in ('自动取数', '安徽电价', '电价 2 点 · 月度集中', '共采集 3 项',
                '能繁母猪存栏 3780万头'):
        assert key in h, '缺: %s' % key
    assert '"price2"' in h and '"idx2"' in h        # 电价月线进了画图 JSON
    assert '月度集中' in h


def test_cmdty_run_manual(env, monkeypatch):
    c, _ = env
    calls = {}

    def fake_scan(cfg=None, refresh=False, data=None):
        calls['refresh'] = refresh
        return _report()

    monkeypatch.setattr(cmdty, 'scan_cmdty', fake_scan)
    r = c.post('/cmdty/run', data={'refresh': '1'}, follow_redirects=True)
    assert r.status_code == 200
    assert calls.get('refresh') is True
    assert (json.loads(open(cmdty.LAST_PATH, encoding='utf-8').read()))['n_items'] == 3


def test_cmdty_run_failure_flashes(env, monkeypatch):
    c, _ = env

    def boom(*a, **k):
        raise RuntimeError('接口断了')

    monkeypatch.setattr(cmdty, 'scan_cmdty', boom)
    h = c.post('/cmdty/run', data={}, follow_redirects=True).get_data(as_text=True)
    assert '商品监控运行失败' in h and '接口断了' in h


def _cfg_form(cd):
    """按页面表单形状拼提交数据（品种逐行 + present 标记）"""
    form = {'cmdty_present': '1', 'varieties_present': '1',
            'enabled_present': '1', 'auto_enabled_present': '1',
            'auto_skip_weekend_present': '1', 'only_changed_present': '1',
            'auto_time_present': '1'}
    for k in web.CMDTY_NUM_KEYS + web.CMDTY_INT_KEYS:
        if cd.get(k) is not None:
            form[k] = str(cd[k])
    for flag in ('enabled', 'auto_enabled', 'auto_skip_weekend', 'only_changed'):
        if cd.get(flag):
            form[flag] = 'on'
    if cd.get('auto_time'):
        form['cmdty_auto_time'] = cd['auto_time']
    for i, v in enumerate(cd.get('varieties') or []):
        tag = '_%d' % i
        form['v_present' + tag] = '1'
        form['v_code' + tag] = v.get('code') or ''
        form['v_name' + tag] = v.get('name') or ''
        form['v_unit' + tag] = v.get('unit') or '吨'
        if v.get('index'):
            form['v_index' + tag] = v['index']
        if v.get('warrant', True):
            form['v_warrant' + tag] = 'on'
        if v.get('spot_price') is not None:
            form['v_spot' + tag] = str(v['spot_price'])
        form['v_spotdate' + tag] = v.get('spot_date') or ''
        if v.get('own_kind'):
            form['v_ownkind' + tag] = v['own_kind']
            form['v_ownunit' + tag] = v.get('own_unit') or ''
            if v.get('own_value') is not None:
                form['v_ownvalue' + tag] = str(v['own_value'])
            if v.get('own_target') is not None:
                form['v_owntarget' + tag] = str(v['own_target'])
            form['v_owndate' + tag] = v.get('own_date') or ''
            form['v_owndir' + tag] = ('price' if (v.get('own_dir') or 1) < 0 else 'qty')
        if v.get('own_auto'):
            form['v_ownauto' + tag] = 'on'
        if v.get('price_pages'):
            form['v_pricepages' + tag] = '\n'.join(v['price_pages'])
        if v.get('price_points'):
            form['v_pricepoints' + tag] = v['price_points']
    return form


def test_cmdty_config_roundtrip(env):
    c, _ = env
    cd = cfg_mod.CMDTY_DEFAULT
    h = c.post('/cmdty/config', data=_cfg_form(cd), follow_redirects=True)
    assert h.status_code == 200
    after = cfg_mod.load_config()['cmdty']
    assert [v['code'] for v in after['varieties']] == [v['code'] for v in cd['varieties']]
    lh = [v for v in after['varieties'] if v['code'] == 'LH'][0]
    assert lh['own_kind'] == '能繁母猪存栏' and lh['own_target'] == 3750.0
    assert lh.get('warrant') is False             # 生猪仓单开关关着
    assert lh.get('own_auto') is True             # 能繁母猪自动取数默认开
    dl = [v for v in after['varieties'] if v['code'] == 'DL'][0]
    assert dl['index'] == 'sh561560' and dl.get('warrant') is False   # 电力走 ETF 代码
    assert dl['own_kind'] == '安徽电价' and dl['own_dir'] == -1        # 价↑=紧
    assert dl['price_pages'] and dl['price_pages'][0].startswith('https://')
    assert after['tight_min'] == 20.0 and after['warrant_days'] == 20
    assert after['auto_time'] == '17:30'


def test_cmdty_config_price_inputs_editable(env):
    """电价公告链接与月度手填可改可清；取消勾选自动取数就回退手填"""
    c, _ = env
    form = _cfg_form(cfg_mod.CMDTY_DEFAULT)
    i = [v['code'] for v in cfg_mod.CMDTY_DEFAULT['varieties']].index('DL')
    form['v_pricepages_%d' % i] = 'https://a.example/1.shtml\n  \nhttps://a.example/2.shtml'
    form['v_pricepoints_%d' % i] = '2026-09, 0.4012, 月度集中'
    j = [v['code'] for v in cfg_mod.CMDTY_DEFAULT['varieties']].index('LH')
    form.pop('v_ownauto_%d' % j)
    c.post('/cmdty/config', data=form)
    vs = cfg_mod.load_config()['cmdty']['varieties']
    dl = [v for v in vs if v['code'] == 'DL'][0]
    assert dl['price_pages'] == ['https://a.example/1.shtml', 'https://a.example/2.shtml']
    assert dl['price_points'] == '2026-09, 0.4012, 月度集中'
    lh = [v for v in vs if v['code'] == 'LH'][0]
    assert lh.get('own_auto') is False          # 关掉自动，用手填值

    # 再提交一次全清空：链接与手填都被抹掉（不残留旧值）
    form2 = _cfg_form(cfg_mod.load_config()['cmdty'])
    form2['v_pricepages_%d' % i] = ''
    form2['v_pricepoints_%d' % i] = ''
    c.post('/cmdty/config', data=form2)
    dl = [v for v in cfg_mod.load_config()['cmdty']['varieties'] if v['code'] == 'DL'][0]
    assert dl['price_pages'] == [] and dl['price_points'] == ''


def test_cmdty_config_row_delete_and_add(env):
    c, _ = env
    form = _cfg_form(cfg_mod.CMDTY_DEFAULT)
    n = len(cfg_mod.CMDTY_DEFAULT['varieties'])
    # 删掉 FG 一行（清空代码即删除），并在第一个空槽追加一行 AU
    for i, v in enumerate(cfg_mod.CMDTY_DEFAULT['varieties']):
        if v['code'] == 'FG':
            form['v_code_%d' % i] = ''
    form['v_present_%d' % n] = '1'
    form['v_code_%d' % n] = 'AU'
    form['v_name_%d' % n] = '沪金'
    form['v_unit_%d' % n] = '克'
    form['v_warrant_%d' % n] = 'on'
    c.post('/cmdty/config', data=form)
    after = cfg_mod.load_config()['cmdty']['varieties']
    codes = [v['code'] for v in after]
    assert 'FG' not in codes and codes[-1] == 'AU'
    assert len(codes) == len(cfg_mod.CMDTY_DEFAULT['varieties']) - 1 + 1


def test_cmdty_send_dryrun_logs(env):
    c, _ = env
    cmdty.save_last(_report())
    r = c.post('/cmdty/send', data={'dry': '1'}, follow_redirects=True)
    assert r.status_code == 200
    lines = [json.loads(x) for x in open(cmdty.LOG_PATH, encoding='utf-8') if x.strip()]
    assert lines and lines[-1]['dry'] is True and lines[-1]['kind'] == 'cmdty'
    assert '商品监控' in lines[-1]['text']


def test_cmdty_send_real_goes_autorun(env, monkeypatch):
    c, _ = env
    seen = {}

    def fake_run(cfg=None, manual=False, dry_run=False):
        seen['manual'] = manual
        seen['dry'] = dry_run
        return {'pushed': True, 'summary': 'ok'}

    monkeypatch.setattr(web.autorun, 'run_cmdty_once', fake_run)
    r = c.post('/cmdty/send', data={'dry': '0'}, follow_redirects=True)
    assert r.status_code == 200
    assert seen == {'manual': True, 'dry': False}
    assert '已推送' in r.get_data(as_text=True)
