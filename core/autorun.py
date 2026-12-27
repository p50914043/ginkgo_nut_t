# -*- coding: utf-8 -*-
"""盘后自动运行开关：内置定时线程，到点自动「更新数据 → 三态扫描 → 飞书趋势播报」一次

与 crontab 二选一（都开也不会重复：同一自然日只跑一次）。
交易日保护：拉到的最新数据日期不是今天（节假日/数据源滞后）时不推送，避免空跑打扰。
"""
import datetime as dt
import json
import os
import threading

from . import config
from . import scan as scan_mod
from .notifier import (push, format_trend_message, format_sell_message, SELL_TITLE,
                       format_pick_message, PICK_TITLE,
                       format_cmdty_message, CMDTY_TITLE)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PATH = os.path.join(BASE_DIR, 'data', 'autorun_state.json')
LOG_PATH = os.path.join(BASE_DIR, 'autorun.log')

_lock = threading.Lock()
_thread_lock = threading.Lock()
_thread = None
_stop = threading.Event()
TITLE = '趋势播报｜三态识别 + 切换分级提醒 + 区间做T纪律提示（只提示，不接管下单）'


# ---------- 状态读写 ----------

def load_state():
    try:
        with open(STATE_PATH, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def save_state(state):
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(STATE_PATH, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _now():
    """单一时钟入口：测试里 monkeypatch 它，避免“跨零点跑用例”时假失败"""
    return dt.datetime.now()


def _log(line):
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write('%s %s\n' % (_now().strftime('%Y-%m-%d %H:%M:%S'), line))
    except Exception:
        pass


def parse_hhmm(text):
    """'15:35' -> (15, 35)；非法返回 None"""
    try:
        h, m = str(text).strip().split(':')
        h, m = int(h), int(m)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h, m
    except Exception:
        pass
    return None


# ---------- 触发判断 ----------

def should_run(now=None, cfg=None, state=None):
    """返回 (是否该跑, 原因说明)"""
    now = now or _now()
    cfg = cfg or config.load_config()
    if not cfg.get('auto_run_enabled'):
        return False, '开关未启用'
    if now.weekday() >= 5:
        return False, '周末非交易日'
    hm = parse_hhmm(cfg.get('auto_run_time', '15:35'))
    if hm is None:
        return False, '触发时间格式非法(应为 HH:MM)'
    if (now.hour, now.minute) < hm:
        return False, '未到触发时间 %s' % cfg.get('auto_run_time')
    state = state if state is not None else load_state()
    today = now.strftime('%Y-%m-%d')
    if state.get('last_run_date') == today:
        return False, '今日已运行过'
    if state.get('last_skip_date') == today and not cfg.get('auto_run_retry'):
        return False, '今日已判定非交易日(不重试)'
    return True, '满足条件'


def latest_data_date(results):
    dates = [r.get('date') for r in results if r.get('date')]
    return max(dates) if dates else None


def should_run_pick(now=None, cfg=None, state=None):
    """周六选股触发判断：pick.enabled & auto_enabled、到 weekday/time、当周未跑。
    不受趋势播报的工作日 skip 限制（周末照常）。返回 (是否该跑, 原因)。"""
    now = now or _now()
    cfg = cfg or config.load_config()
    pk = cfg.get('pick') or {}
    if not pk.get('enabled', True):
        return False, '选股功能已关闭'
    if not pk.get('auto_enabled'):
        return False, '自动选股开关未启用'
    wd = int(pk.get('auto_weekday', 5))
    if now.weekday() != wd:
        return False, '非选股日(每周%s)' % '一二三四五六日'[wd]
    hm = parse_hhmm(pk.get('auto_time', '10:00'))
    if hm is None:
        return False, '触发时间格式非法(应为 HH:MM)'
    if (now.hour, now.minute) < hm:
        return False, '未到触发时间 %s' % pk.get('auto_time')
    state = state if state is not None else load_state()
    week = '%d-%02d' % now.isocalendar()[:2]   # ISO 年-周，当周只跑一次
    if state.get('last_pick_week') == week:
        return False, '本周已运行过'
    return True, '满足条件'


def run_pick_once(cfg=None, manual=False, dry_run=False):
    """跑一轮全市场因子选股并推送飞书；手动/自动都走这里，写 state 与日志。"""
    cfg = cfg or config.load_config()
    started = _now()
    try:
        from . import stockpick
        rep = stockpick.scan_pick(cfg, refresh=True)
        stockpick.save_last(rep)
    except Exception as e:
        _log('选股%s失败: %s: %s' % ('(手动)' if manual else '', type(e).__name__, str(e)[:120]))
        st = load_state()
        st.update(last_pick_result='失败', last_pick_note=str(e)[:80],
                  last_pick_at=started.strftime('%Y-%m-%d %H:%M:%S'))
        save_state(st)
        return {'pushed': False, 'error': str(e)[:120]}
    date_str = rep.get('date') or started.strftime('%Y-%m-%d')
    n_passed = len(rep.get('passed') or [])
    if rep.get('disabled'):
        _log('选股：pick 开关关闭，跳过推送')
        return {'pushed': False, 'skipped': True, 'reason': '开关关闭'}
    lines = format_pick_message(date_str, rep)
    res = push(PICK_TITLE, lines, cfg, dry_run=dry_run)
    ok = res.get('code') == 0
    pushed = ok and res.get('msg') != 'dry_run'
    summary = '候选池%d/初筛%d/精筛%d/通过%d 只 / 通道 %s / code=%s %s' % (
        rep.get('n_pool', 0), rep.get('n_basic', 0), rep.get('n_enriched', 0),
        n_passed, res.get('channel', '-'), res.get('code'), res.get('msg'))
    st = load_state()
    week = '%d-%02d' % started.isocalendar()[:2]
    st.update(last_pick_week=week if not manual else st.get('last_pick_week'),
              last_pick_date=date_str, last_pick_result='成功' if ok else '失败',
              last_pick_note=summary, last_pick_passed=n_passed,
              last_pick_pushed=pushed,
              last_pick_at=started.strftime('%Y-%m-%d %H:%M:%S'))
    save_state(st)
    _log(('手动' if manual else '自动') + '选股: ' + summary)
    return {'pushed': pushed, 'skipped': False, 'n_passed': n_passed,
            'summary': summary, 'report': rep, 'result': res}


def should_run_cmdty(now=None, cfg=None, state=None):
    """商品监控周期触发判断：cmdty.enabled & auto_enabled、到点、当日未跑。

    仓单与行情都是日更，默认限交易日跑（auto_skip_weekend）；返回 (是否该跑, 原因)。"""
    now = now or _now()
    cfg = cfg or config.load_config()
    cd = cfg.get('cmdty') or {}
    if not cd.get('enabled', True):
        return False, '商品监控已关闭'
    if not cd.get('auto_enabled'):
        return False, '自动监控开关未启用'
    if cd.get('auto_skip_weekend', True) and now.weekday() >= 5:
        return False, '周末非交易日'
    hm = parse_hhmm(cd.get('auto_time', '17:30'))
    if hm is None:
        return False, '触发时间格式非法(应为 HH:MM)'
    if (now.hour, now.minute) < hm:
        return False, '未到触发时间 %s' % cd.get('auto_time')
    state = state if state is not None else load_state()
    if state.get('last_cmdty_date') == now.strftime('%Y-%m-%d'):
        return False, '今日已运行过'
    return True, '满足条件'


def run_cmdty_once(cfg=None, manual=False, dry_run=False):
    """跑一轮商品监控并推飞书；手动/自动都走这里，写 state、日志与发送历史。

    自动运行时 only_changed 生效：没有任何品种状态变化就不推送（避免每天同话术打扰）。"""
    cfg = cfg or config.load_config()
    cd = cfg.get('cmdty') or {}
    started = _now()
    from . import cmdty
    try:
        prev = cmdty.load_last()
        rep = cmdty.scan_cmdty(cfg, refresh=True)
        cmdty.save_last(rep)
    except Exception as e:
        _log('商品监控%s失败: %s: %s' % ('(手动)' if manual else '',
                                       type(e).__name__, str(e)[:120]))
        st = load_state()
        st.update(last_cmdty_result='失败', last_cmdty_note=str(e)[:80],
                  last_cmdty_at=started.strftime('%Y-%m-%d %H:%M:%S'))
        save_state(st)
        return {'pushed': False, 'error': str(e)[:120]}
    if rep.get('disabled'):
        _log('商品监控：开关关闭，跳过推送')
        return {'pushed': False, 'skipped': True, 'reason': '开关关闭'}
    date_str = rep.get('date') or started.strftime('%Y-%m-%d')
    changes = cmdty.changed_grades(prev, rep.get('items'))
    cnt = '紧缺%d/平衡%d/过剩%d/未核验%d' % (
        rep.get('n_tight', 0), rep.get('n_bal', 0),
        rep.get('n_loose', 0), rep.get('n_na', 0))
    if (not manual) and cd.get('only_changed') and not changes:
        st = load_state()
        st.update(last_cmdty_date=started.strftime('%Y-%m-%d'),
                  last_cmdty_result='成功(未推)', last_cmdty_note='%s / 状态无变化' % cnt,
                  last_cmdty_pushed=False,
                  last_cmdty_at=started.strftime('%Y-%m-%d %H:%M:%S'))
        save_state(st)
        _log('自动商品监控: %s / 状态无变化，不推送' % cnt)
        return {'pushed': False, 'skipped': True, 'reason': '状态无变化',
                'report': rep, 'summary': cnt}
    lines = format_cmdty_message(date_str, rep)
    res = push(CMDTY_TITLE, lines, cfg, dry_run=dry_run)
    ok = res.get('code') == 0
    pushed = ok and res.get('msg') != 'dry_run'
    summary = '%s 品种 / 状态变化 %d / 通道 %s / code=%s %s' % (
        cnt, len(changes), res.get('channel', '-'), res.get('code'), res.get('msg'))
    st = load_state()
    today = started.strftime('%Y-%m-%d')
    st.update(last_cmdty_date=today if not manual else st.get('last_cmdty_date'),
              last_cmdty_data_date=date_str,
              last_cmdty_result='成功' if ok else '失败',
              last_cmdty_note=summary,
              last_cmdty_tight=rep.get('n_tight', 0),
              last_cmdty_loose=rep.get('n_loose', 0),
              last_cmdty_pushed=pushed,
              last_cmdty_at=started.strftime('%Y-%m-%d %H:%M:%S'))
    save_state(st)
    cmdty.append_log({'ts': started.strftime('%Y-%m-%d %H:%M:%S'),
                      'kind': 'cmdty', 'dry': dry_run, 'ok': ok,
                      'code': res.get('code'), 'msg': str(res.get('msg', ''))[:80],
                      'channel': res.get('channel', '-'),
                      'text': CMDTY_TITLE + '\n' + '\n'.join(lines)})
    _log(('手动' if manual else '自动') + '商品监控: ' + summary)
    return {'pushed': pushed, 'skipped': False, 'changes': changes,
            'summary': summary, 'report': rep, 'result': res}


def push_sell_alert(cfg=None, dry_run=False):
    """盘后自动任务在趋势播报之后追发的卖出预警：仅当出现红/黄信号时才推（0 预警当天不打扰）。
    受 sell_notify.enabled 总开关控制；扫描失败只记日志、不影响趋势播报。"""
    cfg = cfg or config.load_config()
    sn = cfg.get('sell_notify') or {}
    st = load_state()
    now = _now().strftime('%Y-%m-%d %H:%M:%S')

    def _record(pushed, n_alerts, note):
        st.update(last_sell_pushed=pushed, last_sell_alerts=n_alerts,
                  last_sell_note=note, last_sell_at=now)
        save_state(st)

    if not sn.get('enabled', True):
        _record(False, 0, '开关关闭')
        _log('卖出预警：sell_notify 开关关闭，跳过')
        return {'pushed': False, 'skipped': True, 'reason': '开关关闭', 'n_alerts': 0}
    try:
        from . import sellscan
        rep = sellscan.scan_sell(cfg, refresh=False)
    except Exception as e:
        _record(False, 0, '扫描失败 %s' % str(e)[:40])
        _log('卖出预警：扫描失败 %s: %s' % (type(e).__name__, str(e)[:120]))
        return {'pushed': False, 'error': str(e)[:120], 'n_alerts': 0}
    alerts = rep.get('alerts') or []
    n_red, n_yellow = rep.get('n_red', 0), rep.get('n_yellow', 0)
    if rep.get('disabled') or not alerts:
        note = '无触发（监控%d只）' % rep.get('n_monitor', 0)
        _record(False, 0, note)
        _log('卖出预警：%s，跳过推送' % note)
        return {'pushed': False, 'skipped': True, 'reason': '今日无红/黄预警',
                'n_alerts': 0, 'n_monitor': rep.get('n_monitor', 0)}
    note = '红%d/黄%d 共%d只' % (n_red, n_yellow, len(alerts))
    lines = format_sell_message(rep.get('date'), rep)
    res = push(SELL_TITLE, lines, cfg, dry_run=dry_run)
    ok = res.get('code') == 0
    pushed = ok and res.get('msg') != 'dry_run'
    _record(pushed, len(alerts), note)
    _log('卖出预警%s: %s -> 通道 %s code=%s' % (
        '(dry)' if dry_run else '', note, res.get('channel', '-'), res.get('code')))
    return {'pushed': pushed, 'skipped': False, 'n_alerts': len(alerts),
            'n_red': n_red, 'n_yellow': n_yellow, 'result': res}


# ---------- 执行 ----------

def run_once(cfg=None, force=False, manual=False):
    """跑一轮完整流程；force/manual=True 时忽略交易日保护并照常推送"""
    cfg = cfg or config.load_config()
    started = _now()
    with _lock:
        out = scan_mod.scan(cfg, refresh=True)
        trend = scan_mod.build_trend_report(out)
        date_str = trend['date']
        data_date = latest_data_date(out['results']) or date_str
        today = started.strftime('%Y-%m-%d')
        trading_day = data_date == today
        state = load_state()

        if not trading_day and not force:
            state.update(last_skip_date=today, last_result='跳过',
                         last_detail='最新数据日期 %s != 今日 %s，判定非交易日' % (data_date, today),
                         last_run_at=started.strftime('%Y-%m-%d %H:%M:%S'))
            save_state(state)
            _log('跳过推送: 非交易日 (数据日期 %s)' % data_date)
            return {'pushed': False, 'skipped': True, 'data_date': data_date, 'rows': 0}

        lines = format_trend_message(data_date, trend)
        res = push(TITLE, lines, cfg, dry_run=False)
        ok = res.get('code') == 0
        pushed = ok and res.get('msg') != 'dry_run'
        # 摘要里带上分级计数：页面/日志一眼能看出今天有没有强信号
        summary = ('趋势 多头%d/空头%d/震荡%d（今日变化 %d 只：🔴🔴 %d / 🟡 %d；酝酿 %d 只；提示 %d 只）'
                   '/ 未判定 %d 只 / 数据日期 %s / 通道 %s / code=%s %s' % (
            trend['n_bull'], trend['n_bear'], trend['n_range'],
            len(trend['changed']), len(trend['strong_changed']),
            len(trend['momentum_changed']), len(trend['pending']),
            len(trend.get('tips') or []),
            len(trend['quiet']), data_date,
            res.get('channel', '-'), res.get('code'), res.get('msg')))
        state.update(last_run_date=today, last_result='成功' if ok else '失败',
                     last_detail=summary, last_rows=len(trend['rows']),
                     last_trend='%d/%d/%d' % (trend['n_bull'], trend['n_bear'], trend['n_range']),
                     last_trend_changed=[x['name'] for x in trend['changed']],
                     last_strong_flips=len(trend['strong_changed']),
                     last_momentum_flips=len(trend['momentum_changed']),
                     last_tips=len(trend.get('tips') or []),
                     last_data_date=data_date,
                     last_pushed=pushed,
                     last_run_at=started.strftime('%Y-%m-%d %H:%M:%S'))
        if ok:
            state.pop('last_skip_date', None)
        save_state(state)
        _log(('手动' if manual else '自动') + '运行: ' + summary)
        return {'pushed': pushed, 'skipped': False, 'data_date': data_date,
                'rows': len(trend['rows']), 'summary': summary, 'trend': trend,
                'result': res}


# ---------- 线程控制 ----------

def loop(interval=30):
    while not _stop.is_set():
        try:
            cfg = config.load_config()          # 每轮重读，页面改开关立即生效
            due, why = should_run(cfg=cfg)
            if due:
                r = run_once(cfg)
                # 趋势播报后追发卖出预警（仅交易日、有红/黄才推）
                if not r.get('skipped'):
                    push_sell_alert(cfg)
            pdue, pwhy = should_run_pick(cfg=cfg)
            if pdue:
                run_pick_once(cfg)
            cdue, cwhy = should_run_cmdty(cfg=cfg)
            if cdue:
                run_cmdty_once(cfg)
        except Exception as e:
            _log('自动运行异常: %s: %s' % (type(e).__name__, e))
        _stop.wait(interval)


def any_scheduler(cfg):
    """三个定时任务任一开关打开就需要跑定时线程（只靠 auto_run_enabled 会误关选股/商品）"""
    pk = cfg.get('pick') or {}
    cd = cfg.get('cmdty') or {}
    return bool(cfg.get('auto_run_enabled') or pk.get('auto_enabled')
                or cd.get('auto_enabled'))


def start(cfg=None):
    """按当前配置启动守护线程（幂等）"""
    global _thread
    cfg = cfg or config.load_config()
    with _thread_lock:
        if not any_scheduler(cfg):
            _stop.set()
            _thread = None
            return False
        if _thread and _thread.is_alive():
            return True
        _stop.clear()
        _thread = threading.Thread(target=loop, name='autorun', daemon=True)
        _thread.start()
        _log('定时线程已启动 (每日 %s)' % cfg.get('auto_run_time', '15:35'))
        return True


def stop():
    global _thread
    _stop.set()
    t, _thread = _thread, None
    if t is not None and t.is_alive():
        t.join(timeout=2)
    return True


def status(cfg=None):
    """供页面展示的运行状态"""
    cfg = cfg or config.load_config()
    st = load_state()
    now = dt.datetime.now()
    due, why = should_run(now=now, cfg=cfg, state=st)
    pdue, pwhy = should_run_pick(now=now, cfg=cfg, state=st)
    cdue, cwhy = should_run_cmdty(now=now, cfg=cfg, state=st)
    pk = cfg.get('pick') or {}
    cd = cfg.get('cmdty') or {}
    return {'enabled': bool(cfg.get('auto_run_enabled')),
            'time': cfg.get('auto_run_time', '15:35'),
            'alive': bool(_thread and _thread.is_alive()),
            'last_run_date': st.get('last_run_date', '-'),
            'last_run_at': st.get('last_run_at', '-'),
            'last_result': st.get('last_result', '尚未运行'),
            'last_detail': st.get('last_detail', '-'),
            'last_rows': st.get('last_rows', 0),
            'sell_enabled': bool((cfg.get('sell_notify') or {}).get('enabled', True)),
            'last_sell_pushed': bool(st.get('last_sell_pushed', False)),
            'last_sell_alerts': st.get('last_sell_alerts', 0),
            'last_sell_note': st.get('last_sell_note', '-'),
            'pick_enabled': bool(pk.get('enabled', True)),
            'pick_auto': bool(pk.get('auto_enabled')),
            'pick_time': pk.get('auto_time', '10:00'),
            'pick_weekday': int(pk.get('auto_weekday', 5)),
            'last_pick_week': st.get('last_pick_week', '-'),
            'last_pick_date': st.get('last_pick_date', '-'),
            'last_pick_result': st.get('last_pick_result', '尚未运行'),
            'last_pick_note': st.get('last_pick_note', '-'),
            'last_pick_passed': st.get('last_pick_passed', 0),
            'pick_due': pdue, 'pick_why': pwhy,
            'cmdty_enabled': bool(cd.get('enabled', True)),
            'cmdty_auto': bool(cd.get('auto_enabled')),
            'cmdty_time': cd.get('auto_time', '17:30'),
            'cmdty_only_changed': bool(cd.get('only_changed')),
            'cmdty_n': len(cd.get('varieties') or []),
            'last_cmdty_date': st.get('last_cmdty_date', '-'),
            'last_cmdty_data_date': st.get('last_cmdty_data_date', '-'),
            'last_cmdty_at': st.get('last_cmdty_at', '-'),
            'last_cmdty_result': st.get('last_cmdty_result', '尚未运行'),
            'last_cmdty_note': st.get('last_cmdty_note', '-'),
            'cmdty_due': cdue, 'cmdty_why': cwhy,
            'next': ('今日 %s' % cfg.get('auto_run_time')) if due or why.startswith('未到') else '-',
            'why': why}
