"""Plotter rendering for the structural-strength processor."""

import pyvista as pv

from .scene import add_scalar_meshes


class StructuralRenderingMixin:
    """Render structural meshes without parsing or owning their state."""

    def _render_to_plotter(self, plotter: pv.Plotter, settings: dict):
        """
        将场景渲染到指定的plotter对象中，用于支持截图功能
        """
        add_scalar_meshes(
            plotter=plotter,
            settings={
                "blade_count": self.blade_periodicity,
                "total_blades": self.blade_periodicity,
                **settings,
            },
            meshes=self.meshes,
            scalar_variables=self.scalar_variables,
            global_ranges=self.global_ranges,
            surface_transform=lambda mesh: mesh.extract_surface(algorithm="dataset_surface"),
        )

        plotter.add_axes()


__all__ = ["StructuralRenderingMixin"]
