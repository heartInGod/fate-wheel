/* 系统配置「表格」模式的中文字段名（web/cfgform.js 使用）。
   L：通用字段名 → 中文；OV：同名字段在某份配置 / 某个父节点下含义不同时的覆盖，键为「配置名:父字段.字段」或「配置名:字段」
   （顶层字段的父字段为空，写成「配置名:.字段」）；ENUM：字符串取值 → 中文（下拉框显示中文，保存原值）；
   TERM：说明文字里出现的其他术语。
   没登记的字段按原名显示；配置里新增字段后在这里补一行即可。 */
(function () {
  const L = {
    version: '版本', enabled: '启用', mode: '运行模式', file: '文件', note: '备注', name: '名称', code: '代码',
    // system
    shadow_dir: '影子运行目录', daily_dir: '每日数据目录', db_path: '数据库路径', backup_keep_days: '备份保留天数',
    decide_not_before: '最早决策时间', web: '控制台', host: '监听地址', port: '端口', daemon: '后台进程', threads: '线程数',
    lookback_hours: '启动补偿回看（小时）', poll_seconds: '命令队列轮询（秒）', research: '深度研究', max_questions: '最多研究问题数',
    mcode_bin: 'MCode 程序路径', timeout: '超时', max_steps: '最多步数', run_as_user: '运行用户',
    // llm
    default: '主模型', fallback: '备用模型', provider: '接口类型', provider_env: '接口类型（环境变量）', base_url_env: '接口地址（环境变量）',
    model_env: '模型名（环境变量）', api_key_env: '密钥（环境变量）', headers_env: '请求头（环境变量）', anthropic_version: 'Anthropic 接口版本',
    timeout_s: '超时（秒）', max_retries: '最多重试次数', max_output_tokens: '最多输出 token', prefill_json: 'JSON 预填',
    prompt_cache: '提示词缓存', temperature: '温度', tasks: '各任务', premarket: '盘前', intraday: '盘中', review: '复盘', weekly: '周报',
    select_screen: '选股初筛', select_verdict: '选股逐只结论', select_final: '选股定稿', model_ref: '使用模型', max_seconds: '最长耗时（秒）',
    verdict_batch: '逐股每批只数', verdict_concurrency: '逐股并发数', verdict_max_steps: '逐股最多步数', verdict_max_seconds: '逐股最长耗时（秒）',
    decision_max_steps: '决策最多步数', analyze_max: '最多调用分析器次数', budget: '预算', daily_usd: '每日上限（美元）',
    per_call_input_tokens: '单次调用输入上限（token）', per_decision_tokens: '单次决策上限（token）', pricing_usd_per_mtok: '单价（美元 / 百万 token）',
    input: '输入', output: '输出', cache_read: '缓存读取',
    // notify
    channel: '通知渠道', wechat: '微信', bridge_url: '桥接地址', token: '令牌', feishu: '飞书', cli: '命令行工具', open_id: '接收人 open_id',
    // guards
    _default: '默认（未登记的作业）', premarket_watchdog: '盘前看门狗', close: '收盘', stock_selection: '周度选股', maintenance: '维护',
    calendar: '运行日历', trade_date: '业务日期', window: '时间窗', deadline: '截止时间', late_after_min: '算延迟（分钟后）', late_after: '算延迟（时点后）',
    base: '截止时间基准', dedup: '去重', precondition: '前置条件', force: '强制运行时放行',
    // holidays
    closed: '休市日期',
    // monitor
    interval_s: '个股采样间隔（秒）', market_interval_s: '大盘采样间隔（秒）', sample_windows: '采样时段', trigger_windows: '允许触发时段',
    policy: '触发策略', min_gap_min: '两次分析最小间隔（分钟）', merge_before_min: '临近固定时点并入（分钟内）', max_per_day: '每天最多触发次数',
    confirm: '连续确认次数', cooldown_min: '同规则冷却（分钟）', indices: '盯盘指数', rules: '盯盘规则',
    accumulation: '价稳资金进（吸筹）', volume_ignition: '放量启动', breakout: '带量突破', support_rebound: '回踩支撑企稳',
    persistent_inflow: '资金持续流入', breakdown: '带量破位', distribution: '主力出逃', plunge: '急跌', drift: '较上次分析偏移',
    limit_near: '逼近涨跌停', index_speed: '指数急动', index_drift: '指数较上次分析偏移', market_flow_turn: '两市主力资金拐点',
    breadth_shift: '涨跌家数突变',
    trigger: '触发分析', side: '方向', scope: '范围', window_min: '观察窗口（分钟）', min_yuan: '主力净额下限（元）',
    float_frac: '占流通市值下限', intensity: '主力强度下限', max_abs_ret_pct: '窗口涨跌幅上限 %', max_day_pct: '当日涨幅上限 %',
    wvr: '窗口量比下限', min_ret_pct: '窗口涨幅下限 %', limit_gap_pct: '距涨停至少 %', margin_pct: '越过幅度 %',
    near_above_pct: '支撑上方距离 %', near_below_pct: '支撑下方距离 %', rebound_pct: '从低点回升 %', up_frac: '上涨采样占比下限',
    min_drop_pct: '跌幅下限 %', atr_k: 'ATR 倍数', held_pct: '持仓偏移 %', watch_pct: '自选偏移 %', gap_pct: '距涨跌停 %',
    pct: '幅度 %', delta_yi: '资金变化（亿）', flip_min_yi: '翻转后至少（亿）', up_ratio_pp: '上涨占比变化（百分点）',
    sh000001: '上证指数', sz399006: '创业板指',
    // rules_params
    role_keywords: '角色关键词', reduce: '反弹减仓', t: '做T', add: '加仓', price_change_pct: '价格变化不到 % 算重复',
    min_amplitude_pct: '最小振幅 %', high_pos: '高抛日内位置下限', low_rebound_pct: '低吸回升 %', low_pos: '低吸日内位置上限',
    qty_frac: '数量占持仓比例', pair_min_pct: '成对价差下限 %', pair_amp_frac: '成对价差占振幅比例', pair_width_pct: '成对区间宽度 %',
    support_near_pct: '距支撑 %', drop_trigger_pct: '当日跌幅触发 %', cash_frac: '每次占可用资金比例', max_amount: '每次金额上限（元）',
    resist_near_pct: '距压力位 %', sell_frac: '卖出比例', stop: '止损', near_low_pct: '距日内低点 %', limit_guard_pct: '贴近跌停 %',
    alert: '异动', pct_abs: '日内涨跌幅绝对值 %', limit_near_pct: '距涨跌停 %', move_15m_pct: '较上一时点变化 %',
    premium: 'ETF 溢价', alert_pct: '溢价提醒线 %', default_max_pct: '默认溢价上限 %',
    market_pulse: '大盘资金脉搏', strong_ratio: '强档量比', watch_ratio: '关注档量比', watch_rebound_pct: '关注档指数回升 %',
    spike_vol_ratio: '急拉量比', spike_ret_15m: '急拉 15 分钟涨幅 %', shares_strong_pct: '份额强档 %', shares_watch_pct: '份额关注档 %',
    shares_watch_cum_pct: '份额 5 日累计关注档 %', sell_types: '卖出类信号', buy_types: '买入类信号',
    watch: '自选股买点', dip_rebound_pct: '低吸回升 %', dip_support_near_pct: '低吸距支撑 %', dip_min_pct: '低吸当日涨跌下限 %',
    dip_max_pct: '低吸当日涨跌上限 %', break_min_pct: '突破涨幅下限 %', break_max_pct: '突破涨幅上限 %', break_vol_ratio: '突破量比下限',
    break_pos: '突破日内位置下限', max_per_slot: '每个时点最多条数', lot: '每手股数', A: 'A 股', HK: '港股',
    codes: '按代码覆盖', stop_levels: '止损价位', warn_levels: '警戒价位', premium_max: '溢价上限 %', group: '分组', roles: '角色',
    auto: '动态阈值', max_stale_days: '过期天数', daily_change_pct: '单日变动上限 %', min_samples: '最少样本数', shrink_k: '收缩系数',
    regime_min_days: '分市况最少天数', ref_amount: '参考金额（元）', z: '置信系数 z', bounds: '搜索上下限',
    t_amp_k: '做T 振幅系数', t_reb_k: '做T 回升系数', t_pair_k: '做T 成对价差系数', t_high_pos: '做T 高抛位置', t_low_pos: '做T 低吸位置',
    add_reb_k: '加仓回升系数', add_sup_k: '加仓距支撑系数', add_drop_k: '加仓跌幅系数', red_reb_k: '减仓回升系数', red_res_k: '减仓距压力系数',
    wd_reb_k: '自选低吸回升系数', wd_sup_k: '自选低吸距支撑系数', wb_min_k: '自选突破涨幅系数', wb_vol: '自选突破量比', wb_pos: '自选突破位置',
    sizing: '仓位约束', kelly_frac: '凯利比例', max_trade_frac: '单笔上限（占总资产）', position_cap: '单只上限（占总资产）',
    cash_floor: '现金下限（占总资产）', max_positions: '长线仓最多只数', min_position_yuan: '最小持仓（元）', dust_yuan: '碎仓线（元）',
    min_ev_yuan: '单笔期望收益下限（元）',
    sleeves: '两仓', trade: '短线仓', core: '长线仓', budget_frac: '预算占总资产', min_move_pct: '目标波动 %', hold_days: '持有天数',
    target_weight: '每只目标仓位', screen: '筛选条件', min_cap_yi: '市值下限（亿）', roe_last_min: '上年 ROE 下限 %', roe_prev_min: '前年 ROE 下限 %',
    roe_ytd_min: '今年 ROE 下限 %', pe_max: 'PE 上限', debt_max: '负债率上限 %', min_orgs: '覆盖机构下限', valuation: '估值',
    pe_fair_min: '合理 PE 下限', pe_fair_max: '合理 PE 上限', buy_upside_pct: '买入所需空间 %', sell_all_ratio: '清仓价 / 目标价',
    eps_cut_pct: 'EPS 下调触发复查 %', cap_by_aim_max: '目标价不超机构最高', deep_loss_pct: '深套线 %', add_below_cost_pct: '加仓需低于成本 %',
    sell_min_profit_pct: '卖出最少盈利 %', cost_includes_buy_fee: '成本含买入费用',
    etf: 'ETF 长线评估', hist_min_years: '估值历史下限（年）', pe_hist_years: 'PE 回看年数', pe_abs_max: 'PE 异常上限',
    bad_share_max: 'PE 异常天数占比上限 %', earn_cagr_min: '盈利年化下限 %', earn_growth_cap: '长期增速上限 %', cyc_cap_pct: '周期修正上浮 %',
    min_scale_yi: '规模下限（亿）', min_amount_wan: '成交额下限（万）', fee_max_pct: '管理费上限 %', prem_max_pct: '场内溢价上限 %',
    earn_drop_review_pct: '盈利下滑触发复查 %', index_map: '估值指数对照', index: '估值指数', source: '来源', close_symbol: '点位代码',
    industry: '行业', min_members: '成员数下限', hot_min_score: '高景气分数线', cold_max_score: '低景气分数线', cache_days: '缓存天数',
    base_year_min: '基期最早年份', span_years: '跨度（年）', weights: '指标权重', rev_cagr3: '营收 3 年复合增速', np_cagr3: '净利 3 年复合增速',
    ytd_np_yoy: '今年净利同比', ret_1y: '行业指数 1 年涨幅', flow20: '20 日主力净流入占比', hot: '高景气覆盖', cold: '低景气覆盖',
    max_points: '政策分上限', stock_max_points: '个股政策分上限', full_raw: '满分对应原始分', min_weight: '最小有效权重',
    half_life_days: '半衰期（天）', speech: '讲话', presser: '发布会', regulation: '监管规定', document: '政策文件', funding: '资金落地',
    etf_industry: 'ETF 所属行业', eval: '信号评估', flat_band_pct: '持平区间 %', t_target_pct: '做T 目标波动 %', horizons: '跟踪交易日',
    lookback_days: '回看天数', summary_days: '汇总天数', market_regime: '大盘宽度闸门', ice_up_ratio: '冰点上涨占比 %',
    ice_ud_ratio: '冰点涨跌停比', weak_up_ratio: '弱势上涨占比 %', weak_ud_ratio: '弱势涨跌停比', strong_up_ratio: '强势上涨占比 %',
    strong_pct_rank: '强势成交额分位 %', low_pct_rank: '低迷成交额分位 %', big_out_yi: '大额净流出（亿）',
    // risk_policy
    scenarios: '情景', bear: '悲观', bull: '乐观', eps_factor: 'EPS 系数', pe_factor: 'PE 系数', limits: '风险限额',
    single_loss_frac: '单只亏损上限', portfolio_loss_frac: '组合亏损上限', group_weight_frac: '单组仓位上限', cash_floor_frac: '现金下限',
    drawdown: '回撤', watch_frac: '关注线', reduce_frac: '减仓线', exit_frac: '退出线', recovery_frac: '恢复线', stress: '压力测试',
    market_down_frac: '大盘下跌', group_down_frac: '分组下跌', etf_proxies: 'ETF 代理', quality: '代理质量', factor: '因子',
    factor_rules: '因子归并', experiments: '实验参数', trend: '趋势退出', ma_days: '均线天数', confirm_days: '确认天数',
    exit_fraction: '退出比例', recover_days: '恢复天数', profit: '移动止盈', activate_gain_frac: '启动浮盈', trailing_drop_frac: '回撤触发',
    time: '时间止损', review_days: '复查天数', min_return_frac: '最低收益', min_observation_days: '最少观察天数', slippage_bps: '滑点（基点）',
    // policy_signals
    events: '政策事件', id: '编号', date: '日期', type: '类型', title: '标题', url: '链接', local: '本地文件', industries: '行业',
    s: '分值', why: '理由', stocks: '个股',
    // core_sleeves
    asof: '截至日期', sleeve: '归属', value: '市值（元）',
    // universe
    exclude_st: '排除 ST', exclude_bj: '排除北交所', min_listing_days: '上市天数下限', min_total_mv_yi: '总市值下限（亿）',
    max_return_20d_pct: '20 日涨幅上限 %', require_trading: '要求正常交易', themes: '选股线索', only_themed: '只要命中线索的',
    min_np_yoy: '净利同比下限 %', min_rev_yoy: '营收同比下限 %', strong_sector: '强势行业', top_n: '取前几个行业',
    max_return_20d: '20 日涨幅上限 %', oversold: '超跌', max_drop_120d: '120 日跌幅至少 %', max_range_pos: '区间位置上限 %',
    min_return_5d: '5 日涨幅下限 %', sentiment: '新情绪', min_vol_5_60: '5 / 60 日量比下限', max_return_120d: '120 日涨幅上限 %',
    min_pts: '政策分下限', max_age_days: '事件有效天数', pools: '自定义池', concepts: '概念', selection: '观察池',
    watch_size: '观察池只数', sleeve_slots: '两仓名额', min_per_sleeve: '每仓至少', min_per_theme: '每类线索至少', screen_batch: '初筛每批只数',
    max_drill: '最多下钻只数', llm_concurrency: '模型并发数', kline_count: 'K 线根数',
    // sector_groups / registry
    groups: '关注分组', signals: '信号', lens: '视角', sources: '数据来源', cadence: '运行时机', analyzer: '分析提示词',
    compression: '压缩', hash_fields: '变化判断字段', numeric_delta: '数值变化阈值', brief_strength: '摘要强度线', always_full: '总传完整卡',
    event: '事件类',
  };

  const OV = {
    'monitor:.policy': '触发策略', 'monitor:.version': '版本',
    'rules_params:.dedup': '信号去重', 'rules_params:.reduce': '反弹减仓', 'rules_params:role_keywords.reduce': '减仓',
    'rules_params:role_keywords.t': '做T', 'rules_params:role_keywords.add': '加仓', 'rules_params:core.industry': '行业景气',
    'rules_params:industry.policy': '政策加分', 'rules_params:.watch': '自选股买点', 'rules_params:sizing.cash_floor': '现金下限（占总资产）',
    'rules_params:.sleeves': '两仓', 'rules_params:trade.force': '固定归属短线仓的代码', 'rules_params:core.force': '固定归属长线仓的代码',
    'rules_params:sleeves.force': '固定归属的代码',
    'rules_params:core.screen': '个股准入', 'rules_params:core.file': '复查结果文件',
    'rules_params:auto.file': '校准结果文件', 'rules_params:policy.file': '政策事件库文件', 'rules_params:index_map.code': '估值指数代码',
    'universe:.screen': '基础过滤', 'universe:themes.policy': '新政策利好', 'universe:themes.quality': '优质门槛',
    'universe:pools.codes': '补充代码', 'universe:pools.industries': '行业', 'universe:.selection': '观察池',
    'guards:window.base': '截止时间基准', 'guards:.version': '版本',
    'risk_policy:scenarios.base': '中性', 'risk_policy:etf_proxies.industry': '行业', 'risk_policy:.mode': '运行模式',
    'core_sleeves:.sleeves': '两仓归属', 'core_sleeves:sleeves.why': '理由',
    'registry:signals.scope': '范围', 'sector_groups:groups.industries': '行业',
  };

  const ENUM = {
    mode: {live: '正式运行', shadow: '影子验证'},
    channel: {feishu: '飞书', wechat: '微信'},
    side: {buy: '买入', sell: '卖出', both: '双向'},
    scope: {all: '持仓 + 自选', held: '仅持仓', market: '大盘', security: '个股', select: '选股'},
    calendar: {trading_day: '交易日', last_trading_day_of_week: '每周最后一个交易日', saturday: '周六', any_day: '每天'},
    trade_date: {run_day: '运行日', prev_trading_day: '运行日前一个交易日'},
    base: {run_day: '运行日'},
    dedup: {per_day: '每天一次', per_slot: '每个时点一次', per_week: '每周一次', none: '不去重'},
    sleeve: {core: '长线仓', trade: '短线仓'},
    model_ref: {default: '主模型', fallback: '备用模型'},
    type: {speech: '讲话', presser: '发布会', regulation: '监管规定', document: '政策文件', funding: '资金落地'},
    source: {csindex: '中证官网', danjuan: '蛋卷 + 新浪点位'},
    quality: {index_proxy: '指数代理', theme_proxy: '主题代理'},
  };

  // 说明文字里出现的其他术语（信号类型等，不是本配置的字段名）
  const TERM = {
    t_high: '做T高抛', t_low: '做T低吸', watch_dip: '自选低吸', watch_break: '自选突破',
    roles: '角色', lot: '每手股数', concepts: '概念', premarket: '盘前', intraday: '盘中',
  };

  window.FW_CFGLABELS = {L, OV, ENUM, TERM};
})();
