# 分阶段公司行为合同

`lqw.corporate_actions.validate_event` 验证合同，账户使用同一解析器。外层字段精确为 `schema_version="lqw-corporate-action-v2"`、`id`、`security_id`、`kind`、`stages`。每个阶段精确为：

```python
{
    "date": "2024-01-04",
    "known_at": "2024-01-03T18:00:00+08:00",
    "source_refs": ["已登记并复核的来源编号"],
    "terms": terms,
    "terms_sha256": terms_hash(terms)
}
```

`terms_hash` 使用排序键、无多余空格、UTF-8、非 ASCII 原字及拒绝非有限数的规范 JSON。指纹只防条款被改动，不证明事实真实；真实数据还须通过证据包来源文件和独立审阅链。合成反例的来源编号不构成真实证据。

登记阶段在盘后决策时点验证；认购、权益确认、可交易和现金支付分别在生效交易日 09:30 前验证公开时间。未来到账条款无需在登记时已经公开，但到该阶段仍无法核实时会停止。登记、认购和权益确认必须是交易日；非交易日支付或可交易日期在下一交易日开盘处理。每次独立账户初始为空仓，不虚构起点前权益。

| kind | 必须阶段 | 权益或认购条款 |
|---|---|---|
| `distribution` | `registration`、`entitlement`；有追加股份须 `share_listing`，有现金须 `cash_payment` | `retained_ratio`、`bonus_ratio`、`cash_per_old_share`，可加 `reference_price` 和 `fractional_allocation` |
| `rights_issue` | `registration`、`subscription`、`entitlement`、`share_listing` | 认购阶段填 `shares_per_old_share`、`subscription_price`，可加 `fractional_allocation`；权益阶段可填停牌估值用 `reference_price` |
| `share_exchange` | `registration`、`entitlement`、`share_listing`；有现金须 `cash_payment` | `target_security_id`、`shares_per_old_share`、`cash_per_old_share`、`reference_price`，可加 `fractional_allocation` |

登记、现金支付和可交易阶段的 `terms` 为 `{}`。未知字段拒绝，不用默认值猜测尚未实现的条款。

联合分配的保留比例和追加比例都以**登记旧股**为单位。例如旧股 100、保留比例 2、追加比例 1，合计是 300；不会因事件列表顺序变成 400。登记必须在权益确认前一交易日。原成本延续，新增送股没有认购成本，追加股份在明确可交易日前锁定。若多个不同解锁批次需要分配零碎股份而证据无法确定分配到哪个批次，则停止。

配股必须在账户规格的 `corporate_action_policy.rights_issue` 事先选择 `subscribe_all_or_block`、`decline` 或 `block`。没有登记时默认 `block`，但仅实际享有权益才要求选择。全额认购使用该开盘可用现金；同期开盘可确认的公司现金支付可以使用，待执行卖单的未来回款不能使用。资金不足整项停止，不减量、不透支。认购时现金转为等额待到资产，除权确认时转入股票并增加成本；可交易日前锁定。认购必须在登记之后且不晚于除权确认。

换股取消旧持仓，以明示新证券、数量和参考价确认待到股份，保留原成本。新证券有当日收盘价时随该价估值，尚未上市时按已明确参考价估值；可交易到账时移入持仓。旧证券可以在这一过程中退市，不能因此抹去经济权益。现金补偿单独确认应收并按支付阶段到账。换股延续原持仓周期；已有目标持仓时合并现金流、原始成本和最早建仓日期，并记录被合并周期编号，避免把换股伪装成无成本新建仓。

比例乘股数不是整数时，默认停止。只接受以下绑定当前登记数量的明确账户分配结果：

```json
{
  "method": "explicit_account_allocation",
  "record_quantity": 100,
  "retained_shares": 100,
  "additional_shares": 34,
  "cash_compensation": "0"
}
```

例如追加比例 `0.333` 对应 33.3 股，只有已核实该账户实际获配 34 股时才能填此结果；不能自行认定全市场向下取整或随机分配结果。分配数量必须与理论值相差小于一股，整数权益必须精确相等。其他初始现金或滑点导致登记数量不同，原账户分配证据不能移用。配股的认购数量合同不支持额外现金补偿。

账户每天核对现金、股票市值、现金应收、待到资产、原成本、已实现和未实现损益。未注明处置的退市、未核定零碎分配、缺失阶段来源或当时未知条款继续停止；不从复权因子补造行为，不删除受影响股票。

`tests/test_corporate_actions_v2.py` 覆盖联合单位、延迟可交易、未来公开与迟到阻断、数量绑定、配股资金、同日到款顺序、退市换股、已有目标持仓合并和分片对等；这些是软件合同证据，不能替代真实公司公告及账户级分配记录。
