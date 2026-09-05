import math
import os
import numpy as np
from geomdl import NURBS
from geomdl import utilities
from typing import List, Tuple, Dict
import logging

from engine_agent.engineering.turbine.parameterization_profile_design.schems import resolve_wedge_data
from engine_agent.engineering.turbine.parameterization_profile_design.curve_methods import (
    evaluate_body_curve,
    offset_body_curve_midpoint,
    resize_body_curve,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.constants import (
    DEFAULT_CANONICAL_BETAS,
    DEFAULT_PRESSURE_CONTROL_COUNT,
    DEFAULT_SUCTION_CONTROL_COUNT,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.edge_conics import build_edge_conic
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.keypoints import (
    _key_point_tangent_angles_from_values,
    _oriented_trailing_edge_angles,
)
from engine_agent.engineering.turbine.parameterization_profile_design.profile_edges import (
    split_circular_edge_at_centerline,
    split_edge_at_parameter,
)

logger = logging.getLogger(__name__)


SEGMENT_SAMPLE_COUNTS = {
    "r12": 101,
    "r25": 50,
    "r53": 50,
    "r41": 100,
    "r34": 101,
}


class CurveSegment:
    def __init__(
            self,
            name,
            control_points,
            curve_points,
            degree,
            knot_vector,
            weights,
            curve_method=None,
            blade_params_key=None):
        self.name = name
        self.control_points = control_points  # 控制点坐标 (2xN数组)
        self.curve_points = curve_points  # 曲线上的点 (2xN数组)
        self.degree = degree  # 曲线阶数
        self.knot_vector = knot_vector  # 节点向量
        self.weights = weights  # 权重
        self.curve_method = curve_method
        self.blade_params_key = blade_params_key  # 关联的叶片参数键


class BladeGenerator:
    def __init__(self, turbine_1d_design_path, working_path):
        # 添加保存默认路径
        self.working_path = working_path
        self.turbine_1d_design_path = turbine_1d_design_path
        self.output_dir = working_path
        if not os.path.exists(self.output_dir):
            os.makedirs(self.output_dir)

        self.segments = []  # 存储所有曲线段
        self.blade_params_global = None  # 全局叶片参数
        self.original_blade_params = None  # 原始叶片参数
        self.key_points_dict = {}  # 关键点字典


        self.chord = None
        self.open_val = None
        self.stagger = None
        self.theta_in = None
        self.theta_out = None
        self.wedge_in = None
        self.wedge_out_mean = None
        self.wedge_in_suction = None
        self.wedge_in_pressure = None
        self.wedge_out_suction = None
        self.wedge_out_pressure = None
        self.radius_in = None
        self.radius_out = None
        self.pitch = None
        self.unguided_turning = None
        self.leading_edge_shape = "circular"
        self.trailing_edge_shape = "circular"
        self.leading_edge_fullness = 1.0
        self.trailing_edge_fullness = 1.0

        # 控制点系数
        self.d1 = None
        self.d2 = None
        self.d3 = None
        self.d4 = None
        self.d5 = None
        self.d54x = None
        self.d54y = None
        self.d15x = None
        self.d15y = None
        self.d25x = None
        self.d25y = None

    def compute_nurbs_curve(self,
                            control_points: np.ndarray,
                            degree: int,
                            weights: np.ndarray,
                            delta: float,
                            *,
                            sample_count: int | None = None) -> Tuple[np.ndarray,
                                                                      list]:
        """
        使用geomdl计算NURBS曲线点

        参数:
            control_points: 控制点数组 (2xN)
            degree: 曲线阶数
            weights: 权重数组 (长度等于控制点数)
            delta: 曲线精度
            sample_count: 精确采样点数；留空时按delta采样

        返回:
            curve_points: 曲线点数组 (2xM)
            knot_vector: 节点向量
        """
        curve = NURBS.Curve()
        curve.degree = degree

        # 将控制点转换为geomdl格式 ([[x,y], [x,y], ...])
        ctrlpts = control_points.T.tolist()  # 转置为Nx2后转换为列表
        curve.ctrlpts = ctrlpts
        curve.weights = weights.tolist()

        # 自动生成节点向量
        curve.knotvector = utilities.generate_knot_vector(
            curve.degree, len(curve.ctrlpts))

        if sample_count is None:
            curve.delta = delta
        else:
            curve.sample_size = max(2, int(sample_count))

        # 计算曲线点
        curve_points = curve.evalpts
        curve_points = np.array(curve_points).T  # 转换为2xN数组

        return curve_points, curve.knotvector

    def _edge_segment_weights(self, segment_name: str, control_count: int, degree: int) -> np.ndarray:
        weights = np.ones(int(control_count), dtype=float)
        wedge = self.wedge_in if segment_name == "r12" else 0.5 * (
            self.wedge_out_suction + self.wedge_out_pressure
        )
        w_quadratic = np.sin(wedge)
        if control_count == 3:
            weights[1] = w_quadratic
        elif control_count == 4 and degree == 3:
            weights[1] = (1 / 3) * 1 + (2 / 3) * w_quadratic
            weights[2] = (2 / 3) * w_quadratic + (1 / 3) * 1
        return weights

    def _stored_edge_weights(
        self,
        blade_params: dict,
        segment_name: str,
        control_count: int,
        degree: int,
    ) -> np.ndarray:
        stored = blade_params.get(f"{segment_name}_weights")
        if stored is not None:
            weights = np.asarray(stored, dtype=float)
            if (
                weights.shape == (control_count,)
                and np.all(np.isfinite(weights))
                and np.all(weights > 0.0)
            ):
                return weights
        return self._edge_segment_weights(segment_name, control_count, degree)

    @staticmethod
    def _normalize_control_count(value, default=4) -> int:
        try:
            count = int(value if value is not None else default)
        except (TypeError, ValueError):
            count = int(default)
        return max(4, min(8, count))

    @staticmethod
    def _bounded_beta(value, default=0.4) -> float:
        try:
            beta = float(value if value is not None else default)
        except (TypeError, ValueError):
            beta = float(default)
        if not np.isfinite(beta):
            beta = float(default)
        return float(np.clip(beta, 0.04, 0.75))

    @classmethod
    def _normalize_edge_control_count(cls, value, default=4) -> int:
        return cls._normalize_control_count(value, default)

    @classmethod
    def _mapped_control_count(cls, blade_params: dict, specific_key: str, generic_key: str, default=4) -> int:
        value = blade_params.get(specific_key)
        if value is None:
            value = blade_params.get(generic_key)
        return cls._normalize_control_count(value, default)

    @classmethod
    def _mapped_edge_control_count(cls, blade_params: dict, specific_key: str, generic_key: str, default=4) -> int:
        value = blade_params.get(specific_key)
        if value is None:
            value = blade_params.get(generic_key)
        return cls._normalize_edge_control_count(value, default)

    @staticmethod
    def _angle_deg(value, default: float) -> float:
        try:
            result = float(value if value is not None else default)
        except (TypeError, ValueError):
            result = float(default)
        if not np.isfinite(result):
            result = float(default)
        return result

    def _apply_wedge_params(self, blade_params: dict) -> dict:
        blade_params = resolve_wedge_data(blade_params)
        self.wedge_in = math.radians(self._angle_deg(blade_params.get('wedge_in'), 2.0))
        self.wedge_in_suction = math.radians(self._angle_deg(blade_params.get('wedge_in_suction'), blade_params.get('wedge_in', 2.0)))
        self.wedge_in_pressure = math.radians(self._angle_deg(blade_params.get('wedge_in_pressure'), blade_params.get('wedge_in', 2.0)))
        self.wedge_out_suction = math.radians(self._angle_deg(blade_params.get('wedge_out_suction'), blade_params.get('wedge_out', 4.5)))
        self.wedge_out_pressure = math.radians(self._angle_deg(blade_params.get('wedge_out_pressure'), blade_params.get('wedge_out', 4.5)))
        self.wedge_out_mean = 0.5 * (
            self.wedge_out_suction + self.wedge_out_pressure
        )
        return blade_params

    def _key_point_angles(self) -> Tuple[float, float, float, float, float]:
        angles = _key_point_tangent_angles_from_values(
            self.stagger,
            self.theta_in,
            self.theta_out,
            self.wedge_in_suction,
            self.wedge_in_pressure,
            self.wedge_out_suction,
            self.wedge_out_pressure,
            self.unguided_turning,
        )
        return (
            angles["P1"],
            angles["P2"],
            angles["P3"],
            angles["P4"],
            angles["P5"],
        )

    @staticmethod
    def _resample_polyline(points: np.ndarray, count: int) -> np.ndarray:
        pts = np.asarray(points, dtype=float)
        count = max(2, int(count))
        if len(pts) == 0:
            return np.empty((0, 2))
        if len(pts) == 1:
            return np.repeat(pts, count, axis=0)
        ds = np.linalg.norm(np.diff(pts, axis=0), axis=1)
        s = np.concatenate([[0.0], np.cumsum(ds)])
        if s[-1] <= 1e-12:
            t = np.linspace(0.0, 1.0, len(pts))
        else:
            t = s / s[-1]
        target = np.linspace(0.0, 1.0, count)
        return np.column_stack([
            np.interp(target, t, pts[:, 0]),
            np.interp(target, t, pts[:, 1]),
        ])

    def _edge_arc_control_points(
        self,
        p0: np.ndarray,
        p3: np.ndarray,
        radius: float,
        wedge: float,
        control_count: int,
        delta: float,
        segment_name: str,
        endpoint_tangents: Tuple[np.ndarray, np.ndarray] | None = None,
        quadratic_weight: float | None = None,
        shape: str = "circular",
        fullness: float = 1.0,
    ) -> Tuple[np.ndarray, int, np.ndarray]:
        count = self._normalize_edge_control_count(control_count)
        if count != 4:
            raise ValueError("parametric edge presets require exactly four control points")
        del delta, segment_name, quadratic_weight
        result = build_edge_conic(
            p0,
            p3,
            radius=radius,
            wedge=wedge,
            shape=shape,
            fullness=fullness,
            endpoint_tangents=endpoint_tangents,
        )
        return result.control_points.T, result.degree, result.weights

    def generate_curve_points(
            self,
            segments_def: List[Dict]) -> List[CurveSegment]:
        """
        根据曲线段定义生成曲线点

        参数:
            segments_def: 曲线段定义列表，每个元素是包含以下键的字典:
                - 'name': 曲线段名称
                - 'control_points': 控制点数组 (2xN)
                - 'degree': 曲线阶数
                - 'weights': 权重数组
                - 'delta': 曲线精度
                - 'blade_params_key': 关联的叶片参数键 (可选)

        返回:
            包含所有曲线段的列表
        """
        segments = []
        for i, seg_def in enumerate(segments_def):
            sample_count = SEGMENT_SAMPLE_COUNTS.get(seg_def['name'])
            curve_method = seg_def.get('curve_method')
            if curve_method:
                result = evaluate_body_curve(
                    seg_def['control_points'].T,
                    curve_method,
                    delta=seg_def['delta'],
                    knot_vector=seg_def.get('knot_vector'),
                    sample_count=sample_count,
                )
                control_points = result.control_points.T
                curve_points = result.curve_points.T
                degree = result.degree
                knot_vector = result.knot_vector
                weights = result.weights
            else:
                control_points = seg_def['control_points']
                degree = seg_def['degree']
                weights = seg_def['weights']
                curve_points, knot_vector = self.compute_nurbs_curve(
                    control_points,
                    degree,
                    weights,
                    seg_def['delta'],
                    sample_count=sample_count,
                )
            # 创建曲线段对象
            segment = CurveSegment(
                name=seg_def['name'],
                control_points=control_points,
                curve_points=curve_points,
                degree=degree,
                knot_vector=knot_vector,
                weights=weights,
                curve_method=curve_method,
                blade_params_key=seg_def.get('blade_params_key')
            )
            segments.append(segment)

        return segments

    @staticmethod
    def _point_or_none(value):
        if value is None:
            return None
        try:
            point = np.asarray(value, dtype=float)
        except Exception:
            return None
        if point.shape != (2,) or not np.all(np.isfinite(point)):
            return None
        return point

    @staticmethod
    def _shape_point_from_throat(start: np.ndarray, end: np.ndarray, throat_point: np.ndarray) -> np.ndarray:
        axis = np.asarray(end, dtype=float) - np.asarray(start, dtype=float)
        span = float(np.linalg.norm(axis))
        if span <= 1e-12:
            return np.asarray(throat_point, dtype=float)
        tangent = axis / span
        normal = np.array([-tangent[1], tangent[0]], dtype=float)
        rel = np.asarray(throat_point, dtype=float) - np.asarray(start, dtype=float)
        u = float(np.dot(rel, tangent) / span)
        v = float(np.dot(rel, normal) / span)
        u = float(np.clip(u, 0.30, 0.75))
        v = float(np.clip(v, -0.35, 0.35))
        return np.asarray(start, dtype=float) + u * span * tangent + v * span * normal

    def _existing_shape_point_from_body_curves(self, blade_params: dict):
        if self.stagger is None:
            return None
        refs = ((blade_params.get('r25_cp'), -1), (blade_params.get('r53_cp'), 0))
        points = []
        for curve, index in refs:
            if not curve:
                continue
            try:
                point = self._point_or_none(curve[index])
            except Exception:
                point = None
            if point is not None:
                points.append(point)
        if not points:
            return None
        return np.mean(np.vstack(points), axis=0)

    def _shape_point_from_current_segments(self):
        seg_map = {segment.name: segment.control_points.T for segment in self.segments}
        refs = ((seg_map.get('r25'), -1), (seg_map.get('r53'), 0))
        points = []
        for curve, index in refs:
            if curve is None or len(curve) == 0:
                continue
            point = self._point_or_none(curve[index])
            if point is not None:
                points.append(point)
        if not points:
            return None
        return np.mean(np.vstack(points), axis=0)

    def calculate_key_points(self) -> Dict[str, np.ndarray]:
        """
        计算五个关键点坐标

        参数:
            blade_params: 叶片参数字典

        返回:
            关键点字典，键为'point1'到'point5'，值为坐标数组
        """
        # 计算五个连接点
        axial_chord = self.chord * np.cos(self.stagger)
        tangential_chord = self.chord * np.sin(self.stagger)

        a1, a2, a3, a4, a5 = self._key_point_angles()

        trailing_center = np.array(
            [axial_chord - self.radius_out, tangential_chord]
        )

        if self.stagger >= 0:
            x5 = axial_chord - self.radius_out - (self.open_val + self.radius_out) * np.sin(a5)
            y5 = tangential_chord - (self.pitch - (self.open_val + self.radius_out) * np.cos(a5))
        else:
            x5 = axial_chord - self.radius_out + (self.open_val + self.radius_out) * np.sin(a5)
            y5 = tangential_chord + (self.pitch - (self.open_val + self.radius_out) * np.cos(a5))

        if self.stagger >= 0:
            point1 = self.radius_in * np.array(
                [1.0 - np.sin(a1), np.cos(a1)]
            )
            point2 = self.radius_in * np.array(
                [1.0 + np.sin(a2), -np.cos(a2)]
            )
            point3 = trailing_center + self.radius_out * np.array(
                [np.sin(a3), -np.cos(a3)]
            )
            point4 = trailing_center + self.radius_out * np.array(
                [-np.sin(a4), np.cos(a4)]
            )
        else:
            point1 = self.radius_in * np.array(
                [1.0 + np.sin(a1), -np.cos(a1)]
            )
            point2 = self.radius_in * np.array(
                [1.0 - np.sin(a2), np.cos(a2)]
            )
            point3 = trailing_center + self.radius_out * np.array(
                [-np.sin(a3), np.cos(a3)]
            )
            point4 = trailing_center + self.radius_out * np.array(
                [np.sin(a4), -np.cos(a4)]
            )
        point5 = np.array([x5, y5])
        shape_override = getattr(self, "key_point_5_shape_override", None)
        if shape_override is not None:
            point5_shape = shape_override
        else:
            point5_shape = self._shape_point_from_throat(point2, point3, point5)

        return {
            'key_point_1': point1,
            'key_point_2': point2,
            'key_point_3': point3,
            'key_point_4': point4,
            'key_point_5': point5,
            'key_point_5_shape': point5_shape
        }

    def generate_blade_profile(self, design_input):
        """
        生成叶片型线

        参数:
            design_input: 设计输入参数

        返回:
            包含所有曲线段的列表
        """
        # 将输入参数转换为字典
        blade_params = self._apply_wedge_params(design_input)
        self.blade_params_global = blade_params.copy()
        self.original_blade_params = blade_params.copy()

        # 解包叶片参数
        self.chord = blade_params['chord']
        self.open_val = blade_params['open']
        self.stagger = math.radians(blade_params['stagger'])
        self.theta_in = math.radians(blade_params['theta_in'])
        self.theta_out = math.radians(blade_params['theta_out'])
        self.unguided_turning = math.radians(blade_params.get('unguided_turning', 5.0))
        self.radius_in = blade_params['radius_in']
        self.radius_out = blade_params['radius_out']
        self.pitch = blade_params['pitch']
        self.leading_edge_shape = str(blade_params.get("leading_edge_shape") or "circular")
        self.trailing_edge_shape = str(blade_params.get("trailing_edge_shape") or "circular")
        self.leading_edge_fullness = float(blade_params.get("leading_edge_fullness") or 1.0)
        self.trailing_edge_fullness = float(blade_params.get("trailing_edge_fullness") or 1.0)
        existing_shape_point = self._existing_shape_point_from_body_curves(blade_params)
        self.key_point_5_shape_override = (
            existing_shape_point
            if existing_shape_point is not None
            else self._point_or_none(blade_params.get('key_point_5_shape'))
        )
        self.beta_25 = self._bounded_beta(blade_params.get('beta_25'), DEFAULT_CANONICAL_BETAS['beta_25'])
        self.beta_52 = self._bounded_beta(blade_params.get('beta_52'), DEFAULT_CANONICAL_BETAS['beta_52'])
        self.beta_53 = self._bounded_beta(blade_params.get('beta_53'), DEFAULT_CANONICAL_BETAS['beta_53'])
        self.beta_35 = self._bounded_beta(blade_params.get('beta_35'), DEFAULT_CANONICAL_BETAS['beta_35'])
        self.beta_41 = self._bounded_beta(blade_params.get('beta_41'), DEFAULT_CANONICAL_BETAS['beta_41'])
        self.beta_14 = self._bounded_beta(blade_params.get('beta_14'), DEFAULT_CANONICAL_BETAS['beta_14'])

        delta = blade_params['delta']  # 曲线精度

        leading_edge_control_count = self._mapped_edge_control_count(
            blade_params,
            'leading_edge_control_count',
            'leading_edge_order',
            5,
        )
        trailing_edge_control_count = self._mapped_edge_control_count(
            blade_params,
            'trailing_edge_control_count',
            'trailing_edge_order',
            5,
        )
        body_control_counts = {
            "r25": self._mapped_control_count(blade_params, "r25_control_count", "suction_pre_throat_order", DEFAULT_SUCTION_CONTROL_COUNT),
            "r53": self._mapped_control_count(blade_params, "r53_control_count", "suction_post_throat_order", DEFAULT_SUCTION_CONTROL_COUNT),
            "r41": self._mapped_control_count(blade_params, "r41_control_count", "pressure_side_order", DEFAULT_PRESSURE_CONTROL_COUNT),
        }

        # 计算关键点坐标
        key_points = self.calculate_key_points()

        # 初始化关键点字典
        for key in key_points:
            self.key_points_dict[key] = {
                'position': key_points[key],
                'control_points': []
            }

        # 创建曲线段定义
        a1, a2, a3, a4, a5 = self._key_point_angles()
        segments_def = self.create_segments_definition(
            key_points, self.stagger, self.chord,
            a1=a1,
            a2=a2,
            a3=a3,
            a4=a4,
            a5=a5,
            blade_params=blade_params,
            leading_edge_control_count=leading_edge_control_count,
            trailing_edge_control_count=trailing_edge_control_count,
            body_control_counts=body_control_counts,
            delta=delta
        )

        # 生成曲线点
        self.segments = self.generate_curve_points(segments_def)
        final_shape_point = self._shape_point_from_current_segments()
        if final_shape_point is not None:
            key_points['key_point_5_shape'] = final_shape_point
            self.key_points_dict['key_point_5_shape'] = {
                'position': final_shape_point,
                'control_points': []
            }

        control_points = {}
        for segment in self.segments:
            new_key = f"{segment.name}_cp"
            points_array = segment.control_points.T
            list_of_tuples = [tuple(point) for point in points_array.tolist()]
            control_points[new_key] = list_of_tuples
            if segment.name in {"r12", "r34"}:
                control_points[f"{segment.name}_weights"] = segment.weights.tolist()
        method = str(blade_params.get("body_curve_method") or "bezier").lower()
        existing_knots = dict(blade_params.get("body_curve_knot_vectors") or {})
        if method == "nurbs":
            control_points["body_curve_knot_vectors"] = {
                segment.name: list(segment.knot_vector)
                for segment in self.segments
                if segment.curve_method == "nurbs"
            }
        else:
            preserved_knots = {}
            for segment in self.segments:
                if segment.curve_method != "bezier":
                    continue
                knots = existing_knots.get(segment.name)
                if isinstance(knots, list) and len(knots) == segment.control_points.shape[1] + 4:
                    preserved_knots[segment.name] = knots
            control_points["body_curve_knot_vectors"] = preserved_knots or None

        return control_points, key_points

    def create_segments_definition(self,
                                   key_points,
                                   stagger: float,
                                   chord: float,
                                   a1: float,
                                   a2: float,
                                   a3: float,
                                   a4: float,
                                   a5: float,
                                   blade_params: dict,
                                   leading_edge_control_count: int,
                                   trailing_edge_control_count: int,
                                   body_control_counts: Dict[str, int],
                                   delta: float) -> List[Dict]:
        """
        创建曲线段定义列表

        参数:
            key_points: 关键点字典
            stagger: 安装角
            chord: 弦长
            a1-a5: 角度参数
            blade_params: 叶片参数
            leading_edge_control_count: 前缘曲线控制点数
            trailing_edge_control_count: 尾缘曲线控制点数
            body_control_counts: 叶身线段控制点数
            delta: 曲线精度

        返回:
            曲线段定义列表
        """
        # 关键点类型转换
        point1 = np.array(key_points['key_point_1'])
        point2 = np.array(key_points['key_point_2'])
        point3 = np.array(key_points['key_point_3'])
        point4 = np.array(key_points['key_point_4'])
        point5 = np.array(key_points.get('key_point_5_shape', key_points['key_point_5']))

        segments_def = []
        use_free_edge_control_points = bool(blade_params.get("free_edge_mode", False))

        # r12曲线 (前缘圆弧)
        P1_r12_tangent, P2_r12_tangent = None, None
        P1_r34_tangent, P2_r34_tangent = None, None

        if use_free_edge_control_points and blade_params.get('r12_cp') is not None:
            P = np.array(blade_params['r12_cp']).T
            control_count = P.shape[1]
            if control_count >= 4:
                degree_r12 = min(3, control_count - 1)
                P1_r12_tangent, P2_r12_tangent = P[:, 1], P[:, -2]
                W = self._stored_edge_weights(blade_params, "r12", control_count, degree_r12)
            elif control_count == 3:
                degree_r12 = 2
                P1_r12_tangent, P2_r12_tangent = P[:, 1], P[:, 1]
                W = self._stored_edge_weights(blade_params, "r12", control_count, degree_r12)
            else:
                raise ValueError("r12_cp必须至少包含3个控制点！")
        else:
            r12_start, r12_end = (
                (point2, point1) if stagger < 0.0 else (point1, point2)
            )
            P, degree_r12, W = self._edge_arc_control_points(
                r12_start,
                r12_end,
                self.radius_in,
                self.wedge_in,
                4,
                delta,
                "r12",
                shape=self.leading_edge_shape,
                fullness=self.leading_edge_fullness,
            )
            if stagger < 0.0:
                P = P[:, ::-1]
                W = W[::-1]
            P1_r12_tangent, P2_r12_tangent = P[:, 1], P[:, -2]


        segments_def.append({
            'name': "r12",
            'control_points': P,
            'degree': degree_r12,
            'weights': W,
            'delta': delta,
            'blade_params_key': None
        })

        # r34曲线 (尾缘圆弧)
        if use_free_edge_control_points and blade_params.get('r34_cp') is not None:
            P = np.array(blade_params['r34_cp']).T
            control_count = P.shape[1]
            if control_count >= 4:
                degree_r34 = min(3, control_count - 1)
                P1_r34_tangent, P2_r34_tangent = P[:, 1], P[:, -2]
                W = self._stored_edge_weights(blade_params, "r34", control_count, degree_r34)
            elif control_count == 3:
                degree_r34 = 2
                P1_r34_tangent, P2_r34_tangent = P[:, 1], P[:, 1]
                W = self._stored_edge_weights(blade_params, "r34", control_count, degree_r34)
            else:
                raise ValueError("r34_cp必须至少包含3个控制点！")
        else:
            start_tangent = np.array([np.cos(a3), np.sin(a3)], dtype=float)
            end_tangent = -np.array([np.cos(a4), np.sin(a4)], dtype=float)
            P, degree_r34, W = self._edge_arc_control_points(
                point3,
                point4,
                self.radius_out,
                self.wedge_out_mean,
                4,
                delta,
                "r34",
                endpoint_tangents=(start_tangent, end_tangent),
                quadratic_weight=np.sin(self.wedge_out_mean),
                shape=self.trailing_edge_shape,
                fullness=self.trailing_edge_fullness,
            )
            P1_r34_tangent, P2_r34_tangent = P[:, 1], P[:, -2]
        segments_def.append({
            'name': "r34",
            'control_points': P,
            'degree': degree_r34,
            'weights': W,
            'delta': delta,
            'blade_params_key': None
        })

        # 1. 获取前缘尾缘点切向适量
        if degree_r12 == 3:
            T_at_1 = point1 - P1_r12_tangent
            T_at_2 = point2 - P2_r12_tangent
        else: # degree 2
            T_at_1 = point1 - P1_r12_tangent
            T_at_2 = point2 - P1_r12_tangent

        if degree_r34 == 3:
            T_at_3 = point3 - P1_r34_tangent
            T_at_4 = point4 - P2_r34_tangent
        else: # degree 2
            T_at_3 = point3 - P1_r34_tangent
            T_at_4 = point4 - P1_r34_tangent
        T_at_5_norm = np.array([np.cos(a5), np.sin(a5)], dtype=float)

        # 2. 获取法相矢量
        T_at_1_norm = T_at_1 / np.linalg.norm(T_at_1)
        T_at_2_norm = T_at_2 / np.linalg.norm(T_at_2)
        T_at_3_norm = T_at_3 / np.linalg.norm(T_at_3)
        T_at_4_norm = T_at_4 / np.linalg.norm(T_at_4)

        segments = [
            ("r25", blade_params.get('r25_cp'), point2, point5,
             [point2,
              point2 + np.linalg.norm(point2 - point5) * self.beta_25 * T_at_2_norm,
              point5 - np.linalg.norm(point2 - point5) * self.beta_52 * T_at_5_norm,
              point5],
             ('d2', 'd5', 'd25x', 'd25y')),
            ("r53", blade_params.get('r53_cp'), point5, point3,
             [point5,
              point5 + np.linalg.norm(point5 - point3) * self.beta_53 * T_at_5_norm,
              point3 + np.linalg.norm(point5 - point3) * self.beta_35 * T_at_3_norm,
              point3],
             ('d3', 'd5')),
            ("r41", blade_params.get('r41_cp'), point4, point1,
             [point4,
              point4 + np.linalg.norm(point4 - point1) * self.beta_41 * T_at_4_norm,
              point1 + np.linalg.norm(point4 - point1) * self.beta_14 * T_at_1_norm,
              point1],
             ('d1', 'd4')),
        ]

        # 添加中间曲线段定义
        curve_method = str(blade_params.get("body_curve_method") or "bezier").lower()
        body_knots = dict(blade_params.get("body_curve_knot_vectors") or {})
        for name, custom_cp, start, end, default_cp, params_key in segments:
            if custom_cp is not None:
                base_controls = np.asarray(custom_cp, dtype=float)
            else:
                base_controls = np.asarray(default_cp, dtype=float)

            target_count = body_control_counts.get(name, DEFAULT_SUCTION_CONTROL_COUNT)
            if name == "r41" and custom_cp is None and target_count >= 5:
                resized = resize_body_curve(
                    base_controls,
                    curve_method,
                    5,
                    delta=delta,
                    knot_vector=body_knots.get(name),
                )
                span_vector = point4 - point1
                span = float(np.linalg.norm(span_vector))
                if span <= 1e-12:
                    raise ValueError("pressure-side endpoints must not coincide")
                chord_axis = span_vector / span
                normal_axis = np.array([-chord_axis[1], chord_axis[0]])
                if stagger < 0.0:
                    normal_axis = -normal_axis
                displacement = span * (
                    float(blade_params.get("pressure_mid_chord_fraction", 0.0)) * chord_axis
                    + float(blade_params.get("pressure_mid_normal_fraction", 0.0)) * normal_axis
                )
                resized = offset_body_curve_midpoint(
                    resized.control_points,
                    curve_method,
                    displacement,
                    delta=delta,
                    knot_vector=resized.knot_vector,
                )
                if target_count > 5:
                    resized = resize_body_curve(
                        resized.control_points,
                        curve_method,
                        target_count,
                        delta=delta,
                        knot_vector=resized.knot_vector,
                    )
            else:
                resized = resize_body_curve(
                    base_controls,
                    curve_method,
                    target_count,
                    delta=delta,
                    knot_vector=body_knots.get(name),
                )
            P = resized.control_points.T

            segments_def.append({
                'name': name,
                'control_points': P,
                'degree': resized.degree,
                'weights': resized.weights,
                'knot_vector': resized.knot_vector,
                'curve_method': curve_method,
                'delta': delta,
                'blade_params_key': params_key
            })

        return segments_def

    # def load_and_restore_state(self):
    #     """加载和恢复状态点数据"""
    #     state_file_path = os.path.join(self.output_dir, 'design_state.json')
    #     if not os.path.exists(state_file_path):
    #         logger.error(f"在 '{self.output_dir}' 中未找到 'design_state.json' 文件。")
    #         return
    #
    #     logger.info(f"正在从 '{state_file_path}' 加载状态...")
    #     with open(state_file_path, 'r') as f:
    #         state_data = json.load(f)
    #
    #     # 从状态点数据获取控制点和列表
    #     for key, pos_list in state_data['key_points'].items():
    #         if key in self.key_points_dict:
    #             self.key_points_dict[key]['position'] = np.array(pos_list)
    #
    #     control_points_by_segment = state_data['control_points_by_segment']
    #     for segment in self.segments:
    #         if segment.name in control_points_by_segment:
    #             loaded_cps = np.array(control_points_by_segment[segment.name]).T
    #             segment.control_points = loaded_cps

    def calculate_throat(self) -> Dict:
        """
        计算喉道线端点和喉道宽度 (移植自 C 端 blade_2d_logic.py)

        返回:
            dict: {"start": [x,y], "end": [x,y], "width": float} 或 None
        """
        if not self.segments or self.pitch is None:
            return None

        stagger = self.stagger  # 已经是弧度制
        offset_y = self.pitch if stagger >= 0 else -self.pitch
        seg_map = {s.name: s.curve_points.T for s in self.segments}  # Nx2

        # 选取吸力面曲线段并偏移
        shadow_ss = [seg_map[name] for name in ('r25', 'r53') if name in seg_map]
        start_point = self.key_points_dict.get('key_point_4', {}).get('position')

        if not shadow_ss or start_point is None:
            return None

        shadow_ss_arr = np.vstack(shadow_ss) + np.array([0, offset_y])
        dists = np.linalg.norm(shadow_ss_arr - start_point, axis=1)
        min_idx = np.argmin(dists)
        closest_point = shadow_ss_arr[min_idx]
        width = float(dists[min_idx])

        return {
            'start': start_point.tolist(),
            'end': closest_point.tolist(),
            'width': width
        }

    def calculate_passage(self) -> Dict:
        """
        计算通道中心线和内切圆数据 (移植自 C 端 blade_2d_logic.py)

        返回:
            dict: {"circles": [{"center": [x,y], "radius": r}, ...],
                   "centerline": [[x,y], ...]}
        """
        if not self.segments or self.pitch is None:
            return {'circles': [], 'centerline': []}

        stagger = self.stagger
        offset_y = self.pitch if stagger >= 0 else -self.pitch
        seg_map = {s.name: s.curve_points.T for s in self.segments}  # Nx2

        main_ps = [seg_map['r41']] if 'r41' in seg_map else []
        shadow_ss = [seg_map[name] for name in ('r25', 'r53') if name in seg_map]

        if not main_ps or not shadow_ss:
            return {'circles': [], 'centerline': []}

        main_ps_arr = np.vstack(main_ps)
        shadow_ss_arr = np.vstack(shadow_ss) + np.array([0, offset_y])

        # 计算压力面每个点到阴影吸力面的最小距离
        diffs = main_ps_arr[:, np.newaxis, :] - shadow_ss_arr[np.newaxis, :, :]
        dists = np.linalg.norm(diffs, axis=2)
        min_dists = np.min(dists, axis=1)
        min_indices = np.argmin(dists, axis=1)

        circles = []
        centers_line = []
        step = max(1, len(main_ps_arr) // 3)
        sorted_indices = np.argsort(main_ps_arr[:, 0])

        for idx_i, i in enumerate(sorted_indices):
            p_ps = main_ps_arr[i]
            dist = min_dists[i]
            p_ss = shadow_ss_arr[min_indices[i]]
            if dist > 1.2 * self.pitch:
                continue
            center = ((p_ps + p_ss) / 2).tolist()
            radius = float(dist / 2)
            centers_line.append(center)
            if idx_i % step == 0:
                circles.append({'center': center, 'radius': radius})

        return {'circles': circles, 'centerline': centers_line}

    def get_background_sections(self) -> List[Dict]:
        """
        获取已保存的其他截面用于背景显示 (移植自 C 端)

        返回:
            list of dict: [{"id": sec_idx, "suction": [[x,y],...], "pressure": [[x,y],...]}]
        """
        results = []
        # working_path 形如: .../turbine_blade_2D/cascade_X/section_Y
        # 需要上溯到 cascade_X 目录
        cascade_dir = os.path.dirname(self.working_path)
        if not os.path.exists(cascade_dir):
            return results

        # 从 working_path 中提取当前 section 索引
        current_section_name = os.path.basename(self.working_path)

        for name in sorted(os.listdir(cascade_dir)):
            if not name.startswith('section_'):
                continue
            if name == current_section_name:
                continue

            sec_dir = os.path.join(cascade_dir, name)
            suction_path = os.path.join(sec_dir, 'points_suction.txt')
            pressure_path = os.path.join(sec_dir, 'points_pressure.txt')

            if os.path.exists(suction_path) and os.path.exists(pressure_path):
                try:
                    suction = np.loadtxt(suction_path).tolist()
                    pressure = np.loadtxt(pressure_path).tolist()
                    try:
                        sec_idx = int(name.split('_')[1])
                    except (ValueError, IndexError):
                        sec_idx = -1
                    results.append({
                        'id': sec_idx,
                        'suction': suction,
                        'pressure': pressure
                    })
                except Exception:
                    pass

        return results

    def update_curve_segments(self, input_params):
        """
        更新曲线段

        参数:
            segments_def: 曲线段定义列表

        返回:
            更新后的曲线段列表
        """
        # 获取曲线段定义（用于后续修改）
        input_params = self._apply_wedge_params(input_params)
        segments_def = []
        for segment in self.segments:
            segments_def.append({
                'name': segment.name,
                'control_points': segment.control_points,
                'degree': segment.degree,
                'weights': segment.weights,
                'knot_vector': segment.knot_vector,
                'curve_method': segment.curve_method,
                # 'delta': segment.delta,
                'blade_params_key': segment.blade_params_key
            })

        use_free_edge_control_points = bool(input_params.get("free_edge_mode", False))

        def parametric_edge_definition(segment_name):
            if use_free_edge_control_points:
                return None
            try:
                if segment_name == "r12":
                    p0 = np.array(input_params["key_point_1"], dtype=float)
                    p3 = np.array(input_params["key_point_2"], dtype=float)
                    radius = float(input_params["radius_in"])
                    wedge = math.radians(float(input_params["wedge_in"]))
                    endpoint_tangents = None
                    quadratic_weight = None
                    shape = str(input_params.get("leading_edge_shape") or "circular")
                    fullness = float(input_params.get("leading_edge_fullness") or 1.0)
                else:
                    p0 = np.array(input_params["key_point_3"], dtype=float)
                    p3 = np.array(input_params["key_point_4"], dtype=float)
                    radius = float(input_params["radius_out"])
                    wedge_suction = math.radians(float(input_params["wedge_out_suction"]))
                    wedge_pressure = math.radians(float(input_params["wedge_out_pressure"]))
                    wedge = 0.5 * (wedge_suction + wedge_pressure)
                    stagger_value = float(input_params.get("stagger") or 0.0)
                    theta_out = math.radians(float(input_params["theta_out"]))
                    beta3, beta4, _beta5 = _oriented_trailing_edge_angles(
                        math.radians(stagger_value),
                        theta_out,
                        wedge_suction,
                        wedge_pressure,
                    )
                    endpoint_tangents = (
                        np.array([math.cos(beta3), math.sin(beta3)], dtype=float),
                        -np.array([math.cos(beta4), math.sin(beta4)], dtype=float),
                    )
                    shape = str(input_params.get("trailing_edge_shape") or "circular")
                    fullness = float(input_params.get("trailing_edge_fullness") or 1.0)
                stagger_value = float(input_params.get("stagger") or 0.0)
                if segment_name == "r12":
                    arc_start, arc_end = (p3, p0) if stagger_value < 0.0 else (p0, p3)
                else:
                    arc_start, arc_end = p0, p3
                    quadratic_weight = math.sin(wedge)
                P, degree, W = self._edge_arc_control_points(
                    arc_start,
                    arc_end,
                    radius,
                    wedge,
                    4,
                    input_params["delta"],
                    segment_name,
                    endpoint_tangents=endpoint_tangents,
                    quadratic_weight=quadratic_weight,
                    shape=shape,
                    fullness=fullness,
                )
                if segment_name == "r12" and stagger_value < 0.0:
                    P = P[:, ::-1]
                    W = W[::-1]
                return P, degree, W
            except Exception:
                return None

        body_names = {"r25", "r53", "r41"}
        curve_method = str(input_params.get("body_curve_method") or "bezier").lower()
        body_knots = dict(input_params.get("body_curve_knot_vectors") or {})
        for seg_def in segments_def:
            if seg_def['name'] == 'r12':
                edge_def = parametric_edge_definition("r12")
                if edge_def is not None:
                    cp, degree, weights = edge_def
                else:
                    cp = np.array(input_params['r12_cp']).T
                    degree = min(3, cp.shape[1] - 1) if cp.shape[1] >= 4 else 2
                    weights = self._stored_edge_weights(
                        input_params, "r12", cp.shape[1], degree
                    )
                seg_def['control_points'] = cp
                seg_def['degree'] = degree
                seg_def['weights'] = weights
                seg_def['delta'] = input_params['delta']
            if seg_def['name'] in body_names:
                controls = np.asarray(input_params[f"{seg_def['name']}_cp"], dtype=float)
                resized = resize_body_curve(
                    controls,
                    curve_method,
                    len(controls),
                    delta=input_params['delta'],
                    knot_vector=body_knots.get(seg_def['name']),
                )
                seg_def['control_points'] = resized.control_points.T
                seg_def['degree'] = resized.degree
                seg_def['weights'] = resized.weights
                seg_def['knot_vector'] = resized.knot_vector
                seg_def['curve_method'] = curve_method
                seg_def['delta'] = input_params['delta']
            if seg_def['name'] == 'r34':
                edge_def = parametric_edge_definition("r34")
                if edge_def is not None:
                    cp, degree, weights = edge_def
                else:
                    cp = np.array(input_params['r34_cp']).T
                    degree = min(3, cp.shape[1] - 1) if cp.shape[1] >= 4 else 2
                    weights = self._stored_edge_weights(
                        input_params, "r34", cp.shape[1], degree
                    )
                seg_def['control_points'] = cp
                seg_def['degree'] = degree
                seg_def['weights'] = weights
                seg_def['delta'] = input_params['delta']

        self.segments = self.generate_curve_points(segments_def)

        return self.segments

    def save_data(self):
        """保存压力面和吸力面数据到文件"""
        # 创建字典以便按名称快速查找段
        segment_dict = {segment.name: segment for segment in self.segments}
        # # --- 保存设计状态 (关键点和控制点) ---
        # state_data = {
        #     'key_points': {},
        #     'control_points_by_segment': {}
        # }
        #
        # # 保存关键点位置
        # for key, data in self.key_points_dict.items():
        #     state_data['key_points'][key] = data['position'].tolist()
        #
        # # 保存每个段的控制点
        # for segment in self.segments:
        #     state_data['control_points_by_segment'][segment.name] = segment.control_points.T.tolist()
        #
        # state_file_path = os.path.join(self.output_dir, 'design_state.json')
        # try:
        #     with open(state_file_path, 'w') as f:
        #         json.dump(state_data, f, indent=4)
        #     logger.info(f"设计状态成功保存到 '{state_file_path}'")
        # except Exception as e:
        #     logger.error(f"保存设计状态时发生错误: {e}")

        leading = self._split_profile_edge(segment_dict['r12'], "leading")
        trailing = self._split_profile_edge(segment_dict['r34'], "trailing")
        suction_parts = [
            leading.after,
            segment_dict['r25'].curve_points.T,
            segment_dict['r53'].curve_points.T,
            trailing.before,
        ]
        self._write_profile_side(
            f'{self.output_dir}/points_suction.txt', suction_parts
        )

        pressure_parts = [
            leading.before[::-1],
            segment_dict['r41'].curve_points.T[::-1],
            trailing.after[::-1],
        ]
        self._write_profile_side(
            f'{self.output_dir}/points_pressure.txt', pressure_parts
        )

        logger.info((f'数据已保存到 {self.output_dir}/points_suction.txt 和 {self.output_dir}/points_pressure.txt'))

        return {
            'points_suction': f'{self.output_dir}/points_suction.txt',
            'points_pressure': f'{self.output_dir}/points_pressure.txt'}

    def _split_profile_edge(self, segment, edge_name):
        free_edge = bool(self.blade_params_global.get("free_edge_mode", False))
        shape = (
            self.leading_edge_shape
            if edge_name == "leading"
            else self.trailing_edge_shape
        )
        if free_edge or shape != "circular":
            return split_edge_at_parameter(
                segment.control_points.T,
                segment.weights,
                degree=segment.degree,
                knot_vector=segment.knot_vector,
            )
        if edge_name == "leading":
            center = np.asarray([self.radius_in, 0.0], dtype=float)
            return split_circular_edge_at_centerline(
                segment.control_points.T,
                segment.weights,
                degree=segment.degree,
                knot_vector=segment.knot_vector,
                center=center,
                radius=self.radius_in,
                centerline_angle_radians=self.theta_in,
                outward_sign=-1.0,
                start_wedge_radians=self.wedge_in_pressure,
                end_wedge_radians=self.wedge_in_suction,
            )
        if edge_name == "trailing":
            center = np.asarray(
                [
                    self.chord * np.cos(self.stagger) - self.radius_out,
                    self.chord * np.sin(self.stagger),
                ],
                dtype=float,
            )
            return split_circular_edge_at_centerline(
                segment.control_points.T,
                segment.weights,
                degree=segment.degree,
                knot_vector=segment.knot_vector,
                center=center,
                radius=self.radius_out,
                centerline_angle_radians=self.theta_out,
                outward_sign=1.0,
                start_wedge_radians=self.wedge_out_suction,
                end_wedge_radians=self.wedge_out_pressure,
            )
        raise ValueError(f"unknown profile edge: {edge_name}")

    @staticmethod
    def _write_profile_side(path, parts, tolerance=1e-10):
        """Write joined curve parts without repeating their shared endpoints."""
        previous = None
        with open(path, 'w') as stream:
            for part in parts:
                for point in np.asarray(part, dtype=float):
                    if (
                        previous is not None
                        and float(np.linalg.norm(point - previous)) <= tolerance
                    ):
                        continue
                    stream.write(f'{point[0]} {point[1]}\n')
                    previous = point

    def read_points(self):
        """加载持久化的坐标点文件"""
        pressure_file = os.path.join(self.output_dir, "points_pressure.txt")
        suction_file = os.path.join(self.output_dir, "points_suction.txt")

        pressure_points = []
        suction_points = []

        # 读取压力面数据
        try:
            with open(pressure_file, 'r') as f:
                for line in f:
                    parts = line.strip().split()
                    if len(parts) == 2:
                        try:
                            x = float(parts[0])
                            y = float(parts[1])
                            pressure_points.extend([(x, y)])
                        except ValueError:
                            logger.warning(f"无法解析行 '{line.strip()}'，已跳过。")

        except FileNotFoundError:
            logger.error(f"文件未找到 {pressure_file}")
            return {'suction_points': [], 'pressure_points': []}

        # 读取吸力面数据
        try:
            with open(suction_file, 'r') as f:
                for line in f:
                    parts = line.strip().split()
                    if len(parts) == 2:
                        try:
                            x = float(parts[0])
                            y = float(parts[1])
                            suction_points.extend([(x, y)])
                        except ValueError:
                            logger.warning(f"无法解析行 '{line.strip()}'，已跳过。")
        except FileNotFoundError:
            logger.error(f"文件未找到 {suction_file}")
            return {'suction_points': [], 'pressure_points': []}

        return {'suction_points': suction_points,
                'pressure_points': pressure_points}
