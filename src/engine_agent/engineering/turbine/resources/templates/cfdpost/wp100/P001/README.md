# WP100 CFD-Post P001 模板包

该目录保存 D001 正式批量后处理使用的版本化输入：

- `WP100_turb_110_exp.cst`：CFD-Post 21.2 状态模板，定义 `Table 1`、表达式和 26 个导出结果量。
- `table_export.cse.in`：生产 session 的可读参考模板；`{{STATE_FILE}}`、`{{OUTPUT_CSV}}` 和 `{{TABLE_NAME}}` 是运行时值。

生产代码由 `engine_agent.engineering.turbine.postprocess.cfdpost_batch.render_table_session()` 为每个 Solver attempt 生成独立 `postprocess.cse`，避免把结果路径写死在仓库模板中。流水线从 package data 读取本目录中的 CST。

仓库 CST 已移除创建状态文件时记录的个人 `.res` 绝对路径；案例名称、区域、表达式和表格定义保持不变。程序使用 `readstate ... load=false`，先由命令行加载当前 `.res`，再追加该状态模板。

`turbine_100_sync/05_postprocess_tables/` 中的 `table_save.cse` 和 `WP100_turb_tablesave.cse` 是旧批次人工验证记录，包含已废弃的绝对路径，不属于该生产模板包。
