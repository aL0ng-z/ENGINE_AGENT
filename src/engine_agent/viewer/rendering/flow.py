"""Plotter rendering for the flow-field processor."""

import pyvista as pv

from .scene import add_scalar_meshes, repeat_rotated_mesh


class FlowRenderingMixin:
    """Render loaded and analyzed flow data without owning either concern."""

    def _render_to_plotter(self, plotter: pv.Plotter, settings: dict):
        """
        将场景渲染到指定的plotter对象中，用于支持截图功能
        完整复制export_html的渲染逻辑，确保视角和内容一致
        """
        render_settings = {"blade_count": 16, **settings}
        active_heights, variable, clim, blade_count = add_scalar_meshes(
            plotter=plotter,
            settings=render_settings,
            meshes=self.meshes,
            scalar_variables=self.scalar_variables,
            global_ranges=self.global_ranges,
        )
        angle_step = 360.0 / 16

        # 2. 绘制激波 (与export_html一致)
        if settings.get("show_shocks", False):
            if not self.shock_meshes:
                self.detect_shocks(active_heights)

            for h_key in active_heights:
                if h_key in self.shock_meshes:
                    merged_shock = repeat_rotated_mesh(self.shock_meshes[h_key], blade_count)

                    plotter.add_mesh(
                        merged_shock,
                        color=self.visual_shock_params["color"],
                        point_size=self.visual_shock_params["point_size"],
                        render_points_as_spheres=True,
                        opacity=self.visual_shock_params["opacity"],
                        style="points",
                    )

        # 3. 绘制泄漏流 (与export_html一致)
        if settings.get("show_leakage", False):
            if not self.leakage_meshes:
                self.detect_leakage(active_heights)

            for h_key in active_heights:
                if h_key in self.leakage_meshes:
                    merged_leak = repeat_rotated_mesh(self.leakage_meshes[h_key], blade_count)

                    plotter.add_mesh(
                        merged_leak,
                        color=self.visual_leakage_params["color"],
                        point_size=self.visual_leakage_params["point_size"],
                        render_points_as_spheres=True,
                        opacity=self.visual_leakage_params["opacity"],
                        style="points",
                    )

        # 4. 拟合线显示
        if settings.get("show_fitted", False):
            # 计算拟合线（如果还未计算）
            if (
                settings.get("show_shocks", False)
                and self.shock_meshes
                and not self.fitted_shock_lines
            ) or (
                settings.get("show_leakage", False)
                and self.leakage_meshes
                and not self.fitted_leakage_lines
            ):
                self.compute_fitted_lines(active_heights)

            # 激波拟合线
            if self.fitted_shock_lines:
                shock_line_color = self.fitted_line_params.get("shock_line_color", "#FF3333")
                line_width = self.fitted_line_params.get("line_width", 8)
                line_opacity = self.fitted_line_params.get("line_opacity", 0.95)

                for h_key in active_heights:
                    if h_key in self.fitted_shock_lines:
                        fitted_lines = self.fitted_shock_lines[h_key]
                        for line in fitted_lines:
                            plotter.add_mesh(
                                line,
                                color=shock_line_color,
                                line_width=line_width,
                                opacity=line_opacity,
                            )

                            if blade_count > 1:
                                for i in range(1, blade_count):
                                    copy_line = line.copy()
                                    copy_line.rotate_z(i * angle_step, inplace=True)
                                    plotter.add_mesh(
                                        copy_line,
                                        color=shock_line_color,
                                        line_width=line_width,
                                        opacity=line_opacity,
                                    )

            # 泄漏流拟合线
            if self.fitted_leakage_lines:
                leakage_line_color = self.fitted_line_params.get("leakage_line_color", "#00BFFF")
                line_width = self.fitted_line_params.get("line_width", 8)
                line_opacity = self.fitted_line_params.get("line_opacity", 0.95)

                for h_key in active_heights:
                    if h_key in self.fitted_leakage_lines:
                        fitted_lines = self.fitted_leakage_lines[h_key]
                        for line in fitted_lines:
                            plotter.add_mesh(
                                line,
                                color=leakage_line_color,
                                line_width=line_width,
                                opacity=line_opacity,
                            )

                            if blade_count > 1:
                                for i in range(1, blade_count):
                                    copy_line = line.copy()
                                    copy_line.rotate_z(i * angle_step, inplace=True)
                                    plotter.add_mesh(
                                        copy_line,
                                        color=leakage_line_color,
                                        line_width=line_width,
                                        opacity=line_opacity,
                                    )

        plotter.add_axes()


__all__ = ["FlowRenderingMixin"]
