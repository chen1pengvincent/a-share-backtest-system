# 固定包设备预检交接

本交付用于第二台Mac检查设备、系统和安装环境差异。已确认的退出、本地草稿和AI预算锁冲突均已在本机修复；当前43c包本地自动检查、系统读取许可及真实合成AI解释的后台核对通过。AI输出页面读取与刷新、其他页面及部分实体系统项目仍单列。004包实际重启已通过，但不能替代新包整体验收。真实资料和聚宽独立推进，不阻塞合成设备预检。

|交付内容|位置与用途|
|---|---|
|固定安装包及完整校验值|`dist/Local-Quant-Workbench-0.2.0-arm64.dmg`；以 `evidence/release-manifest.json` 的字节数和SHA-256为最终准绳|
|同包合成迁移与容量输入|`dist/Local-Quant-Workbench-0.2.0-second-mac.zip`，内有 `synthetic-workspace.lqw.zip`、`capacity-inputs/full` 与 `pilot`|
|可以照做的设备步骤|设备包根目录 `README.md`：安装、系统许可、中文路径、同包迁移、断网复算、实际16GiB资源测试|
|空白设备记录与预期|设备包根目录 `TEST-RESULTS-TEMPLATE.md`、`EXPECTED-RESULTS.json`、逐文件 `FILES.sha256.json`；17项设备结果均未执行|
|本机实际范围及缺口|[本机验收矩阵](ROUND2_ACCEPTANCE.md)、[集中操作清单](LOCAL_ACCEPTANCE_ACTIONS.md)；已做与未做项分开；AI草稿待核对，不冒称两用途均通过|
|真实资料审查|[四项审查清单](REAL_DATA_REVIEW_SHORTLIST.md)：原文位置、摘录、程序用途、可回答的问题和项目负责补的缺件|
|维护资料与完整证据|`dist/Local-Quant-Workbench-0.2.0-source.zip`；最终归档审计 `evidence/round2/final-delivery-audit.json` 单独提供，避免互相包含导致摘要循环|

收到设备包先核对ZIP校验值，再按包内清单核对DMG、迁移输入和所有容量文件。版本号相同不足以认定是同一个程序；固定源码、安装包、迁移原记录和结果摘要必须一致。设备测试不要求开发工具、供应商凭据或付费模型调用。

安装/环境问题保留系统提示，在系统正常许可流程内处理；不关闭Gatekeeper、不删除隔离属性、不改应用签名。原输入复算若不完全一致，保留差异并返回本机主流程，不能放宽金额或股数容差。资源不足或超时如实失败，不缩小负载后冒称完整通过。遇到缺文件只标对应项“待输入”，由项目补交，不让设备测试者补代码或真实数据。

Apple Silicon/macOS13、干净机器与16GiB是待覆盖的实际设备条件。本机较新系统和32GiB通过不能代替它们。当前包仍是未公证的开发验收版，不是正式发布或实盘投资系统；交接就绪只表示指定设备预检有完整输入和步骤。

当前固定源码43c101cc；DMG为168,882,753字节，SHA-256 `75596c50d5ed06853ecec2646578b0375dce8ac99fc135056bd2cecab83069e8`。设备包 `local-baseline/` 只放当前包实际记录；`historical-baseline/` 明确存旧915包完整容量参考，相关引擎未变，但不当作43c包完整容量实跑。目标设备仍按原全量输入、时限及明细要求验收。
