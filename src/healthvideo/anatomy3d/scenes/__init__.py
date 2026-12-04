"""Scene modules expose build(request, work_dir, render_frames) -> SceneResult.

Validate scene-specific inputs and configure the active Blender scene for PNG
output before calling render_frames(frame_numbers). A scene may call it for
multiple batches.
Use work_dir for temporary files and return projected anchors and QA for the
runner to write. Return None for anchors when the scene has no anchors.
"""
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SceneResult:
    anchors: dict[str, Any] | None
    qa: dict[str, Any]
