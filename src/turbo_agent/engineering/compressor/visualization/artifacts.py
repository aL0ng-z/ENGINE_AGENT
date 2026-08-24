"""Filesystem implementation of the visualization artifact publication port."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Protocol
import uuid


class VisualizationArtifactWriter(Protocol):
    def __call__(
        self,
        figure: Any,
        payload: Mapping[str, Any],
        *,
        filename_prefix: str,
        savefig_options: Mapping[str, Any] | None = None,
    ) -> tuple[str, str]: ...


class FilesystemVisualizationArtifactWriter:
    def __init__(self, image_dir: Path) -> None:
        self._image_dir = Path(image_dir).expanduser().resolve()

    @property
    def image_dir(self) -> Path:
        return self._image_dir

    def __call__(
        self,
        figure: Any,
        payload: Mapping[str, Any],
        *,
        filename_prefix: str,
        savefig_options: Mapping[str, Any] | None = None,
    ) -> tuple[str, str]:
        self._image_dir.mkdir(parents=True, exist_ok=True)
        file_id = uuid.uuid4().hex
        image_name = f"{filename_prefix}_{file_id}.png"
        json_name = f"{filename_prefix}_{file_id}.json"
        image_file = self._image_dir / image_name
        json_file = self._image_dir / json_name
        options = {
            "format": "png",
            "dpi": 150,
            "bbox_inches": "tight",
        }
        options.update(dict(savefig_options or {}))
        figure.savefig(image_file, **options)
        with json_file.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
        return str(image_file), str(json_file)


__all__ = ["FilesystemVisualizationArtifactWriter", "VisualizationArtifactWriter"]
