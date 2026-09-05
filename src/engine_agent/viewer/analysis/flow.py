"""Shock, leakage, clustering, and fitted-line analysis for flow fields."""

from typing import List, Optional

import numpy as np
import pyvista as pv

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

SHOCK_VISUALIZATION_CONFIG = {
    "color": "#FF4444",
    "point_size": 10,
    "opacity": 0.85,
    "render_as_spheres": True,
    "max_centers": 3,
}

LEAKAGE_VISUALIZATION_CONFIG = {
    "color": "#00CED1",
    "point_size": 10,
    "opacity": 0.80,
    "render_as_spheres": True,
    "max_centers": 2,
}

FITTED_LINE_CONFIG = {
    "fit_method": "spline",
    "polynomial_degree": 3,
    "grid_resolution": 150,
    "extension_ratio": 0,
    "line_points": 1000,
    "shock_line_color": "#FF3333",
    "leakage_line_color": "#00BFFF",
    "line_width": 10,
    "line_opacity": 0.95,
    "render_lines_as_tubes": True,
    "line_tube_radius": None,
    "fitted_point_size": 6,
    "fitted_point_color_shock": "red",
    "fitted_point_color_leakage": "black",
    "fitted_point_opacity": 1.0,
    "fitted_points_spacing": 10,
    "use_all_points": False,
    "project_to_mesh": True,
    "fallback_method": "center_line",
    "min_points_for_fit": 3,
}


class FlowAnalysisMixin:
    """Analyze meshes already loaded by the parsing layer."""

    def _compute_gradient_manual(self, points: np.ndarray, scalar_values: np.ndarray) -> np.ndarray:
        """
        增强版梯度计算：使用KDTree优化的加权梯度算法
        移植自原版CFD_flow_visualization.py的精确梯度算法
        """
        grad_magnitude = np.zeros(len(points))

        try:
            from scipy.spatial import cKDTree

            tree = cKDTree(points)
            k_nearest = min(5, len(points) - 1)

            # 批量查询所有点的最近邻（比循环查询快）
            distances_all, indices_all = tree.query(points, k=k_nearest + 1)  # +1 因为包含自身

            # 处理每个点的梯度
            for i in range(len(points)):
                indices = indices_all[i][1:]  # 排除自身
                distances = distances_all[i][1:]

                if len(indices) < 2:
                    continue

                neighbor_points = points[indices] - points[i]
                neighbor_values = scalar_values[indices] - scalar_values[i]
                distances = np.where(distances > 1e-10, distances, 1e-10)

                # 距离平方反比加权
                weights = 1.0 / (distances**2)
                gradients = (neighbor_points.T * (neighbor_values / distances * weights)).T
                gradient_vec = np.sum(gradients, axis=0) / np.sum(weights)
                grad_magnitude[i] = np.linalg.norm(gradient_vec)

        except ImportError:
            # 如果没有scipy，使用简化的方法（较慢，但不依赖scipy）
            print("[Warning] scipy不可用，使用较慢的梯度计算方法")
            for i in range(len(points)):
                distances = np.linalg.norm(points - points[i], axis=1)
                k_nearest = min(5, len(points) - 1)
                nearest_indices = np.argsort(distances)[1 : k_nearest + 1]

                if len(nearest_indices) < 2:
                    continue

                neighbor_points = points[nearest_indices] - points[i]
                neighbor_values = scalar_values[nearest_indices] - scalar_values[i]
                neighbor_distances = distances[nearest_indices]
                neighbor_distances = np.where(neighbor_distances > 1e-10, neighbor_distances, 1e-10)

                weights = 1.0 / (neighbor_distances**2)
                gradients = (neighbor_points.T * (neighbor_values / neighbor_distances * weights)).T
                gradient_vec = np.sum(gradients, axis=0) / np.sum(weights)
                grad_magnitude[i] = np.linalg.norm(gradient_vec)

        return grad_magnitude

    def _filter_small_clusters(self, points, mask, min_points):
        if not mask.any() or min_points <= 0:
            return mask
        try:
            from scipy.spatial import cKDTree
            from scipy.sparse import csr_matrix
            from scipy.sparse.csgraph import connected_components

            sel_idx = np.where(mask)[0]
            if len(sel_idx) < min_points:
                return np.zeros_like(mask)

            sel_pts = points[sel_idx]
            tree = cKDTree(sel_pts)
            pairs = tree.query_pairs(r=tree.query(sel_pts, k=2)[0][:, 1].mean() * 3)

            rows, cols = zip(*pairs) if pairs else ([], [])
            n = len(sel_pts)
            mat = csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(n, n))
            n_cmp, labels = connected_components(mat, directed=False)

            new_mask = mask.copy()
            for i in range(n_cmp):
                if np.sum(labels == i) < min_points:
                    new_mask[sel_idx[labels == i]] = False
            return new_mask
        except:
            return mask

    def _compute_centers(
        self, points: np.ndarray, max_centers: int = 1, verbose: bool = False
    ) -> List[np.ndarray]:
        """
        增强版中心点计算：移植自原版CFD_flow_visualization.py
        使用连通分量分析识别多个独立区域的中心点

        参数:
            points: 点坐标数组 (N, 3)
            max_centers: 最大中心点数量（用于多道激波或多个泄漏流区域）
            verbose: 是否输出详细信息

        返回:
            中心点列表，每个中心点是一个 (3,) 数组
        """
        if len(points) == 0:
            return []
        if max_centers == 1:
            return [np.mean(points, axis=0)]

        # 多个中心：使用连通分量方法识别多个区域
        try:
            from scipy.spatial import cKDTree
            from scipy.sparse import csr_matrix
            from scipy.sparse.csgraph import connected_components

            if verbose:
                print(f"[Info] 开始识别多个中心点（最大数量: {max_centers}）...")
                print(f"[Info] 输入点数: {len(points)}")

            # 构建KDTree
            tree = cKDTree(points)

            # 计算每个点的第10个最近邻距离，用于估计点云密度
            distances = []
            k_neighbors = min(10, len(points))
            for pt in points:
                dists, _ = tree.query(pt, k=k_neighbors)
                distances.append(dists[-1])  # 第10个最近邻的距离

            typical_distance = np.median(distances) * 2  # 典型距离的2倍作为连接阈值

            if verbose:
                print(f"[Info] 典型距离（第10近邻中位数）: {np.median(distances):.6f}")
                print(f"[Info] 连接阈值（典型距离×2）: {typical_distance:.6f}")

            # 构建邻接矩阵：距离小于连接阈值的点对视为连通
            pairs = tree.query_pairs(r=typical_distance)
            n = len(points)

            if len(pairs) == 0:
                # 没有连接的点，返回整体质心
                if verbose:
                    print(f"[Warning] 未找到连通的点对，返回整体质心")
                return [np.mean(points, axis=0)]

            if verbose:
                print(f"[Info] 找到 {len(pairs)} 个连通点对")

            # 创建稀疏邻接矩阵
            rows, cols = zip(*pairs)
            data = np.ones(len(pairs))
            adjacency = csr_matrix((data, (rows, cols)), shape=(n, n))
            adjacency = adjacency + adjacency.T  # 对称化

            # 找连通分量（独立的区域）
            n_components, labels = connected_components(adjacency, directed=False)

            if verbose:
                print(f"[Info] 识别到 {n_components} 个连通区域（独立簇）")

            # 计算每个连通分量的质心
            centers = []
            cluster_sizes = []
            for i in range(n_components):
                cluster_points = points[labels == i]
                cluster_size = len(cluster_points)
                cluster_sizes.append(cluster_size)
                if cluster_size > 0:
                    center = np.mean(cluster_points, axis=0)
                    centers.append(center)
                    if verbose:
                        print(f"[Info]   区域 {i+1}: {cluster_size} 个点, 中心点: {center}")

            # 按簇大小排序，保留最大的max_centers个
            if len(centers) > max_centers:
                sorted_indices = np.argsort(cluster_sizes)[::-1]  # 从大到小排序
                selected_centers = [centers[i] for i in sorted_indices[:max_centers]]
                if verbose:
                    print(
                        f"[Info] 连通区域数量 ({len(centers)}) 超过最大数量 ({max_centers})，保留最大的 {max_centers} 个区域"
                    )
                return selected_centers

            if verbose:
                print(f"[Info] 最终识别到 {len(centers)} 个中心点")

            return centers if centers else [np.mean(points, axis=0)]

        except ImportError:
            # 如果没有scipy，使用简化的KMeans方法
            try:
                from sklearn.cluster import KMeans

                n_clusters = min(max_centers, len(points))
                kmeans = KMeans(n_clusters=n_clusters, n_init=10).fit(points)
                return list(kmeans.cluster_centers_)
            except ImportError:
                if verbose:
                    print("[Warning] scipy和sklearn都不可用，使用整体质心")
                return [np.mean(points, axis=0)]
        except Exception as e:
            if verbose:
                print(f"[Warning] 计算中心点失败: {e}，使用整体质心")
            return [np.mean(points, axis=0)]

    def extract_leading_edge_points(
        self, points: np.ndarray, grid_resolution: int = 100
    ) -> np.ndarray:
        """
        提取前缘点：移植自原版CFD_flow_visualization.py
        将3D点按周向角度网格化，在每个角度区间内选择Z值最小的点（轴向最前端）作为前缘点

        参数:
            points: 点坐标数组 (N, 3)，[x, y, z]，其中z是轴向
            grid_resolution: 角度网格分辨率（将360度分成多少个区间）

        返回:
            前缘点坐标数组 (M, 3)，M <= N
        """
        if len(points) == 0:
            return np.array([])

        # 提取坐标分量
        x, y, z = points[:, 0], points[:, 1], points[:, 2]

        # 计算周向角度（弧度，范围 -π 到 π）
        theta = np.arctan2(y, x)

        # 计算径向距离
        radius = np.sqrt(x**2 + y**2)

        # 将角度标准化到 [0, 2π] 以便网格化
        theta_normalized = theta + np.pi

        # 创建角度网格：将360度分成grid_resolution个区间
        grid_size_theta = (2 * np.pi) / grid_resolution

        # 在每个角度区间内选择Z值最小的点（前缘）
        grid_dict = {}
        for i in range(len(points)):
            grid_idx = int(theta_normalized[i] / grid_size_theta)
            grid_idx = min(grid_idx, grid_resolution - 1)  # 防止溢出

            if grid_idx not in grid_dict:
                grid_dict[grid_idx] = i
            else:
                idx_existing = grid_dict[grid_idx]
                # 优先选择Z值较小的点（轴向更前）
                # 如果Z值相近，选择半径较小的点（更靠近中心）
                z_diff = abs(z[i] - z[idx_existing])
                if z[i] < z[idx_existing] - 1e-6:
                    grid_dict[grid_idx] = i
                elif z_diff < 1e-6 and radius[i] < radius[idx_existing]:
                    grid_dict[grid_idx] = i

        # 提取前缘点的索引
        leading_edge_indices = list(grid_dict.values())
        if len(leading_edge_indices) == 0:
            return np.array([])

        leading_edge_points = points[leading_edge_indices]
        return leading_edge_points

    def fit_line_to_points(self, points: np.ndarray) -> Optional[pv.PolyData]:
        """
        对前缘点进行曲线拟合：移植自原版CFD_flow_visualization.py
        在周向角度-轴向平面上进行2D拟合，然后映射回3D空间

        参数:
            points: 前缘点坐标 (N, 3)，其中z是轴向

        返回:
            拟合曲线的PolyData线条，如果拟合失败返回None
        """
        min_points_for_fit = self.fitted_line_params.get("min_points_for_fit", 3)
        if len(points) < min_points_for_fit:
            return None

        try:
            # 准备拟合数据
            x, y, z = points[:, 0], points[:, 1], points[:, 2]
            theta = np.arctan2(y, x)
            radius = np.sqrt(x**2 + y**2)
            radius_mean = np.mean(radius)

            # 排序并去重
            sort_idx = np.argsort(theta)
            theta_sorted = theta[sort_idx]
            z_sorted = z[sort_idx]

            unique_theta = np.unique(theta_sorted)
            if len(unique_theta) < len(theta_sorted):
                z_unique = np.array([z_sorted[theta_sorted == th].mean() for th in unique_theta])
                theta_sorted, z_sorted = unique_theta, z_unique

            # 生成拟合角度范围
            method = self.fitted_line_params.get("fit_method", "polynomial")
            n_points = self.fitted_line_params.get("line_points", 800)
            extension_ratio = self.fitted_line_params.get("extension_ratio", 0.0)

            theta_min = theta_sorted.min()
            theta_max = theta_sorted.max()
            theta_range = theta_max - theta_min

            # 限制扩展以避免连接不同组的点
            extension_ratio = min(extension_ratio, 0.0)  # 完全禁止扩展
            theta_fit = np.linspace(
                theta_min - theta_range * extension_ratio,
                theta_max + theta_range * extension_ratio,
                n_points,
            )

            # 确保theta_fit不超出数据范围
            theta_fit = np.clip(theta_fit, theta_min, theta_max)

            # 执行拟合
            if method == "polynomial":
                degree = self.fitted_line_params.get("polynomial_degree", 2)
                degree = min(degree, len(theta_sorted) - 1)
                coeffs = np.polyfit(theta_sorted, z_sorted, degree)
                poly_func = np.poly1d(coeffs)
                z_fit = poly_func(theta_fit)

                # 平滑处理
                if len(z_fit) > 5:
                    window_size = min(5, len(z_fit) // 10)
                    if window_size >= 3:
                        z_fit = np.convolve(z_fit, np.ones(window_size) / window_size, mode="same")

            elif method == "spline":
                try:
                    from scipy.interpolate import UnivariateSpline, CubicSpline

                    if len(theta_sorted) >= 4:
                        spline = CubicSpline(theta_sorted, z_sorted, bc_type="natural")
                    else:
                        spline = UnivariateSpline(
                            theta_sorted,
                            z_sorted,
                            s=len(theta_sorted) * 0.1,
                            k=min(3, len(theta_sorted) - 1),
                        )
                    z_fit = spline(theta_fit)
                except ImportError:
                    print("[Warning] scipy未安装，使用多项式拟合替代")
                    # 回退到多项式拟合
                    degree = min(2, len(theta_sorted) - 1)
                    coeffs = np.polyfit(theta_sorted, z_sorted, degree)
                    poly_func = np.poly1d(coeffs)
                    z_fit = poly_func(theta_fit)
            else:
                print(f"[Warning] 未知的拟合方法: {method}")
                return None

            # 映射回3D空间
            x_fit = radius_mean * np.cos(theta_fit)
            y_fit = radius_mean * np.sin(theta_fit)
            fitted_points = np.column_stack([x_fit, y_fit, z_fit])

            # 创建PolyData线条
            fitted_line = pv.PolyData(fitted_points)
            n_points_line = len(fitted_points)
            lines = np.insert(np.arange(n_points_line), 0, n_points_line)
            fitted_line.lines = lines

            return fitted_line

        except Exception as e:
            print(f"[Warning] 拟合失败: {e}")
            return None

    def compute_fitted_lines(self, active_heights: List[str]):
        """
        计算激波和泄漏流的拟合线
        """
        # 清除之前的拟合线
        self.fitted_shock_lines.clear()
        self.fitted_leakage_lines.clear()

        # 激波拟合线
        if self.shock_meshes:
            print(f"\n[Info] 计算激波拟合线...")
            for h_key in active_heights:
                if h_key in self.shock_meshes:
                    shock_mesh = self.shock_meshes[h_key]
                    shock_points = shock_mesh.points
                    domain_scalar = getattr(
                        self, "domain_id_scalar", "__engine_agent_domain_id"
                    )
                    shock_domain_ids = (
                        np.asarray(shock_mesh[domain_scalar], dtype=np.int16)
                        if domain_scalar in shock_mesh.point_data
                        else None
                    )

                    # 根据中心点分组拟合
                    if h_key in self.shock_centers:
                        centers = self.shock_centers[h_key]
                        fitted_lines = []

                        # 简化版分组：为每个中心点拟合一条线
                        for i, center in enumerate(centers):
                            # 找到距离中心点最近的一部分点用于拟合
                            distances = np.linalg.norm(shock_points - center, axis=1)
                            # 使用最近的一定比例的点
                            n_points_for_fit = max(10, len(shock_points) // len(centers))
                            closest_indices = np.argsort(distances)[:n_points_for_fit]
                            group_points = shock_points[closest_indices]
                            domain_id = None
                            if shock_domain_ids is not None:
                                ids, counts = np.unique(
                                    shock_domain_ids[closest_indices], return_counts=True
                                )
                                if ids.size:
                                    domain_id = int(ids[np.argmax(counts)])

                            # 提取前缘点并拟合
                            if self.fitted_line_params.get("use_all_points", False):
                                fit_points = group_points
                            else:
                                fit_points = self.extract_leading_edge_points(
                                    group_points,
                                    self.fitted_line_params.get("grid_resolution", 100),
                                )

                            fitted_line = self.fit_line_to_points(fit_points)
                            if fitted_line:
                                if domain_id is not None:
                                    fitted_line[domain_scalar] = np.full(
                                        fitted_line.n_points,
                                        domain_id,
                                        dtype=np.int16,
                                    )
                                fitted_lines.append(fitted_line)
                                print(f"[Info] ✓ 切片 {h_key}: 激波拟合线 {i+1} 创建成功")

                        if fitted_lines:
                            self.fitted_shock_lines[h_key] = fitted_lines

        # 泄漏流拟合线
        if self.leakage_meshes:
            print(f"\n[Info] 计算泄漏流拟合线...")
            for h_key in active_heights:
                if h_key in self.leakage_meshes:
                    leakage_mesh = self.leakage_meshes[h_key]
                    leakage_points = leakage_mesh.points
                    domain_scalar = getattr(
                        self, "domain_id_scalar", "__engine_agent_domain_id"
                    )
                    leakage_domain_ids = (
                        np.asarray(leakage_mesh[domain_scalar], dtype=np.int16)
                        if domain_scalar in leakage_mesh.point_data
                        else None
                    )

                    # 根据中心点分组拟合
                    if h_key in self.leakage_centers:
                        centers = self.leakage_centers[h_key]
                        fitted_lines = []

                        for i, center in enumerate(centers):
                            # 找到距离中心点最近的一部分点用于拟合
                            distances = np.linalg.norm(leakage_points - center, axis=1)
                            n_points_for_fit = max(10, len(leakage_points) // len(centers))
                            closest_indices = np.argsort(distances)[:n_points_for_fit]
                            group_points = leakage_points[closest_indices]
                            domain_id = None
                            if leakage_domain_ids is not None:
                                ids, counts = np.unique(
                                    leakage_domain_ids[closest_indices], return_counts=True
                                )
                                if ids.size:
                                    domain_id = int(ids[np.argmax(counts)])

                            # 提取前缘点并拟合
                            if self.fitted_line_params.get("use_all_points", False):
                                fit_points = group_points
                            else:
                                fit_points = self.extract_leading_edge_points(
                                    group_points,
                                    self.fitted_line_params.get("grid_resolution", 100),
                                )

                            fitted_line = self.fit_line_to_points(fit_points)
                            if fitted_line:
                                if domain_id is not None:
                                    fitted_line[domain_scalar] = np.full(
                                        fitted_line.n_points,
                                        domain_id,
                                        dtype=np.int16,
                                    )
                                fitted_lines.append(fitted_line)
                                print(f"[Info] ✓ 切片 {h_key}: 泄漏流拟合线 {i+1} 创建成功")

                        if fitted_lines:
                            self.fitted_leakage_lines[h_key] = fitted_lines

    def detect_shocks(self, active_heights: List[str]):
        """
        增强版激波检测算法：移植自原版CFD_flow_visualization.py
        包含多层过滤机制：Wall Distance、梯度阈值、马赫数物理判断、聚类过滤
        """
        var_name = self.shock_params["shock_variable"]
        if var_name not in self.scalar_variables and "Pressure" in self.scalar_variables:
            var_name = "Pressure"  # fallback

        self.shock_meshes.clear()
        self.shock_centers.clear()
        self.fitted_shock_lines.clear()
        self.fitted_shock_points.clear()
        print(f"[Info] 开始激波检测，使用变量: {var_name}")

        for h_key in active_heights:
            if h_key not in self.meshes:
                continue
            mesh = self.meshes[h_key]
            if var_name not in mesh.point_data:
                continue

            try:
                # === 步骤0：Wall Distance过滤（排除叶片表面附近的点）===
                enable_wall_filter = self.shock_params.get("enable_wall_distance_filter", False)
                wall_distance_var = self.shock_params.get(
                    "wall_distance_variable", "Wall Distance [ m ]"
                )

                if enable_wall_filter and wall_distance_var in mesh.point_data:
                    wall_distance = mesh[wall_distance_var]
                    wall_threshold = self.shock_params.get("wall_distance_threshold", 0.005)
                    wall_mask = wall_distance >= wall_threshold
                    excluded_count = (~wall_mask).sum()
                    print(f"[Info] Wall Distance过滤: 排除 {excluded_count} 个靠近叶片表面的点")
                    if not wall_mask.any():
                        print(f"[Warning] Wall Distance过滤后无剩余点")
                        continue
                else:
                    wall_mask = np.ones(len(mesh.points), dtype=bool)

                # 1. 计算梯度（使用增强算法）
                print(f"[Info] 正在计算切片 {h_key} 的梯度...")
                grad = self._compute_gradient_manual(mesh.points, mesh[var_name])
                if grad.max() <= 0:
                    continue

                # 2. 归一化梯度并应用阈值
                grad_normalized = grad / grad.max()

                # 基于梯度强度的下限过滤
                min_grad_ratio = self.shock_params.get("min_gradient_ratio", 0.0)
                strong_gradient_mask = grad_normalized >= min_grad_ratio

                # 主阈值过滤
                threshold_factor = self.shock_params.get("gradient_threshold_factor", 0.75)
                threshold = grad.max() * threshold_factor
                shock_mask = (grad >= threshold) & strong_gradient_mask

                if not shock_mask.any():
                    continue

                # 3. 应用Wall Distance掩码
                shock_mask = shock_mask & wall_mask
                remaining_after_wall = shock_mask.sum()

                if not shock_mask.any():
                    print(f"[Info] 切片 {h_key}: Wall Distance过滤后无剩余激波候选点")
                    continue

                print(
                    f"[Info] 切片 {h_key}: Wall Distance过滤后剩余 {remaining_after_wall} 个激波候选点"
                )

                # 4. 马赫数物理判断（激波通常发生在超音速流动中）
                enable_mach_filter = self.shock_params.get("enable_mach_filter", True)
                mach_threshold = self.shock_params.get("mach_threshold", 1.0)
                mach_variable = self.shock_params.get("mach_variable", "Mach Number")

                if enable_mach_filter and mach_variable in mesh.point_data:
                    mach_values = mesh[mach_variable]
                    before_mach_count = shock_mask.sum()
                    mach_mask = mach_values > mach_threshold
                    shock_mask = shock_mask & mach_mask
                    after_mach_count = shock_mask.sum()
                    excluded_by_mach = before_mach_count - after_mach_count

                    if excluded_by_mach > 0:
                        print(f"[Info] 切片 {h_key}: 马赫数过滤排除 {excluded_by_mach} 个点")

                    if not shock_mask.any():
                        print(f"[Info] 切片 {h_key}: 马赫数过滤后无剩余激波候选点")
                        continue

                    print(f"[Info] 切片 {h_key}: 马赫数过滤后剩余 {after_mach_count} 个激波候选点")
                elif enable_mach_filter:
                    print(
                        f"[Warning] 切片 {h_key}: 未找到马赫数变量 '{mach_variable}'，跳过马赫数过滤"
                    )

                # 5. 聚类过滤小区域
                min_cluster_points = self.shock_params.get("min_cluster_points", 0)
                if min_cluster_points > 0:
                    shock_mask = self._filter_small_clusters(
                        mesh.points, shock_mask, min_cluster_points
                    )

                if not shock_mask.any():
                    continue

                # 6. 创建激波网格
                sel_pts = mesh.points[shock_mask]
                s_mesh = pv.PolyData(sel_pts)

                # 添加标量数据
                s_mesh["gradient_magnitude"] = grad[shock_mask]
                s_mesh["original_var"] = mesh[var_name][shock_mask]
                if wall_distance_var in mesh.point_data:
                    s_mesh["wall_distance"] = mesh[wall_distance_var][shock_mask]
                if mach_variable in mesh.point_data:
                    s_mesh["mach_number"] = mesh[mach_variable][shock_mask]
                domain_scalar = getattr(
                    self, "domain_id_scalar", "__engine_agent_domain_id"
                )
                if domain_scalar in mesh.point_data:
                    s_mesh[domain_scalar] = mesh[domain_scalar][shock_mask]

                self.shock_meshes[h_key] = s_mesh

                # 计算多中心点（支持多道激波）
                max_centers = self.visual_shock_params["max_centers"]
                self.shock_centers[h_key] = self._compute_centers(sel_pts, max_centers)

                print(
                    f"[Info] ✓ 切片 {h_key}: 检测到 {sel_pts.shape[0]} 个激波点，{len(self.shock_centers[h_key])} 个中心"
                )

            except Exception as e:
                print(f"[Warning] 切片 {h_key} 激波检测失败: {e}")
                import traceback

                traceback.print_exc()
                continue

        if self.shock_meshes:
            print(
                f"\n[Info] ✓ 激波检测完成！共 {len(self.shock_meshes)}/{len(active_heights)} 个切片检测到激波"
            )
        else:
            print(f"\n[Warning] ✗ 所有选中的切片均未检测到激波")
            print(f"         建议:")
            print(
                f"         1. 降低 gradient_threshold_factor (当前: {self.shock_params['gradient_threshold_factor']})"
            )
            print(
                f"         2. 降低 wall_distance_threshold (当前: {self.shock_params.get('wall_distance_threshold', 'N/A')})"
            )
            print(f"         3. 调整其他过滤参数")

    def detect_leakage(self, active_heights: List[str]):
        """
        增强版泄漏流检测算法：移植自原版CFD_flow_visualization.py
        基于熵值的多方法检测，支持位置过滤和多中心识别
        """
        var_name = self.leakage_params["leakage_variable"]
        self.leakage_meshes.clear()
        self.leakage_centers.clear()
        self.fitted_leakage_lines.clear()
        self.fitted_leakage_points.clear()
        print(f"[Info] 开始泄漏流检测，使用变量: {var_name}")

        for h_key in active_heights:
            if h_key not in self.meshes:
                continue
            mesh = self.meshes[h_key]
            if var_name not in mesh.point_data:
                print(f"[Warning] 切片 {h_key} 不包含变量 {var_name}")
                continue

            try:
                entropy = mesh[var_name]

                # === 步骤1：基于熵值选择候选点 ===
                method = self.leakage_params.get("detection_method", "percentile")

                if method == "percentile":
                    percentile = self.leakage_params.get("entropy_percentile", 85)
                    threshold = np.percentile(entropy, percentile)
                    leakage_mask = entropy > threshold
                    print(f"[Info] 切片 {h_key}: 熵阈值（{percentile}百分位）: {threshold:.2f}")

                elif method == "relative":
                    mean = entropy.mean()
                    std = entropy.std()
                    multiplier = self.leakage_params.get("entropy_std_multiplier", 2.0)
                    threshold = mean + multiplier * std
                    leakage_mask = entropy > threshold
                    print(
                        f"[Info] 切片 {h_key}: 熵阈值（mean + {multiplier}*std）: {threshold:.2f}"
                    )

                elif method == "absolute":
                    threshold = self.leakage_params.get("entropy_absolute_threshold")
                    if threshold is None:
                        print(
                            f"[Warning] 切片 {h_key}: absolute方法需要设置entropy_absolute_threshold"
                        )
                        continue
                    leakage_mask = entropy > threshold
                    print(f"[Info] 切片 {h_key}: 熵绝对阈值: {threshold:.2f}")

                else:
                    print(f"[Warning] 切片 {h_key}: 未知的检测方法: {method}")
                    continue

                if not leakage_mask.any():
                    print(f"[Info] 切片 {h_key}: 未找到高熵区域")
                    continue

                print(f"[Info] 切片 {h_key}: 初步筛选 {leakage_mask.sum()} 个高熵点")

                # === 步骤2：Wall Distance过滤 ===
                if self.leakage_params.get("enable_wall_filter", True):
                    wall_var = "Wall Distance [ m ]"
                    if wall_var in mesh.point_data:
                        min_dist = self.leakage_params.get("min_wall_distance", 0.001)
                        wall_dist = mesh[wall_var]
                        wall_mask = wall_dist > min_dist

                        excluded = leakage_mask.sum() - (leakage_mask & wall_mask).sum()
                        leakage_mask = leakage_mask & wall_mask
                        print(
                            f"[Info] 切片 {h_key}: Wall Distance过滤排除 {excluded} 个靠近壁面的点"
                        )
                    else:
                        print(f"[Warning] 切片 {h_key}: 未找到Wall Distance变量，跳过壁面过滤")

                if not leakage_mask.any():
                    print(f"[Info] 切片 {h_key}: Wall Distance过滤后无剩余点")
                    continue

                # === 步骤3：位置过滤（可选，用于叶尖泄漏流）===
                if self.leakage_params.get("enable_position_filter", False):
                    axis_map = {"x": 0, "y": 1, "z": 2}
                    axis = self.leakage_params.get("position_filter_axis", "z")
                    axis_idx = axis_map.get(axis, 2)

                    pos_min = self.leakage_params.get("position_filter_min")
                    pos_max = self.leakage_params.get("position_filter_max")

                    coords = mesh.points[:, axis_idx]
                    pos_mask = np.ones(len(coords), dtype=bool)

                    if pos_min is not None:
                        pos_mask &= coords >= pos_min
                    if pos_max is not None:
                        pos_mask &= coords <= pos_max

                    excluded_pos = leakage_mask.sum() - (leakage_mask & pos_mask).sum()
                    leakage_mask = leakage_mask & pos_mask
                    print(f"[Info] 切片 {h_key}: 位置过滤({axis}轴)排除 {excluded_pos} 个点")

                if not leakage_mask.any():
                    print(f"[Info] 切片 {h_key}: 位置过滤后无剩余点")
                    continue

                # === 步骤4：簇过滤 ===
                min_cluster = self.leakage_params.get("min_cluster_points", 10)
                if min_cluster > 0:
                    leakage_mask = self._filter_small_clusters(
                        mesh.points, leakage_mask, min_cluster
                    )

                if not leakage_mask.any():
                    print(f"[Info] 切片 {h_key}: 簇过滤后无剩余点")
                    continue

                # === 步骤5：创建泄漏流网格 ===
                selected_indices = np.where(leakage_mask)[0]
                leakage_points = mesh.points[selected_indices]
                l_mesh = pv.PolyData(leakage_points)

                # 添加标量数据
                l_mesh["entropy"] = entropy[selected_indices]
                if "Wall Distance [ m ]" in mesh.point_data:
                    l_mesh["wall_distance"] = mesh["Wall Distance [ m ]"][selected_indices]
                domain_scalar = getattr(
                    self, "domain_id_scalar", "__engine_agent_domain_id"
                )
                if domain_scalar in mesh.point_data:
                    l_mesh[domain_scalar] = mesh[domain_scalar][selected_indices]

                self.leakage_meshes[h_key] = l_mesh

                # 计算多中心点（泄漏流可能有多个区域）
                max_centers = self.visual_leakage_params["max_centers"]
                self.leakage_centers[h_key] = self._compute_centers(leakage_points, max_centers)

                print(
                    f"[Info] ✓ 切片 {h_key}: 检测到 {leakage_points.shape[0]} 个泄漏流点，{len(self.leakage_centers[h_key])} 个中心"
                )

            except Exception as e:
                print(f"[Warning] 切片 {h_key} 泄漏流检测失败: {e}")
                import traceback

                traceback.print_exc()
                continue

        if self.leakage_meshes:
            print(
                f"\n[Info] ✓ 泄漏流检测完成！共 {len(self.leakage_meshes)}/{len(active_heights)} 个切片检测到泄漏流"
            )
        else:
            print(f"\n[Warning] ✗ 所有选中的切片均未检测到泄漏流")
            print(f"         建议:")
            print(
                f"         1. 降低 entropy_percentile (当前: {self.leakage_params.get('entropy_percentile', 'N/A')})"
            )
            print(
                f"         2. 降低 min_wall_distance (当前: {self.leakage_params.get('min_wall_distance', 'N/A')})"
            )
            print(f"         3. 调整其他过滤参数")


__all__ = [
    "FITTED_LINE_CONFIG",
    "FlowAnalysisMixin",
    "LEAKAGE_DETECTION_CONFIG",
    "LEAKAGE_VISUALIZATION_CONFIG",
    "SHOCK_DETECTION_CONFIG",
    "SHOCK_VISUALIZATION_CONFIG",
]
