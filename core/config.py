# -*- coding: utf-8 -*-
"""配置与股票清单读写

需求：判定层只做行情识别（三态 + 强/弱档），参数留三态判定 + 提示层 + 数据 + 盘后自动运行 + 飞书通道；
更早一轮的仓位/成本/网格/寻优类交易参数仍列为废弃键（OBSOLETE），读写两侧都会丢弃；
但提示层的 %B 上下沿、硬止损、最长持有日数现在是“区间纪律提示”的参数，不再属于交易记账。
"""
import os

import yaml

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, 'config.yaml')
STOCKLIST_PATH = os.path.join(BASE_DIR, 'stocklist.yaml')

# 卖出通知工具：标的类型 → 估值口径说明（判定在 core/sellscan.py，PEV 数据源缺失，保险暂用 PB 代理）
SELL_TYPES = ('value', 'bank', 'insurance', 'cycle')

# 选股工具：标的类型（与卖出通知共用口径，另加 financial 归入证券/信托等专项负债率）
PICK_TYPES = ('value', 'bank', 'insurance', 'cycle', 'financial')

# 选股因子（可配阈值）默认段：全 A 股两阶段筛选 + 每周六定时推送 + 社保保险手动扫描
PICK_DEFAULT = {
    'enabled': True,                 # 功能总开关（页面/推送）
    # 1 基础筛选
    'mcap_min': 100.0,               # 总市值(亿) > ，可配
    'require_non_st': True,          # 非ST，强制（界面只读）
    'soe_on': False,                 # 国央企背景，可选，默认关
    'roe_min': 10.0,                 # ROE(TTM) > ，可配
    'debt_max': 60.0,                # 资产负债率 < ，通用可配
    'debt_max_bank': 93.0,           # 银行单独，可配
    'debt_max_ins': 90.0,            # 保险单独，可配
    'pe_max': 20.0,                  # PE(TTM) < ，可配
    'bank_npl_max': 1.5,             # 银行不良率 ≤ ，强制项
    'bank_prov_min': 200.0,          # 银行拨备覆盖率 > ，强制项
    # 2 估值分位
    'pe_pct_max': 30.0, 'pe_pct_years': 5,              # 非金融 PE-TTM 5年分位 <30%
    'pb_pct_max_bank': 30.0, 'pb_pct_years_bank': 10,   # 银行 PB 10年分位 <30%
    'pev_pct_max_ins': 30.0, 'pev_pct_years_ins': 5,    # 保险 PEV(PB代理) 5年分位 <30%
    'pb_pct_max_cycle': 30.0, 'pb_pct_years_cycle': 10,  # 周期 PB 10年分位 <30%
    'cycle_gap_min': -10.0,          # 周期附加 (PE分位-PB分位) > -10
    # 3 股息
    'div_years': 3,                  # 连续 N 年分红，可配
    'dy_min': 3.5,                   # 股息率 > ，可配
    # 4 现金流
    'ocf_years': 3, 'ocf_ratio_min': 0.8,  # OCF/净利润 连续 N 年 >0.8，年数可配
    'fcf_years': 3,                  # FCF 连续 N 年为正，年数可配
    # 精筛规模：初筛存活只按快照顺序精筛前 enrich_max 只（每只约 4 个请求，当日有缓存后不重拉）
    'enrich_max': 500,
    # 触发/推送
    'auto_enabled': False, 'auto_time': '10:00', 'auto_weekday': 5,  # 周六=5
}

# 商品监控：默认盯的 9 个品种（code=东财期货品种码，大小写按交易所原生写法）
#   warrant=False 表示该品种不看注册仓单（生猪仓单常年不变、原油不在东财仓单表内）
#   spot_price 为现货价（手填，填了基差因子才计入）
#   own_* 为品种特有产业指标（生猪＝能繁母猪存栏，正常保有量 3750 万头）
#   index 为非期货品种的指数/ETF 代码（电力没有场内期货，用电力ETF 跟踪板块价格走势，
#         只有价格动量可核验，仓单/期限结构记未核验）
CMDTY_VARIETIES = [
    {'code': 'CU', 'name': '沪铜', 'unit': '吨', 'warrant': True,
     'spot_price': None, 'spot_date': ''},
    {'code': 'AL', 'name': '沪铝', 'unit': '吨', 'warrant': True,
     'spot_price': None, 'spot_date': ''},
    {'code': 'lc', 'name': '碳酸锂', 'unit': '吨', 'warrant': True,
     'spot_price': None, 'spot_date': ''},
    {'code': 'RB', 'name': '螺纹钢', 'unit': '吨', 'warrant': True,
     'spot_price': None, 'spot_date': ''},
    {'code': 'LH', 'name': '生猪', 'unit': '吨', 'warrant': False,
     'spot_price': None, 'spot_date': '',
     # 能繁母猪存栏自动取数（农业农村部季度末监测表，连正常保有量一起拿）；
     # 拉不到时回退下面手填的 own_value（own_target 只作为兜底基准）
     'own_auto': True, 'own_kind': '能繁母猪存栏', 'own_unit': '万头',
     'own_value': None, 'own_target': 3750.0, 'own_date': ''},
    {'code': 'JM', 'name': '焦煤', 'unit': '吨', 'warrant': True,
     'spot_price': None, 'spot_date': ''},
    {'code': 'SC', 'name': '原油', 'unit': '桶', 'warrant': False,
     'spot_price': None, 'spot_date': ''},
    {'code': 'FG', 'name': '玻璃', 'unit': '吨', 'warrant': True,
     'spot_price': None, 'spot_date': ''},
    {'code': 'DL', 'name': '电力', 'unit': '份', 'warrant': False,
     'index': 'sh561560', 'spot_price': None, 'spot_date': '',
     # 特有属性用安徽电价（元/千瓦时）：price_pages 是公告链接（自动解析各口径
     # 成交/出清均价），price_points 是月度手填行；own_dir=-1 表示电价高于基准=偏紧
     'own_kind': '安徽电价', 'own_unit': '元/千瓦时', 'own_value': None,
     'own_target': 0.41, 'own_date': '', 'own_dir': -1,
     'price_pages': ['https://shupeidian.bjx.com.cn/news/20260910/1512236.shtml'],
     'price_points': ''},
]

# 商品监控默认段：五因子权重 + 分段阈值 + 周期执行
CMDTY_DEFAULT = {
    'enabled': True,
    # 因子权重（页面显示为百分比，未核验因子的权重会自动归一化摊给其余因子）
    'w_warrant': 35.0, 'w_basis': 25.0, 'w_term': 25.0, 'w_mom': 15.0, 'w_own': 10.0,
    # 分级阈值：总分 ≥ tight_min → 紧缺；≤ loose_max → 过剩；之间 → 平衡
    'tight_min': 20.0, 'loose_max': -20.0,
    # 各因子的“打满”幅度（超过即按 ±100 计）
    'warrant_days': 20, 'warrant_full_pct': 15.0,
    'basis_full_pct': 3.0,
    'term_full_pct': 3.0,
    'mom_days': 20, 'mom_full_pct': 10.0,
    'own_full_pct': 12.0,
    'varieties': [dict(v) for v in CMDTY_VARIETIES],
    # 周期执行：交易日到点跑一轮（当日只跑一次）
    'auto_enabled': False, 'auto_time': '17:30', 'auto_skip_weekend': True,
    'only_changed': True,      # 状态与上次一致时自动运行不重复推送
}

DEFAULT_CONFIG = {
    # 三态行情识别（唯一判定层，只用均线）：MA20 与慢线的高低定结构，MA20 五日斜率定方向
    'regime': {
        'ma_fast': 5,           # 快线：界面展示与辅助用（判据以 MA20/慢线为准）
        'ma_slow': 60,          # 慢线：中期结构分界
        'slope_min': 0.3,       # MA20 的 5 日斜率阈值%(绝对值)：不到它就不算“强”趋势
        'confirm_days': 3,      # 滞回：新状态连续成立 N 个交易日才切换
        'adx_min': 25.0,        # ADX(14) 动能门槛：结构+方向都对但 ADX 不够 → 弱多头/弱空头
        'spike_days': 3,        # 毛刺过滤：持续不足 N 日的片段并入相邻主状态，不成波段
    },
    # 提示层（不改变三态判定）：只在震荡段给做T纪律提示，多头段给回踩介入提示
    't_trade': {
        'enabled': True,
        'buy_pctb': 0.10,       # 区间下沿：%B ≤ 此值给买入提示
        'sell_pctb': 0.90,      # 区间上沿：持仓中 %B ≥ 此值给卖出提示
        'stop_pct': 5.0,        # 硬止损：自提示买入当日收盘跌这么多就走
        'max_hold': 15,         # 最长持有交易日数，超了提示离场
        'pb_touch': 1.5,        # 多头回踩容差%：最低价距 MA20 这么近算“踩到”
        'vol_shrink': 0.8,      # 缩量：当日量比(20) 低于此倍数才算缩
    },
    # 卖出通知工具（信号 A 估值 / B 基本面 / C 行业与宏观 / D 社保保险减持）：只出预警，不接管下单
    'sell_notify': {
        'enabled': True,
        # 信号 A：估值分位预警（非金融 PE-TTM 5 年 / 银行 PB 10 年 / 保险 PB 代理 PEV 5 年 / 周期 PB 10 年）
        'a_yellow': 70.0,       # 历史分位 ≥ 此值 → 黄色预警（%）
        'a_red': 80.0,          # 历史分位 ≥ 此值 → 红色预警（%）
        'a_years_pe': 5,        # PE / PEV（代理）分位回看年数
        'a_years_pb': 10,       # PB 分位回看年数
        # 信号 B：基本面恶化（同源性分组，跨组才计数；任一组命中即黄色）
        'b_ocf_ratio': 0.5,     # 经营现金流/净利润 低于此值算现金流恶化（连续 2 期触发）
        'b_debt_up': 10.0,      # 资产负债率同比升超此值（百分点）
        'b_growth_gap': 30.0,   # 应收/存货平均增速 − 营收增速 超过此值（百分点）算显著超前
        'b_roe_years': 3,       # ROE 连降判定的年报份数（3 = 最近三个年度逐级下降）
        'b_div_drop': 30.0,     # 年度分红总额同比降超此 % 或取消 → 命中
        'b_red_groups': 3,      # 命中组数 ≥ 此值 → 升红色（默认要三组全中）
        # 信号 C：行业与宏观（行业指数回撤 × 同行业绩预警，双条件同时成立才预警）
        'c_dd_pct': 20.0,       # 行业指数自近期高点回撤阈值（%）
        'c_dd_days': 250,       # 近期高点回看交易日数
        'c_warn_days': 30,      # 业绩预警公告回看自然日数
        'c_warn_peers': 2,      # 同行发预警的公司数 ≥ 此值算“多家”
        # 信号 D：社保/保险减持
        'd_on': True,
        # 历史回测
        'bt_years': 3,          # 默认回测年数
    },
    # 选股工具（因子选股 + 社保保险新进扫描）：阈值可配，只给清单与依据，不给仓位金额、不接管下单
    'pick': dict(PICK_DEFAULT),
    # 商品监控工具（注册仓单/基差/期限结构/价格动量/产业指标 → 紧缺·平衡·过剩 标注）
    'cmdty': dict(CMDTY_DEFAULT),
    # 盘后自动运行：工作日到点自动「更新数据→扫描→飞书播报」一次，当日只跑一次
    'auto_run_enabled': False,
    'auto_run_time': '15:35',
    'auto_run_retry': False,     # 判定为非交易日后，本轮是否继续重试
    # 通知通道: auto(优先应用机器人) / app_bot / webhook
    'notify_channel': 'auto',
    'feishu_webhook': '',
    'feishu_webhook_secret': '',     # 群机器人"加签"密钥，未启用则留空
    'feishu_app_id': '',             # 企业自建应用 App ID
    'feishu_app_secret': '',         # 企业自建应用 App Secret
    'feishu_receive_id': '',         # open_id(ou_xxx) / user_id / union_id / chat_id(oc_xxx)
    'feishu_receive_id_type': 'open_id',
    'data_start': '2015-01-01',
}

# 已从工具中移除的废弃键（含更早一轮删掉的仓位/日内参数）：读入丢弃、写出不落盘
OBSOLETE = (
    'capital', 'cost_rate', 'fixed_t_amount', 'max_hold_days', 'sl_atr', 'tp_atr',
    'tp_part', 'trail_atr', 'entry_box_max', 'entry_pullback', 'adx_min', 'adx_max',
    'min_votes', 'redline_loss_pct', 'enable_base_filter', 'tier_thresholds', 'grid',
    'pos_frac', 'sizing_mode', 'exit_on_flip', 'close_stop_atr', 'intraday',
    'tier_max_positions',
)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding='utf-8') as f:
            user_cfg = yaml.safe_load(f) or {}
        for k, v in user_cfg.items():
            if k in OBSOLETE:
                continue                          # 已废弃的旧键不再读入，免得界面不显示却影响结果
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                merged = dict(cfg[k])
                merged.update({kk: vv for kk, vv in v.items() if kk in cfg[k]})
                cfg[k] = merged
            else:
                cfg[k] = v
    return cfg


def save_config(cfg):
    out = {k: v for k, v in cfg.items() if k not in OBSOLETE}
    for k, v in list(out.items()):
        if isinstance(v, dict):
            out[k] = {kk: vv for kk, vv in v.items() if kk in DEFAULT_CONFIG.get(k, {})}
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        yaml.safe_dump(out, f, allow_unicode=True, sort_keys=False)


def load_stocks():
    """股票清单：趋势识别只关心代码/名称；卖出预警额外用 type(估值口径)/index(行业指数)/enabled(纳入预警)
    三个字段（早期“单独维护一份 sellwatchlist”已合并到这份主清单，两功能共用）"""
    if not os.path.exists(STOCKLIST_PATH):
        return []
    with open(STOCKLIST_PATH, encoding='utf-8') as f:
        data = yaml.safe_load(f) or []
    out = []
    for item in data:
        code = str(item.get('code', '')).strip()
        if not code:
            continue
        stype = item.get('type') or 'value'
        out.append({
            'code': code,
            'name': item.get('name', '') or '',
            'type': stype if stype in SELL_TYPES else 'value',
            'index': str(item.get('index', '') or '').strip(),
            'enabled': bool(item.get('enabled', True)),
        })
    return out


def save_stocks(stocks):
    out = [{'code': str(s.get('code', '')).strip(),
            'name': s.get('name', '') or '',
            'type': (s.get('type') or 'value') if (s.get('type') or 'value') in SELL_TYPES else 'value',
            'index': str(s.get('index', '') or '').strip(),
            'enabled': bool(s.get('enabled', True))}
           for s in stocks if str(s.get('code', '')).strip()]
    with open(STOCKLIST_PATH, 'w', encoding='utf-8') as f:
        yaml.safe_dump(out, f, allow_unicode=True, sort_keys=False)


# 卖出预警不再单独维护清单：早期 load_sell_stocks/save_sell_stocks 一律映射到主清单（兼容旧引用）
load_sell_stocks = load_stocks
save_sell_stocks = save_stocks
