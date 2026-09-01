"""Headless surface preview for a selected combustor STEP assembly."""

from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import Any

import numpy as np

_GMSH_LOCK = Lock()


def _equal_axes(axis, lower: np.ndarray, upper: np.ndarray) -> None:
    center = (lower + upper) * 0.5
    radius = max(float(np.max(upper - lower)) * 0.52, 1e-6)
    axis.set_xlim(center[0] - radius, center[0] + radius)
    axis.set_ylim(center[1] - radius, center[1] + radius)
    axis.set_zlim(center[2] - radius, center[2] + radius)


def render_step_preview(
    step_path: str | Path,
    image_path: str | Path,
    json_path: str | Path,
    *,
    max_faces: int = 30000,
) -> dict[str, Any]:
    """Mesh a STEP surface and save a complete, continuous preview plus scene JSON."""

    source = Path(step_path).expanduser().resolve()
    if not source.is_file() or source.stat().st_size <= 0:
        raise FileNotFoundError(f"combustor STEP geometry is missing: {source}")
    if max_faces < 1:
        raise ValueError("max_faces must be at least 1")
    image = Path(image_path).expanduser().resolve()
    scene = Path(json_path).expanduser().resolve()
    image.parent.mkdir(parents=True, exist_ok=True)
    scene.parent.mkdir(parents=True, exist_ok=True)

    import gmsh

    with _GMSH_LOCK:
        # Flask executes chat turns in worker threads.  Gmsh's Python wrapper
        # installs a SIGINT handler by default, which Python only permits in
        # the main thread; the native meshing API itself is safe under this
        # process-wide lock and does not need that interactive handler here.
        gmsh.initialize(interruptible=False)
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add("combustor_preview")
            imported = gmsh.model.occ.importShapes(str(source))
            if not imported:
                raise ValueError("STEP geometry contains no importable entities")
            gmsh.model.occ.synchronize()
            bounds = np.asarray(
                [gmsh.model.getBoundingBox(dim, tag) for dim, tag in imported],
                dtype=float,
            )
            lower = bounds[:, :3].min(axis=0)
            upper = bounds[:, 3:].max(axis=0)
            characteristic = max(float(np.max(upper - lower)) / 90.0, 0.2)
            mesh_size_min = characteristic * 0.45
            mesh_size_max = characteristic * 1.8
            coordinates = np.empty((0, 3), dtype=float)
            faces: list[tuple[int, int, int]] = []

            # Control preview size by remeshing the complete CAD surface at a
            # coarser resolution.  Never reduce the payload by dropping an
            # arbitrary subset of triangles: doing so creates visible holes
            # and destroys surface connectivity.
            for attempt in range(5):
                gmsh.option.setNumber("Mesh.MeshSizeMin", mesh_size_min)
                gmsh.option.setNumber("Mesh.MeshSizeMax", mesh_size_max)
                if attempt:
                    gmsh.model.mesh.clear()
                gmsh.model.mesh.generate(2)

                node_tags, node_coordinates, _ = gmsh.model.mesh.getNodes()
                coordinates = np.asarray(node_coordinates, dtype=float).reshape((-1, 3))
                lookup = {int(tag): index for index, tag in enumerate(node_tags)}
                faces = []
                element_types, _, element_nodes = gmsh.model.mesh.getElements(2)
                for element_type, flattened in zip(
                    element_types, element_nodes, strict=True
                ):
                    properties = gmsh.model.mesh.getElementProperties(element_type)
                    nodes_per_element = int(properties[3])
                    primary_nodes = int(properties[5])
                    tags = np.asarray(flattened, dtype=np.int64).reshape(
                        (-1, nodes_per_element)
                    )
                    for row in tags:
                        corners = [lookup[int(tag)] for tag in row[:primary_nodes]]
                        if len(corners) == 3:
                            faces.append((corners[0], corners[1], corners[2]))
                        elif len(corners) == 4:
                            faces.append((corners[0], corners[1], corners[2]))
                            faces.append((corners[0], corners[2], corners[3]))
                if not faces:
                    raise ValueError("STEP surface meshing produced no triangles")
                if len(faces) <= max_faces:
                    break

                scale = max((len(faces) / max_faces) ** 0.5 * 1.08, 1.1)
                mesh_size_min *= scale
                mesh_size_max *= scale
        finally:
            gmsh.finalize()

    face_array = np.asarray(faces, dtype=np.int64)
    used = np.unique(face_array.reshape(-1))
    remap = np.full(len(coordinates), -1, dtype=np.int64)
    remap[used] = np.arange(len(used), dtype=np.int64)
    scene_vertices = coordinates[used]
    scene_faces = remap[face_array]

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    figure = plt.figure(figsize=(10, 7), dpi=150)
    axis = figure.add_subplot(111, projection="3d")
    polygons = scene_vertices[scene_faces]
    collection = Poly3DCollection(
        polygons,
        facecolor="#d99148",
        edgecolor="#6a3e1f",
        linewidth=0.08,
        alpha=0.92,
    )
    axis.add_collection3d(collection)
    lower = coordinates.min(axis=0)
    upper = coordinates.max(axis=0)
    _equal_axes(axis, lower, upper)
    axis.view_init(elev=24, azim=-58)
    axis.set_xlabel("X / mm")
    axis.set_ylabel("Y / mm")
    axis.set_zlabel("Z / mm")
    axis.set_title("Combustor full-annulus geometry")
    axis.grid(False)
    figure.tight_layout()
    figure.savefig(image, dpi=220, bbox_inches="tight")
    plt.close(figure)

    payload = {
        "schema_version": "combustor-assembly-v1",
        "units": "mm",
        "coordinate_system": "right-handed; engine axis is +X",
        "bounds": {"minimum": lower.tolist(), "maximum": upper.tolist()},
        "mesh": {
            "vertices": scene_vertices.tolist(),
            "indices": scene_faces.tolist(),
        },
        "source_node_count": int(len(coordinates)),
        "source_triangle_count": int(len(faces)),
        "preview_triangle_count": int(len(scene_faces)),
    }
    scene.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return {
        "image_path": str(image),
        "json_path": str(scene),
        "node_count": int(len(coordinates)),
        "triangle_count": int(len(faces)),
        "preview_triangle_count": int(len(scene_faces)),
        "bounds": payload["bounds"],
    }


__all__ = ["render_step_preview"]
