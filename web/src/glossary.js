// Local, reviewed definitions. No network or AI is involved in reading these entries.
import { normalizationIssues } from "./normalization.js";
const ACCOUNT = "docs/ACCOUNT_CONTRACT.md · lqw/engine.py";
const RESEARCH = "docs/RESEARCH_CONTRACT.md · lqw/research.py";
const ROLLING = "docs/ROLLING_RESEARCH.md · lqw/rolling_pipeline.py";
const DATA = "docs/INGESTION_CONTRACT.md · docs/INTERFACES.md";
const STRATEGY = "docs/STRATEGY_TEMPLATES.md · lqw/strategies.py";
const MACRO = "docs/MACRO_OVERLAY.md · lqw/macro_overlay.py";
const WORKER = "docs/WORKER_CONTRACT.md · docs/INTERFACES.md";
const FACTOR = "docs/FACTOR_CONTRACT.md · lqw/factors.py";
const NORMALIZATION = "docs/NORMALIZATION_CONTRACT.md · lqw/normalization.py";

function entry(id, title, summary, detail, options = {}) {
  return {
    id,
    title,
    summary,
    detail,
    unit: "不适用",
    example: "",
    caution: "缺失值不会按零处理；请同时查看原始记录和原因。",
    source: WORKER,
    aliases: [],
    keys: [],
    ...options,
  };
}

export const glossary = [
  entry("v04_workbench", "v0.4 研究与账户", "保存策略和资料版本，分别运行研究与独立模拟账户。", "全市场研究、手动 Python、每日计划和公司事件共用明确的版本与来源。历史探索保留资料限制，不能冒充当时保存或真实前瞻。计划在信号日冻结，模拟成交只处理已提交的固定指令；未知依据保留具体原因，不自动采用收益最高的策略。", { source: "docs/v04/EXECUTION_CONTRACT.md · docs/v04/PARTITIONED_INPUT_CONTRACT.md · lqw/v04_service.py" }),
  entry("historical_data_update", "历史资料更新", "通过已登记的请求额度更新原件，再导入和核验新的资料版本。", "该工作区保留原始响应、实际取得时间和旧版本。下载成功不等于全范围可研究，身份、交易日、价格、公司事件和规则仍分别核验；存在冲突或缺口时保留明细。", { source: "lqw/historical_data.py · lqw/multiyear_provider.py" }),
  entry("research_model", "真实数据＋研究假设", "数据质量已自动核对，历史未知项和模型假设分别保留。", "支持所选冻结资料已经核对通过的证券和日期；多年研究可以从2012年开始，具体范围见资料报告。候选名单或已下载资料不等于全部可以回测。缺失历史原始版本不等于拥有已证实的公开时点；次交易日开盘价和派息现金时序属于模型。关键价格、权益、身份或账目冲突仍阻断。", { source: "lqw/daily_contract.py · lqw/daily_research.py · lqw/multiyear_inputs.py", aliases: ["日频研究模式", "已有Tushare原始版本", "已冻结的AKShare核对资料目录", "研究策略名称", "策略规则"], keys: ["daily_research", "research_classification"] }),
  entry("cash_payment_timing", "派息现金何时可用于下单", "登记日持仓决定分红权益，现金到账时点决定最早能否用于买入。", "主方案在派息日收盘后、净值和信号计算前将应收转为现金，最早次交易日使用。替代场景假设派息日开盘前可用，两份结果均保留。两者都不是实际券商到账证明，也不保证收益大小排序。", { source: ACCOUNT, keys: ["cash_payment_timing"] }),
  entry(
    "normalization",
    "数据规范化检查",
    "把原始回执按证券、日期和已核对事实整理成可研究的数据。",
    "六类检查分别是身份、日历、原始价、公司行为、历史规则和当时可知。缺证据包也可生成缺口报告；任何关键缺口会阻断快照发布，不能删除问题证券后冒称全范围完成。行数预算超限会停止，不以截断结果替代完整数据。",
    {
      source: "lqw/normalization.py · lqw/app.py",
      aliases: [
        "检查原始数据并生成研究快照",
        "规范化报告",
        "本次规范化行数上限",
        "核验类别",
        "缺口原因",
        "缺口数量",
        "缺口样例",
      ],
      keys: [
        "normalization_id",
        "normalized_preview",
        "max_rows",
        "collection_ids",
        "base_collection_ids",
      ],
      unit: "预算为记录行数，不是网络请求次数",
    },
  ),
  entry(
    "evidence_pack",
    "来源证据包",
    "把历史事实、适用范围和来源原文件绑定在一起的资料版本。",
    "证据包保存证券身份、代码有效期、日历、规则、公司行为和公开时间等依据。获取时间是本机拿到文件的时间，不等于资料首次公开时间。文件指纹只证明内容未变；网址或正确哈希不自动证明事实真实、历史范围完整。来源预览只显示文字，不执行 HTML，截断或二进制时需核对完整本机原件。",
    {
      source: "lqw/evidence.py · lqw/normalization.py",
      aliases: [
        "用于核验的证据包",
        "本机证据包 JSON 路径",
        "来源标识",
        "来源网址",
        "来源获取时间",
        "来源文件指纹",
      ],
      keys: ["evidence_pack_id", "pack_sha256", "facts_sha256", "source_ids"],
    },
  ),
  entry(
    "vendor_code_mapping",
    "供应商历史返回码映射",
    "把某次下载中供应商返回的代码归到已核对的稳定证券身份。",
    "每条映射限定 provider、api、原返回 code、历史行日期范围及 collection_ids，并引用 source_refs 证据。当前 provider 为 tushare，api 指具体取数接口。供应商可能用新代码返回较早历史数据；这条映射只解释原始行属于哪只证券，不更改历史实际交易代码或别名生效日期。每份下载来源都独立核对。",
    { source: NORMALIZATION, keys: ["vendor_code_mappings"] },
  ),
  entry(
    "vendor_return_code",
    "供应商原返回代码",
    "原始接口行实际携带的证券代码，按原样保留。",
    "vendor_code_mappings 中的 code 与来源记录中的 raw_code 指供应商返回码。该代码可能用于回填较早历史行情；不能据此认定它在历史当日已经启用。历史当日交易代码另存为 trading_code，证券身份由有证据且范围匹配的映射或当时有效别名确定。",
    { source: NORMALIZATION, keys: ["raw_code"] },
  ),
  entry(
    "vendor_mapping_dates",
    "映射适用的历史行日期",
    "此供应商映射可以解释的原始历史数据日期范围。",
    "start_date 与 end_date 均包含在范围内，核对的是原始数据行所属日期，不是下载时间，也不是交易代码的启用和停用日期。代码别名的实际生效区间独立核验，不能为了接纳历史返回码而提前改写。",
    { source: NORMALIZATION, unit: "日期，含起止两端", keys: [] },
  ),
  entry(
    "vendor_mapping_sources",
    "映射绑定的下载与来源",
    "明确这条代码映射适用于哪些下载版本、依据哪些来源文件。",
    "collection_ids 绑定不可变原始采集版本；source_refs 引用证据包中的来源标识。相同代码、日期和数值来自另一份下载时，仍须独立核对来源身份，不能沿用首份记录的映射。来源存在或指纹一致只证明可追溯，不自动证明内容真实。",
    { source: NORMALIZATION, keys: [] },
  ),
  entry(
    "trading_code",
    "历史当日交易代码",
    "按证券身份和实际生效区间确定的当日交易代码。",
    "规范化预览与最终 bars 的 trading_code 取自该稳定证券在当日唯一有效的交易代码别名。供应商原返回码另存于来源链，二者可以不同。历史当日缺少唯一有效代码时阻断，不能直接用供应商新代码补上。",
    { source: NORMALIZATION, keys: ["trading_code"] },
  ),
  entry(
    "row_provenance",
    "逐行来源与身份核对记录",
    "保存这行数据来自哪里，以及怎样核对证券身份。",
    "row_provenance 是保留原文的 JSON 字符串。来源链记录下载版本、请求、回执、原始行位置、获取时间、接口、原返回码与原始行指纹；identical_row_sources 保留数值相同的其他来源，market_inputs 按接口列出输入行。identity_resolutions 记录采用供应商映射还是当时有效别名；采用映射时另存映射指纹、日期范围与证据引用。指纹只核对内容，获取时间不等于历史公开时间。",
    {
      source: NORMALIZATION,
      keys: [
        "row_provenance",
        "raw_row_sha256",
        "mapping_sha256",
        "identical_row_sources",
        "market_inputs",
        "identity_resolutions",
      ],
    },
  ),
  entry(
    "raw_scope_exclusion",
    "有证据的范围外原始记录",
    "保留并列明已证明不属于本次A股研究范围的原始行。",
    "当前只接受 instrument_type=b_share 的B股排除依据，逐条限定供应商、接口、原返回码、历史行起止日期、下载版本和来源文件；日期含两端，不是上市或退市日期。每份相同原始行的下载来源都须有匹配依据，不能据代码前缀或缺失数据自动排除，也不能排除已登记的A股身份。报告 count 与 rows 保存实际排除数量、原始行指纹、来源链及 exclusion_facts，原始下载记录不删除。",
    {
      source: `${NORMALIZATION} · lqw/scope_contracts.py`,
      keys: ["raw_scope_exclusions", "exclusion_facts", "exclusion_sha256"],
    },
  ),
  entry(
    "price_limit_decision",
    "无涨跌幅限制的采用记录",
    "说明某证券某日为何采用已核对的无涨跌幅限制事实。",
    "有来源依据的豁免状态为 unrestricted 时，规范化采用该事实，并独立核对当时公开时间。供应商仍返回的上下限原值与来源保存在 vendor_limits；vendor_limits_overridden 表示这些原值没有被采用，conflict 记录这项差异，不会改写原始下载。报告还保存采用依据 basis、来源引用与豁免指纹。多份供应商限价有歧义仍会阻断，不能用豁免掩盖来源冲突。",
    {
      source: NORMALIZATION,
      keys: [
        "price_limit_decisions",
        "adopted_status",
        "exemption_sha256",
        "vendor_limits_overridden",
        "vendor_limits",
      ],
    },
  ),
  entry(
    "evidence_review",
    "本机来源审查",
    "用户在当前机器核对来源与事实后保存的人工记录。",
    "必须分别核对六类资料，并登记原文、适用证券和日期范围。导入来源不会自动确认；规范化仍会检查字段和覆盖。迁移保留历史审查证据，但不会赋予新机器同样授权，新研究需要当地重新核对。修改选择或审查依据后需重新确认。",
    {
      source: "lqw/evidence.py · lqw/normalization.py · lqw/migration.py",
      aliases: ["来源证据包与本机人工审查", "本次审查依据与适用范围"],
      keys: [
        "local_review",
        "local_source_review",
        "source_review_confirmed",
        "review_note",
        "review_record_id",
        "reviewer_kind",
      ],
    },
  ),
  entry(
    "continuous_account",
    "跨年连续资金账户",
    "跨年保留现金与持仓，只在最初投入一次起始资金。",
    "测试年开始时按上一调参阶段冻结的模型日程切换，产生的实际订单仍经过费用、滑点、可卖与成交限制。不会为了换年强制清仓或重置现金。这组连续账户单独展示；正式家族统计仍使用年度独立重置账户的日收益，二者口径不能混用。",
    {
      source:
        "lqw/scheduled_models.py · lqw/rolling_pipeline.py · tests/test_continuous_models.py",
      keys: [
        "continuous_accounts",
        "model_schedules",
        "segments",
        "decision_from",
        "selected_through",
        "initial_reset_count",
        "forced_year_end_liquidation",
      ],
      caution:
        "连续不表示每个目标都已成交；停牌、拒单和待成交都会延续，并以账本为准。",
    },
  ),
  entry(
    "detail_store",
    "分块保存的完整明细",
    "把大量逐行记录保存为不可变文件，查看时只读取一页。",
    "账户曲线摘要和指标仍在运行结果中；完整权益持仓、信号、订单、成交、账本和标签按表分片。界面每页最多 100 行，不表示其余记录被删除。分页核对内容指纹、表名、行数；只导出此页与导出整个工作区范围不同。",
    {
      source: "lqw/detail_store.py · lqw/app.py · lqw/migration.py",
      aliases: ["按需查看完整明细表"],
      keys: [
        "detail_refs",
        "detail_counts",
        "detail_id",
        "manifest_id",
        "rows_included",
      ],
      caution:
        "读取失败不能改成空表或零交易；请核对原始错误。未载入全部页面也不影响原始明细保存。",
    },
  ),
  entry(
    "snapshot",
    "数据快照",
    "一次研究固定使用的数据版本。",
    "保存证券、交易日历、行情、规则和证据等输入。任务提交后引用该版本，后续新数据不会悄悄改变旧结果。",
    {
      source: DATA,
      aliases: [
        "不可变数据快照",
        "本次使用的快照",
        "滚动研究数据快照",
        "标签数据快照",
        "数据版本",
      ],
      keys: ["snapshot_id", "snapshot_hash"],
    },
  ),
  entry(
    "strategy_version",
    "策略版本",
    "保存后可追溯、不会被新修改覆盖的策略。",
    "回测引用明确的策略版本。修改或采用候选会创建新的版本，复算仍使用原版本。",
    {
      source: STRATEGY,
      aliases: ["基础策略版本", "每日观察的基线策略", "策略版本库", "策略"],
      keys: ["strategy_id", "baseline_strategy_id", "candidate_strategy_ids"],
    },
  ),
  entry(
    "name",
    "名称",
    "便于辨认资料的人工名称。",
    "名称不是唯一身份；同名记录仍应按其编号、版本和输入内容区分。",
    { aliases: ["版本名称", "策略名称"], keys: ["name"] },
  ),
  entry(
    "identity",
    "稳定证券身份",
    "识别同一证券的内部身份，不能只看当前代码。",
    "证券可能换码、退市或变更板块。历史记录必须用稳定身份和有效时间连接，不能把今天仍上市的股票当作过去全部股票。",
    {
      source: DATA,
      aliases: ["证券身份", "证券身份与目标权重（JSON）"],
      keys: ["security_id", "universe"],
      example: "DEMO_SH 是合成身份，不是真实可交易证券代码。",
    },
  ),
  entry(
    "weights",
    "目标权重",
    "希望某只证券占账户权益的比例。",
    "各证券权重非负、合计不超过 1；余下为现金。目标会经过股数、费用、预算和历史交易规则检查，实际成交后仓位不保证恰好等于目标。",
    {
      source: STRATEGY,
      unit: "小数比例；0.5 为 50%",
      keys: ["weights", "weight", "target_weights"],
      example:
        "100 万元账户、目标 0.5，表示目标市值约 50 万元，不代表立即成交。",
    },
  ),
  entry(
    "priority",
    "成交优先顺序",
    "多只证券同时调整目标时的固定排序。",
    "已声明的证券按给定顺序处理，未声明的按稳定身份排序。先冻结预算，不把随后卖出的预计回款借给新买单。",
    { source: STRATEGY, keys: ["priority"] },
  ),
  entry(
    "strategy_spec",
    "策略规格",
    "把策略写成可检查的明确规则。",
    "规格写清策略类型、证券、权重和参数；不支持或拼错的字段会被拒绝。保存后也不会自动运行。",
    {
      source: STRATEGY,
      aliases: [
        "可执行策略规格（JSON）",
        "数据声明与参数（JSON）",
        "明确采用的规则模板",
      ],
      keys: ["strategy", "suggested_spec", "spec", "template"],
    },
  ),
  entry(
    "chinese_draft",
    "中文策略草稿",
    "将明确提交的中文转成待核对的规则。",
    "必须明确买入、退出、仓位、信号与成交时点，并处理歧义。草稿不是已采用策略，人工确认后才进入策略校验。",
    {
      source: STRATEGY,
      aliases: ["中文经验原句", "中文经验与策略说明"],
      keys: ["original_text", "unresolved", "semantics_confirmed", "draft_id"],
    },
  ),
  entry(
    "python",
    "Python 源码",
    "由用户确认可信后在本机执行的策略程序。",
    "程序需定义 create_strategy(parameters) 并返回可响应收盘事件的策略。只读行情接口和独立后台进程不是恶意代码沙箱；不要把模型返回的代码直接当可信程序。",
    { source: STRATEGY, keys: ["source", "trusted_code_ack"] },
  ),
  entry(
    "lookback",
    "历史观察窗口",
    "计算规则时使用多少个过去已公开的观察值。",
    "窗口按观察值而非自然日计算。均线包含当日共 lookback 个收盘价；动量与波动率需要 lookback+1 个价格；量比的分母用此前 lookback 个成交股数，不含当日。固定均线规则只有收盘严格高于均线才给出目标权重。",
    {
      source: FACTOR,
      unit: "已公开观察值个数；合法范围按因子种类检查",
      aliases: ["均线天数", "均线窗口列表（逗号分隔）", "加入的均线因子"],
      keys: ["lookback"],
      example: "lookback=20 使用 20 个已知收盘价，不是 20 个自然日。",
    },
  ),
  entry(
    "warmup",
    "预热与历史窗口",
    "正式作决定前需要的历史行情长度。",
    "warmup 是最少预热记录，history_window 是允许读入的历史长度。历史不足时不能伪造信号；窗口不能小于预热期。省略历史窗口可能读取全部过去资料并增加内存。",
    {
      source: STRATEGY,
      unit: "交易日记录数",
      keys: ["warmup", "history_window"],
    },
  ),
  entry(
    "price_basis",
    "原始价与复权价",
    "账户撮合使用未复权的真实价格单位。",
    "当前合同要求原始行情；股息、送股及拆并股另由权益事件处理，防止再计一次收益。均线模板用原始价，除权可能影响信号。",
    {
      source: ACCOUNT,
      keys: ["price_basis", "adjustment", "raw_prices"],
      caution: "复权价格不能直接当作当时可成交价格；本软件不替用户猜复权口径。",
    },
  ),
  entry(
    "publication",
    "公开时点",
    "这条信息最早可以被策略使用的时刻。",
    "信息必须在决策时已经公开。数据对应的日期不等于实际发布时间；晚发布的信息不能倒填到过去。",
    {
      source: ACCOUNT,
      aliases: ["来源公开时间"],
      keys: [
        "known_at",
        "published_at",
        "end_published_at",
        "availability",
        "point_in_time",
      ],
    },
  ),
  entry(
    "required_fields",
    "数据字段声明",
    "策略明确要求哪些行情字段。",
    "当前策略接口只提供已经公开、合同支持的字段。缺少或尚未实现的财报、宏观字段会拒绝，不以默认数值补齐。",
    { source: STRATEGY, keys: ["required_fields"] },
  ),
  entry(
    "initial_cash",
    "初始资金",
    "账户从空仓开始时投入的现金。",
    "默认 100 万元是可修改的开发假设。年度独立账户和独立分段重新从这笔现金开始，不继承先前持仓。",
    {
      source: ACCOUNT,
      unit: "人民币元；输入十进制字符串",
      aliases: ["初始资金（元）", "起始资金（元）"],
      keys: ["initial_cash", "initial_equity"],
      example: '"1000000" 表示 100 万元。',
    },
  ),
  entry(
    "commission",
    "佣金",
    "每笔买卖按成交金额计算的经纪费用。",
    "佣金按费率计算，并受每笔最低佣金约束；每笔金额按人民币分四舍五入。默认万分之三只是开发假设。",
    {
      source: ACCOUNT,
      unit: "commission_rate 为小数费率；commission 为元",
      aliases: ["佣金率", "佣金比例"],
      keys: ["commission", "commission_rate"],
      example: "0.0003 为万分之三。",
    },
  ),
  entry(
    "minimum_commission",
    "最低佣金",
    "一笔成交至少收取的佣金金额。",
    "计算佣金时取按比例金额与最低佣金中较大者；默认每笔 5 元可配置。",
    {
      source: ACCOUNT,
      unit: "人民币元／笔",
      aliases: ["最低佣金（元）"],
      keys: ["minimum_commission"],
    },
  ),
  entry(
    "slippage",
    "滑点",
    "用固定价差模拟开盘代理成交的不利价格。",
    "买入在开盘价上加滑点，卖出减滑点，再按价格单位舍入。它是模型假设，不还原排队或真实冲击成本。零滑点和双倍滑点会重新执行账户，可能改变股数、拒单和费用。",
    {
      source: ACCOUNT,
      unit: "slippage_bps 为基点；1 基点=0.01%",
      aliases: ["单边滑点（基点）", "滑点敏感性", "研究结果与敏感性"],
      keys: ["slippage_bps", "slippage"],
      example: "10 基点为 0.1%；10 元开盘价的买入代理约为 10.01 元。",
    },
  ),
  entry(
    "participation",
    "参与率",
    "限制下一开盘整单规模的比例假设。",
    "上限根据 T 日已知成交股数乘该比例，在收盘时冻结。不会读取 T+1 全天成交量来决定其开盘能否成交；超过上限整单拒绝。",
    {
      source: ACCOUNT,
      unit: "小数比例；默认 0.01 为 1%",
      aliases: ["最大参与率", "成交量参与率", "历史成交量参与上限"],
      keys: ["max_participation"],
      caution: "它不是次日实际成交量占比，也不证明市场有此成交能力。",
    },
  ),
  entry(
    "execution",
    "日线开盘代理",
    "收盘决定目标，下个交易日开盘尝试成交。",
    "T 日按当时权益、原始价格与规则冻结股数、预算和规模上限；T+1 只用开盘已知条件检查。资金或规则不满足就整单拒绝，不临时缩单。",
    {
      source: ACCOUNT,
      aliases: [
        "执行模型",
        "执行合同",
        "账户参数（JSON，可配置样例假设）",
        "每日账户参数（JSON）",
        "本次回测参数",
      ],
      keys: ["execution", "parameters", "assumptions"],
    },
  ),
  entry(
    "frozen_budget",
    "冻结预算",
    "收盘时为一笔买单锁定的最大可用资金。",
    "只使用当时现金。次日卖出所得或其他订单拒绝后空出的预算，不会在同批次重新分配给它。",
    { source: ACCOUNT, unit: "人民币元", keys: ["frozen_budget"] },
  ),
  entry(
    "t_plus",
    "可卖日期与 T+",
    "买入后需经过规定交易日才允许卖出。",
    "可卖时点使用快照里的历史交易制度及交易日历；不是按自然日简单加天数。",
    {
      source: ACCOUNT,
      unit: "交易日",
      keys: ["t_plus", "sellable_date", "tradable_date"],
    },
  ),
  entry(
    "historical_rules",
    "历史交易制度",
    "当时有效的税费、数量、价格单位和可卖限制。",
    "按证券状态、板块和生效日期匹配。缺少、冲突或未核验的真实规则会阻断；不能把今天的规则套到全部历史。",
    {
      source: ACCOUNT,
      keys: [
        "historical_rules",
        "buy_min",
        "buy_step",
        "sell_step",
        "sell_odd_lot",
        "price_tick",
        "effective_from",
        "effective_to",
      ],
      caution:
        "各数量字段单位为股；price_tick 是元。真实规则不能用合成默认值认证。",
    },
  ),
  entry(
    "taxes",
    "税费",
    "已成交订单产生的佣金、印花税和过户费。",
    "佣金来自账户假设，法定税费来自快照中的历史规则；各项分别按人民币分四舍五入。当前收益扣交易税费和滑点，股息按税前处理。",
    {
      source: ACCOUNT,
      unit: "金额为人民币元；税率为小数",
      aliases: ["印花税", "过户费", "费用"],
      keys: ["fees", "fee", "stamp_tax", "stamp_tax_sell", "transfer_fee"],
    },
  ),
  entry(
    "dates",
    "日期范围",
    "这份输入或记录覆盖的开始和结束日期。",
    "使用实际交易日历确定参与计算的日期。自然日输入不证明区间内交易日齐全；结果中的实际日期范围可能受上市时间和所选区间约束。",
    {
      source: ACCOUNT,
      aliases: [
        "开始日期",
        "结束日期",
        "开始",
        "结束",
        "采集开始日期",
        "采集结束日期",
        "实际日期覆盖",
        "实际日期范围",
        "实际日期",
        "实际覆盖",
        "账户实际日期",
        "实际数据覆盖",
        "观察日开始",
        "观察日结束",
        "声明范围",
      ],
      keys: [
        "start_date",
        "end_date",
        "coverage",
        "scope",
        "anchor_start",
        "anchor_end",
      ],
    },
  ),
  entry(
    "date",
    "日期",
    "当前行记录对应的日期。",
    "信号日、执行日、观察日与标签到期日是不同角色，请按对应列名阅读。中文页面时间显示使用北京时间。",
    {
      aliases: ["时间", "本次研究日期", "观察日"],
      keys: ["date", "anchor_date"],
    },
  ),
  entry(
    "record_time",
    "保存时间",
    "本机保存或创建该记录的时间。",
    "它用于追溯版本，不等于行情或政策当时公开的时间，不能用来证明历史策略没有使用未来信息。",
    { aliases: ["创建时间"], keys: ["created_at", "saved_at", "updated_at"] },
  ),
  entry(
    "benchmark",
    "基准指数",
    "用作比较的固定参照序列。",
    "基准首个所需交易日收盘归一为 1。所需日期缺失或真实指数口径未确认时，超额指标不可计算，不自动换一个基准。",
    {
      source: ACCOUNT,
      aliases: ["基准指数代码（逗号分隔）", "基准净值"],
      keys: ["benchmark_codes", "benchmark", "benchmark_nav"],
    },
  ),
  entry(
    "total_return",
    "累计收益",
    "这段账户期末权益相对起始权益的变化。",
    "累计收益=期末权益÷起始权益−1。包括现金、持仓市值和股息应收的权益变化，扣已执行交易税费和滑点，股息税前。",
    {
      source: ACCOUNT,
      unit: "百分比，整个所选账户区间",
      keys: ["total_return"],
      example: "100 万变为 110 万，累计收益为 10%。",
    },
  ),
  entry(
    "annualized_return",
    "年化收益",
    "把当前累计变化按每年 252 个交易日折算。",
    "计算为 (期末权益÷起始权益)^(252÷日数)−1。它是比例折算，不是未来每年可以获得的收益。短样本极端折算溢出时给出原因。",
    { source: ACCOUNT, unit: "百分比／年", keys: ["annualized_return"] },
  ),
  entry(
    "excess_return",
    "累计超额",
    "账户净值相对基准净值的比例变化。",
    "主口径为策略累计净值÷基准累计净值−1，不是两个累计收益直接相减。任一所需基准日期缺失就不计算。",
    {
      source: ACCOUNT,
      unit: "百分比，所选账户区间",
      aliases: ["超额收益", "相对基准的超额收益"],
      keys: ["excess_return"],
      example: "策略涨 10%、基准涨 5%，累计超额约为 4.76%，不是 5%。",
    },
  ),
  entry(
    "max_drawdown",
    "最大回撤",
    "权益从此前最高点下跌的最大比例。",
    "逐日比较权益与此前最高权益，起始资金也算一个高点。显示正数表示下跌幅度；越大代表历史最大跌幅越深。",
    {
      source: ACCOUNT,
      unit: "百分比，所选账户区间",
      keys: ["max_drawdown"],
      example: "100 万降到 90 万且未有更大跌幅，最大回撤为 10%。",
    },
  ),
  entry(
    "drawdown_duration",
    "回撤持续天数",
    "权益低于此前最高点持续最久的交易日数。",
    "达到或超过前高时重新计数。期末尚未恢复的回撤也计入最长区间，不只统计已恢复的回撤。",
    {
      source: ACCOUNT,
      unit: "交易日，不是自然日",
      aliases: ["最长回撤天数"],
      keys: ["drawdown_duration_days"],
    },
  ),
  entry(
    "volatility",
    "年化波动",
    "日账户收益起伏幅度的年化表示。",
    "日收益使用样本标准差（分母 n−1），再乘根号 252。少于两个日收益样本不能计算。",
    { source: ACCOUNT, unit: "百分比／年化尺度", keys: ["volatility"] },
  ),
  entry(
    "sharpe",
    "夏普比率",
    "平均日收益相对日收益波动的比例。",
    "当前无风险收益假设为 0：日收益均值÷日收益样本标准差×根号 252。少于两个样本或日收益零波动时不可计算。",
    {
      source: ACCOUNT,
      unit: "无量纲",
      aliases: ["夏普"],
      keys: ["sharpe"],
      caution: "数值高不等于必然赚钱；零波动时不能写成无限大或零。",
    },
  ),
  entry(
    "closed_trades",
    "闭合交易",
    "同一证券从空仓建仓直到再次归零的完整周期。",
    "中间加仓和减仓都属于同一周期；期末仍有持仓的周期单独保存，不算闭合交易。",
    {
      source: ACCOUNT,
      aliases: ["闭合交易数", "已平仓交易数"],
      keys: ["closed_trades", "closed_trade_count", "open_trades"],
      unit: "完整持仓周期数",
    },
  ),
  entry(
    "win_rate",
    "闭合交易胜率",
    "已闭合交易中盈利周期所占比例。",
    "盈利闭合周期数÷全部闭合周期数；持平周期也在分母内。没有闭合周期时不可计算，不是胜率为零。",
    { source: ACCOUNT, unit: "百分比", keys: ["win_rate"] },
  ),
  entry(
    "profit_loss_ratio",
    "盈亏比",
    "平均盈利金额与平均亏损绝对金额之比。",
    "只对闭合周期计算。没有盈利周期或没有亏损周期时不可计算，不用零或无穷大补齐。",
    { source: ACCOUNT, unit: "倍", keys: ["profit_loss_ratio"] },
  ),
  entry(
    "turnover",
    "换手率",
    "买入与卖出成交金额合计相对日均权益的比例。",
    "本区间双边成交额合计÷本区间日均权益。当前没有年化，区间长短不同的值不能直接当年换手比较。",
    {
      source: ACCOUNT,
      unit: "百分比，整个区间，非年化",
      keys: ["turnover", "turnover_definition"],
    },
  ),
  entry(
    "exposure",
    "平均仓位",
    "每日持仓市值占当日权益比例的平均数。",
    "先按每天实际成交后的持仓市值÷权益，再取日均值。它不是策略声明的目标权重；拒单、价格变化和现金都会使两者不同。",
    { source: ACCOUNT, unit: "百分比", keys: ["average_exposure"] },
  ),
  entry(
    "total_cost",
    "总成本",
    "已成交税费与模型滑点成本的人民币合计。",
    "税费逐笔相加，滑点成本记录价格偏离开盘参考价造成的金额。账户已按含滑点的成交价格执行，展示时不能再从净值重复扣除。",
    {
      source: ACCOUNT,
      unit: "人民币元",
      aliases: ["成本", "年度成本合计"],
      keys: ["total_cost"],
    },
  ),
  entry(
    "slippage_cost",
    "滑点成本",
    "成交代理价格相对原始开盘价造成的金额差。",
    "用于解释固定滑点假设的影响。该价格影响已进入现金和持仓账户，不应再次扣减结果。",
    { source: ACCOUNT, unit: "人民币元", keys: ["slippage_cost"] },
  ),
  entry(
    "rejection_ratio",
    "拒单比例",
    "已执行或拒绝的订单中，被拒绝的比例。",
    "分母只含 filled 与 rejected 订单。挂起、取消等未进入这两类的订单不在分母。无此类订单时不可计算。",
    { source: ACCOUNT, unit: "百分比", keys: ["rejection_ratio"] },
  ),
  entry(
    "equity",
    "账户权益",
    "现金、持仓市值、现金应收和待到资产之和。",
    "每天核对权益与初始权益、已实现及未实现盈亏之间的恒等式。账本核对通过不表示已清仓，也不认证真实数据或外部平台对账。",
    {
      source: ACCOUNT,
      unit: "人民币元",
      aliases: ["账户账本", "账本核验"],
      keys: ["equity", "accounting_validated", "ledger"],
    },
  ),
  entry(
    "cash",
    "现金",
    "当前账户已经可用的现金余额。",
    "尚未到账的分红保留在应收项目。收盘冻结买单时不预借次日同批卖单回款。",
    { source: ACCOUNT, unit: "人民币元", keys: ["cash", "cash_after"] },
  ),
  entry(
    "market_value",
    "持仓市值",
    "所持股份按当前估值价格计算的总额。",
    "正常按收盘原始价估值；明确停牌时可沿用最后已知价格。公司行为当天停牌需明确除权参考价，否则阻断。",
    { source: ACCOUNT, unit: "人民币元", keys: ["market_value"] },
  ),
  entry(
    "receivables",
    "应收权益",
    "已确认享有、尚未到账或尚待入股的资产金额。",
    "权益曲线的 receivables 合计现金应收与待到资产。分红到账前保留应收，配股已付款未入股时保留等额资产，换股待到股份按明确参考价或已知收盘价估值。到账只是资产形式转换，不能再算一次收益。登记后卖出不会抹去已确认现金权益。",
    { source: ACCOUNT, unit: "人民币元", keys: ["receivables"] },
  ),
  entry(
    "shares",
    "股数",
    "订单、成交或持仓所包含的股份数量。",
    "数量规则依据当时证券制度。可卖股份需另看可卖时点，不保证全部持仓可立即卖出；不是统一按 100 股一手处理所有证券。",
    {
      source: ACCOUNT,
      unit: "股",
      aliases: ["持有股份", "可卖股份", "可卖股数"],
      keys: ["quantity", "positions", "available", "sellable"],
    },
  ),
  entry(
    "price",
    "价格",
    "当前记录使用的每股人民币价格。",
    "订单、成交和估值的时点不同，应同时查看日期与记录类型。账户成交价包含声明滑点并按最小价格单位舍入。",
    {
      source: ACCOUNT,
      unit: "人民币元／股",
      keys: ["price", "open", "high", "low", "close"],
    },
  ),
  entry(
    "amount",
    "金额",
    "当前记录的人民币金额。",
    "具体用途由列名和事件决定；成交额、现金和盈亏不可混为一项。金额计算使用十进制，每项费用按人民币分舍入。",
    {
      source: ACCOUNT,
      unit: "人民币元",
      aliases: ["成交额", "净额"],
      keys: ["amount", "notional", "gross", "net"],
    },
  ),
  entry(
    "side",
    "方向",
    "该订单或成交是买入还是卖出。",
    "本软件首版账户支持多头和现金；卖出代表减少现有股份，不能据此解释为融券做空。",
    { source: ACCOUNT, keys: ["side"] },
  ),
  entry(
    "orders",
    "订单与拒单",
    "收盘冻结、下一开盘检查的交易请求。",
    "请求不是成交。停牌、涨跌停、预算、可卖股份或数量规则不满足时整单拒绝，原数量及原因保留。",
    {
      source: ACCOUNT,
      aliases: ["全部订单与拒单原因", "订单编号"],
      keys: ["orders", "order_id"],
    },
  ),
  entry(
    "fills",
    "成交记录",
    "通过全部执行条件、实际写入模拟账户的交易。",
    "每笔保存股数、价格和税费。成交次数统计逐笔成交，不等于闭合持仓周期数。",
    {
      source: ACCOUNT,
      aliases: ["成交编号", "成交次数"],
      keys: ["fills", "fill_id", "fill_count"],
    },
  ),
  entry(
    "signal_date",
    "信号日期",
    "策略在此交易日收盘作出目标决定。",
    "只允许使用截至该收盘已经公开的信息。目标不等于同日收盘已经成交。",
    { source: ACCOUNT, keys: ["signal_date"] },
  ),
  entry(
    "execution_date",
    "执行日期",
    "冻结订单在此交易日开盘尝试成交。",
    "它通常是信号日之后的下一个交易日，仍须通过停牌、涨跌停、股份及预算检查。",
    { source: ACCOUNT, keys: ["execution_date"] },
  ),
  entry(
    "curve",
    "策略与基准净值",
    "将账户与基准统一为从 1 起步的走势。",
    "横轴为交易日期，纵轴为累计净值；1.1 表示相对各自起点上涨 10%。拖动底部滑块可查看局部，局部缩放不改变任何指标计算区间。缺失点不补值。",
    {
      source: ACCOUNT,
      aliases: ["策略净值"],
      keys: ["equity_curve", "nav", "net_value", "normalized_equity"],
    },
  ),
  entry(
    "periods",
    "分时期表现",
    "在不同日期段检查同一策略的表现。",
    "连续分段从完整账本切片并保留跨界持仓；独立分段从同额现金空仓重跑。两者起点、持仓和闭合周期统计不同，不能混合比较。",
    {
      source: ACCOUNT,
      aliases: ["时期", "连续分段", "独立分段"],
      keys: ["periods", "continuous", "independent", "period"],
    },
  ),
  entry(
    "labels",
    "研究标签",
    "观察日之后一段价格变化的研究记录。",
    "从 T+1 开盘至 T+h 收盘，h 为 1、3、5、7、10。它不是扣税费的账户收益，也不替代股票可卖规则。",
    {
      source: "lqw/labels.py · docs/RESEARCH_CONTRACT.md",
      aliases: [
        "逐日研究标签",
        "价格标签分类与逐行结果",
        "标签报告",
        "价格收益",
        "期限",
        "期限（交易日）",
      ],
      keys: ["horizon", "horizons", "label_horizons", "label_return"],
      unit: "期限为交易日；价格收益为比例",
    },
  ),
  entry(
    "label_maturity",
    "标签成熟",
    "标签所需的未来结束价格在截止时刻已可见。",
    "尚未到期或未来收盘还不可见时为 immature，数值为空；即使稍后有数据，也不能倒称先前已经可用。",
    {
      source: "lqw/labels.py",
      aliases: ["标签可见截止日期", "尚未成熟", "到期日期"],
      keys: ["as_of", "label_end", "end_at"],
      caution: "未成熟不等于零收益，也不等于亏损。",
    },
  ),
  entry(
    "label_validity",
    "标签有效性",
    "这一观察窗口是否满足价格研究口径。",
    "价格缺失、开始或结束停牌、退市或跨权益事件等情况，会按后端合同标记无效及原因；不是从总表删掉该证券。",
    {
      source: "lqw/labels.py",
      aliases: ["有效", "无效", "无效或未成熟原因"],
      keys: ["valid", "invalid", "immature"],
    },
  ),
  entry(
    "evidence",
    "证据等级",
    "说明数据来自合成测试还是已核验的真实资料。",
    "synthetic 只证明流程；real_unverified 是真实来源但核验不足；verified 还需完整质量合同通过才能进入正式账户。任务完成不能改变证据等级。",
    { source: ACCOUNT, keys: ["evidence"] },
  ),
  entry(
    "synthetic",
    "合成示例",
    "为验证计算和流程人工构造的数据。",
    "可用独立算例检查软件，但不能证明真实证券、历史覆盖、真实收益或全市场性能。",
    { source: DATA, keys: [] },
  ),
  entry(
    "real_unverified",
    "真实 · 未核验",
    "来自真实接口，但尚未满足完整回测合同。",
    "仍可能缺少历史身份、日历、权益事件、交易制度或公开时点。该等级永久不能直接进入账户回测。",
    { source: ACCOUNT },
  ),
  entry(
    "verified",
    "已核验数据",
    "已按明确数据合同逐项核验的真实快照。",
    "还需 quality.complete=true，身份、日历、原始行情、公司行为、历史规则、公开时点全部通过，成交量单位为股。这个状态不等于策略盈利或外部平台对账通过。",
    { source: ACCOUNT },
  ),
  entry(
    "quality",
    "数据质量检查",
    "列出资料是否满足特定研究入口的要求。",
    "原始接口请求成功、回执完整和数据可回测是不同层次。缺口必须逐项修复并留下证据，不能靠手动改状态绕过。",
    {
      source: DATA,
      aliases: [
        "质量",
        "快照覆盖与缺口",
        "关键质量缺口",
        "当前检查完整",
        "检查状态",
        "研究前的三个检查",
        "数据使用约束",
      ],
      keys: ["quality", "complete", "validated_contracts", "issues", "gaps"],
    },
  ),
  entry(
    "status",
    "状态",
    "说明这条记录目前处于哪一步。",
    "任务、接口、采集、标签与数据证据各有自己的状态。请按对象阅读；“完成”只表示相应处理流程结束，不代表数据认证、显著性通过或策略有效。",
    { aliases: ["本次检测", "采集状态"], keys: ["status"] },
  ),
  entry(
    "task_completed",
    "任务已完成",
    "后台已经结束此项任务并保存结果。",
    "结果内仍可能有统计阻断、原始数据未核验、零交易或其他限制。需分别查看证据等级、质量、账本和检验状态。",
    { aliases: ["已完成", "完成运行"] },
  ),
  entry(
    "task_active",
    "排队与运行",
    "任务已登记，或后台正在执行。",
    "排队不表示已开始计算。正在取消表示收到取消请求，最终是否取消以任务终态为准；不能把已完成任务回写成取消。",
    { aliases: ["排队中", "等待执行", "运行中", "正在取消", "进行中的任务"] },
  ),
  entry(
    "failure",
    "错误与缺失原因",
    "说明某个步骤为什么未能按合同完成。",
    "阻断表示关键输入或前提不满足；失败表示执行异常；中断可能留下已开始未结束的试验。保留原始代码与说明，修复原因后创建或继续任务，不靠删记录宣称通过。",
    {
      aliases: [
        "原因",
        "说明",
        "失败",
        "已阻断",
        "已中断",
        "未完成",
        "不可用",
        "无权限",
        "网络异常",
        "限流等待",
      ],
      keys: ["reason", "error", "code", "message", "unavailable", "warning"],
    },
  ),
  entry(
    "cancelled",
    "已取消",
    "执行已按取消请求停止。",
    "已发生的接口请求和保存证据仍保留；不能假定取消撤销了外部请求、费用或已写出的结果。",
    { keys: ["cancelled"] },
  ),
  entry(
    "zero_trades",
    "零交易",
    "账户运行期间没有实际成交。",
    "可能源于无信号、预热、拒单或其他已记录条件；页面不会替结果猜原因。仍可有完整账本，但胜率、盈亏比或拒单比例可能不可计算。",
    { source: ACCOUNT },
  ),
  entry(
    "collection",
    "原始数据采集",
    "按明确计划取得原始接口回执并保存检查点。",
    "每批有请求上限。中断后按同一计划继续，只补待处理请求；失败重试需明确选择。采集完成后仍须独立整理、核验成研究快照。",
    {
      source: DATA,
      aliases: [
        "可继续的真实原始数据采集",
        "要继续的采集计划",
        "原始请求已完成 · 尚未核验",
        "已保存部分原始数据",
      ],
      keys: ["job_id", "data_collections", "requests", "retry_failed"],
    },
  ),
  entry(
    "checkpoint",
    "检查点版本",
    "某个采集阶段留下的不可变进度记录。",
    "同一计划继续后会产生新检查点，原检查点不会覆盖。比较计划编号、进度和回执，才能确认究竟新增了什么。",
    { source: DATA, keys: ["collection_id", "checkpoint_id"] },
  ),
  entry(
    "request_budget",
    "本批最多请求次数",
    "此批允许发出的接口请求数量上限。",
    "当前数据采集每批 1 至 500 次；按请求而非返回行数计。重复和失败可能消耗请求预算，继续需要重新明确本批预算。",
    { source: DATA, unit: "次", keys: ["max_requests"] },
  ),
  entry(
    "receipts",
    "接口回执",
    "接口是否接受请求、返回多少行及错误的记录。",
    "接受请求但返回空结果，不等于证券不存在；行数达到接口上限，也不证明全量完整。脱敏回执用于核查权限与缺口。",
    {
      source: DATA,
      aliases: [
        "请求被接受",
        "返回行数",
        "返回上限",
        "接受但为空",
        "请求接受 · 空结果",
        "请求已接受",
      ],
      keys: ["receipts", "accepted", "rows", "row_count", "row_limit"],
    },
  ),
  entry(
    "progress",
    "进度",
    "已处理、待处理与阻断的数量摘要。",
    "进度表示任务处理量，不能推导预计耗时或真实资料已核验百分比。尝试次数包含重新尝试，可能大于成功请求数。",
    {
      source: DATA,
      aliases: ["已完成请求块", "待处理请求块", "受阻请求块", "已保存请求回执"],
      keys: ["progress", "pending", "completed", "blocked", "attempts"],
    },
  ),
  entry(
    "calendar",
    "交易日历",
    "指定市场哪些日期实际为交易日的证据。",
    "用于下一交易日、标签期限和可卖日计算。日期集合看起来连续或每年超过最低日数，仍不能自行认证真实日历没有漏日。",
    {
      source: DATA,
      keys: ["calendar", "calendar_validation"],
      aliases: ["缺失日期", "共同日期数"],
    },
  ),
  entry(
    "market_rows",
    "证券与行情行数",
    "本次请求或资料实际包含的证券及记录量。",
    "查看实际身份、日期覆盖和缺失列表；三只样本或两个日期端点不代表完整市场或完整年份。",
    {
      source: DATA,
      aliases: ["证券 / 行数", "日线行数", "请求证券", "实际请求证券"],
    },
  ),
  entry(
    "corporate_stages",
    "公司行为阶段",
    "分别记录登记、认购、权益确认、股份可卖与现金到账的时间和来源。",
    "登记阶段在盘后决策时核验；其他阶段在生效开盘前核验当时可知的条款。未来到账条款无需在登记时已公开，但生效时仍无法证明就停止。现金支付或可交易日期若非交易日，在下一交易日开盘处理；不会把登记、除权和到账合为同一天。",
    {
      source: "docs/CORPORATE_ACTIONS_V2.md · lqw/corporate_actions.py",
      keys: [
        "stages",
        "registration",
        "subscription",
        "entitlement",
        "cash_payment",
        "share_listing",
        "terms_sha256",
      ],
      caution: "阶段指纹只能防止内容变化，不能代替公告和适用日期证据。",
    },
  ),
  entry(
    "corporate_allocation",
    "公司行为数量与分配",
    "按登记旧股数量计算保留股份、新增股份与现金，并核对实际零碎分配。",
    "保留比例和追加比例都以登记旧股为单位：旧股 100、保留比例 2、追加比例 1，总数为 300。非整数股份默认停止；只能使用绑定当前登记数量的明确账户分配结果，不猜测全市场统一向下取整。配股数量还须对应认购价格和可用现金。",
    {
      source: "docs/CORPORATE_ACTIONS_V2.md · lqw/corporate_actions.py",
      keys: [
        "retained_ratio",
        "bonus_ratio",
        "cash_per_old_share",
        "shares_per_old_share",
        "fractional_allocation",
        "record_quantity",
        "retained_shares",
        "additional_shares",
        "cash_compensation",
        "subscription_price",
      ],
      unit: "股份为股；比例为每登记旧股数量；价格与现金以人民币计",
      caution:
        "改变初始现金或成交成本后，登记数量可能变化，不能套用另一账户的分配证据。",
    },
  ),
  entry(
    "share_exchange",
    "换股与待到股份",
    "旧持仓转换成明确的新证券权益，并延续原成本和持仓周期。",
    "新股到账前保留待到资产；目标有当日收盘价时按该价估值，否则需要明确参考价。可交易时才移入持仓，不把换股当成无成本的新买入。若已有目标证券持仓，合并原始成本、现金流和最早建仓日，同时保留原周期编号。",
    {
      source: "docs/CORPORATE_ACTIONS_V2.md · lqw/corporate_actions.py",
      keys: [
        "target_security_id",
        "carried_cost",
        "pending_share_valuation",
        "corporate_trade_cycles",
        "merged_into",
      ],
      caution:
        "旧证券退市不等于经济权益归零；缺少去向、数量或估值证据仍须停止。",
    },
  ),
  entry(
    "rights_issue",
    "配股处理选择",
    "账户实际享有配股权益时，预先选择停止、主动放弃或全额认购。",
    "默认 block：出现实际权益时先停止，等待确定。decline：主动放弃这项权益。subscribe_all_or_block：全额认购，钱不够就停止；只用认购开盘可用现金，不借用待成交卖单的未来回款，不减量、不透支。认购款转入待到资产，除权确认后入股，可卖日前保持锁定。",
    {
      source: "docs/CORPORATE_ACTIONS_V2.md · lqw/corporate_actions.py",
      aliases: ["持有配股权益时如何处理"],
      keys: ["corporate_action_policy", "rights_issue"],
      caution:
        "这是预先登记的账户决策，不能在看到结果后改变选择再声称原研究已固定。",
    },
  ),
  entry(
    "corporate_actions",
    "公司行为",
    "分红、联合送转、配股和换股等改变现金、股份或待到资产的事件。",
    "分阶段合同分别核对登记、权益确认、现金到账和股份可卖；配股另需预先选择认购或放弃。未知事件不能删除受影响证券后继续声称完整，也不能从复权因子反推补造事实。",
    {
      source:
        "docs/CORPORATE_ACTIONS_V2.md · lqw/corporate_actions.py · lqw/engine.py",
      keys: [
        "corporate_actions",
        "record_date",
        "ex_date",
        "pay_date",
        "amount_per_share",
        "ratio",
      ],
    },
  ),
  entry(
    "baseline",
    "基线",
    "预先固定、用于比较候选的参照账户或策略。",
    "基线与候选需使用同一快照、账户假设和完整共同日期。生成均线消融家族时使用每日固定权重基线，避免把再平衡变化混入因子效果。",
    {
      source: ROLLING,
      aliases: ["基线回测", "基线或候选", "加入前"],
      keys: ["baseline", "baseline_run_id"],
    },
  ),
  entry(
    "candidate",
    "候选",
    "同一研究家族中预先登记、等待验证的策略。",
    "必须保留全部已登记候选及失败尝试，不能只挑成功或盈利的结果。成为候选不表示自动采用，采用会创建新策略版本。",
    {
      source: RESEARCH,
      aliases: [
        "等待人工采用的候选",
        "有限候选策略集合",
        "完整候选家族",
        "加入后",
      ],
      keys: ["candidates", "candidate", "candidate_id", "candidate_family"],
    },
  ),
  entry(
    "family",
    "试验家族",
    "一次共同统计校正所覆盖的完整候选集合。",
    "预先冻结成员、顺序和版本。看过结果后改规则是新研究，不应换日期或删失败候选来重置检验。",
    {
      source: RESEARCH,
      aliases: ["试验家族名称", "冻结一批研究", "生成完整单因子与成对家族"],
      keys: ["family_id", "max_depth"],
    },
  ),
  entry(
    "protocol",
    "研究协议",
    "执行前固定的候选、账户、选择规则和预算。",
    "任何候选或年份超出预登记预算会整项停止，不暗中截断范围。协议编辑后需重新确认适用假设。",
    {
      source: ROLLING,
      aliases: [
        "候选、费用、选择规则与预算（JSON）",
        "统计检验协议（JSON）",
        "冻结滚动研究协议",
      ],
      keys: ["protocol", "protocol_hash"],
    },
  ),
  entry(
    "rolling",
    "滚动研究",
    "按过去训练、随后调参、再后测试的时间顺序评估。",
    "按三年／一年／一年移动窗口。训练只用保留的训练观察值；每个测试年前冻结所有候选的调参选择，不能用测试年结果倒改选择。是否实际拟合由 training_mode、fit_performed 和冻结产物共同说明。",
    {
      source: ROLLING,
      aliases: [
        "滚动执行与外层结果",
        "三年历史",
        "外层年",
        "测试年",
        "对应测试年",
        "外层账户日期",
        "调参账户日期",
        "调参年全部参数试验",
        "已形成外层折数",
      ],
      keys: ["folds", "test_year", "train_years", "tune_year", "account_dates"],
    },
  ),
  entry(
    "training",
    "训练处理",
    "在训练段估计参数或仅校验固定规则输入的记录。",
    "fixed_no_fit 表示固定规则不进行拟合，fit_performed=false 不能称为模型训练成功。train_only 在训练段依次拟合缺失值中位数、均值与总体标准差、转换后分位阈值；按所有登记标签期限清除跨界日期。调参和测试只应用冻结参数，不重新估计。",
    {
      source: FACTOR,
      keys: [
        "training_mode",
        "fit_performed",
        "training",
        "fits",
        "retained_anchors",
      ],
    },
  ),
  entry(
    "training_observations",
    "训练证券日样本数",
    "训练期逐日、逐证券送入因子拟合的观察数。",
    "在清除跨界日期后的训练期，每个保留日期中已登记且存在于当日上下文的证券计一次。因子值缺失的证券日仍包含在总数中；每个因子的 valid_observations 与 missing_observations 另记有效和缺失数量。它不是交易日数、成交笔数，也不表示训练有效性已经得到证明。",
    { source: FACTOR, unit: "证券日", keys: [] },
  ),
  entry(
    "return_observations",
    "日收益样本数",
    "账户指标或已对齐比较实际采用的日收益观察数。",
    "账户 metrics 中记录本账户日收益数量；研究 statistics 与描述性比较使用完整共同测试日期的数量；连续账户摘要记录全测试期日期数量。按日计数，不乘证券数量，也不代表独立样本数或统计假设已经成立。",
    {
      source: `${ACCOUNT} · ${ROLLING} · ${RESEARCH}`,
      unit: "交易日",
      keys: [],
    },
  ),
  entry(
    "factor",
    "通用因子",
    "按当时已公开行情计算的每证券数值。",
    "可用字段、动量、均线偏离、波动率、量比，或明确确认可信的 Python。因子值本身不是账户收益，也不是未来价格标签。生成器登记全部单因子和两两同时满足组合，未知类型会被拒绝。",
    {
      source: FACTOR,
      aliases: [
        "因子候选输入方式",
        "通用因子候选（JSON）",
        "加入的因子",
        "因子 A",
        "因子 B",
      ],
      keys: ["factors", "factor"],
    },
  ),
  entry(
    "factor_condition",
    "因子条件组合",
    "比较因子值后决定是否设置已登记目标权重。",
    "all 要求全部明确满足；any 至少一项明确满足；not 对未知取反仍为未知。未知按 invalid_policy 选择现金目标或停止账户。现金目标不保证当日卖出，仍须通过真实可卖与成交检查。",
    {
      source: FACTOR,
      keys: [
        "condition",
        "all",
        "any",
        "not",
        "op",
        "threshold",
        "invalid_policy",
      ],
      caution: "缺失值不是零；未知条件取反也不能变为买入。",
    },
  ),
  entry(
    "factor_preprocessing",
    "因子预处理",
    "只在训练期估计、之后冻结的填缺与数值转换。",
    "train_median 用训练有效值中位数填缺；train_zscore 用训练均值和总体标准差转换；train_quantile 在转换后的训练值上用线性插值确定分位阈值。零方差、整列无效或溢出会停止家族。invalid 和 none 分别保留缺失、不转换。",
    {
      source: FACTOR,
      keys: ["preprocessing", "missing", "standardize", "train_quantile"],
      caution:
        "不得用调参或测试资料重算这些参数；总体标准差口径与波动率因子的样本标准差不同。",
    },
  ),
  entry(
    "fitted_model",
    "训练模型指纹",
    "区分学得参数与训练来源的内容标识。",
    "model_sha256 只标识定义和学得参数；training_input_sha256 标识实际训练观察值；产物指纹还包含来源快照。改动未来测试数据可能合理改变来源指纹，但不得改变训练输入与模型参数。普通账户使用产物时会重算训练输入与参数，不能只靠手填哈希。",
    {
      source: FACTOR,
      aliases: ["训练输入指纹"],
      keys: [
        "fitted_state",
        "model_sha256",
        "training_input_sha256",
        "artifact_sha256",
        "fitted_strategy",
      ],
    },
  ),
  entry(
    "factor_correlation",
    "因子值相关系数",
    "同日同证券的共同有效因子值如何共同变化。",
    "使用各测试折冻结的预处理，在相同交易日、同一证券的共同有效值上算 Pearson，证券日等权。记录共同样本与排除数量；常数列或不足两点不可计算。不提供显著性结论，且与账户日收益相关性分别计算。",
    {
      source: FACTOR,
      aliases: [
        "同日同证券的因子值相关性",
        "共同有效证券日数",
        "排除的证券日数",
      ],
      keys: [
        "factor_correlations",
        "excluded_not_jointly_valid",
        "definitions_by_fold",
      ],
      unit: "−1 至 1；样本单位为证券日",
    },
  ),
  entry(
    "selection_goal",
    "调参主目标",
    "只用调参账户、按预登记指标和方向挑选参数。",
    "total_return 为税费后累计收益，sharpe 为夏普，两者取最大；max_drawdown 为最大回撤，取最小。方向不允许倒置，精确同分按登记网格顺序。只有达到调参风险门槛的变体可参与选择；所有未选、未达标与失败记录保留。指标不可计算时不能改用另一个目标或补零。外层测试结果不能倒用于选参。",
    {
      source: `${ROLLING} · lqw/research_policy.py`,
      aliases: ["主目标数值"],
      keys: ["selection"],
    },
  ),
  entry(
    "risk_constraints",
    "调参风险门槛",
    "在选择参数前，核对调参账户是否符合登记的回撤上限。",
    "risk_constraints.max_drawdown_lte 是最大回撤上限，0.20 表示不超过20%，范围0至1；空对象表示没有登记风险门槛。先保留并核对所有变体，再在合格变体中按主目标选择。只要一个候选没有合格变体，完整家族停止，不删除该候选后继续统计。它不是外层结果的采用门槛，也不是显著性检验。",
    {
      source: `${ROLLING} · lqw/research_policy.py`,
      aliases: ["调参最大回撤上限", "调参资格"],
      keys: ["risk_constraints", "risk_checks", "ineligible_reasons"],
      unit: "比例；0.20 表示20%",
    },
  ),
  entry(
    "adoption_criteria",
    "预登记采用门槛",
    "完成研究后，把已登记数值要求与实际账户结果逐项比较。",
    "min_total_return 是最低累计收益；min_incremental_total_return 是候选累计收益减基线累计收益的最低差值，0.01表示至少高1个百分点；max_drawdown_lte 是最大回撤上限。滚动研究使用跨年连续资金账户，每日研究只评价本次探索账户。空对象表示未登记，缺失或不可核验不能算通过。门槛必须事先冻结，不筛除测试候选，也不改变年度独立账户日收益均值差的Holm检验。达到门槛仍须人工决定；人工采用未达标候选时，原失败判断和人工选择都保留。",
    {
      source: `${ROLLING} · lqw/research_policy.py · lqw/app.py`,
      aliases: [
        "预登记采用门槛判断",
        "采用最低累计收益",
        "采用最低收益增量",
        "采用最大回撤上限",
        "门槛项目",
        "比较关系",
        "登记门槛",
        "实际指标",
        "逐项判断",
      ],
      keys: [
        "adoption_criteria",
        "adoption_assessment",
        "criteria_passed",
        "meets_criteria",
        "manual_choice",
        "automatic_adoption",
        "significance_used",
      ],
      unit: "收益与回撤为比例，增量为收益比例差；不是额外p值",
      caution:
        "数值门槛、统计显著性、证据等级和人工采用是四件不同的事，不能相互替代。",
    },
  ),
  entry(
    "python_rolling",
    "Python 固定规则滚动",
    "已确认可信的 Python 策略按冻结参数参与调参、测试与连续账户。",
    "本版不提供任意Python模型拟合接口。Python策略要求明确有限history_window与warmup，以及事先登记的parameters/参数名网格。独立调参、外层、期间和滑点账户各创建新实例；连续账户同一模型定义保留内部状态，定义改变时建立新实例但资金和持仓继续。它可与train_only通用因子同家族；只有需要拟合的因子在训练期拟合，Python不会因此变成已训练模型。",
    {
      source: `${ROLLING} · lqw/strategies.py`,
      keys: ["python_lifecycle"],
      caution:
        "可信确认不是代码安全审计；不要执行来源不明的Python。固定规则通过流程不能冒称通用模型训练通过。",
    },
  ),
  entry(
    "parameter_grid",
    "参数变体",
    "在调参年全部尝试的预登记参数组合。",
    "按预登记主目标及调参风险门槛选优，支持累计收益、夏普或最大回撤；精确平局按网格顺序。所有调参结果与失败必须保存，不能只保留赢家。Python参数只允许预登记的有限parameters/参数名网格，不据测试表现扩展。",
    {
      source: ROLLING,
      aliases: ["调参年税费后累计收益", "选择结果", "选择时点"],
      keys: [
        "parameter_grid",
        "variants",
        "selected_variant_id",
        "frozen_before_test",
        "tie_break",
      ],
    },
  ),
  entry(
    "budget",
    "研究运行预算",
    "一项研究允许的候选、参数组合和账户总数上限。",
    "主账户、独立期间以及零／双滑点重跑都消耗账户预算。已完成账户数不同于主账户数，不能只报较小的一个。",
    {
      source: ROLLING,
      aliases: ["候选上限", "主账户已完成 / 计划", "含敏感性与期间账户"],
      keys: [
        "budget",
        "max_candidates",
        "max_parameter_variants",
        "max_account_runs",
        "account_runs_completed",
        "account_runs_planned",
      ],
    },
  ),
  entry(
    "trial",
    "子试验",
    "一次训练拟合、调参或测试账户的独立执行证据。",
    "运行前保存开始事件，结束后保存完整结果；中断只留下开始事件不能当作完成。按需查看账本和哈希，避免一次加载全部大结果。",
    {
      source: ROLLING,
      aliases: ["逐次账户尝试与账本", "查看滚动研究中的独立账户", "账户结果"],
      keys: ["trial_id", "attempt", "attempt_id"],
    },
  ),
  entry(
    "oos",
    "年度独立测试结果",
    "每个测试年从同额现金空仓开始的账户结果。",
    "年度日收益拼接出的复利指数是描述性统计，没有模拟跨年清仓、转仓、资金延续和相应成本。不能称为连续可交易资金曲线。",
    {
      source: ROLLING,
      aliases: ["年度重置描述性收益", "描述性指数最大回撤", "独立年度账户数"],
      keys: [
        "out_of_sample",
        "continuous_tradable_account",
        "year_boundary_cost_included",
        "series_summary",
      ],
    },
  ),
  entry(
    "incremental_mean",
    "日均增量",
    "候选减去基线的日账户收益差的均值。",
    "逐日先对齐完整共同日期，再算每个候选相对基线的平均差。它不是累计收益差，也不是胜率变化。",
    {
      source: RESEARCH,
      unit: "日收益比例",
      keys: ["mean_difference", "mean_incremental_return"],
    },
  ),
  entry(
    "p_value",
    "单侧 p 值",
    "检验候选是否比基线有更高日均收益的统计量。",
    "在登记的时间序列假设下，将收益差中心化后联合块抽样，计算不少于观察均值的频率，并使用加一修正。不是策略盈利概率，也不是零假设为真的概率。",
    {
      source: RESEARCH,
      unit: "0 至 1",
      aliases: ["主检验"],
      keys: ["p_value", "raw_p_value"],
      caution:
        "只对应税费后日账户收益均值差，不能转称回撤、胜率或夏普显著改善。",
    },
  ),
  entry(
    "holm",
    "Holm 校正 p 值",
    "考虑整个候选家族多次比较后的 p 值。",
    "对完整家族一次做 Holm 校正。不能先删掉失败或不利候选再校正；校正后低于登记阈值也不代表未来必然有效。",
    {
      source: RESEARCH,
      aliases: ["校正 p 值"],
      keys: ["adjusted_p_value", "holm_p_value"],
    },
  ),
  entry(
    "significance",
    "统计显著性",
    "在预登记检验与假设下是否越过阈值。",
    "默认阈值 alpha=0.05。共同日期不足、差序列退化、账户未核验或未确认假设时不输出结论。账户任务完成可以同时存在 statistics.status=blocked。",
    {
      source: RESEARCH,
      aliases: [
        "是否显著",
        "候选相对基线的正式检验",
        "检验的边界",
        "正式统计状态",
      ],
      keys: ["significant", "significance_available", "alpha", "statistics"],
    },
  ),
  entry(
    "bootstrap",
    "联合块抽样",
    "以连续日期块重抽样，保留时间与候选间关联。",
    "所有候选共享抽中的日期索引。默认 9,999 次，20 日平均块长作主检验，10／40 日仅做敏感性；不能挑最有利块长替换主检验。",
    {
      source: RESEARCH,
      unit: "抽样数为次；块长为交易日",
      keys: ["bootstrap_samples", "block_length", "sensitivity_blocks", "seed"],
    },
  ),
  entry(
    "assumptions",
    "时间序列假设确认",
    "研究者确认本次检验的适用前提。",
    "明确确认才能计算 p 值，但勾选不是软件证明平稳性等假设成立。默认至少 252 个共同日期只是软件门槛，不是统计有效性的保证。",
    {
      source: RESEARCH,
      keys: ["time_series_assumptions_confirmed", "min_observations"],
    },
  ),
  entry(
    "correlation",
    "日收益相关系数",
    "两条账户日收益共同变动的程度。",
    "对完整共同日期计算 Pearson 相关，范围 −1 至 1；序列不变等情况不可计算。这里不是因子原值相关性，也不证明新增因子有价值。",
    {
      source: ROLLING,
      keys: [
        "pearson_correlation",
        "return_correlation",
        "return_pearson_correlation",
      ],
    },
  ),
  entry(
    "jaccard",
    "目标意向重合度",
    "两策略共同持有意向相对全部意向的比例。",
    "按日期和证券判断上一明确目标权重是否为正；保持目标会延续，年度账户重置会清空。Jaccard=共同意向数÷并集意向数。",
    {
      source: ROLLING,
      aliases: ["共同目标 / 全部目标"],
      keys: ["jaccard", "target_overlap"],
      unit: "0 至 1",
      caution: "没有任何正权重意向时不可计算；意向不是实际持仓或成交。",
    },
  ),
  entry(
    "ablation",
    "加入或移除因子",
    "比较只增加一个明确因子的两条固定策略。",
    "权重、优先级与每日再平衡必须相同，且不能同时调参。收益、回撤与成本差按终点减起点，仅作描述；没有额外的消融 p 值。",
    {
      source: ROLLING,
      aliases: ["相关性、目标重合与加入或移除因子", "版本 A", "版本 B"],
      keys: [
        "ablation_edges",
        "ablation_comparisons",
        "from_candidate",
        "to_candidate",
        "added_factor",
      ],
    },
  ),
  entry(
    "differences",
    "描述性差值",
    "比较两个已算出结果的数值差。",
    "当前加入／移除因子表以终点减起点，四组表以该组减基础组。回撤差为正表示更大回撤；成本差为正表示更多成本。差值不等于统计显著性或因果效果。",
    {
      source: ROLLING,
      aliases: [
        "回撤差（正值更大）",
        "描述性收益差",
        "成本差",
        "相对基础收益差",
      ],
      keys: ["return_difference", "drawdown_difference", "cost_difference"],
    },
  ),
  entry(
    "macro",
    "宏观周期记录",
    "由用户提供、带时间与来源证据的周期标签。",
    "系统不会自行识别政策，也不把几千个交易日当作几千次独立政策实验。标签须明确公开、记录和确认时点，以及对应规则。",
    {
      source: MACRO,
      aliases: [
        "宏观版本",
        "周期记录（JSON 数组）",
        "宏观版本记录",
        "导入与确认周期",
      ],
      keys: [
        "macro_id",
        "regimes",
        "recorded_at",
        "confirmed_at",
        "rule_version",
        "input_evidence",
      ],
    },
  ),
  entry(
    "macro_kind",
    "宏观标签类型",
    "区分事后解释、历史重放和当时实录。",
    "retrospective 是事后解释，禁止进入四组账户；replayable 需冻结规则与输入证据，只重放当时已公开信息；recorded 要公开、实际记录和人工确认时间都不晚于决策收盘。",
    {
      source: MACRO,
      aliases: ["标签类型", "事后解释示例，不是历史事实"],
      keys: ["label_kind"],
    },
  ),
  entry(
    "macro_policy",
    "宏观策略与仓位表",
    "明确每个周期标签对应何种策略和仓位系数。",
    "映射必须完整覆盖标签。无可见周期时必须预先选择基础策略、目标现金或阻断。仓位系数 0 至 1，每次应用原始目标，不逐日重复缩小已有仓位。",
    {
      source: MACRO,
      aliases: ["标签对应的策略与仓位表（JSON）"],
      keys: [
        "policy",
        "strategy_by_label",
        "exposure_by_label",
        "no_visible_regime",
      ],
    },
  ),
  entry(
    "macro_groups",
    "宏观四组比较",
    "同一输入执行基础、切换、仓位、两者同时四个账户。",
    "每组独立重新计算成交、拒单、费用与权益，不是把收益乘系数。逐周期盈亏分组是账面贡献，不能解释为政策的因果效果。",
    {
      source: MACRO,
      aliases: ["四组账户叠加研究", "组别", "查看对应组的完整净值与账本"],
      keys: [
        "factor_switch",
        "exposure_only",
        "both",
        "cycle_contributions",
        "observed_cycle_count",
        "statistical_independence_verified",
      ],
    },
  ),
  entry(
    "task",
    "任务",
    "持久登记、由本机后台执行的一次操作。",
    "界面提交后返回任务编号，不代表已成功完成。结果、取消、超时和失败以任务记录为准。后台与浏览器分离，关闭页面不等于停止任务。",
    {
      source: WORKER,
      aliases: ["任务动态", "持久任务队列", "任务记录"],
      keys: ["task_id", "tasks"],
    },
  ),
  entry(
    "timeout",
    "单任务上限",
    "后台允许该任务占用的最长运行时间。",
    "当前界面默认说明为 60 分钟。超时会保留未完成状态和已写证据，不将部分结果包装为完整研究。",
    { source: WORKER, unit: "分钟", keys: ["timeout_seconds", "deadline"] },
  ),
  entry(
    "schedule",
    "定时运行",
    "由本机计划程序在指定时间触发已确认流程。",
    "默认关闭，北京时间 21:30。生成配置文件不等于启用；计划、数据和质量要求满足后才可启用。休眠、重启等实机行为须单独验证。",
    { source: WORKER, keys: ["schedule", "schedule_enabled"] },
  ),
  entry(
    "daily",
    "每日有限研究计划",
    "按固定候选和参数在指定日期执行的研究流程。",
    "触发前检查快照日期、成熟性与质量；每日观察不是新的独立显著性证据。候选始终需人工采用。",
    { source: WORKER, keys: ["daily_plan", "development_mode", "confirmed"] },
  ),
  entry(
    "data_update",
    "每日原始数据更新",
    "每日流程是否先执行已声明的真实原始采集。",
    "默认关闭；开启要明确指数代码和每批请求数。增量原始资料与指定历史集合合并后，使用本机已审查的证据包逐项核验；只有新快照成功发布后才继续研究。缺少证据或覆盖会保存缺口报告并停止，不能用旧快照的研究成功冒充本次更新成功。",
    {
      source: DATA,
      aliases: ["每日原始数据更新（JSON，默认关闭）"],
      keys: ["data_update"],
    },
  ),
  entry(
    "ai",
    "云端付费 AI",
    "将明确预览并提交的有限内容发送给 DeepSeek。",
    "本轮仅中文策略草稿和合成结果解释。本次追加授权后的累计上限为 50 次请求与 10 元，原请求和费用保留；未追加的原账本仍按20次限制。失败和重试计数。它不自动运行或采用策略，不认证数据或更改统计结论。术语说明完全离线。",
    { source: "lqw/ai.py · lqw/ai_budget.py", keys: ["ai"] },
  ),
  entry(
    "capabilities",
    "接口能力矩阵",
    "当前配置下各数据接口的真实检测结果。",
    "分别展示权限、返回上限、检测状态和回执。凭据存在不代表接口已验证可用；请求成功也不证明历史覆盖完整。",
    {
      source: DATA,
      aliases: ["接口", "Tushare Pro", "当前能力边界"],
      keys: ["capabilities", "endpoint"],
    },
  ),
  entry(
    "credentials",
    "本机安全凭据",
    "由本机安全配置管理、用于连接外部服务的密钥。",
    "页面不把密钥写入浏览器持久存储，不应显示在原始记录、日志或迁移包。修改配置与验证连接是不同步骤，不能凭存在状态保证有效。",
    {
      source: WORKER,
      aliases: [
        "已配置",
        "未配置",
        "已配置 · 连接另核验",
        "可用",
        "未核验",
        "验证并更换 Token",
        "输入 Token",
      ],
      keys: ["candidate_account", "credential_account", "previous_account"],
    },
  ),
  entry(
    "migration",
    "研究资料迁移",
    "导出或导入明确引用的研究输入和结果。",
    "导入会核对结构、哈希和引用完整性，在新工作区恢复；完整路径指本机文件位置。包中不应含凭据，导入成功不等于目标机器实测通过。",
    {
      source: WORKER,
      aliases: [
        "本机数据包的完整路径",
        "导入到新工作区",
        "导出研究数据包",
        "本机结果位置",
        "导入的新工作区",
      ],
      keys: ["archive_path", "destination", "manifest"],
    },
  ),
  entry(
    "provenance",
    "可复现身份",
    "记录这次计算使用的源码、依赖、输入与结果身份。",
    "哈希是内容指纹，用于判断内容是否相同；不能证明算法正确。原输入复算还会检查源码与运行依赖身份，避免旧后台进程混入新包。",
    {
      source: WORKER,
      aliases: ["可复现完整记录", "运行环境", "这次运行必须留下什么"],
      keys: [
        "provenance",
        "source_sha256",
        "sha256",
        "result_hash",
        "packaged",
        "runtime",
        "output_sha256",
        "payload_sha256",
      ],
    },
  ),
  entry(
    "record_id",
    "记录编号",
    "用来精确引用不可变资料或运行的标识。",
    "界面可能缩写显示，完整编号保留在原始 JSON 与导出中。编号不等于内容校验值，也不能凭编号判断结果好坏。",
    {
      aliases: [
        "运行",
        "运行编号",
        "研究编号",
        "滚动研究编号",
        "最近运行",
        "运行记录",
        "历史研究",
        "已保存的滚动研究",
        "宏观研究记录",
      ],
      keys: ["id", "run_id", "runs"],
    },
  ),
  entry(
    "kind",
    "记录类型",
    "表明这条记录或事件属于哪一种对象。",
    "任务类型、运行类型与账本事件类型作用不同。按当前对象的完整内容解释；未知类型保留原名，不自动推断能力。",
    {
      aliases: ["类型", "事件类型", "阶段"],
      keys: ["kind", "run_kind", "phase"],
    },
  ),
  entry(
    "duration",
    "耗时",
    "本次操作实际消耗的时间。",
    "回执中的 duration_ms 使用毫秒；记录的时间只对应本次操作，不是后续任务完成时间的承诺。",
    {
      aliases: ["耗时（毫秒）"],
      keys: ["duration_ms"],
      unit: "毫秒；1000 毫秒为 1 秒",
    },
  ),
  entry(
    "runtime_python",
    "Python",
    "运行账户引擎和后台任务的程序语言版本。",
    "封装应用使用自带运行时。复算核对版本与依赖身份；不是使用浏览器中的 JavaScript 计算账户。",
    { source: WORKER },
  ),
  entry(
    "runtime_sqlite",
    "SQLite 实际运行库",
    "本机任务队列与记录数据库所使用的实际库版本。",
    "它可能与开发时预期的版本不同，所以按实际运行值保存证据。数据库事务保证结果与任务终态一起发布。",
    { source: WORKER },
  ),
  entry(
    "runtime_platform",
    "系统",
    "当前实际运行的操作系统信息。",
    "当前机器成功运行不能证明所有 macOS 版本都适用；目标版本仍需在目标机器实测。",
    { source: WORKER },
  ),
  entry(
    "architecture",
    "CPU 架构",
    "当前运行的是 Apple 芯片还是 Intel 指令架构。",
    "依赖与安装包需匹配架构。模拟测试或一台 Mac 通过，不能代替另一架构的实机验收。",
    { source: WORKER },
  ),
  entry(
    "runtime_mode",
    "运行方式",
    "区分打包应用与本地开发源码运行。",
    "交付验收需确认后台和结果都来自封装应用。浏览器页面来自新包，不等于占用工作区的旧后台已停止。",
    { source: WORKER },
  ),
  entry(
    "workspace",
    "工作区",
    "存放本组策略、数据、结果和任务的本机目录。",
    "后台按工作区加独占锁，防止重复执行。迁移用新目录；切换目录不会重置本轮 AI 总预算。",
    { source: WORKER },
  ),
  entry(
    "draft_conditions",
    "买入与退出",
    "把一句策略话拆成可以逐日判断的条件。",
    "需明确比较对象、阈值、严格大于还是包含相等，以及缺值和预热不足时怎样处理。没有明确证券或仓位时保留歧义。",
    {
      source: STRATEGY,
      aliases: [
        "买入",
        "退出",
        "仓位",
        "参数",
        "信号与成交时点",
        "信号时点",
        "成交时点",
        "价格口径",
        "边界样例",
        "正例",
        "反例",
      ],
    },
  ),
  entry(
    "ai_request_count",
    "本轮 AI 请求次数",
    "本轮预算账本已登记的请求尝试数。",
    "在发送前登记，失败、取消后的未知请求和明确重试都不能通过重启或更换工作区清零。生成本机预览不调用模型，也不占付费次数。",
    {
      source: "lqw/ai_budget.py · lqw/ai_workflow.py",
      unit: "次；以已核验账本为准，本次追加上限50次",
      aliases: ["本轮已计请求"],
      keys: [
        "request_count",
        "request_limit",
        "manual_retry_count",
        "root_task_id",
      ],
    },
  ),
  entry(
    "ai_cost",
    "AI 费用上界",
    "用于控制本轮最多 10 元的保守记账金额。",
    "有效用量按已核对的高峰、输入缓存未命中价格计上界；用量未知时保留整笔预留。它不是供应商账单，也不会把失败请求当免费。",
    {
      source: "lqw/ai_budget.py · lqw/ai.py",
      unit: "人民币元；本轮总上限 10 元",
      aliases: ["累计费用上界", "剩余费用额度"],
      keys: [
        "charged_upper_bound_cny",
        "remaining_cny",
        "budget_cny",
        "actual_invoice_verified",
        "accounting",
      ],
    },
  ),
  entry(
    "ai_reservation",
    "AI 费用预留",
    "发送前必须留足的一次最大可能费用。",
    "当前按整个 1,048,576 输入 token 上限和 2,048 输出 token 上限、已核验峰值费率保守预留 2.113536 元。余额不足就不发送；收到有效用量后才结算上界。价格页面变化或无法核验时停止付费调用。",
    {
      source: "lqw/ai_budget.py · lqw/ai.py",
      unit: "人民币元／次；token 是模型计量的文字单元，不等于汉字数",
      aliases: ["每次最保守预留", "本次最保守预留"],
      keys: [
        "per_request_reservation_cny",
        "max_output_tokens",
        "usage",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
      ],
    },
  ),
  entry(
    "ai_preview",
    "AI 外发预览",
    "本机保存的、将发送到 DeepSeek 的完整消息。",
    "包含固定任务说明和本次策略文字或合成指标白名单。预览可核对但不会发起付费调用；点击确认后服务端还会重新核验内容指纹、价格和预算。重复提交同一预览不会自动重复收费。",
    {
      source: "lqw/ai_workflow.py · lqw/ai.py",
      aliases: ["确认本次外发内容"],
      keys: [
        "messages",
        "user_text",
        "synthetic_summary",
        "purpose",
        "external_payload_sha256",
        "preview_id",
        "external_send_confirmed",
      ],
    },
  ),
  entry(
    "ai_credential_commit",
    "凭据验证与启用",
    "连接测试通过后，将这份候选 Key 设为本轮使用的凭据。",
    "验证、启用和任务结果共用一次预算保护，状态查询不能插入并打断切换。已完成验证的记录绑定本机工作区、原始任务和候选引用；中断后明确重试可据此恢复启用，不新增模型请求。旧记录没有这些绑定时不能冒认。原始失败和费用仍保留，取消先完成则保留原凭据。引用只是本机记录编号，不是 Key 内容。",
    {
      source: "lqw/ai_budget.py · lqw/ai.py · lqw/ai_workflow.py",
      keys: [
        "credential_operation",
        "validated_response",
        "validated_at",
        "activation",
        "activation_id",
        "credential_changes",
        "last_credential_activation",
        "api_request_performed",
        "ai_attempt_id",
      ],
    },
  ),
  entry(
    "json",
    "原始 JSON 与字段解释",
    "可复制的结构化输入或完整记录。",
    "字段名、层级、空值和原值都保留。字段解释仅使用本地已核对词典，未知字段明确标记未收录；解释不会替换、修改或提交输入。",
    { aliases: ["数值"], keys: [] },
  ),
];

export const termsById = Object.fromEntries(
  glossary.map((term) => [term.id, term]),
);
const aliases = new Map();
const keys = new Map();
for (const term of glossary) {
  for (const name of [term.title, ...term.aliases]) {
    if (aliases.has(name)) throw new Error(`重复术语别名：${name}`);
    aliases.set(name, term.id);
  }
  for (const name of term.keys) {
    // Ambiguous field names require explicit path handling below, never last-one-wins.
    if (keys.has(name)) throw new Error(`重复字段解释：${name}`);
    keys.set(name, term.id);
  }
}

export function resolveTerm(label) {
  return typeof label === "string" ? aliases.get(label) || null : null;
}

const executionParameterFields = new Set([
  "initial_cash",
  "commission_rate",
  "minimum_commission",
  "slippage_bps",
  "max_participation",
  "start_date",
  "end_date",
  "decision_time",
  "corporate_action_policy",
]);
const labelParameterFields = new Set([
  "as_of",
  "anchor_start",
  "anchor_end",
  "horizons",
  "decision_time",
]);
const scalarIdMaps = new Set([
  "weights",
  "target_weights",
  "exposure_by_label",
  "test_runs",
]);
const structuredIdMaps = new Set([
  "preprocessing",
  "strategy_by_label",
  "strategies",
]);
const selectionPath =
  /^(?:selection|.*\.protocol\.selection|protocol\.selection)$/;

// Arrays use null segments internally. Literal JSON keys are never split into
// pretend paths; only the public string-path convenience API parses brackets.
function fieldSegments(path) {
  if (Array.isArray(path)) return path;
  return path
    .replace(/\[(?:\d+)?\]/g, ".\u0000")
    .split(".")
    .map((part) => (part === "\u0000" ? null : part));
}

function fieldPath(segments) {
  return segments.reduce(
    (path, key) =>
      key === null
        ? `${path}[]`
        : key === "" || /[.\[\]]/.test(key)
          ? `${path}[${JSON.stringify(key)}]`
          : path
            ? `${path}.${key}`
            : key,
    "",
  );
}

function systemParameterContext(value, context) {
  // The caller supplies the record type. JSON content alone cannot grant a
  // custom subtree the meaning of a system execution-parameter object.
  const kind = context === "run" ? value?.run_kind : value?.kind;
  if (context === "run" && kind === "labels")
    return { path: ["parameters"], fields: labelParameterFields };
  if (!["backtest", "macro_compare"].includes(kind)) return null;
  if (context === "run")
    return { path: ["parameters"], fields: executionParameterFields };
  if (context === "task")
    return {
      path: ["payload", "parameters"],
      fields: executionParameterFields,
    };
  return null;
}

function isCustomField(segments, parameterContext) {
  if (
    segments.some((key) => key !== null && (key === "" || /[.\[\]]/.test(key)))
  )
    return true;
  let nextIsId = false;
  for (let index = 0; index < segments.length; index += 1) {
    const key = segments[index];
    if (nextIsId) {
      nextIsId = false;
      if (index === segments.length - 1) return true;
      continue;
    }
    if (key === null) continue;
    if (key === "parameters") {
      const prefix = segments.slice(0, index + 1);
      if (
        !parameterContext ||
        prefix.length !== parameterContext.path.length ||
        !prefix.every((part, i) => part === parameterContext.path[i])
      )
        return true;
      const rest = segments.slice(index + 1);
      // A recognized scalar field cannot authorize arbitrary nested children.
      return !(
        (rest.length === 1 && parameterContext.fields.has(rest[0])) ||
        (parameterContext.fields === executionParameterFields &&
          rest.length === 2 &&
          rest[0] === "corporate_action_policy" &&
          rest[1] === "rights_issue")
      );
    }
    if (scalarIdMaps.has(key) && index < segments.length - 1) return true;
    if (key === "preprocessing" && index < segments.length - 1) {
      const rest = segments.slice(index + 1);
      return !(
        rest.length === 2 &&
        rest[0] !== null &&
        ["missing", "standardize"].includes(rest[1])
      );
    }
    if (
      structuredIdMaps.has(key) ||
      (key === "selection" &&
        !selectionPath.test(fieldPath(segments.slice(0, index + 1))))
    )
      nextIsId = true;
  }
  return false;
}

export function resolveField(path, parameterContext = null) {
  const segments = fieldSegments(path);
  // This boundary precedes every special case and the global key fallback.
  if (isCustomField(segments, parameterContext)) return null;
  const parts = fieldPath(segments).split(".");
  const key = parts.at(-1);
  const normalizedPath = parts.join(".");
  if (parts.at(-2) === "raw_scope_exclusions[]") {
    if (key === "code") return "vendor_return_code";
    if (
      [
        "provider",
        "api",
        "instrument_type",
        "start_date",
        "end_date",
        "collection_ids",
        "source_refs",
      ].includes(key)
    )
      return "raw_scope_exclusion";
  }
  if (
    /(^|\.)raw_scope_exclusions\.(count|rows)$/.test(normalizedPath) ||
    /(^|\.)raw_scope_exclusions\.rows\[\]\.(api|instrument_type)$/.test(
      normalizedPath,
    ) ||
    /(^|\.)exclusion_facts\[\]\.(collection_id|start_date|end_date|source_refs)$/.test(
      normalizedPath,
    )
  )
    return "raw_scope_exclusion";
  if (/(^|\.)raw_scope_exclusions\.rows\[\]\.provenance$/.test(normalizedPath))
    return "row_provenance";
  if (
    /(^|\.)price_limit_decisions\.(count|rows)$/.test(normalizedPath) ||
    /(^|\.)price_limit_decisions\.rows\[\]\.(basis|conflict|source_refs)$/.test(
      normalizedPath,
    ) ||
    /(^|\.)vendor_limits\[\]\.value$/.test(normalizedPath)
  )
    return "price_limit_decision";
  if (/(^|\.)vendor_limits\[\]\.provenance$/.test(normalizedPath))
    return "row_provenance";
  if (/(^|\.)vendor_limits\[\]\.value\.ts_code$/.test(normalizedPath))
    return "vendor_return_code";
  if (parts.at(-2) === "vendor_code_mappings[]") {
    if (key === "code") return "vendor_return_code";
    if (["start_date", "end_date"].includes(key)) return "vendor_mapping_dates";
    if (["collection_ids", "source_refs"].includes(key))
      return "vendor_mapping_sources";
    if (["provider", "api"].includes(key)) return "vendor_code_mapping";
  }
  if (parts.at(-2) === "identity_resolutions[]") {
    if (["start_date", "end_date"].includes(key)) return "vendor_mapping_dates";
    if (key === "source_refs") return "vendor_mapping_sources";
    if (["kind", "api"].includes(key)) return "row_provenance";
  }
  if (key === "manifest_id")
    return parts.includes("detail_refs") ? "detail_store" : "provenance";
  if (key === "sha256" && parts.includes("sources[]")) return "evidence_pack";
  if (
    /^(?:selection|.*\.protocol\.selection|protocol\.selection)\.(metric|direction|tie_break)$/.test(
      normalizedPath,
    )
  )
    return "selection_goal";
  if (
    /(^|\.)folds\[\]\.selection\.[^.]+\.(?:objective\.(metric|direction|tie_break)|scores\[\]\.(metric|direction|objective_value))$/.test(
      normalizedPath,
    )
  )
    return "selection_goal";
  if (
    /(^|\.)risk_constraints\.max_drawdown_lte$/.test(normalizedPath) ||
    /(^|\.)risk_checks\[\]\.(criterion|metric|operator|threshold|actual|passed)$/.test(
      normalizedPath,
    ) ||
    /(^|\.)folds\[\]\.selection\.[^.]+\.scores\[\]\.eligible$/.test(
      normalizedPath,
    )
  )
    return "risk_constraints";
  if (
    /(^|\.)adoption_criteria\.(min_total_return|min_incremental_total_return|max_drawdown_lte)$/.test(
      normalizedPath,
    ) ||
    /(^|\.)adoption_assessment\.(?:candidates\[\]\.)?(?:criteria\.(min_total_return|min_incremental_total_return|max_drawdown_lte)|checks\[\]\.(criterion|metric|operator|threshold|actual|passed)|account_mode|status|message|reason|definition)$/.test(
      normalizedPath,
    )
  )
    return "adoption_criteria";
  if (key === "budget")
    return parts.includes("orders[]")
      ? "frozen_budget"
      : parts.includes("protocol")
        ? "budget"
        : null;
  // source may be strategy program text or a data evidence citation. No guessed definition.
  if (key === "source")
    return parts.includes("strategy") || parts.includes("suggested_spec")
      ? "python"
      : null;
  if (key === "parameters") return null;
  if (key === "pearson")
    return parts.includes("factor_correlations") ? "factor_correlation" : null;
  if (key === "observations") {
    const normalized = parts.join(".");
    if (/(^|\.)fitted_state\.training\.observations$/.test(normalized))
      return "training_observations";
    if (/(^|\.)factor_correlations\.pairs\[\]\.observations$/.test(normalized))
      return "factor_correlation";
    if (
      /(^|\.)(metrics|statistics)\.observations$/.test(normalized) ||
      /(^|\.)descriptive\.(?:(series_summary|pairwise_comparisons|ablation_comparisons)\[\]\.)?observations$/.test(
        normalized,
      ) ||
      /(^|\.)continuous_accounts\.summary\[\]\.observations$/.test(normalized)
    )
      return "return_observations";
    return null;
  }
  if (
    key === "year_boundary_cost_included" &&
    parts.includes("continuous_accounts")
  )
    return "continuous_account";
  if (key === "end_at") return parts.includes("regimes[]") ? "macro" : null;
  return keys.get(key) || null;
}

export function describeFields(value, max = 200, context = null) {
  const fields = [];
  const seen = new Map();
  const parameterContext = systemParameterContext(value, context);
  let truncated = false;
  const walk = (node, segments, depth) => {
    if (!node || typeof node !== "object" || depth > 12) return;
    const items = Array.isArray(node)
      ? node.slice(0, 12).map((v) => [null, v])
      : Object.entries(node);
    for (const [key, child] of items) {
      const childSegments = [...segments, key];
      const childPath = fieldPath(childSegments);
      if (key !== null) {
        const termId = resolveField(childSegments, parameterContext);
        if (!seen.has(childPath)) {
          if (fields.length >= max) {
            truncated = true;
            return;
          }
          seen.set(childPath, fields.length);
          fields.push({ path: childPath, termId });
        } else if (fields[seen.get(childPath)].termId !== termId) {
          // Merged array rows must never retain a first-row-only interpretation.
          fields[seen.get(childPath)].termId = null;
        }
      }
      walk(child, childSegments, depth + 1);
      if (fields.length >= max) {
        truncated = true;
        return;
      }
    }
  };
  walk(value, [], 0);
  return { fields, truncated };
}

export const statusTerms = {
  synthetic: "synthetic",
  real_unverified: "real_unverified",
  verified: "verified",
  research_model: "research_model",
  completed: "task_completed",
  complete: "task_completed",
  succeeded: "task_completed",
  success: "task_completed",
  queued: "task_active",
  pending: "task_active",
  running: "task_active",
  cancelling: "task_active",
  cancelled: "cancelled",
  zero_trades: "zero_trades",
  partial: "collection",
  completed_raw: "collection",
  valid: "label_validity",
  invalid: "label_validity",
  immature: "label_maturity",
  accepted_empty: "receipts",
  accepted: "receipts",
  configured: "credentials",
  configured_unverified: "credentials",
  missing: "credentials",
  validation_reconciled: "ai_credential_commit",
  activation_reconciled: "ai_credential_commit",
  validated: "ai_credential_commit",
  available: "capabilities",
  unverified: "quality",
  failed: "failure",
  blocked: "failure",
  interrupted: "failure",
  incomplete: "failure",
  unavailable: "failure",
  permission_denied: "failure",
  rate_limited: "failure",
  network_error: "failure",
};

export const pageTopics = {
  home: [
    "snapshot",
    "strategy_version",
    "evidence",
    "task_completed",
    "quality",
  ],
  "daily-backtests": ["strategy_spec", "warmup", "evidence", "initial_cash"],
  v04: ["v04_workbench", "strategy_version", "evidence", "python"],
  strategies: [
    "strategy_spec",
    "chinese_draft",
    "weights",
    "lookback",
    "warmup",
    "python",
    "publication",
  ],
  data: [
    "normalization",
    "evidence_pack",
    "evidence_review",
    "collection",
    "checkpoint",
    "receipts",
    "identity",
    "quality",
    "labels",
    "label_maturity",
  ],
  backtest: [
    "execution",
    "initial_cash",
    "commission",
    "slippage",
    "participation",
    "frozen_budget",
    "t_plus",
  ],
  results: [
    "total_return",
    "excess_return",
    "max_drawdown",
    "sharpe",
    "equity",
    "periods",
    "curve",
  ],
  research: [
    "rolling",
    "selection_goal",
    "risk_constraints",
    "adoption_criteria",
    "python_rolling",
    "training",
    "factor",
    "factor_condition",
    "factor_preprocessing",
    "factor_correlation",
    "oos",
    "continuous_account",
    "family",
    "bootstrap",
    "p_value",
    "holm",
    "significance",
    "ablation",
  ],
  macro: ["macro", "macro_kind", "macro_policy", "macro_groups", "publication"],
  daily: [
    "daily",
    "data_update",
    "schedule",
    "candidate",
    "adoption_criteria",
    "task",
    "timeout",
  ],
  settings: [
    "capabilities",
    "credentials",
    "ai",
    "ai_credential_commit",
    "migration",
    "provenance",
  ],
};

export const issueTerms = {
  ...Object.fromEntries(
    Object.entries(normalizationIssues).map(([code, value]) => [
      code,
      value[1],
    ]),
  ),
  EXPECTED_MARKET_ROWS_MISSING: "market_rows",
  CALENDAR_UNVERIFIED: "calendar",
  BSE_CODE_EFFECTIVE_DATE_UNPROVEN: "identity",
  HISTORICAL_IDENTITY_UNVERIFIED: "identity",
  HISTORICAL_RULES_UNVERIFIED: "historical_rules",
  CORPORATE_ACTION_COMPLETENESS_UNVERIFIED: "corporate_actions",
  UNIVERSE_COVERAGE_UNVERIFIED: "identity",
  SUSPENSION_COMPLETENESS_UNVERIFIED: "quality",
  NOT_A_BACKTEST_SNAPSHOT: "quality",
  TIME_SERIES_ASSUMPTIONS_NOT_CONFIRMED: "assumptions",
  INSUFFICIENT_OBSERVATIONS: "assumptions",
  DEGENERATE_DIFFERENCE: "significance",
  ACCOUNTING_NOT_VALIDATED: "equity",
  COMMON_DATES_INCOMPLETE: "calendar",
  RETROSPECTIVE_LABEL_IS_NOT_HISTORICAL_SIGNAL: "macro_kind",
  future_close_not_available: "label_maturity",
  delisted_before_label_end: "label_validity",
  entry_or_exit_price_row_missing: "label_validity",
  suspension_state_unknown: "label_validity",
  entry_or_exit_suspended: "label_validity",
  corporate_action_requires_total_return_contract: "corporate_actions",
  entry_or_exit_price_invalid: "price",
  zero_return_variance: "correlation",
  no_positive_target_intentions: "jaccard",
  RAW_DATA_NOT_ACCOUNTING_VALIDATED: "quality",
  HISTORICAL_UNIVERSE_NOT_CERTIFIED: "identity",
  COMPANY_ACTIONS_NOT_RECONCILED: "corporate_actions",
  POINT_IN_TIME_RULES_NOT_CERTIFIED: "historical_rules",
  BSE_CODE_EFFECTIVE_DATES_NOT_CERTIFIED: "identity",
  MISSING_BAR_NOT_SUSPENSION: "quality",
};
