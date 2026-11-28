export const normalizationContracts = [
  ["identity", "历史证券身份", "identity"],
  ["calendar", "真实交易日历", "calendar"],
  ["raw_prices", "原始价格与覆盖", "quality"],
  ["corporate_actions", "公司行为与权益", "corporate_actions"],
  ["historical_rules", "历史交易规则", "historical_rules"],
  ["point_in_time", "当时可知与公开时点", "publication"],
];
export const normalizationIssues = {
  FROZEN_CASE_WARMUP_INCOMPLETE: [
    "冻结个案的指标预热资料不足，或无法证明当时已经公开",
    "publication",
  ],
  LOCAL_SOURCE_FACT_REVIEW_REQUIRED: [
    "来源事实尚未在本机逐项人工核验",
    "evidence_review",
  ],
  EVIDENCE_SOURCE_INVALID: ["来源文件或来源证据无法核对", "evidence_pack"],
  FACT_FILE_SOURCE_INVALID: ["事实文件与来源引用不一致", "evidence_pack"],
  DUPLICATE_FACT_KEY: ["同一事实存在重复登记", "normalization"],
  RAW_COLLECTION_INCOMPLETE: ["所选原始集合仍有未完成请求", "collection"],
  CONFLICTING_SOURCE_VERSIONS: ["同一事实的来源版本互相冲突", "normalization"],
  CALENDAR_DATE_MISSING_OR_CONFLICTING: [
    "交易日历存在缺失日期或冲突",
    "calendar",
  ],
  OFFICIAL_CALENDAR_SCOPE_EVIDENCE_MISSING: [
    "缺少覆盖本次范围的官方日历证据",
    "calendar",
  ],
  SECURITY_IDENTITY_EVIDENCE_INVALID: ["证券历史身份的证据无效", "identity"],
  CODE_EFFECTIVE_DATE_UNPROVEN: ["证券代码的生效日期尚未证明", "identity"],
  CODE_ALIAS_INTERVAL_OVERLAP: ["同一代码的有效日期区间重叠", "identity"],
  NORMALIZE_VENDOR_CODE_MAPPING_CONTRACT: [
    "供应商代码映射的字段、适用范围或来源不符合约定",
    "vendor_code_mapping",
  ],
  NORMALIZE_VENDOR_CODE_MAPPING_OVERLAP: [
    "同一下载和接口中的供应商代码映射日期重叠",
    "vendor_mapping_dates",
  ],
  NORMALIZE_VENDOR_CODE_MAPPING_COLLECTION: [
    "供应商代码映射引用的下载版本无法核对",
    "vendor_mapping_sources",
  ],
  VENDOR_CODE_MAPPING_EVIDENCE_INVALID: [
    "供应商代码映射缺少有效证券身份或来源依据",
    "vendor_code_mapping",
  ],
  VENDOR_CODE_MAPPING_AMBIGUOUS: [
    "此原始行同时匹配多条供应商代码映射",
    "vendor_code_mapping",
  ],
  VENDOR_CODE_CONFLICTS_WITH_TRADING_ALIAS: [
    "供应商映射与当时有效交易代码指向不同证券",
    "vendor_code_mapping",
  ],
  RAW_ROW_OUTSIDE_SECURITY_LIFETIME: [
    "原始行日期不在该证券的上市存续期内",
    "identity",
  ],
  VENDOR_CODE_SOURCE_IDENTITY_CONFLICT: [
    "数值相同的不同下载来源指向不同证券身份",
    "row_provenance",
  ],
  TRADING_CODE_MISSING_OR_AMBIGUOUS_ON_DATE: [
    "历史当日缺少唯一有效的实际交易代码",
    "trading_code",
  ],
  NORMALIZE_RAW_SCOPE_EXCLUSION_CONTRACT: [
    "范围外原始行的排除依据不符合限定合同",
    "raw_scope_exclusion",
  ],
  NORMALIZE_RAW_SCOPE_EXCLUSION_OVERLAP: [
    "同一下载和接口中的排除依据日期重叠",
    "raw_scope_exclusion",
  ],
  NORMALIZE_RAW_SCOPE_EXCLUSION_COLLECTION: [
    "排除依据引用的原始下载版本无法核对",
    "raw_scope_exclusion",
  ],
  RAW_SCOPE_EXCLUSION_EVIDENCE_INVALID: [
    "范围外原始行的排除来源无效",
    "raw_scope_exclusion",
  ],
  RAW_SCOPE_EXCLUSION_CONFLICT: [
    "拟排除的代码已属于登记的A股研究范围",
    "raw_scope_exclusion",
  ],
  RAW_SCOPE_EXCLUSION_AMBIGUOUS: [
    "同一原始行匹配多条排除依据",
    "raw_scope_exclusion",
  ],
  RAW_SCOPE_EXCLUSION_SOURCE_MISSING: [
    "相同原始行的部分下载来源缺少排除依据",
    "raw_scope_exclusion",
  ],
  PRICE_LIMIT_SOURCE_AMBIGUOUS: [
    "同一证券同一日期的供应商限价来源存在歧义",
    "price_limit_decision",
  ],
  HISTORICAL_IDENTITY_NOT_CERTIFIED: ["历史证券身份尚未核验", "identity"],
  HISTORICAL_UNIVERSE_COVERAGE_NOT_CERTIFIED: [
    "尚不能证明历史证券范围完整",
    "identity",
  ],
  CODE_MISSING_OR_AMBIGUOUS_ON_DATE: [
    "该日期的证券代码缺失或有歧义",
    "identity",
  ],
  PUBLICATION_EVIDENCE_INVALID: ["公开时间的证据无效", "publication"],
  HISTORICAL_PUBLICATION_OR_VINTAGE_MISSING: [
    "缺少历史公开时间或当时版本",
    "publication",
  ],
  PUBLICATION_NOT_AVAILABLE_AT_DECISION: [
    "资料在当时决策时点尚不可知",
    "publication",
  ],
  HISTORICAL_STATE_EVIDENCE_INVALID: [
    "证券历史状态的证据无效",
    "historical_rules",
  ],
  HISTORICAL_STATE_MISSING_OR_LATE: [
    "历史状态缺失或晚于决策时点",
    "historical_rules",
  ],
  RULE_SOURCE_MISSING: ["缺少历史交易规则的来源", "historical_rules"],
  RULE_PUBLISHED_AFTER_EFFECTIVE_DATE: [
    "规则公开时间晚于登记生效日期",
    "historical_rules",
  ],
  RULE_PUBLICATION_MISSING: ["缺少规则公开时间", "historical_rules"],
  HISTORICAL_RULES_INCOMPLETE_OR_INVALID: [
    "历史交易规则不完整或不合法",
    "historical_rules",
  ],
  CORPORATE_ACTION_COVERAGE_INVALID: [
    "公司行为覆盖范围无法核对",
    "corporate_actions",
  ],
  ALL_EQUITY_EVENT_COVERAGE_MISSING: [
    "缺少全部权益事件的完整覆盖证据",
    "corporate_actions",
  ],
  CORPORATE_ACTION_V2_EVIDENCE_INVALID: [
    "公司行为事件的时间、股数或资金证据无效",
    "corporate_actions",
  ],
  SNAPSHOT_ACTION_METADATA_BUDGET_EXCEEDED: [
    "公司行为记录超出本次保存预算，未截断后发布",
    "corporate_actions",
  ],
  PRICE_LIMIT_EXEMPTION_INVALID: [
    "无涨跌幅限制的例外证据无效",
    "historical_rules",
  ],
  DUPLICATE_DATED_PRICE: ["同一证券同一日期存在重复价格", "quality"],
  MISSING_BAR_NOT_SUSPENSION: ["行情缺失，不能推断为停牌", "quality"],
  PRICE_AND_FULL_DAY_SUSPENSION_CONFLICT: [
    "价格记录与全天停牌状态冲突",
    "historical_rules",
  ],
  INTRADAY_SUSPENSION_OPEN_STATE_UNRESOLVED: [
    "临时停牌的开盘可交易状态尚未明确",
    "historical_rules",
  ],
  ST_LIST_CONFLICTS_WITH_NORMAL_STATE: [
    "特别处理名单与普通证券状态冲突",
    "historical_rules",
  ],
  ADJUSTMENT_FACTOR_MISSING_OR_AMBIGUOUS: [
    "复权因子缺失或存在歧义",
    "corporate_actions",
  ],
  PRICE_LIMITS_OR_EXEMPTION_MISSING: [
    "涨跌停价格或例外依据缺失",
    "historical_rules",
  ],
  RULE_MISSING_OR_OVERLAPPING_ON_DATE: [
    "该日规则缺失或有效范围重叠",
    "historical_rules",
  ],
  INVALID_PRICE_VOLUME_OR_LIMIT_VALUE: [
    "价格、成交股数或涨跌停数值不合法",
    "quality",
  ],
  BENCHMARK_CHOICE_REQUIRED: ["需要明确本次使用的基准指数", "benchmark"],
  BENCHMARK_VALUE_INVALID: ["基准价格数值不合法", "benchmark"],
  BENCHMARK_DATE_MISSING: ["基准缺少本次范围内的交易日期", "benchmark"],
  NORMALIZE_CANCELLED: ["本次规范化已取消，未认证资料", "cancelled"],
};
