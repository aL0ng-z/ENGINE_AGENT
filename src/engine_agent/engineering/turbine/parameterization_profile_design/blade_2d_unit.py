import os
import json
import numpy as np
from .schems import (
    DesignInput2D,
    Blade2DPointsFilepath,
    Points2D,
    resolve_design_wedge_fields,
    resolve_wedge_data,
)
from . import blade_2d
from .parametric.throat import enforce_parametric_throat_constraint
from .parametric.constants import BETA_MAX, BETA_MIN
import logging

from .curve_methods import evaluate_body_curve, resize_body_curve

logger = logging.getLogger(__name__)

class TurbineBlade2DUnit:
    BODY_CURVE_FIELDS = (
        "r25_cp",
        "r53_cp",
        "r41_cp",
        "r23_cp",
        "r45_cp",
        "r51_cp",
    )
    CONTROL_COUNT_FIELDS = {
        "r12_cp": "leading_edge_control_count",
        "r25_cp": "r25_control_count",
        "r53_cp": "r53_control_count",
        "r41_cp": "r41_control_count",
        "r23_cp": "r23_control_count",
        "r45_cp": "r45_control_count",
        "r51_cp": "r51_control_count",
        "r34_cp": "trailing_edge_control_count",
    }

    @staticmethod
    def _curve_endpoint(data, curve_key, index):
        points = data.get(curve_key)
        if not isinstance(points, list) or not points:
            return None
        try:
            point = points[index]
            if len(point) != 2:
                return None
            return (float(point[0]), float(point[1]))
        except (TypeError, ValueError, IndexError):
            return None

    @classmethod
    def _sync_key_point_5_shape_from_curves(cls, data):
        refs = (("r25_cp", -1), ("r53_cp", 0))
        points = [cls._curve_endpoint(data, key, index) for key, index in refs]
        points = [point for point in points if point is not None]
        if not points:
            return
        data["key_point_5_shape"] = (
            sum(point[0] for point in points) / len(points),
            sum(point[1] for point in points) / len(points),
        )
        if data.get("key_point_5") is None:
            data["key_point_5"] = data["key_point_5_shape"]

    @classmethod
    def _migrate_design_input_data(cls, data):
        migrated = cls._migrate_fixed_surface_topology(dict(data or {}))
        if migrated.get("unguided_turning") is not None:
            migrated["unguided_turning"] = abs(float(migrated["unguided_turning"]))
        valid_fields = set(DesignInput2D.model_fields)
        legacy_curve_file = "body_curve_method" not in migrated
        has_body_controls = any(
            isinstance(migrated.get(key), list) and len(migrated[key]) >= 3
            for key in cls.BODY_CURVE_FIELDS
        )
        if legacy_curve_file:
            migrated["body_curve_method"] = "nurbs" if has_body_controls else "bezier"

        knot_vectors = dict(migrated.get("body_curve_knot_vectors") or {})
        if migrated.get("body_curve_method") == "nurbs":
            for cp_key in cls.BODY_CURVE_FIELDS:
                points = migrated.get(cp_key)
                if not isinstance(points, list) or len(points) < 3:
                    continue
                segment_name = cp_key.removesuffix("_cp")
                if len(points) < 4:
                    resized = resize_body_curve(
                        points,
                        "nurbs",
                        4,
                        knot_vector=knot_vectors.get(segment_name),
                    )
                    migrated[cp_key] = resized.control_points.tolist()
                    points = migrated[cp_key]
                    knot_vectors[segment_name] = resized.knot_vector
                elif segment_name not in knot_vectors:
                    knot_vectors[segment_name] = evaluate_body_curve(
                        points,
                        "nurbs",
                    ).knot_vector
            migrated["body_curve_knot_vectors"] = knot_vectors or None

        for cp_key, count_key in cls.CONTROL_COUNT_FIELDS.items():
            points = migrated.get(cp_key)
            if isinstance(points, list) and len(points) >= 3:
                migrated[count_key] = max(4, min(8, len(points)))
        if migrated.get("leading_edge_order") is None and migrated.get("leading_edge_control_count") is not None:
            migrated["leading_edge_order"] = migrated.get("leading_edge_control_count")
        if migrated.get("trailing_edge_order") is None and migrated.get("trailing_edge_control_count") is not None:
            migrated["trailing_edge_order"] = migrated.get("trailing_edge_control_count")
        curve_map = {
            "suction_pre_throat_order": "r25_control_count",
            "suction_post_throat_order": "r53_control_count",
            "pressure_side_order": "r41_control_count",
        }
        for generic_key, legacy_key in curve_map.items():
            if migrated.get(generic_key) is None and migrated.get(legacy_key) is not None:
                migrated[generic_key] = migrated.get(legacy_key)
            if migrated.get(generic_key) is not None:
                migrated[generic_key] = max(4, min(8, int(migrated[generic_key])))
        cls._sync_key_point_5_shape_from_curves(migrated)
        migrated = resolve_wedge_data(migrated)
        return {key: value for key, value in migrated.items() if key in valid_fields}

    @staticmethod
    def _migrate_fixed_surface_topology(data):
        migrated = dict(data or {})
        if migrated.get("surface_topology_version") == "surface_fixed_v1":
            return migrated

        stagger = float(migrated.get("stagger") or 0.0)
        if stagger < 0.0:
            for left, right in (
                ("key_point_1", "key_point_2"),
                ("key_point_3", "key_point_4"),
            ):
                if left in migrated and right in migrated:
                    migrated[left], migrated[right] = migrated[right], migrated[left]

            curve_map = {
                "r51_cp": "r25_cp",
                "r45_cp": "r53_cp",
                "r23_cp": "r41_cp",
            }
            for source, target in curve_map.items():
                points = migrated.get(source)
                if isinstance(points, list) and points:
                    migrated[target] = list(reversed(points))
                migrated[source] = None
            for edge in ("r12_cp", "r34_cp"):
                points = migrated.get(edge)
                if isinstance(points, list) and points:
                    migrated[edge] = list(reversed(points))

            count_map = {
                "r51_control_count": "r25_control_count",
                "r45_control_count": "r53_control_count",
                "r23_control_count": "r41_control_count",
            }
            for source, target in count_map.items():
                if migrated.get(source) is not None:
                    migrated[target] = migrated[source]
                migrated[source] = None

            beta_map = {
                "beta_15": "beta_25",
                "beta_51": "beta_52",
                "beta_54": "beta_53",
                "beta_45": "beta_35",
                "beta_32": "beta_41",
                "beta_23": "beta_14",
            }
            for source, target in beta_map.items():
                if migrated.get(source) is not None:
                    value = float(migrated[source])
                    migrated[target] = max(BETA_MIN, min(BETA_MAX, value))

            knots = dict(migrated.get("body_curve_knot_vectors") or {})
            migrated_knots = {}
            for source, target in (("r51", "r25"), ("r45", "r53"), ("r23", "r41")):
                values = knots.get(source)
                if isinstance(values, list) and values:
                    migrated_knots[target] = [1.0 - float(value) for value in reversed(values)]
            migrated["body_curve_knot_vectors"] = migrated_knots or None

        for field in ("beta_25", "beta_52", "beta_53", "beta_35", "beta_41", "beta_14"):
            if migrated.get(field) is not None:
                value = float(migrated[field])
                migrated[field] = max(BETA_MIN, min(BETA_MAX, value))

        migrated["surface_topology_version"] = "surface_fixed_v1"
        return migrated

    def __init__(self, design_input_2D, cascade_idx=0, section_idx=0, prj_path=os.getcwd(), turbine_1d_design_filepath='turbine_axial_1D_design/turbine_design.json', working_path='turbine_blade_2D'):
        self.design_input_2D = design_input_2D if design_input_2D else DesignInput2D()
        self.new_design_input_2D = None # 用于储存最终版的输入参数
        self.cascade_idx = cascade_idx
        self.section_idx = section_idx
        self.turbine_1d_design_path_ful = os.path.join(prj_path, turbine_1d_design_filepath)
        if turbine_1d_design_filepath == 'turbine_axial_1D_design/turbine_design.json':
            project_manifest = os.path.join(prj_path, 'turbine_project_manifest.json')
            if os.path.isfile(project_manifest):
                from engine_agent.engineering.turbine.design1d.project import resolve_project_final_one_d

                try:
                    final_root, _, _ = resolve_project_final_one_d(prj_path)
                except ValueError:
                    pass
                else:
                    self.turbine_1d_design_path_ful = str(final_root / 'turbine_design.json')
        self.working_path_ful = os.path.join(prj_path, working_path, f'cascade_{self.cascade_idx}', f'section_{self.section_idx}')

        # 径向积叠结果路径
        self.radial_stacking_path = os.path.join(prj_path, 'turbine_3D', f'cascade_{self.cascade_idx}', 'radial_stacking.json')

        # ===== 优先级 1: 已保存的二维叶型设计参数 =====
        design_input_json = os.path.join(self.working_path_ful, 'DesignInput2D.json')
        if os.path.exists(design_input_json):
            """如果历史输入参数json文件，则读取该参数文件"""
            logger.info('历史设计已存在，已默认加载！')
            with open(design_input_json, 'r', encoding='utf-8') as file:
                exists_data = self._migrate_design_input_data(json.load(file))

                for key, value in exists_data.items():
                    # 检查值是否为列表类型
                    if isinstance(value, list) and value:  # 确保列表不为空
                        if key in {"r12_weights", "r34_weights"}:
                            setattr(self.design_input_2D, key, [float(item) for item in value])
                            continue
                        # 检查列表的第一个元素是否也是列表，以此判断是否为嵌套列表
                        if isinstance(value[0], list):
                            # 如果是嵌套列表 (e.g., r12_cp)
                            # 将每一个内部的 list 转换为 tuple
                            new_value = [tuple(item) for item in value]
                            setattr(self.design_input_2D, key, new_value)
                        else:
                            # 如果是简单列表 (e.g., key_point_1)
                            # 将整个 list 转换为 tuple
                            setattr(self.design_input_2D, key, tuple(value))
                    else:
                        # 对于其他类型（字符串、数字、空列表等），直接赋值
                        setattr(self.design_input_2D, key, value)

            # 初始化类并更新参数
            self._impl = blade_2d.BladeGenerator(self.turbine_1d_design_path_ful, self.working_path_ful)
            if getattr(self.design_input_2D, "geometry_mode", "parametric") != "library_shape":
                self.input_param(self.design_input_2D)

        # ===== 优先级 2: 径向积叠结果 =====
        elif os.path.exists(self.radial_stacking_path):
            logger.info(f'径向积叠结果已存在，正在加载截面 {self.section_idx} 的参数！')
            from engine_agent.engineering.turbine.design1d.radial_stacking import (
                load_radial_stacking_result,
            )
            from .radial_stacking_adapter import (
                design_input_2d_from_radial_section,
            )

            stacking = load_radial_stacking_result(self.radial_stacking_path)
            self.design_input_2D = design_input_2d_from_radial_section(
                self.design_input_2D,
                stacking,
                self.section_idx,
            )
            logger.info(
                f'截面 {self.section_idx} 参数已从径向积叠结果加载 '
                f'(h={stacking.sections[self.section_idx].h_percent})'
            )

            self._impl = blade_2d.BladeGenerator(self.turbine_1d_design_path_ful, self.working_path_ful)

        # ===== 优先级 3: 一维设计中径参数 =====
        elif os.path.exists(self.turbine_1d_design_path_ful):
            logger.info('一维设计已存在，已加载一维设计结果！')
            self._load_from_1d_design()
            self._impl = blade_2d.BladeGenerator(self.turbine_1d_design_path_ful, self.working_path_ful)
        else:
            logger.warning('未找到历史设计数据，请手动输入设计参数！')
            self._impl = blade_2d.BladeGenerator(self.turbine_1d_design_path_ful, self.working_path_ful)

        resolve_design_wedge_fields(self.design_input_2D)

    def _load_from_1d_design(self):
        """从一维设计结果加载中径处参数"""
        if not os.path.exists(self.turbine_1d_design_path_ful):
            logger.warning(f'一维设计文件不存在: {self.turbine_1d_design_path_ful}')
            return
        with open(self.turbine_1d_design_path_ful, 'r', encoding='utf-8') as file:
            turbine_data = json.load(file)

        self.design_input_2D.chord = turbine_data['cascade'][self.cascade_idx]['c']
        self.design_input_2D.open = turbine_data['cascade'][self.cascade_idx]['o']
        self.design_input_2D.stagger = np.rad2deg(turbine_data['cascade'][self.cascade_idx]['stagger'])
        self.design_input_2D.theta_in = np.rad2deg(turbine_data['cascade'][self.cascade_idx]['theta_in'])
        self.design_input_2D.theta_out = np.rad2deg(turbine_data['cascade'][self.cascade_idx]['theta_out'])
        self.design_input_2D.radius_in = turbine_data['cascade'][self.cascade_idx]['t_max'] * 0.3
        self.design_input_2D.radius_out = turbine_data['cascade'][self.cascade_idx]['t_te']
        self.design_input_2D.pitch = turbine_data['cascade'][self.cascade_idx]['s']


    def input_param(self, input_params: DesignInput2D):
        """输入二维叶型参数"""
        input_params = resolve_design_wedge_fields(input_params)
        mode = str(input_params.throat_mode or "locked").strip().lower()
        if mode not in {"free", "locked", "locked_actual"}:
            raise ValueError(f"unknown throat_mode: {input_params.throat_mode}")
        input_params.throat_mode = mode
        if mode == "free":
            input_params.throat_target = None
        elif mode == "locked":
            input_params.throat_target = input_params.open
        elif input_params.throat_target is None:
            input_params.throat_target = input_params.open

        control_points, key_points = self._impl.generate_blade_profile(
            input_params.model_dump())
        original_data = input_params.model_dump()
        merged_data = {**original_data, **control_points, **key_points}
        self.new_design_input_2D = DesignInput2D(**merged_data)

        if mode == "locked_actual":
            self.new_design_input_2D = enforce_parametric_throat_constraint(
                self.new_design_input_2D,
                target_open=self.new_design_input_2D.throat_target,
            )
            self._impl.update_curve_segments(self.new_design_input_2D.model_dump())

        throat = self._impl.calculate_throat()
        actual = throat.get("width") if throat else None
        self.new_design_input_2D.throat_actual = actual
        target = self.new_design_input_2D.throat_target
        self.new_design_input_2D.throat_error_pct = (
            (actual - target) / target * 100.0
            if actual is not None and target is not None and target > 0.0
            else None
        )
        return self.new_design_input_2D

    def update_param(self, input_params: DesignInput2D):
        """更新NURB曲线参数"""
        input_params = resolve_design_wedge_fields(input_params)
        self.new_design_input_2D = input_params
        return self._impl.update_curve_segments(input_params.model_dump())

    # def load_and_restore_state(self):
    #     """[新增]加载和恢复状态点"""
    #     self._impl.load_and_restore_state()

    def save_data(self):
        """保存叶型数据"""
        points_filepath = self._impl.save_data()
        points_filepath = Blade2DPointsFilepath(
            points_suction='points_suction.txt',
            points_pressure='points_pressure.txt',
        )

        # 保存输入数据结构参数
        with open(os.path.join(self.working_path_ful, 'DesignInput2D.json'), 'w', encoding='utf-8') as file:
            file.write(self.new_design_input_2D.model_dump_json())

        with open(os.path.join(self.working_path_ful, 'Blade2DPointsFilepath.json'), 'w', encoding='utf-8') as file:
            file.write(points_filepath.model_dump_json())

        return points_filepath

    def read_points(self):
        """读取叶型数据坐标点"""
        points2D_dict = self._impl.read_points()
        points2D_dict = Points2D(**points2D_dict)

        with open(os.path.join(self.working_path_ful, 'Points2D.json'), 'w', encoding='utf-8') as file:
            file.write(points2D_dict.model_dump_json())

        return points2D_dict

    def calculate_throat(self):
        """计算喉道数据"""
        return self._impl.calculate_throat()

    def calculate_passage(self):
        """计算通道数据"""
        return self._impl.calculate_passage()

    def get_background_sections(self):
        """获取已保存的其他截面"""
        return self._impl.get_background_sections()

    def get_pitch(self):
        """获取栅距"""
        return self._impl.pitch
