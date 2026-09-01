# WP100 CFX C002 模板包

该目录保存 CFX-Pre 21.2 单 case 生成所需的全部版本化文本模板：

- `WP100_Turb.ccl`：baseline 物理设置和工况。
- `cfx_build.pre`：导入 CGNS/CCL并生成 `.cfx/.def`。
- `cfx_reopen.pre`：分别重开 `.cfx/.def` 并导出验证 CCL。

`.pre` 中的 `{{...}}` 是生产程序替换的显式占位符。每个 case 都会在仓库外渲染自己的 `.pre`，所以模板不包含个人电脑、runtime 或 sync 的绝对路径。

生产适配器使用 `cfx5pre -cgns -batch` 执行 build 会话；`-cgns` 显式启用 CGNS 导入。reopen 会话仅使用 `-batch`，分别加载生成的 `.cfx/.def`。

`case_id` 表示共享 CGNS 的几何/网格 ID。默认 `condition_id=design` 保持无后缀文件名；额外工况使用 `_1`、`_2` 等后缀，并连同 `.pre`、验证 CCL 和 manifest 一起保存在该几何唯一的 `cfx/` 目录。CFX-Pre 的 stdout/stderr 只在临时目录用于成功判定，流程结束前删除，不作为算例产物。

生成流水线可按批次覆盖 CCL 中的 `BCTtIn`、`BCPtIn`、`BCPsOut`、`BCRotSpeed`。默认或 `null` 保留模板原值；部分覆盖只替换对应 CEL 行，模板文件本身永不修改。算例 manifest 同时记录模板值、覆盖值和最终 SI 值。
