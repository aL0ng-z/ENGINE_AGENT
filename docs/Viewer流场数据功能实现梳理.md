# Viewer 流场数据读取、特征识别与标注实现详解

## 1. 本文要回答的问题

本文只围绕当前 Viewer 流场处理代码回答三个问题：

1. 一个流场结果目录进入 Viewer 后，程序究竟怎样读取每个 `*_flow.csv`，怎样把文本中的点、面和
   物理量组织成可计算的 PyVista 网格；
2. 程序怎样从压力、马赫数、壁面距离和静熵等字段中依次筛选出激波候选区、泄漏流候选区；
3. 这些候选区怎样进一步形成连通区域中心、拟合曲线，并作为红色/青色点云和曲线叠加到流场上。

本文按照代码真实执行顺序展开，而不是按照页面控件逐项罗列。主要源码是：

- `src/engine_agent/viewer/flow.py`；
- `src/engine_agent/viewer/parsing/flow.py`；
- `src/engine_agent/viewer/analysis/flow.py`；
- `src/engine_agent/viewer/rendering/flow.py`；
- `src/engine_agent/viewer/rendering/scene.py`。

外围的 Artifact、Flask 路由、会话历史、截图和服务启动不在本文讨论。只需要知道：上层把一个已经
校验过的结果目录交给 `FlowFieldProcessor`，随后渲染时把用户选中的位置和标注开关传给该处理器。

## 2. 从结果目录到内存流场：完整读取过程

### 2.1 FlowFieldProcessor 创建时立即读取全部数据

流场处理器定义在 `viewer/flow.py`：

```python
class FlowFieldProcessor(
    FlowParsingMixin,
    FlowAnalysisMixin,
    FlowRenderingMixin,
    SceneHtmlExporter,
):
    ...
```

它通过 Mixin 把四类逻辑组合起来：

```text
FlowParsingMixin   ：文件读取、网格构造、变量和范围统计
FlowAnalysisMixin  ：激波、泄漏流、连通区域和拟合线
FlowRenderingMixin ：把基础流场和识别结果加入 Plotter
SceneHtmlExporter  ：把 Plotter 导出成浏览器场景
```

构造函数接收结果目录和解析限制，然后初始化所有基础数据与特征缓存：

```python
self.folder_path = folder_path
self.parser_limits = parser_limits

self.meshes = {}
self.height_keys = []
self.scalar_variables = []
self.global_ranges = {}
self.performance_data = {}

self.default_height = None
self.default_variable = None

self.shock_meshes = {}
self.shock_centers = {}
self.leakage_meshes = {}
self.leakage_centers = {}

self.fitted_shock_lines = {}
self.fitted_leakage_lines = {}
self.fitted_shock_points = {}
self.fitted_leakage_points = {}
```

最后直接调用：

```python
self.load_data()
```

所以数据不是等用户选择某个叶高时才读取，而是在处理器创建阶段一次性读取目录中全部
`*_flow.csv`。页面开始显示时，所有有效切片已经被转换成 PyVista 网格并保存在内存中。

### 2.2 目录中的文件怎样被解释

一个典型结果目录如下：

```text
flow_result/
├── 0.0_flow.csv
├── 0.1_flow.csv
├── 0.5_flow.csv
├── 0.9_flow.csv
├── 1.0_flow.csv
└── performance.txt
```

程序用下面的模式寻找流场文件：

```python
glob.glob(os.path.join(self.folder_path, "*_flow.csv"))
```

每个文件代表一个位置或叶高切片。文件名去掉扩展名和 `_flow` 后成为位置键：

```text
0.5_flow.csv    → 0.5
tip_flow.csv    → tip
midspan_flow.csv → midspan
```

如果文件名主体能转换成浮点数，程序将浮点数重新转成字符串。例如：

```text
0.50_flow.csv → float("0.50") → "0.5"
5e-1_flow.csv → float("5e-1") → "0.5"
```

因此这两个文件同时出现会映射到同一个键，程序会报“多个流场文件映射到相同叶高键”，而不是覆盖
其中一个。

数值键按数值大小排序，字符串键排在数值键后面并按字符串排序。排序后的键写入
`self.height_keys`，是后续位置选择和所有识别函数中的 `active_heights`。

### 2.3 解析限制先于实际解析

当前默认上限为：

```python
MAX_DATA_FILES = 64
MAX_DATA_FILE_BYTES = 256 * 1024 * 1024
MAX_MESH_POINTS = 2_000_000
MAX_MESH_FACES = 2_000_000
```

目录中的文件数超过 64 时，`load_data()` 整体失败，不会只读前 64 个。单个文件进入
`parse_file()` 后，先用 `os.path.getsize()` 检查大小，超过 256 MiB 时抛出异常。

这些限制约束的是输入文件、点数和面数，不是进程内存。当前实现会把完整文本、Python 数值列表、
DataFrame、NumPy 数组和 VTK 网格先后保存在内存中，所以一个 256 MiB 文件的真实峰值内存可能远大于
256 MiB。

### 2.4 `*_flow.csv` 不是普通二维 CSV

单文件解析入口是：

```python
FlowParsingMixin.parse_file(file_path)
```

文件虽然以 `.csv` 结尾，但实际是带区段标记的自定义格式：

```text
[Data]
X [ m ],Y [ m ],Z [ m ],Mach Number,Pressure [ Pa ],Static Entropy [ J kg^-1 K^-1 ],Wall Distance [ m ]
0.000,0.000,0.000,1.20,101325.0,100.0,0.003
0.010,0.000,0.000,1.10,103000.0,101.0,0.003
0.000,0.010,0.000,0.95,106000.0,102.0,0.003
[Faces]
0,1,2
```

程序按 UTF-8 一次性读完整文件：

```python
with open(file_path, "r", encoding="utf-8") as file:
    lines = [line.strip() for line in file.readlines()]
```

随后精确查找：

```python
data_start = lines.index("[Data]")
faces_start = lines.index("[Faces]")
```

缺少任意标记时，函数返回 `(None, [])`，不尝试猜测格式，也不会只构造点云或只读取标量。

### 2.5 `[Data]` 区段怎样变成坐标和物理量

`[Data]` 与 `[Faces]` 之间的非空行构成数据区：

```python
data_lines = [
    line
    for line in lines[data_start + 1 : faces_start]
    if line
]
```

第一条数据行是表头：

```python
header = [
    item.strip()
    for item in data_lines[0].split(",")
    if item.strip()
]
```

代码只要求表头至少四列，并不验证前三列是否真的叫 X、Y、Z。它直接把前三列解释为坐标，第四列
及以后解释为点物理量：

```text
第 0 列 → X 坐标
第 1 列 → Y 坐标
第 2 列 → Z 坐标
第 3 列及以后 → Mach、Pressure、Entropy、Wall Distance 等点标量
```

每条数据行这样转换：

```python
row = [
    float(item.strip())
    for item in line.split(",")
    if item.strip()
]
```

这里有三个重要行为：

1. 所有字段都必须能通过 `float()` 转换；
2. 空字段不是保留为 NaN，而是直接从行中删除；
3. 删除空字段后，只要某一行长度与表头不同，整个文件返回无效。

例如：

```text
0.0,0.0,0.0,,101325
```

中间的空字段会被删除，行长度因此减少，文件不会被解释成“该点少一个物理量”，而是无法构造网格。

全部数据行长度一致后，程序建立 DataFrame：

```python
df = pandas.DataFrame(data_values, columns=header)
```

坐标为：

```python
coords = df.iloc[:, :3].values
```

形状是：

```text
(N_points, 3)
```

程序明确要求所有坐标有限：

```python
numpy.isfinite(coords).all()
```

如果坐标包含 NaN 或正负无穷，文件解析失败。

非坐标列在这一阶段没有统一做 `isfinite` 检查。因此压力、Mach 或熵可以包含 NaN；它们能进入
`PolyData`，但会影响后面的全局范围和物理特征识别。全局范围会主动过滤非有限值，激波和泄漏算法
则直接使用原始数组，其中一个 NaN 就可能使阈值变成 NaN，最终得不到候选点。

### 2.6 `[Faces]` 区段怎样变成网格连接

`[Faces]` 后每条非空行表示一个面：

```text
0,1,2
0,2,3,4
```

解析时每个索引都转换为整数。代码要求：

- 一个面至少三个节点；
- 最小索引不能小于 0；
- 最大索引必须小于点数；
- 面数不能超过配置上限。

每个面被转换成 VTK 的扁平连接表示：

```text
原始三角形：0,1,2
VTK 表示：  3,0,1,2

原始四边形：0,2,3,4
VTK 表示：  4,0,2,3,4
```

其中第一个数字是该面的节点数。所有面连续拼接到一个 `numpy.int64` 数组：

```python
faces_array = numpy.array(faces_list, dtype=numpy.int64)
```

然后创建：

```python
mesh = pyvista.PolyData(coords, faces_array)
```

代码没有要求面一定是三角形，因此三角形和一般多边形都可进入 `PolyData`。如果 `[Faces]` 标记
存在但后面没有任何面，当前解析器没有额外的“至少一个面”检查；最终可能得到只有点、没有面的
`PolyData`。

### 2.7 物理量怎样附加到网格

表头中除前三列外的变量按原名称保存：

```python
vars_found = [
    column
    for column in df.columns
    if column not in df.columns[:3]
]

for variable in vars_found:
    mesh[variable] = df[variable].values
```

得到的单个切片大致是：

```text
mesh.points                                  → (N, 3)
mesh.faces                                   → 面连接
mesh.point_data["Mach Number"]               → (N,)
mesh.point_data["Pressure [ Pa ]"]            → (N,)
mesh.point_data["Static Entropy [ ... ]"]     → (N,)
mesh.point_data["Wall Distance [ m ]"]        → (N,)
```

所有物理量都是 point data。当前协议没有 cell data，也没有把三列速度组合成一个向量字段的规则。

### 2.8 单个坏文件如何处理

`load_data()` 在逐文件调用 `parse_file()` 时捕获异常：

```python
try:
    mesh, variables = self.parse_file(file_path)
    if mesh:
        temp_data.append(...)
except Exception as exc:
    print(f"[Warning] 跳过无法解析的流场文件 {filename}: {exc}")
```

所以单个坏切片被跳过，其他有效切片继续加载。以下情况都只影响当前文件：

- 字段不能转为数字；
- 坐标含非有限值；
- 面节点不足；
- 面索引越界；
- 文件点数、面数或大小超限；
- `[Data]`、`[Faces]` 或数据行不完整。

如果所有文件都失败，处理器最终没有可用位置和变量，上层才把整个结果目录判为无法加载。

### 2.9 多个切片怎样统一成一个数据集

有效文件排序后，处理器建立：

```python
self.height_keys = [item["key"] for item in temp_data]
self.meshes = {
    item["key"]: item["mesh"]
    for item in temp_data
}
```

例如：

```python
self.height_keys = ["0.0", "0.5", "1.0"]

self.meshes = {
    "0.0": mesh_at_hub,
    "0.5": mesh_at_midspan,
    "1.0": mesh_at_tip,
}
```

变量列表不是所有切片变量的并集，而是交集。程序以排序后第一个有效切片的变量顺序为基准，
只保留每个切片都具有的变量：

```python
self.scalar_variables = [
    variable
    for variable in temp_data[0]["vars"]
    if all(variable in item["mesh"].point_data for item in temp_data)
]
```

假设：

```text
0.0：Mach、Pressure、Entropy、Wall Distance、Vorticity
0.5：Mach、Pressure、Entropy、Wall Distance
1.0：Mach、Pressure、Entropy、Wall Distance
```

最终共同变量为：

```text
Mach、Pressure、Entropy、Wall Distance
```

`Vorticity` 即使在一个切片中存在，也不会出现在整个数据集的变量列表中。这样保证用户选择任意位置
时当前标量都存在，但也会隐藏只存在于部分切片的诊断字段。

### 2.10 全局标量范围怎样计算

每个共同变量的全部切片数组被合并：

```python
all_values = [mesh[variable] for mesh in all_meshes]
concat = numpy.concatenate(all_values)
finite = concat[numpy.isfinite(concat)]
```

然后保存：

```python
self.global_ranges[variable] = (
    numpy.min(finite),
    numpy.max(finite),
)
```

如果没有任何有限值，范围回退为 `(0, 1)`。

这一范围只服务于基础云图的统一色标，使不同位置可以用相同颜色尺度比较。激波检测仍以每个切片的
压力变化指标最大值做相对阈值；泄漏检测也在每个切片内单独计算熵百分位。全局色标不会改变特征
识别结果。

### 2.11 默认位置和默认变量

默认位置目标是 `0.5`。程序遍历位置键：

- 数值键选择与 `0.5` 差值最小者；
- 非数值键如果包含字符串 `0.5`，可以被选中；
- 都找不到时使用排序后的中间位置。

默认变量优先选择名称中包含 `mach` 的变量，否则选择第一个共同变量。

这两个默认值只决定首次显示哪个切片、哪种云图，不决定激波和泄漏识别使用什么变量。激波仍固定
寻找压力，泄漏仍固定寻找静熵。

### 2.12 `performance.txt` 的位置

在读取流场 CSV 前，处理器尝试读取同目录的 `performance.txt`：

```python
read_cfd_performance_tsv(
    performance_path,
    require_complete=False,
)
```

解析结果映射为：

```text
flow_rate      → MassFlow
efficiency     → Efficiency
pressure_ratio → PressureRatio
```

它只提供数据集级性能摘要，不参与压力梯度、熵阈值或任何物理现象识别。文件不存在或解析失败不会
阻止流场网格加载。

到这里，一个结果目录已经被整理成稳定的内存模型：

```text
位置键列表 height_keys
位置到 PolyData 的映射 meshes
全部切片共同变量 scalar_variables
变量全局范围 global_ranges
性能摘要 performance_data
```

后续所有识别都只在这些内存网格上工作，不再重新读取 CSV。

## 3. 渲染时怎样触发物理特征识别

当用户选择一个或多个位置并要求显示物理特征时，上层把位置键传给处理器。例如：

```python
active_heights = ["0.5", "1.0"]
```

实际顺序是：

```text
若 show_shocks=true
    processor.detect_shocks(active_heights)

若 show_leakage=true
    processor.detect_leakage(active_heights)

processor.export_html(...)
    → FlowRenderingMixin._render_to_plotter()
    → 若需要 fitted，再 processor.compute_fitted_lines(active_heights)
```

基础 `self.meshes` 不会被修改。激波、泄漏和拟合结果分别保存到新的字典：

```python
self.shock_meshes
self.shock_centers
self.leakage_meshes
self.leakage_centers
self.fitted_shock_lines
self.fitted_leakage_lines
```

每次重新执行某一类检测都会清除该类旧候选点、中心和拟合结果。因此标注对应本次
`active_heights`，而不是所有曾经查看过的位置的累积。

下面分别沿着代码中的实际数组和 mask 说明激波、泄漏识别。

## 4. 激波识别：从压力数组到红色候选点

激波入口是：

```python
detect_shocks(active_heights)
```

默认参数为：

```python
SHOCK_DETECTION_CONFIG = {
    "gradient_threshold_factor": 0.6,
    "shock_variable": "Pressure [ Pa ]",
    "min_gradient": None,
    "enable_wall_distance_filter": True,
    "wall_distance_threshold": 0.001,
    "wall_distance_variable": "Wall Distance [ m ]",
    "border_filter_ratio": 0.0,
    "min_cluster_points": 20,
    "min_gradient_ratio": 0.10,
    "enable_mach_filter": True,
    "mach_threshold": 1.0,
    "mach_variable": "Mach Number",
}
```

当前真正参与检测的核心条件是：

```text
高压力变化指标
    ∩ 远离壁面
    ∩ 可用时满足 Mach > 1
    ∩ 属于至少 20 点的空间连通区域
    = 激波候选点
```

`min_gradient` 和 `border_filter_ratio` 虽然存在于配置中，但当前检测函数没有使用。

### 4.1 第一步：清空上一次激波结果

检测开始时执行：

```python
self.shock_meshes.clear()
self.shock_centers.clear()
self.fitted_shock_lines.clear()
self.fitted_shock_points.clear()
```

这样可以避免前一次选择 `0.5` 叶高后，再选择 `1.0` 时仍显示旧切片激波。

### 4.2 第二步：确定压力字段

首选变量名是：

```text
Pressure [ Pa ]
```

如果该名称不在整个数据集的共同变量中，但存在精确的 `Pressure`，则回退到：

```text
Pressure
```

没有其他别名、模糊匹配或单位转换。诸如 `Static Pressure [Pa]`、`Pressure(Pa)` 不会自动被识别。

对于每个位置：

```python
mesh = self.meshes[height_key]
pressure = mesh[pressure_variable]
points = mesh.points
```

数组形状为：

```text
points   → (N, 3)
pressure → (N,)
```

如果当前网格没有选定的压力变量，该位置直接跳过。

### 4.3 第三步：先准备壁面距离 mask

若开启壁面过滤并且网格含有：

```text
Wall Distance [ m ]
```

程序计算：

```python
wall_mask = wall_distance >= 0.001
```

`wall_mask` 是长度 N 的布尔数组。距离壁面不足 1 mm 的点为 `False`。

这里要注意执行顺序：程序此时只是准备 `wall_mask`，随后计算压力变化指标时仍使用完整点云和完整
压力数组。也就是说，近壁点虽然最终不能成为激波候选点，但仍可能作为相邻点参与其他点的局部压力
变化计算。壁面过滤不是先裁剪网格再计算梯度。

若壁面距离字段不存在，程序使用全真 mask：

```python
wall_mask = numpy.ones(N, dtype=bool)
```

所以缺少壁面距离只会降低过滤能力，不会阻止激波检测。

### 4.4 第四步：计算代码所谓的“压力梯度”

调用：

```python
grad = self._compute_gradient_manual(points, pressure)
```

正常路径先建立 `scipy.spatial.cKDTree(points)`，然后为所有点批量查询最近邻。每个点最多使用五个
非自身近邻：

```python
k_nearest = min(5, N - 1)
distances_all, indices_all = tree.query(points, k=k_nearest + 1)
```

对第 `i` 个点，去掉查询结果中的自身后，定义：

```text
Δr_ij = r_j - r_i             相邻点坐标差
Δp_ij = p_j - p_i             相邻点压力差
d_ij  = |Δr_ij|               相邻点距离
w_ij  = 1 / d_ij²             距离平方反比权重
```

距离小于 `1e-10` 时被替换为 `1e-10`，避免除零。

代码对每个邻点构造：

```text
contribution_ij = Δr_ij × (Δp_ij / d_ij) × w_ij
```

然后求加权平均：

```text
g_i = Σ contribution_ij / Σ w_ij
grad_i = |g_i|
```

对应源码是：

```python
weights = 1.0 / distances**2
gradients = (
    neighbor_points.T
    * (neighbor_values / distances * weights)
).T
gradient_vector = numpy.sum(gradients, axis=0) / numpy.sum(weights)
gradient_magnitude[i] = numpy.linalg.norm(gradient_vector)
```

这个量在代码和日志中被称为梯度模，但它不是通过网格形函数、最小二乘或有限体积面通量得到的严格
`∇p`。如果对公式做量纲分析，除以权重和后并不严格保持 `Pa/m` 量纲。因此更准确的理解是：

> 它是一个利用近邻方向、压力差和距离平方权重构造的局部压力突变强度指标。

当前后续只使用它在同一切片内的相对大小，不把它当作具有确定单位的物理梯度输出。

如果 SciPy 不可用，代码会对每个点计算到全部点的距离并排序，再取最近五点。该降级路径近似
O(N²)，百万点网格无法实用；正常项目环境已经固定安装 SciPy，应走 KDTree 路径。

### 4.5 第五步：按切片最大值筛高突变区

若：

```python
grad.max() <= 0
```

该切片不再处理。否则先归一化：

```python
grad_normalized = grad / grad.max()
```

再构造两个条件：

```python
strong_gradient_mask = grad_normalized >= 0.10

threshold = grad.max() * 0.60
main_gradient_mask = grad >= threshold
```

合并：

```python
shock_mask = main_gradient_mask & strong_gradient_mask
```

在默认参数下，`grad >= 0.60 × max` 已经自动满足 `grad/max >= 0.10`，所以
`min_gradient_ratio=0.10` 实际不会进一步删点。只有把主阈值降低到 0.10 以下时，这个附加下限才会
产生独立作用。

这个阈值是每个切片相对自身最大值计算的。其含义是“保留该切片最强压力突变的顶部区域”，而不是
“保留所有超过统一 Pa/m 阈值的区域”。后果是：

- 不同叶高的实际阈值不同，候选强度不能直接跨切片比较；
- 即使某个切片没有真实激波，只要存在非零压力变化，最强的一部分仍可能进入候选；
- 强激波切片和弱扰动切片都可能各自留下相对于自身最大值较高的点。

如果压力包含 NaN，近邻计算可能生成 NaN，`grad.max()` 也可能成为 NaN。随后阈值和比较都失效，
通常表现为没有任何候选点。代码没有在进入检测前统一清洗非有限压力值。

### 4.6 第六步：排除近壁候选点

将第三步准备的壁面 mask 合并：

```python
shock_mask = shock_mask & wall_mask
```

物理意图是：边界层和壁面数值处理也可能产生较大压力变化，不能全部当作激波。默认只允许壁面距离
不小于 `0.001 m` 的点继续参与。

如果这一层过滤后没有候选点，当前切片结束。

### 4.7 第七步：使用超音速条件过滤

默认启用 Mach 过滤。若网格包含 `Mach Number`：

```python
mach_mask = mesh["Mach Number"] > 1.0
shock_mask = shock_mask & mach_mask
```

这里使用严格大于 1.0。物理意图是激波通常与上游超音速流动相关，通过 Mach 条件排除亚音速区中的
高压力梯度。

但是当前代码是在同一个候选点上直接要求 `Mach > 1`，没有沿局部流向寻找该点上游状态，也没有
检查激波后 Mach 是否下降到 1 以下。因此它不是“上游超音速、下游亚音速”的跨激波验证。

如果 Mach 字段不存在，代码只输出警告并跳过这一层，而不是放弃激波检测。此时激波完全依赖压力
突变、壁面距离和空间聚类。

### 4.8 第八步：删除小的空间离散区域

剩余 mask 送入：

```python
shock_mask = self._filter_small_clusters(
    mesh.points,
    shock_mask,
    min_points=20,
)
```

该函数只提取 `shock_mask=True` 的候选点。若候选总数少于 20，直接返回全假 mask。

候选数足够时，函数建立候选点 KDTree，并查询每个点最近的非自身邻点距离：

```python
nearest_distance = tree.query(candidate_points, k=2)[0][:, 1]
connection_radius = nearest_distance.mean() * 3
```

随后用这个半径查找点对，构造稀疏邻接图，并通过：

```python
connected_components(adjacency, directed=False)
```

求连通分量。点数少于 20 的分量从 mask 中删除。

这一步的含义是“保留空间上连续、且点数足够的高压力突变区域”。它不是按真实面积或长度过滤，
而是按点数过滤，所以受网格密度影响很大：

- 同一物理激波在细网格上更容易超过 20 点；
- 在粗网格上可能被当成小簇删除；
- 局部网格间距会影响自适应连通半径；
- 候选点高度非均匀时，平均最近邻距离可能把相邻区域错误连接或把稀疏区域拆开。

若 KDTree 或连通分量计算异常，函数选择保留原始 mask，而不是让整个检测失败。

### 4.9 第九步：生成激波候选点云

最终候选坐标为：

```python
selected_points = mesh.points[shock_mask]
shock_mesh = pyvista.PolyData(selected_points)
```

该 `PolyData` 只有点，没有原流场面的连接。程序还把诊断字段附加到候选点：

```python
shock_mesh["gradient_magnitude"] = grad[shock_mask]
shock_mesh["original_var"] = pressure[shock_mask]

if wall_distance exists:
    shock_mesh["wall_distance"] = wall_distance[shock_mask]

if Mach Number exists:
    shock_mesh["mach_number"] = mach[shock_mask]
```

随后保存：

```python
self.shock_meshes[height_key] = shock_mesh
```

到这一步，激波识别的主要数值过程结束。后续中心和拟合线只是对候选点云做几何摘要。

### 4.10 激波方法的物理含义与边界

当前判据有明确工程动机：激波附近压力变化大，激波通常与超音速区相关，普通近壁边界层和零散噪点
需要排除。但它没有执行以下验证：

- 压力变化是否为沿流向的压升；
- 当前突变是压缩波还是膨胀区；
- 压力梯度方向是否与速度方向一致；
- 激波前后密度、温度、总压和 Mach 的跃迁；
- Rankine–Hugoniot 条件；
- 激波面法向或激波面连续重构。

因为代码最后取向量范数，正负压力差都会形成正的突变强度。尖锐的压力下降、数值振荡、尾迹或其他
局部压力结构也可能被标成候选。因此图中的红点应解释为：

> 满足当前相对压力突变、壁面距离、Mach 和空间连续性规则的激波候选区。

它不是严格证明该点位于物理激波面上。

## 5. 泄漏流识别：从静熵数组到青色候选点

泄漏入口是：

```python
detect_leakage(active_heights)
```

默认参数：

```python
LEAKAGE_DETECTION_CONFIG = {
    "leakage_variable": "Static Entropy [ J kg^-1 K^-1 ]",
    "detection_method": "percentile",
    "entropy_percentile": 92,
    "entropy_std_multiplier": 2.0,
    "entropy_absolute_threshold": None,
    "enable_wall_filter": True,
    "min_wall_distance": 0.002,
    "enable_position_filter": False,
    "position_filter_axis": "z",
    "position_filter_min": None,
    "position_filter_max": None,
    "min_cluster_points": 30,
}
```

默认识别链是：

```text
切片内最高约 8% 的静熵点
    ∩ 壁面距离大于 2 mm
    ∩ 可选的坐标范围
    ∩ 至少 30 点的空间连通区域
    = 泄漏流候选点
```

这个方法没有直接计算间隙流量或泄漏涡，而是把高熵、远离普通壁面边界层、空间上连续的区域作为
泄漏流候选。

### 5.1 第一步：清空上一次泄漏结果

每次检测前清空：

```python
self.leakage_meshes.clear()
self.leakage_centers.clear()
self.fitted_leakage_lines.clear()
self.fitted_leakage_points.clear()
```

### 5.2 第二步：精确读取静熵字段

泄漏识别要求网格存在精确变量名：

```text
Static Entropy [ J kg^-1 K^-1 ]
```

与压力不同，它没有 `Entropy`、`Static Entropy` 等回退名称，也没有单位转换。字段名不完全一致时，
该位置直接跳过。

数组为：

```python
entropy = mesh["Static Entropy [ J kg^-1 K^-1 ]"]
```

形状是 `(N,)`，与网格点一一对应。

### 5.3 第三步：按熵值选择初始候选

代码支持三种方法。

默认的 `percentile` 方法计算：

```python
threshold = numpy.percentile(entropy, 92)
leakage_mask = entropy > threshold
```

即以当前切片第 92 百分位熵值为阈值，只保留严格高于阈值的点。理论上大约是最高 8% 点，但实际
数量取决于重复值分布；所有等于阈值的点都会被排除。

这个阈值同样是逐切片自适应：

- 每个叶高都有自己的第 92 百分位；
- 不同叶高的绝对熵阈值可能完全不同；
- 即使一个切片没有明显泄漏，只要熵值有分布，最高约 8% 仍会成为初始候选；
- 后续壁面和聚类过滤决定这些候选是否最终保留。

代码使用 `numpy.percentile()` 而不是 `numpy.nanpercentile()`。如果熵数组含 NaN，计算结果可能为
NaN；`entropy > NaN` 全部为假，最终表现为没有高熵候选。

第二种 `relative` 方法为：

```python
mean = entropy.mean()
std = entropy.std()
threshold = mean + 2.0 * std
leakage_mask = entropy > threshold
```

它保留高于均值加若干标准差的点。默认乘数为 2.0。若熵分布明显偏态、多峰或含 NaN，均值和标准差
阈值可能不稳定。

第三种 `absolute` 方法为：

```python
threshold = entropy_absolute_threshold
leakage_mask = entropy > threshold
```

它可以让多个切片使用相同绝对物理阈值，但必须显式配置阈值；值为 `None` 时当前切片跳过。

当前页面没有暴露三种方法和阈值，正常 UI 路径始终使用处理器默认的第 92 百分位。

### 5.4 第四步：排除近壁高熵点

若开启壁面过滤且存在：

```text
Wall Distance [ m ]
```

代码计算：

```python
wall_mask = wall_distance > 0.002
leakage_mask = leakage_mask & wall_mask
```

这里使用严格大于 2 mm，而激波过滤使用大于等于 1 mm。

物理动机是：普通边界层本身可能因黏性耗散表现为高熵，如果只取高熵百分位，大量近壁点会被误标为
泄漏。壁面距离过滤试图保留脱离普通壁面的高损失结构。

但这也带来一个明显风险：叶尖间隙泄漏和泄漏涡可能恰好靠近端壁或叶尖。固定的 2 mm 阈值可能把
真正需要识别的近壁泄漏结构一起删除。阈值是否合理取决于模型尺度、间隙高度和坐标单位。

如果没有壁面距离字段，代码只发出警告并继续，高熵候选不做近壁排除。

### 5.5 第五步：可选的空间位置过滤

位置过滤默认关闭。打开后，代码从 X/Y/Z 中选择一个轴：

```python
axis_map = {"x": 0, "y": 1, "z": 2}
coordinates = mesh.points[:, selected_axis]
```

然后按配置构造：

```text
coordinates >= position_filter_min（若设置）
coordinates <= position_filter_max（若设置）
```

并与 `leakage_mask` 相交。

这一层是当前代码中唯一可以显式告诉算法“只看叶尖附近”或“只看某个轴向区间”的机制。但默认
配置为：

```python
enable_position_filter = False
```

而且页面没有提供范围输入，因此当前正常使用时，算法并不知道叶尖在哪里，也不知道间隙区域的
几何范围。

### 5.6 第六步：删除小的高熵区域

泄漏候选使用与激波完全相同的 `_filter_small_clusters()`，只是最少点数从 20 改为 30：

```python
leakage_mask = self._filter_small_clusters(
    mesh.points,
    leakage_mask,
    min_points=30,
)
```

仍然使用候选点平均最近邻距离的三倍作为连通半径，然后删除少于 30 点的连通分量。

这会去除零散高熵噪点，但 30 是网格点数而非物理面积或体积。同一泄漏结构在不同网格密度下可能
得到不同结果。

### 5.7 第七步：生成泄漏候选点云

最终索引为：

```python
selected_indices = numpy.where(leakage_mask)[0]
leakage_points = mesh.points[selected_indices]
```

新建点云：

```python
leakage_mesh = pyvista.PolyData(leakage_points)
leakage_mesh["entropy"] = entropy[selected_indices]
```

如果存在壁面距离，再附加：

```python
leakage_mesh["wall_distance"] = wall_distance[selected_indices]
```

最后保存：

```python
self.leakage_meshes[height_key] = leakage_mesh
```

与激波一样，该结果只有候选点，没有原流场面的连接。

### 5.8 泄漏方法的物理含义与边界

高熵通常表示不可逆损失和强混合，因此用静熵寻找泄漏流具有工程依据。但高熵并不唯一对应泄漏：

- 尾迹会产生高熵；
- 分离和回流会产生高熵；
- 激波损失和激波—边界层相互作用会产生高熵；
- 强剪切混合区会产生高熵；
- 数值耗散也可能抬高局部熵。

当前算法没有使用：

- 叶尖和间隙几何位置；
- 从压力面跨间隙流向吸力面的速度分量；
- 涡量、Q-criterion 或 λ₂；
- 泄漏流线的来源追踪；
- 总压损失与主流/尾迹分类；
- 涡核中心识别。

因此青色点更准确的解释是：

> 满足当前静熵阈值、壁面距离、可选位置范围和空间连续性规则的高损失候选区。

在已知这些高损失区域位于叶尖间隙并符合泄漏结构时，才可以进一步把它们解释为泄漏流标注。

## 6. 从候选点云到区域中心

激波和泄漏候选点生成后，都会调用：

```python
_compute_centers(candidate_points, max_centers)
```

激波最多三个中心，泄漏最多两个中心。中心没有直接画到场景里，主要用于：

1. 估计有几个主要独立候选区；
2. 为拟合线选择各区域附近的点。

中心识别重新建立一套连通关系，不直接复用小簇过滤时的分量标签。

对每个候选点，程序查询最多十个近邻。取查询结果中最远一个近邻的距离，再对所有点取中位数：

```text
base_distance = median(each point's k-th neighbor distance)
connection_radius = base_distance × 2
```

在该半径内的点对视为连通，构造对称稀疏邻接矩阵后求连通分量。每个分量的中心是所有点坐标的
算术平均：

```text
center = mean(cluster_points, axis=0)
```

如果区域数超过允许上限，按分量点数从大到小保留主要区域：

```text
激波：保留最大 3 个分量中心
泄漏：保留最大 2 个分量中心
```

如果没有任何连通点对，直接返回所有候选点的整体质心。SciPy 不可用时尝试 KMeans；再不可用则也
返回整体质心。

需要注意，小簇过滤用的是“平均最近邻距离 × 3”，中心识别用的是“第 k 近邻距离中位数 × 2”。
两者不是同一个空间分区，因此保留下来的一个小簇过滤分量，可能在中心阶段被重新拆分或合并。

中心只是几何质心，不是激波面物理中心，也不是泄漏涡涡核。

## 7. 从候选区域到拟合线

当用户同时要求显示候选点和 `Fitted` 时，渲染层调用：

```python
compute_fitted_lines(active_heights)
```

只打开 `Fitted` 而没有打开激波或泄漏，不会生成线，因为拟合输入来自已经识别的候选点云。

### 7.1 怎样按中心选择拟合点

对一个位置的激波或泄漏候选点：

```python
candidate_points = candidate_mesh.points
centers = shock_centers[height_key]  # 或 leakage_centers
```

对每个中心计算全部候选点到中心的欧氏距离，并选择最近的：

```text
max(10, 候选点总数 // 中心数)
```

个点。

这个过程没有使用前一步连通分量的标签，也没有把一个点唯一分配给某个中心。因此两个中心的最近点
集合可能重叠。算法的含义是“在每个主要中心附近取一组点做趋势拟合”，不是严格地为每个物理区域
恢复原始分区。

### 7.2 怎样从一团候选点提取所谓“前缘点”

默认参数：

```python
use_all_points = False
grid_resolution = 150
```

因此拟合前调用：

```python
extract_leading_edge_points(group_points, grid_resolution=150)
```

对每个点计算：

```text
theta = atan2(y, x)
radius = sqrt(x² + y²)
z = point[:, 2]
```

`theta` 范围是 `[-π, π]`，代码先加 π 变成 `[0, 2π]`，然后把整个圆周均分为 150 个角度区间。

对每个角度区间：

- 选择 Z 最小的点；
- 如果两个点 Z 差小于 `1e-6`，选择半径更小的点。

这样一团候选点被压缩成“每个周向角度上最靠前的一个点”。这一步明确假设：

- 周向旋转轴是 Z；
- Z 是轴向坐标；
- Z 越小越靠流动特征的前缘；
- 同一候选区域在周向上可以表示为单值的 `z(theta)`。

如果坐标系不是这样定义，或者一个角度上存在多层特征，这个前缘提取会产生错误或丢失分支。

### 7.3 怎样拟合 `z(theta)`

进入 `fit_line_to_points()` 后至少需要三个点。程序重新计算每点的 `theta`、半径和 Z，并按 theta
排序。

相同 theta 的多个点会把 Z 取平均：

```python
unique_theta = numpy.unique(theta_sorted)
z_unique = [mean(z at same theta) for theta in unique_theta]
```

然后在最小和最大 theta 之间生成默认 1000 个采样角：

```python
theta_fit = numpy.linspace(theta_min, theta_max, 1000)
```

默认拟合方法是样条：

```text
不同 theta 不少于 4 个
    → CubicSpline(theta, z, bc_type="natural")

点数较少
    → UnivariateSpline，阶数不超过点数 - 1

SciPy 插值不可用
    → 最高二次多项式
```

若配置选择多项式，则使用 `numpy.polyfit()`，次数不超过点数减一，并可能使用短滑动平均平滑 Z。

正的 `extension_ratio` 会被强制限制为 0，拟合线不向输入角度范围外延伸。生成的 theta 还会被 clip
到原数据范围。

### 7.4 怎样从二维拟合映射回三维

程序没有把拟合结果投影回原始网格表面，而是取输入点平均半径：

```text
radius_mean = mean(sqrt(x² + y²))
```

然后映射：

```text
x_fit = radius_mean × cos(theta_fit)
y_fit = radius_mean × sin(theta_fit)
z_fit = fitted_z(theta_fit)
```

这意味着整条拟合线位于一个半径恒定的圆柱面上。即使原候选点半径随 theta 变化，拟合线也不会保留
这种径向变化。

配置中虽然有：

```python
project_to_mesh = True
```

但当前主实现没有执行网格投影。`fallback_method`、tube 半径以及拟合控制点显示等配置也未接入实际
绘制。

另一个几何边界是 theta 的 `-π/π` 接缝：代码直接按数值排序，没有对跨接缝的区域做角度展开。
如果同一特征跨越接缝，它可能被解释为横跨接近整个 `[-π, π]` 范围，生成不符合预期的长曲线。

### 7.5 拟合线怎样保存

拟合后的三维点构造成 `PolyData`，并设置一条连续 polyline：

```python
fitted_line = pyvista.PolyData(fitted_points)
fitted_line.lines = [N, 0, 1, 2, ..., N-1]
```

分别保存为：

```python
self.fitted_shock_lines[height_key] = [line_1, line_2, ...]
self.fitted_leakage_lines[height_key] = [line_1, line_2, ...]
```

默认最多对应三个激波中心和两个泄漏中心，但某个中心的可用前缘点不足或样条失败时，不会生成该
中心的线。

## 8. 识别结果怎样成为可见标注

`FlowRenderingMixin._render_to_plotter()` 按固定图层顺序加入场景：

```text
基础流场标量云图
    ↓
激波候选点
    ↓
泄漏候选点
    ↓
激波拟合线
    ↓
泄漏拟合线
    ↓
坐标轴
```

### 8.1 基础流场云图

对选中的每个位置：

```python
plotter.add_mesh(
    display_mesh,
    scalars=selected_variable,
    cmap="jet",
    show_edges=show_edges,
    clim=color_limits,
)
```

基础云图可以显示 Mach、Pressure、Entropy 或任何共同标量。其颜色范围可以是所有切片全局范围、
当前选中切片局部范围或自定义范围。

基础云图所选变量与特征检测变量相互独立。例如页面可以显示 Mach 云图，同时激波仍用 Pressure
检测，泄漏仍用 Static Entropy 检测。

### 8.2 激波点云标注

每个 `shock_mesh` 以红色球形点绘制：

```python
plotter.add_mesh(
    shock_mesh,
    color="#FF4444",
    point_size=10,
    render_points_as_spheres=True,
    opacity=0.85,
    style="points",
)
```

颜色只表示“属于激波候选类别”，没有用 `gradient_magnitude` 再做连续着色，也没有显示置信度。

### 8.3 泄漏点云标注

每个 `leakage_mesh` 以青色球形点绘制：

```python
plotter.add_mesh(
    leakage_mesh,
    color="#00CED1",
    point_size=10,
    render_points_as_spheres=True,
    opacity=0.80,
    style="points",
)
```

同样，颜色表示类别，不表示熵值高低。

### 8.4 拟合线标注

激波拟合线默认：

```text
颜色 #FF3333
线宽 10
透明度 0.95
```

泄漏拟合线默认：

```text
颜色 #00BFFF
线宽 10
透明度 0.95
```

当前渲染实际使用普通线宽，没有按照配置把线转换成 tube；也没有显示拟合使用的离散点。

### 8.5 多叶片复制时发生什么

当前假定完整叶轮为 16 片，角度步长固定：

```text
360° / 16 = 22.5°
```

基础网格、激波点云和泄漏点云通过绕 Z 轴旋转后合并；拟合线逐条复制和旋转。

算法只在原始网格上识别一次。其他叶片上的红点、青点和拟合线只是几何旋转副本，不是每个叶片
分别重新计算得到的独立结果。

## 9. 用伪代码串起完整过程

下面的伪代码与当前实现顺序基本一致，可用来理解从文件到标注的全过程。

### 9.1 数据读取

```python
processor = FlowFieldProcessor(folder)

# 构造阶段立即执行
parse performance.txt if present

files = glob("*_flow.csv")
assert len(files) <= max_data_files

valid_slices = []

for file in files:
    key = normalize_filename_to_location_key(file)
    reject_duplicate_key(key)

    try:
        lines = read_all_utf8_lines(file)
        locate("[Data]", "[Faces]")

        header = parse_header()
        values = parse_all_rows_as_float()
        assert every_row_has_same_columns()

        points = values[:, 0:3]
        assert all_coordinates_are_finite(points)

        faces = parse_and_validate_face_indices()
        mesh = PolyData(points, faces)

        for variable in header[3:]:
            mesh.point_data[variable] = values[:, variable_column]

        valid_slices.append((key, mesh, header[3:]))
    except Exception:
        log_and_skip_this_file()

sort(valid_slices)
meshes = {key: mesh for each valid slice}

scalar_variables = intersection_of_all_slice_variables()

for variable in scalar_variables:
    global_ranges[variable] = finite_min_max_across_all_slices()
```

### 9.2 激波识别

```python
for height in active_heights:
    mesh = meshes[height]
    p = mesh[pressure_variable]

    if wall_distance exists:
        wall_mask = wall_distance >= 0.001
    else:
        wall_mask = all_true

    pressure_change_indicator = nearest_neighbor_weighted_pressure_change(
        mesh.points,
        p,
        neighbors=5,
    )

    shock_mask = (
        pressure_change_indicator
        >= 0.60 * max(pressure_change_indicator)
    )

    shock_mask &= (
        normalized_pressure_change_indicator >= 0.10
    )

    shock_mask &= wall_mask

    if Mach exists:
        shock_mask &= Mach > 1.0

    shock_mask = remove_connected_components_smaller_than(
        shock_mask,
        20 points,
    )

    shock_meshes[height] = point_cloud(mesh.points[shock_mask])
    shock_centers[height] = largest_component_centers(
        shock_meshes[height],
        at_most=3,
    )
```

### 9.3 泄漏识别

```python
for height in active_heights:
    mesh = meshes[height]
    entropy = mesh["Static Entropy [ J kg^-1 K^-1 ]"]

    threshold = percentile(entropy, 92)
    leakage_mask = entropy > threshold

    if wall_distance exists:
        leakage_mask &= wall_distance > 0.002

    if position_filter enabled:
        leakage_mask &= coordinate_in_configured_range()

    leakage_mask = remove_connected_components_smaller_than(
        leakage_mask,
        30 points,
    )

    leakage_meshes[height] = point_cloud(mesh.points[leakage_mask])
    leakage_centers[height] = largest_component_centers(
        leakage_meshes[height],
        at_most=2,
    )
```

### 9.4 拟合和绘制

```python
for each shock/leakage center:
    nearby_points = nearest_candidate_points(center)
    leading_points = minimum_z_point_in_each_theta_bin(nearby_points)
    z_of_theta = cubic_spline(leading_points)
    fitted_line = map_to_constant_mean_radius(z_of_theta)

plot base scalar meshes
plot shock candidates as red points
plot leakage candidates as cyan points
plot shock fitted lines as red lines
plot leakage fitted lines as blue-cyan lines
```

## 10. 目前最需要注意的技术事实

如果要基于这些标注做工程判断，必须记住以下事实：

1. 流场文件前三列按位置而不是列名解释为坐标；
2. 物理量必须是所有切片共同拥有的同名 point data；
3. 压力变化算法是近邻加权突变指标，不是严格的有量纲压力梯度；
4. 激波阈值相对于每个切片自身最大值，不是跨切片统一绝对阈值；
5. 激波 mask 不检查压力变化正负，也不验证激波前后守恒跃迁；
6. 泄漏默认只是每切片最高 8% 静熵点经过壁面和聚类过滤；
7. 高熵并不唯一对应泄漏流；
8. 壁面距离阈值使用固定米制数值，必须与实际模型尺度匹配；
9. 20/30 点的小簇阈值受网格密度影响；
10. 中心识别重新计算空间连通关系，不复用小簇过滤标签；
11. 拟合线假定周向绕 Z、Z 是轴向、最小 Z 是特征前缘；
12. 拟合线位于平均半径圆柱面，没有投影回真实网格；
13. 跨越 `-π/π` 接缝的特征没有角度展开处理；
14. 红点和青点是候选类别标注，没有置信度；
15. 多叶片标注是原始识别结果的旋转复制；
16. 非有限压力或熵值可能使整片识别失效；
17. 识别结果只存在于处理器缓存和导出场景，不写回原始结果。

因此，当前代码适合把复杂流场中的高压力突变区和高熵损失区快速突出，供工程人员交互检查；如果要
把结果用作自动定量结论，还需要结合坐标与单位元数据、几何位置、速度矢量、跨特征状态跃迁、网格
尺度和算法版本进一步验证。
