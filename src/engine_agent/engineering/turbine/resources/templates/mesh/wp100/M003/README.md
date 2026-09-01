# WP100 AutoGrid M003 模板说明

WP100 基准工况的 AutoGrid 模板属于本机运行资产，不随 Python 源码分发。当前项目从以下目录读取同名的冻结输入：

`var/assets/turbine/mesh/`

运行资产包括：

- `WP100_Turb_Scale_97W.trb`
- `WP100_Turb_Scale_97W.igg`
- `WP100_Turb_Scale_97W.geomTurbo`

任务执行时会把这三个文件复制到任务私有目录，再使用当前方案生成的目标 `geomTurbo` 完成网格流程。请勿直接编辑这些冻结模板，也不要把生成的 CGNS、BCS、质量报告或求解日志放回源码目录。
