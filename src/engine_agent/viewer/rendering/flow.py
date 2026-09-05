"""Plotter rendering for the flow-field processor."""

import numpy as np
import pyvista as pv

from .scene import add_scalar_meshes, repeat_rotated_mesh, resolve_color_limits

_CFD_DOMAIN_IDS = {"impeller": 0, "diff_rad": 1, "diff_ax": 2}
_DOMAIN_ID_SCALAR = "__engine_agent_domain_id"


def _repeat_centrifugal_overlay(
    base_mesh: pv.PolyData,
    domain_periodicities: dict[str, int],
) -> list[pv.DataSet]:
    """Repeat overlay points/lines using the periodicity of their source domain."""

    if _DOMAIN_ID_SCALAR not in base_mesh.point_data or not domain_periodicities:
        return [base_mesh]
    domain_ids = np.asarray(base_mesh[_DOMAIN_ID_SCALAR])
    repeated: list[pv.DataSet] = []
    for domain, domain_id in _CFD_DOMAIN_IDS.items():
        mask = domain_ids == domain_id
        if not np.any(mask):
            continue
        if np.all(mask):
            domain_mesh = base_mesh
        else:
            domain_mesh = pv.PolyData(np.asarray(base_mesh.points)[mask])
        periodicity = int(domain_periodicities.get(domain, 1))
        repeated.append(
            repeat_rotated_mesh(
                domain_mesh,
                periodicity,
                total_blades=periodicity,
            )
        )
    return repeated or [base_mesh]


def _add_centrifugal_full_annulus(
    *,
    plotter: pv.Plotter,
    settings: dict,
    meshes: dict,
    domain_meshes: dict,
    domain_periodicities: dict[str, int],
    scalar_variables: list[str],
    global_ranges: dict,
) -> tuple[list[str], str, tuple[float, float] | None] | None:
    """Render every CFD domain with the periodicity of its current blade row."""

    locations = list(settings.get("locations", []))
    variable = str(settings.get("variable", scalar_variables[0] if scalar_variables else ""))
    selected_domains = {
        domain
        for location in locations
        for domain in domain_meshes.get(location, {})
    }
    if not selected_domains or any(
        domain not in domain_periodicities for domain in selected_domains
    ):
        return None

    clim = resolve_color_limits(
        settings=settings,
        meshes=meshes,
        locations=locations,
        variable=variable,
        global_ranges=global_ranges,
    )
    scalar_bar_args = {
        "width": 0.08,
        "height": 0.8,
        "position_x": 0.9,
        "position_y": 0.1,
        "title_font_size": 12,
        "label_font_size": 10,
        "fmt": "%.2e",
    }
    scalar_bar_added = False
    for location in locations:
        for domain, base_mesh in domain_meshes.get(location, {}).items():
            periodicity = int(domain_periodicities[domain])
            display_mesh = repeat_rotated_mesh(
                base_mesh,
                periodicity,
                total_blades=periodicity,
            )
            plotter.add_mesh(
                display_mesh,
                scalars=variable,
                cmap="jet",
                show_edges=bool(settings.get("show_edges", False)),
                clim=clim,
                label=f"{location} {domain}",
                scalar_bar_args=scalar_bar_args,
                show_scalar_bar=not scalar_bar_added,
            )
            scalar_bar_added = True
    return locations, variable, clim


class FlowRenderingMixin:
    """Render loaded and analyzed flow data without owning either concern."""

    def _render_to_plotter(self, plotter: pv.Plotter, settings: dict):
        """
        将场景渲染到指定的plotter对象中，用于支持截图功能
        完整复制export_html的渲染逻辑，确保视角和内容一致
        """
        render_settings = {"blade_count": 1, **settings}
        centrifugal_scene = _add_centrifugal_full_annulus(
            plotter=plotter,
            settings=render_settings,
            meshes=self.meshes,
            domain_meshes=self.domain_meshes,
            domain_periodicities=self.domain_periodicities,
            scalar_variables=self.scalar_variables,
            global_ranges=self.global_ranges,
        )
        if centrifugal_scene is None:
            active_heights, variable, clim, _blade_count = add_scalar_meshes(
                plotter=plotter,
                settings=render_settings,
                meshes=self.meshes,
                scalar_variables=self.scalar_variables,
                global_ranges=self.global_ranges,
            )
        else:
            active_heights, variable, clim = centrifugal_scene

        # 2. 绘制激波 (与export_html一致)
        if settings.get("show_shocks", False):
            if not self.shock_meshes:
                self.detect_shocks(active_heights)

            for h_key in active_heights:
                if h_key in self.shock_meshes:
                    for merged_shock in _repeat_centrifugal_overlay(
                        self.shock_meshes[h_key], self.domain_periodicities
                    ):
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
                    for merged_leak in _repeat_centrifugal_overlay(
                        self.leakage_meshes[h_key], self.domain_periodicities
                    ):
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
                            for repeated_line in _repeat_centrifugal_overlay(
                                line, self.domain_periodicities
                            ):
                                plotter.add_mesh(
                                    repeated_line,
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
                            for repeated_line in _repeat_centrifugal_overlay(
                                line, self.domain_periodicities
                            ):
                                plotter.add_mesh(
                                    repeated_line,
                                    color=leakage_line_color,
                                    line_width=line_width,
                                    opacity=line_opacity,
                                )

        plotter.add_axes()


__all__ = ["FlowRenderingMixin"]
