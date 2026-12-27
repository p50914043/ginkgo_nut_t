# -*- coding: utf-8 -*-
"""飞书通知：支持两种通道
1) 自定义群机器人 Webhook（可选加签）
2) 企业自建应用机器人（tenant_access_token + im/v1/messages，可私聊直达个人）
"""
import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request

OPEN_BASE = 'https://open.feishu.cn/open-apis'
_token_cache = {}   # app_id -> (token, expire_at)


def _post(url, payload, headers=None, timeout=15):
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=body,
                                 headers=dict({'Content-Type': 'application/json'}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode('utf-8'))
        except Exception:
            return {'code': e.code, 'msg': str(e)}
    except Exception as e:
        return {'code': -1, 'msg': '%s: %s' % (type(e).__name__, e)}


def _get(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode('utf-8'))
        except Exception:
            return {'code': e.code, 'msg': str(e)}
    except Exception as e:
        return {'code': -1, 'msg': '%s: %s' % (type(e).__name__, e)}


# ---------------- 群机器人 Webhook ----------------

def gen_sign(secret, timestamp):
    """飞书自定义机器人"加签"算法：timestamp+"\n"+secret 作 key，空消息，SHA256 后 base64"""
    key = ('%d\n%s' % (timestamp, secret)).encode('utf-8')
    digest = hmac.new(key, b'', digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode('utf-8')


def send_webhook(webhook_url, title, lines, secret='', dry_run=False):
    """发送飞书文本消息；dry_run 仅打印，未配置地址则报错不静默"""
    text = title + '\n' + '\n'.join(lines)
    if dry_run:
        print('[通知-dry run]\n' + text)
        return {'code': 0, 'msg': 'dry_run', 'text': text}
    if not webhook_url:
        return {'code': -1, 'msg': '未配置飞书群机器人 Webhook', 'channel': 'webhook'}
    payload = {'msg_type': 'text', 'content': {'text': text}}
    if secret:
        ts = int(time.time())
        payload.update(timestamp=ts, sign=gen_sign(secret, ts))
    out = _post(webhook_url, payload)
    out.setdefault('channel', 'webhook')
    return out


# ---------------- 企业自建应用机器人 ----------------

def get_tenant_access_token(app_id, app_secret):
    """获取 tenant_access_token（进程内缓存，提前 5 分钟过期）"""
    if not app_id or not app_secret:
        return None, {'code': -1, 'msg': 'app_id/app_secret 未配置'}
    cached, exp = _token_cache.get(app_id, (None, 0))
    if cached and time.time() < exp:
        return cached, {'code': 0, 'msg': 'cached'}
    out = _post(OPEN_BASE + '/auth/v3/tenant_access_token/internal',
                {'app_id': app_id, 'app_secret': app_secret})
    if out.get('code') != 0:
        return None, out
    _token_cache[app_id] = (out['tenant_access_token'], time.time() + int(out.get('expire', 7200)) - 300)
    return out['tenant_access_token'], out


def app_send_text(app_id, app_secret, receive_id, title, lines,
                  id_type='open_id', dry_run=False):
    """应用机器人发消息（receive_id 可为 open_id / user_id / union_id / chat_id）"""
    text = title + '\n' + '\n'.join(lines)
    if dry_run:
        print('[通知-dry run]\n' + text)
        return {'code': 0, 'msg': 'dry_run', 'text': text}
    token, err = get_tenant_access_token(app_id, app_secret)
    if not token:
        err.setdefault('channel', 'app_bot')
        return err
    url = '%s/im/v1/messages?receive_id_type=%s' % (OPEN_BASE, id_type)
    out = _post(url, {'receive_id': receive_id, 'msg_type': 'text',
                      'content': json.dumps({'text': text}, ensure_ascii=False)},
                {'Authorization': 'Bearer ' + token})
    out.setdefault('channel', 'app_bot')
    return out


def app_list_chats(app_id, app_secret):
    """列出机器人已加入的群聊，便于获取 chat_id"""
    token, err = get_tenant_access_token(app_id, app_secret)
    if not token:
        return err
    out = _get(OPEN_BASE + '/im/v1/chats?page_size=100', {'Authorization': 'Bearer ' + token})
    if out.get('code') != 0:
        return out
    return {'code': 0, 'chats': [{'chat_id': c.get('chat_id'), 'name': c.get('name')}
                                 for c in (out.get('data') or {}).get('items', [])]}


def app_resolve_user_id(app_id, app_secret, mobiles=None, emails=None, id_type='open_id'):
    """手机号/邮箱 -> 用户 id（需应用开通"通过手机号或邮箱获取用户ID"权限）"""
    token, err = get_tenant_access_token(app_id, app_secret)
    if not token:
        return err
    url = '%s/contact/v3/users/batch_get_id?user_id_type=%s' % (OPEN_BASE, id_type)
    out = _post(url, {'mobiles': mobiles or [], 'emails': emails or []},
                {'Authorization': 'Bearer ' + token})
    if out.get('code') != 0:
        return out
    users = [{'input': u.get('mobile') or u.get('email'),
              'user_id': u.get('user_id'), 'name': u.get('name')}
             for u in ((out.get('data') or {}).get('user_list') or [])]
    return {'code': 0, 'users': users}


# ---------------- 统一入口 ----------------

def push(title, lines, cfg, dry_run=False, force_channel=None):
    """按配置自动选择通道：优先应用机器人，退回群机器人 Webhook"""
    channel = force_channel or cfg.get('notify_channel', 'auto')
    app_id = (cfg.get('feishu_app_id') or '').strip()
    app_secret = (cfg.get('feishu_app_secret') or '').strip()
    receive_id = (cfg.get('feishu_receive_id') or '').strip()
    wh = (cfg.get('feishu_webhook') or '').strip()

    want_app = channel in ('auto', 'app_bot') and app_id and receive_id
    if want_app or channel == 'app_bot':
        if not (app_id and app_secret and receive_id):
            return {'code': -1, 'msg': '应用机器人配置不全(app_id/app_secret/receive_id)', 'channel': 'app_bot'}
        return app_send_text(app_id, app_secret, receive_id, title, lines,
                             cfg.get('feishu_receive_id_type', 'open_id'), dry_run)
    if channel in ('auto', 'webhook'):
        return send_webhook(wh, title, lines, (cfg.get('feishu_webhook_secret') or '').strip(), dry_run)
    return {'code': -1, 'msg': '未知通道 %s' % channel}


def describe_channel(cfg):
    """返回当前生效通道的中文描述，供页面展示"""
    app_ok = bool(cfg.get('feishu_app_id') and cfg.get('feishu_app_secret') and cfg.get('feishu_receive_id'))
    wh_ok = bool(cfg.get('feishu_webhook'))
    ch = cfg.get('notify_channel', 'auto')
    if ch == 'app_bot' or (ch == 'auto' and app_ok):
        return '应用机器人(私聊/群聊)' if app_ok else '应用机器人(配置不全)'
    if ch == 'webhook' or (ch == 'auto' and wh_ok):
        return '群机器人Webhook' + ('+加签' if cfg.get('feishu_webhook_secret') else '')
    return '未配置(仅dry-run)'


def _chg(v):
    """涨跌幅统一写法：+1.20% / -0.80% / 无数据时空串"""
    if v is None:
        return ''
    return ('+%.2f%%' % v) if v >= 0 else ('%.2f%%' % v)


def _tip_line(x):
    """提示行：标记 + 一句话纪律 + 关键价位 + 为何这么提示（全程不出现仓位与金额）"""
    t = x.get('tip') or {}
    seg = []
    if t.get('pctb') is not None:
        seg.append('%%B %.2f' % t['pctb'])
    if t.get('stop_price') is not None:
        seg.append('硬止损位 %.2f' % t['stop_price'])
    if t.get('hold_days'):
        seg.append('第 %d/%d 日' % (t['hold_days'], t.get('max_hold') or 0))
    if t.get('action') in ('watch', 'bull_wait') and t.get('ma20') is not None:
        seg.append('MA20 %s · 量比 %s×' % (
            _px(t.get('ma20')), ('%.2f' % t['vol_ratio']) if t.get('vol_ratio') is not None else '-'))
    tail = (' ⚠️ ' + t['risk']) if t.get('risk') else ''
    return '   %s %s｜%s %s｜%s｜%s%s' % (
        x['name'], x['code'], t.get('mark', ''), t.get('action_cn', ''),
        ' · '.join(seg) or '-', t.get('reason', ''), tail)


def format_trend_message(date_str, trend, title_tag='趋势播报'):
    """盘后飞书播报：趋势概览 → 逐只行情+三态(强/弱) → 分级切换提醒 → 区间做T提示 → 酝酿中。

    trend 是 scan.build_trend_report 的结果。描述行情与分级提示，不给仓位与金额。
    """
    trend = trend or {}
    lines = ['%s %s｜盘后生成 · 只做行情识别与区间纪律提示，不接管下单' % (date_str, title_tag)]
    rows = trend.get('rows') or []
    lines.append('📊 趋势：%d 多头 · %d 空头 · %d 震荡（共 %d 只已判定，其中强趋势 %d 只）' % (
        trend.get('n_bull', 0), trend.get('n_bear', 0), trend.get('n_range', 0), len(rows),
        trend.get('n_strong_rows', 0)))
    if trend.get('n_tip'):
        lines.append('🎯 提示：%d 只到动作（🟢 买入 %d · 🔺 卖出 %d · 🛑 止损/回避 %d · 🟠 多头回踩 %d）' % (
            trend.get('n_tip', 0), trend.get('n_tip_buy', 0), trend.get('n_tip_sell', 0),
            trend.get('n_tip_stop', 0), trend.get('n_tip_watch', 0)))
    for x in rows:
        sg = x.get('segment') or {}
        span = ('本波段自 %s，第 %d 日' % (sg['start'], x['days'])) if sg.get('start') \
            else ('已持续 %d 日' % x['days'])
        ma = x.get('ma') or {}
        ind = x.get('ind') or {}
        extra = ''
        if x.get('kind') == 'range' and ind.get('pctb') is not None:
            extra = ' · 区间位置%%B %.2f' % ind['pctb']
        adx = x.get('adx')
        lines.append('   %s %s 收盘 %.2f%s ｜ %s ｜ %s ｜ MA20 %s / 慢线 %s · 斜率 %s%s%s' % (
            x['name'], x['code'], x['close'] or 0.0, _chg(x['chg_pct']),
            x.get('level_cn') or x['label_cn'], span,
            _px(ma.get('mid')), _px(ma.get('slow')),
            ('%+.2f%%' % ma['slope5']) if ma.get('slope5') is not None else '-',
            (' · ADX %.1f' % adx) if adx is not None else '', extra))
    strong = trend.get('strong_changed') or []
    momentum = trend.get('momentum_changed') or []
    changed = trend.get('changed') or []
    if strong:
        lines.append('🔴🔴 强信号｜震荡 → 趋势（历史未来 10 日有效性最高，已确认切换）')
        for x in strong:
            lines.append('   %s %s：%s → %s（%s）%s' % (
                x['name'], x['code'], x['prev_cn'], x['label_cn'], x['desc'],
                '' if x.get('strong') else '·当前偏弱'))
    if momentum:
        lines.append('🟡 动能变化｜趋势 → 震荡（方向性弱，只是减速信号）')
        for x in momentum:
            lines.append('   %s %s：%s → %s（%s）' % (
                x['name'], x['code'], x['prev_cn'], x['label_cn'], x['desc']))
    other = [x for x in changed
             if (x.get('grade') or {}).get('grade') not in ('strong', 'momentum')]
    if other:
        lines.append('⚪ 其它切换')
        for x in other:
            lines.append('   %s %s：%s → %s（%s）' % (
                x['name'], x['code'], x['prev_cn'], x['label_cn'], x['desc']))
    if not changed and rows:
        lines.append('今日无趋势变化：%d 只标的延续各自波段' % len(rows))
    tip_rows = trend.get('tips') or []
    if tip_rows:
        lines.append('🎯 提示｜第一纪律：趋势段停手（只给纪律提示，不接管下单）')
        for x in tip_rows:
            lines.append(_tip_line(x))
    hold_rows = trend.get('holds') or []
    if hold_rows:
        lines.append('🔵 区间持仓中（按上下沿与止损纪律走）')
        for x in hold_rows:
            lines.append(_tip_line(x))
    pending = trend.get('pending') or []
    if pending:
        lines.append('⏳ 酝酿中（新状态还没凑满确认天数，今日口径不变）')
        for x in pending:
            lines.append('   %s %s：当前%s，原始判定已转%s（连续 %d/%d 日）' % (
                x['name'], x['code'], x['label_cn'], x['pending_cn'],
                x['pending_days'], x['confirm_days']))
    quiet = trend.get('quiet') or []
    if quiet:
        lines.append('--- 未纳入判定：%s ---' % '、'.join(
            '%s(%s)' % (q['name'], q.get('status') or '-') for q in quiet))
    return lines


def _px(v):
    return ('%.2f' % v) if v else '-'


SELL_TITLE = '卖出通知工具｜估值/基本面/行业/社保与保险持仓 四路风险预警（只提示，不接管下单）'


def format_sell_message(date_str, report, title_tag='卖出预警'):
    """卖出预警推送：逐只列命中信号与依据；无预警时也要说一句，避免静默难辨。

    report 是 sellscan.scan_sell 的结果；只出风险预警，不算收益、不给仓位金额。
    """
    report = report or {}
    if report.get('disabled'):
        return ['%s %s｜工具已在因子配置中关闭，无内容可播' % (date_str, title_tag)]
    alerts = report.get('alerts') or []
    lines = ['%s %s｜🔴 红 %d · 🟡 黄 %d（共 %d 只在监控）｜只提示风险，不接管下单' % (
        date_str, title_tag, report.get('n_red', 0), report.get('n_yellow', 0),
        len(report.get('rows') or []))]
    from . import sellscan as _ss
    for r in alerts:
        q = r.get('quote') or {}
        lines.append('%s %s %s 收盘 %s%s' % (
            _ss.LEVEL_MARK.get(r['level'], ''), r['name'], r['code'],
            _px(q.get('close')), _chg(q.get('chg_pct'))))
        for k in 'abcd':
            sig = r.get(k) or {}
            if sig.get('level') and sig['level'] != 'none':
                lines.append('   %s｜%s' % (_ss.SIG_CN.get(k.upper(), k.upper()),
                                             sig.get('detail', '')))
    if not alerts:
        lines.append('今日无预警：%d 只标的四路信号均未触发' % len(report.get('rows') or []))
    errors = [r for r in (report.get('rows') or []) if r.get('error')]
    if errors:
        lines.append('--- 数据异常：%s ---' % '、'.join(
            '%s(%s)' % (e['name'], e['error'][:30]) for e in errors))
    lines.append('--- 数据截至 %s · 分位窗口与阈值见网页 /sell ---' % (date_str or '-'))
    return lines


PICK_TITLE = '因子选股工具｜基础/估值分位/股息/现金流 四段全A股筛选（只出清单与依据，不接管下单）'
PICK_INST_TITLE = '社保/保险新进扫描｜估算持仓成本高于现价的标的（现价已跌破机构成本，只出清单，不接管下单）'


def format_pick_message(date_str, report, title_tag='因子选股'):
    """因子选股推送：先给汇总（候选池/初筛存活/通过数），再逐只列通过项与依据。

    report 是 stockpick.scan_pick 的结果；只给清单与依据，不算收益、不给仓位金额。
    """
    report = report or {}
    if report.get('disabled'):
        return ['%s %s｜工具已在因子配置中关闭，无内容可播' % (date_str, title_tag)]
    rows = report.get('rows') or []
    passed = report.get('passed') or []
    lines = ['%s %s｜候选池 %d · 初筛存活 %d · 精筛 %d · 全部通过 %d（只给清单，不接管下单）' % (
        date_str, title_tag, report.get('n_pool', 0), report.get('n_basic', 0),
        report.get('n_enriched', 0), len(passed))]
    if not passed:
        lines.append('本次无标的全通过四段因子（%d 只进入精筛，均未满足全部条件）' % len(rows))
    for r in passed:
        lines.append('✅ %s %s｜%s·%s 市值%.0f亿 PE%.1f PB%.2f 股息%s' % (
            r['name'], r['code'], r.get('type_cn') or '-', r.get('industry') or '-',
            r.get('mcap') or 0, r.get('pe_ttm') or 0, r.get('pb') or 0,
            ('%.2f%%' % r['dy']) if r.get('dy') is not None else '-'))
        for c in (r.get('checks') or []):
            if c.get('status') == 'pass':
                lines.append('   · %s：%s' % (c.get('name'), c.get('detail')))
        na = [c.get('name') for c in (r.get('checks') or []) if c.get('status') == 'na']
        if na:
            lines.append('   ⚠️ 未核验：%s' % '、'.join(na))
    lines.append('--- 数据截至 %s · 阈值与分位窗口见网页 /pick ---' % (date_str or '-'))
    return lines


def format_inst_message(date_str, report, title_tag='社保保险新进'):
    """社保/保险新进推送：列机构类型/持股数/成本区间/现价/较成本幅度，仅给清单不给仓位金额。"""
    report = report or {}
    kept = report.get('rows') or []
    lines = ['%s %s｜报告期 %s · 新进命中 %d 只（共扫描 %d 条，只留成本高于现价＝现价已跌破机构成本）｜不接管下单' % (
        date_str, title_tag, report.get('date') or '-', report.get('n_kept', len(kept)),
        report.get('n_total', 0))]
    if not kept:
        lines.append('本次无“持仓成本高于现价”的社保/保险新进标的')
    for r in kept:
        lo, hi = r.get('cost_lo'), r.get('cost_hi')
        cost = ('成本 %s~%s' % (_px(lo), _px(hi))) if (lo and hi) else ('成本(隐含) %s' % _px(r.get('implied')))
        lines.append('%s %s｜%s 持股%s %s 现价 %s 较成本 %s' % (
            r['name'], r['code'], r.get('kind') or '-',
            ('%.0f股' % r['shares']) if r.get('shares') else '-',
            cost, _px(r.get('price')),
            _chg(r['gap_pct']) if r.get('gap_pct') is not None else '-'))
    lines.append('--- 成本为报告期隐含均价（市值/持股数）估算·区间取季度日K高低（日K取不到则只列隐含均价）· 详见网页 /pick ---')
    return lines


CMDTY_TITLE = '商品监控工具｜注册仓单/基差/期限结构/价格动量/产业指标 → 紧缺·平衡·过剩 标注（只标注状态，不预测价格、不接管下单）'


def _cmdty_px(v):
    """商品价格不带小数容易读：大额取整、中额一位，ETF/指数这类低价位留三位"""
    if not v:
        return '-'
    a = abs(v)
    if a >= 100:
        return '%.0f' % v
    if a >= 10:
        return '%.1f' % v
    return '%.3f' % v


def _pct_g(v):
    """权重等百分数按最短写法输出（35.0 → 35，缺配 → 0）"""
    try:
        return '%g' % float(v)
    except (TypeError, ValueError):
        return '0'


def format_cmdty_message(date_str, report, title_tag='商品监控'):
    """商品监控推送：先给汇总（各状态只数），再逐品种给评级徒章与五因子依据。

    report 是 cmdty.scan_cmdty 的结果；只标注紧缺/平衡/过剩，不给目标价、不算仓位。
    """
    report = report or {}
    if report.get('disabled'):
        return ['%s %s｜工具已在商品监控配置中关闭，无内容可播' % (date_str, title_tag)]
    items = report.get('items') or []
    head = ('%s %s｜%d 个品种：紧缺 %d · 平衡 %d · 过剩 %d · 未核验 %d'
            '（评分 %+.0f 以上紧缺，%+.0f 以下过剩）') % (
        date_str, title_tag, report.get('n_items', len(items)),
        report.get('n_tight', 0), report.get('n_bal', 0),
        report.get('n_loose', 0), report.get('n_na', 0),
        (report.get('thresholds') or {}).get('tight') or 20,
        (report.get('thresholds') or {}).get('loose') or -20)
    lines = [head]
    w = report.get('weights') or {}
    lines.append('规则：五因子加权 仓单%s%% · 基差%s%% · 期限%s%% · 动量%s%% · 特有%s%%，'
                 '各因子按“打满幅度”线性计 −100~+100（正分=紧缺）；'
                 '缺数据不补 0、记未核验，权重在可核验因子间归一化摊派；'
                 '特有属性分量/价：存栏低于目标=紧缺，电价高于基准=紧缺'
                 '（能繁母猪与安徽电价默认自动取数，拉不到回退手填）' % (
                     _pct_g(w.get('warrant')), _pct_g(w.get('basis')),
                     _pct_g(w.get('term')), _pct_g(w.get('momentum')),
                     _pct_g(w.get('own'))))
    if not items:
        lines.append('没有可展示的品种：监控清单为空或全部取数失败')
    order = {'紧缺': 0, '过剩': 1, '平衡': 2, '未核验': 3}
    ranked = sorted(items, key=lambda x: (order.get(x.get('grade'), 9),
                                          -(x.get('score') or 0)))
    for r in ranked:
        badge = '%s%s' % (r.get('grade') or '未核验',
                          (' %+.0f' % r['score']) if r.get('score') is not None else '')
        src = (' · 非期货品种，价格取自 %s' % r['index']) if r.get('index') else ''
        fs = r.get('factors') or []
        if sum(1 for f in fs if f.get('status') == 'ok') == 1 and fs:
            src += '（单因子生效，标注即该因子方向）'
        if r.get('price_points'):
            pkind = (r.get('price_series') or {}).get('kind')
            src += ' · 特有属性取安徽电价（%s%d 个点）' % (
                ('%s，' % pkind) if pkind else '', len(r['price_points']))
        elif r.get('own_auto_ok'):
            src += ' · 特有属性为自动取数'
        lines.append('【%s】%s %s｜现价 %s 元/%s 当日 %s · 仓单 %s%s' % (
            badge, r.get('name') or r.get('symbol') or '-', r.get('symbol') or '-',
            _cmdty_px(r.get('price')), r.get('unit') or '吨',
            _chg(r.get('day_chg_pct')) or '-',
            ('%.0f' % r['warrant']) if r.get('warrant') else '无仓单', src))
        for f in (r.get('factors') or []):
            if f.get('status') == 'ok':
                lines.append('   · %s(%s%%) %+.0f：%s' % (
                    f.get('name'), ('%g' % (f.get('weight_eff') or 0)),
                    f.get('score') or 0, f.get('detail')))
            else:
                lines.append('   ⚠️ %s 未核验：%s' % (f.get('name'), f.get('detail')))
    errs = report.get('errors') or []
    if errs:
        lines.append('取数异常：%s' % '、'.join(
            '%s(%s)' % (e.get('name') or e.get('symbol'), str(e.get('error'))[:40])
            for e in errs))
    lines.append('--- 仓单为交易所注册仓单（可交割显性库存，非全社会库存）；'
                 '生猪靠能繁母猪存栏判定（农业农村部季度末监测，季度发布、滞后约 1 个月）；'
                 '电力无场内期货：价格以电力ETF走势代理，特有属性用安徽长协/交易均价（元/千瓦时） ---')
    lines.append('--- 数据截至 %s · 权重与阈值见网页 /cmdty · 本标注不构成投资建议 ---' % (
        date_str or '-'))
    return lines
