"""Contact sheets are disposable QA aids; never write workflow or approval artifacts."""

import json
import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont, ImageOps

from healthvideo.domain.quality_standards import resolve_myth_stamp_frame
from healthvideo.domain.storyboard import MECHANISM_VISUALS, Anatomy3DRenderProps
from healthvideo.render.input import RenderInput
from healthvideo.render.remotion import (
    RemotionRunner,
    build_render_argv,
    renderer_identity,
)
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.visuals.anatomy_library import (
    LIBRARY_PATH,
    ComponentStatus,
    library_status,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
ACTION_CUE_FONT_PATH = (
    REPOSITORY_ROOT / "video" / "public" / "fonts" / "BeVietnamPro-SemiBold.woff2"
)
UNAPPROVED_COMPONENTS_HEADING = "Component giải phẫu mới hoặc vừa sửa cần soát kỹ"
FFMPEG_SELECT_BATCH_SIZE = 50
LABEL_STRIP_HEIGHT = 30


def assert_label_outside_frame(
    frame_height: int,
    label_top: int,
    cell_height: int,
    *,
    context: str = "contact_sheet",
) -> None:
    """Enforce that contact-sheet label strips never overlap the rendered video frame."""
    if frame_height <= 0:
        raise ValueError(f"{context}: frame_height phải dương ({frame_height}).")
    if label_top < frame_height:
        raise ValueError(
            f"{context}: nhãn contact sheet (y={label_top}) đè lên khung hình "
            f"(frame_height={frame_height})."
        )
    if cell_height <= label_top:
        raise ValueError(
            f"{context}: cell_height ({cell_height}) phải lớn hơn label_top ({label_top})."
        )


def imported_reviewed_paths(revision_root: Path) -> dict[str, Path]:
    """Bound imported rasters and their inert contact sheet enter video review hashes."""
    manifest_path = revision_root / 'assets/asset-manifest.yaml'
    if not manifest_path.is_file():
        return {}
    result = {}
    for asset in read_yaml(manifest_path).get('assets', []):
        relative = asset.get('path', '')
        if not relative.startswith('assets/imported/') or not asset.get('storyboard_role'):
            continue
        path = revision_root / relative
        if not path.resolve().is_relative_to(revision_root.resolve()) or path.suffix != '.png':
            raise ValueError('Imported review asset escapes revision')
        if not path.is_file() or sha256_file(path) != asset.get('sha256'):
            raise ValueError('Imported review asset hash changed')
        result[relative] = path
    if result:
        for relative in ('reviews/imported-contact-sheet.png', 'reviews/imported-contact-sheet.yaml'):
            path = revision_root / relative
            if not path.resolve().is_relative_to(revision_root.resolve()) or not path.is_file():
                raise ValueError('Imported contact sheet is missing or outside revision')
            result[relative] = path
        metadata = read_yaml(result['reviews/imported-contact-sheet.yaml'])
        expected = {name: sha256_file(path) for name, path in result.items() if name.startswith('assets/')}
        if metadata.get('assets') != expected or metadata.get('sheet_sha256') != sha256_file(result['reviews/imported-contact-sheet.png']):
            raise ValueError('Imported contact sheet is stale')
    return result


def imported_contact_sheet(revision_root: Path) -> Path | None:
    """Tile imported assets actually bound to scenes; no render or workflow calls."""
    from healthvideo.workflows.asset_library import _index, _local

    manifest = read_yaml(revision_root / 'assets/asset-manifest.yaml')
    records = [a for a in manifest.get('assets', []) if a.get('path', '').startswith('assets/imported/') and a.get('storyboard_role')]
    if not records:
        return None
    metadata = {i['path']: i for i in _index(revision_root)}
    frame_height, label_top, cell_height = 220, 228, 260
    assert_label_outside_frame(frame_height, label_top, cell_height, context="imported_contact_sheet")
    sheet = Image.new('RGB', (720, cell_height * math.ceil(len(records) / 2)), '#121b30')
    hashes = {}
    provenance = []
    for index, record in enumerate(records):
        path = _local(revision_root, record['path'])
        if not path.is_file() or sha256_file(path) != record['sha256']:
            raise ValueError('Imported image changed before contact sheet')
        with Image.open(path) as image:
            tile = ImageOps.pad(image.convert('RGB'), (360, frame_height), color='#121b30')
        x, y = index % 2 * 360, index // 2 * cell_height
        sheet.paste(tile, (x, y))
        row = metadata[record['path']]
        label = f"{row['origin'][:24]} · {', '.join(row.get('used_in', []))}"
        ImageDraw.Draw(sheet).text((x + 8, y + label_top), label, fill='white')
        hashes[record['path']] = record['sha256']
        provenance.append(row)
    output = revision_root / 'reviews/imported-contact-sheet.png'
    if not output.resolve().is_relative_to(revision_root.resolve()):
        raise ValueError('Imported contact sheet escapes revision')
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)
    sidecar = revision_root / 'reviews/imported-contact-sheet.yaml'
    if not sidecar.resolve().is_relative_to(revision_root.resolve()):
        raise ValueError('Imported contact sheet metadata escapes revision')
    write_yaml_atomic(sidecar, {'assets': hashes, 'sheet_sha256': sha256_file(output), 'provenance': provenance})
    return output


def _resolve_repo_root(project_dir: Path, repo: Path | None = None) -> Path:
    if repo is not None:
        return repo
    resolved = project_dir.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / LIBRARY_PATH).is_file():
            return candidate
    return REPOSITORY_ROOT


def unapproved_anatomy_components(
    data: RenderInput,
    *,
    repo: Path = REPOSITORY_ROOT,
) -> dict[str, ComponentStatus]:
    """Return used anatomy subjects whose library status is 'new' or 'modified'."""
    used_subjects = list(
        dict.fromkeys(
            scene.anatomy.subject
            for scene in data.scenes
            if scene.anatomy is not None
        )
    )
    if not used_subjects or not (repo / LIBRARY_PATH).is_file():
        return {}
    statuses = library_status(repo)
    return {
        subject: status
        for subject in used_subjects
        if (status := statuses.get(subject)) in ("new", "modified")
    }


def render_unapproved_components_section(
    components: Mapping[str, ComponentStatus],
) -> str:
    if not components:
        return ""
    lines = [f"## {UNAPPROVED_COMPONENTS_HEADING}"]
    for subject, status in components.items():
        lines.append(f"- {subject}: {status}")
    return "\n".join(lines)


@dataclass(frozen=True)
class FrameSample:
    scene_id: str
    frame: int
    tag: str = ""


@dataclass(frozen=True)
class ActionCueRow:
    scene_id: str
    cue: str
    before_frame: int
    at_frame: int
    after_frame: int
    priority: int = 0

    @property
    def frames(self) -> tuple[int, int, int]:
        return (self.before_frame, self.at_frame, self.after_frame)


@dataclass(frozen=True)
class _SheetCell:
    image: Path
    label: str
    entry: dict


HOOK_WINDOW_SECONDS = 3.0
HOOK_SAMPLE_STEP_SECONDS = 0.5
TRANSITION_BEFORE_SECONDS = 0.2
TRANSITION_AFTER_SECONDS = 0.4
ACTION_CUE_BEFORE_FRAMES = 3
ACTION_CUE_AFTER_SECONDS = 0.3
ACTION_CUE_MAX_PER_SCENE = 8
ACTION_CUE_MAX_TOTAL_FRAMES = 240
ACTION_CUE_COLS = 3
ACTION_CUE_MAX_ROWS_LANDSCAPE = 4
ACTION_CUE_MAX_ROWS_PORTRAIT = 2
_ACTION_CUE_R5_COMPONENTS = frozenset({
    "ScaleChain",
    "ZoomChain",
    "R5LiverLeakSignature",
    "MythOpener",
})
_ACTION_CUE_BACKGROUND_TOKENS = frozenset({
    "background",
    "background motion",
    "nền",
    "chuyển động nền",
})
_ACTION_CUE_PHASES = (
    ("before", "trước"),
    ("at", "đúng"),
    ("after", "sau"),
)
KEYFRAME_720P_COUNT = 6
KEYFRAME_720P_HOOK_SECONDS = 0.5
KEYFRAME_720P_OUTRO_MARGIN_SECONDS = 1.0
KEYFRAME_720P_SHORT_SIDE = 720
CLIP_SHEET_FRAME_COUNT = 6
CLIP_SHEET_COLS = 3
CLIP_SHEET_ROWS = 2
CLIP_SHEET_CELL_WIDTH = 360


def _scene_for_frame(data: RenderInput, frame: int):
    for scene in data.scenes:
        if scene.start_frame <= frame < scene.start_frame + scene.duration_frames:
            return scene
    return None


def sample_hook_and_transition_frames(
    data: RenderInput,
    *,
    start: float | None = None,
    end: float | None = None,
) -> list[FrameSample]:
    """Sample frames around the 0-3s hook and every scene transition boundary."""
    for value in (start, end):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError("Sampling seconds must be finite and nonnegative")
    if not data.scenes:
        raise ValueError("Render input has no scenes")
    last = max(s.start_frame + s.duration_frames for s in data.scenes) - 1
    first_frame = math.ceil((start or 0) * data.fps)
    last_frame = min(last, math.floor(end * data.fps) if end is not None else last)
    if first_frame > last_frame:
        return []
    tagged: dict[int, list[str]] = {}

    def _add(frame: int, tag: str) -> None:
        if not (first_frame <= frame <= last_frame):
            return
        if _scene_for_frame(data, frame) is None:
            return
        tags = tagged.setdefault(frame, [])
        if tag not in tags:
            tags.append(tag)

    hook_steps = round(HOOK_WINDOW_SECONDS / HOOK_SAMPLE_STEP_SECONDS)
    for i in range(hook_steps + 1):
        _add(round(i * HOOK_SAMPLE_STEP_SECONDS * data.fps), "hook")

    ordered_scenes = sorted(data.scenes, key=lambda s: s.start_frame)
    before_offset = max(1, round(TRANSITION_BEFORE_SECONDS * data.fps))
    after_offset = max(1, round(TRANSITION_AFTER_SECONDS * data.fps))
    for prev_scene, next_scene in pairwise(ordered_scenes):
        boundary = next_scene.start_frame
        before_frame = max(prev_scene.start_frame, boundary - before_offset)
        after_frame = min(
            next_scene.start_frame + next_scene.duration_frames - 1,
            boundary + after_offset,
        )
        for frame in (before_frame, boundary, after_frame):
            _add(frame, "transition")

    samples: list[FrameSample] = []
    for frame in sorted(tagged):
        scene = _scene_for_frame(data, frame)
        if scene is not None:
            samples.append(FrameSample(scene.id, frame, "+".join(tagged[frame])))
    return samples


def sample_action_cue_rows(
    data: RenderInput,
    *,
    start: float | None = None,
    end: float | None = None,
    max_per_scene: int = ACTION_CUE_MAX_PER_SCENE,
    max_total_frames: int = ACTION_CUE_MAX_TOTAL_FRAMES,
) -> list[ActionCueRow]:
    """Sample before/at/after triplets around anatomy/R5 action cues and timed beats."""
    for value in (start, end):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError("Sampling seconds must be finite and nonnegative")
    if max_per_scene < 1:
        raise ValueError("max_per_scene must be at least 1")
    if max_total_frames < ACTION_CUE_COLS:
        raise ValueError(f"max_total_frames must be at least {ACTION_CUE_COLS}")
    if not data.scenes:
        raise ValueError("Render input has no scenes")

    ordered_scenes = sorted(data.scenes, key=lambda s: s.start_frame)
    last = max(s.start_frame + s.duration_frames for s in ordered_scenes) - 1
    first_frame = math.ceil((start or 0) * data.fps)
    last_frame = min(last, math.floor(end * data.fps) if end is not None else last)
    if first_frame > last_frame:
        return []

    after_offset = max(1, round(ACTION_CUE_AFTER_SECONDS * data.fps))
    all_rows: list[ActionCueRow] = []

    for scene in ordered_scenes:
        scene_start = scene.start_frame
        scene_end = scene_start + scene.duration_frames - 1
        beat_label_actions = {
            beat.action.strip()
            for beat in scene.beats
            if beat.action and beat.labels
        }
        by_frame: dict[int, dict] = {}

        def _add(
            local_frame: int,
            *,
            action_name: str | None = None,
            label_name: str | None = None,
            zoom_name: str | None = None,
            priority: int,
            _scene_start: int = scene_start,
            _scene_dur: int = scene.duration_frames,
            _by_frame: dict[int, dict] = by_frame,
        ) -> None:
            clamped_local = max(0, min(_scene_dur - 1, local_frame))
            abs_frame = _scene_start + clamped_local
            if not (first_frame <= abs_frame <= last_frame):
                return
            entry = _by_frame.get(abs_frame)
            if entry is None:
                entry = {
                    "priority": priority,
                    "action_names": [],
                    "label_names": [],
                    "zoom_names": [],
                }
                _by_frame[abs_frame] = entry
            elif priority < entry["priority"]:
                entry["priority"] = priority
            if action_name and action_name not in entry["action_names"]:
                entry["action_names"].append(action_name)
            if label_name and label_name not in entry["label_names"]:
                entry["label_names"].append(label_name)
            if zoom_name and zoom_name not in entry["zoom_names"]:
                entry["zoom_names"].append(zoom_name)

        if scene.anatomy is not None:
            for cue in scene.anatomy.cues:
                if cue.start_frame is not None:
                    cue_name = " ".join(cue.action.split())
                    prio = 0 if cue_name in beat_label_actions else 1
                    _add(cue.start_frame, action_name=cue_name, priority=prio)

        for beat in scene.beats:
            if beat.start_frame is not None:
                prio = 0 if beat.labels else (1 if (beat.action or beat.focus) else 2)
                action_name = " ".join(beat.action.split()) if beat.action else None
                label_name = (
                    " ".join(beat.focus.split())
                    if beat.focus
                    else (" / ".join(beat.labels[:2]) if beat.labels else None)
                )
                _add(
                    beat.start_frame,
                    action_name=action_name,
                    label_name=label_name,
                    priority=prio,
                )

        for shot in scene.resolved_shots:
            is_action_comp = shot.component in _ACTION_CUE_R5_COMPONENTS
            label_starts = {w.start_frame for w in shot.text_windows if w.kind == "label"}
            if is_action_comp:
                for action in shot.actions:
                    actor_norm = " ".join(action.actor.lower().split())
                    comp_norm = " ".join(action.compartment.lower().split())
                    if (
                        actor_norm in _ACTION_CUE_BACKGROUND_TOKENS
                        or comp_norm in _ACTION_CUE_BACKGROUND_TOKENS
                    ):
                        continue
                    change = " ".join(action.change.split())
                    outcome = " ".join(action.outcome.split())
                    name = outcome if (len(change) > 28 and 0 < len(outcome) <= 28) else change
                    has_label = (action.start_frame in label_starts) or (name in beat_label_actions)
                    _add(action.start_frame, action_name=name, priority=0 if has_label else 1)
                if shot.component == "MythOpener":
                    _add(resolve_myth_stamp_frame(shot), action_name="SAI", priority=0)
            for window in shot.text_windows:
                if window.kind == "label":
                    _add(
                        window.start_frame,
                        label_name=" ".join(window.text.split()),
                        priority=0 if is_action_comp else 2,
                    )

        if isinstance(scene.anatomy3d, Anatomy3DRenderProps):
            for label in scene.anatomy3d.labels:
                _add(label.fromFrame, label_name=" ".join(label.text.split()), priority=0)
            for step in scene.anatomy3d.zoomSteps:
                _add(step.fromFrame, zoom_name=" ".join(step.tier.split()), priority=1)

        scene_rows: list[ActionCueRow] = []
        for at_frame, meta in by_frame.items():
            if meta["action_names"]:
                cue_text = "+".join(meta["action_names"][:2])
            elif meta["label_names"]:
                cue_text = " / ".join(meta["label_names"][:2])
            elif meta["zoom_names"]:
                cue_text = f"zoom:{meta['zoom_names'][0]}"
            else:
                cue_text = "beat"
            before_frame = max(scene_start, at_frame - ACTION_CUE_BEFORE_FRAMES)
            after_frame = min(scene_end, at_frame + after_offset)
            scene_rows.append(
                ActionCueRow(
                    scene_id=scene.id,
                    cue=cue_text,
                    before_frame=before_frame,
                    at_frame=at_frame,
                    after_frame=after_frame,
                    priority=meta["priority"],
                )
            )
        if len(scene_rows) > max_per_scene:
            scene_rows.sort(key=lambda row: (row.priority, row.at_frame))
            scene_rows = scene_rows[:max_per_scene]
        scene_rows.sort(key=lambda row: row.at_frame)
        all_rows.extend(scene_rows)

    max_rows = max_total_frames // ACTION_CUE_COLS
    if len(all_rows) > max_rows:
        all_rows.sort(key=lambda row: (row.priority, row.at_frame, row.scene_id))
        all_rows = all_rows[:max_rows]
        all_rows.sort(key=lambda row: (row.at_frame, row.scene_id))
    return all_rows


def sample_keyframes(
    data: RenderInput,
    *,
    count: int = KEYFRAME_720P_COUNT,
) -> list[FrameSample]:
    """Sample evenly-spaced keyframes from hook (~0.5s) through body to near-outro."""
    if count < 2:
        raise ValueError("Keyframe count must be at least 2")
    if not data.scenes:
        raise ValueError("Render input has no scenes")
    ordered_scenes = sorted(data.scenes, key=lambda s: s.start_frame)
    last_frame = max(s.start_frame + s.duration_frames for s in ordered_scenes) - 1
    hook_frame = min(last_frame, round(KEYFRAME_720P_HOOK_SECONDS * data.fps))
    outro_margin = min(
        round(KEYFRAME_720P_OUTRO_MARGIN_SECONDS * data.fps),
        max(0, last_frame // 10),
    )
    outro_frame = max(hook_frame, last_frame - outro_margin)
    samples: list[FrameSample] = []
    for index in range(count):
        frame = round(hook_frame + (outro_frame - hook_frame) * index / (count - 1))
        scene = _scene_for_frame(data, frame) or ordered_scenes[-1]
        if index == 0:
            tag = "hook"
        elif index == count - 1:
            tag = "outro"
        else:
            tag = "body"
        samples.append(FrameSample(scene.id, frame, tag))
    return samples


def _save_keyframe_720p(source: Path, destination: Path) -> None:
    """Save a single full-resolution PNG downscaled to 720p on the short side when larger."""
    with Image.open(source) as image:
        rgb = image.convert("RGB")
        short_side = min(rgb.width, rgb.height)
        if short_side > KEYFRAME_720P_SHORT_SIDE:
            scale = KEYFRAME_720P_SHORT_SIDE / short_side
            new_size = (round(rgb.width * scale), round(rgb.height * scale))
            rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)
        rgb.save(destination)


def _write_keyframes_720p(
    samples: list[FrameSample],
    frame_images: Mapping[int, Path],
    output: Path,
    fps: int,
) -> list[dict]:
    """Write 720p keyframe PNGs under output/keyframes-720p/ and return index metadata."""
    keyframes_dir = output / "keyframes-720p"
    keyframes_dir.mkdir(parents=True, exist_ok=True)
    for old_keyframe in keyframes_dir.glob("keyframe-*.png"):
        if re.fullmatch(r"keyframe-\d{2,}\.png", old_keyframe.name):
            old_keyframe.unlink()
    entries: list[dict] = []
    for index, sample in enumerate(samples, start=1):
        filename = f"keyframe-{index:02d}.png"
        destination = keyframes_dir / filename
        _save_keyframe_720p(frame_images[sample.frame], destination)
        entries.append(
            {
                "path": f"keyframes-720p/{filename}",
                "time_s": round(sample.frame / fps, 3),
            }
        )
    return entries


def _tile_clip_sheet(
    clip_id: str,
    samples: list[FrameSample],
    images: list[Path],
    destination: Path,
    *,
    width: int,
    height: int,
    fps: int,
) -> None:
    """Tile vertical clip frames into one compact 3x2 9:16 contact sheet."""
    cell_width = CLIP_SHEET_CELL_WIDTH
    frame_height = round(cell_width * height / width)
    cell_height = frame_height + LABEL_STRIP_HEIGHT
    assert_label_outside_frame(frame_height, frame_height, cell_height, context="_tile_clip_sheet")
    font = ImageFont.load_default(size=18)
    sheet = Image.new(
        "RGB",
        (cell_width * CLIP_SHEET_COLS, cell_height * CLIP_SHEET_ROWS),
        "#151b25",
    )
    sheet_draw = ImageDraw.Draw(sheet)
    max_cells = CLIP_SHEET_COLS * CLIP_SHEET_ROWS
    for cell, (sample, image_path) in enumerate(
        zip(samples[:max_cells], images[:max_cells], strict=True)
    ):
        with Image.open(image_path) as image:
            tile = ImageOps.pad(
                image.convert("RGB"), (cell_width, frame_height), color="black"
            )
        x = cell % CLIP_SHEET_COLS * cell_width
        y = cell // CLIP_SHEET_COLS * cell_height
        sheet.paste(tile, (x, y))
        sheet_draw.rectangle(
            (x, y + frame_height, x + cell_width, y + cell_height),
            fill="black",
        )
        label = (
            f"{clip_id} {sample.scene_id} {timestamp(sample.frame, fps)}"
            if sample.scene_id != clip_id
            else f"{clip_id} {timestamp(sample.frame, fps)}"
        )
        sheet_draw.text((x + 8, y + frame_height + 4), label, font=font, fill="white")
    destination.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(destination)


def _build_clip_sheets(
    renders: Path,
    output: Path,
    *,
    runner: RemotionRunner,
) -> list[dict]:
    """Generate compact 9:16 contact sheets for any renders/clips/CL*.mp4 files."""
    sheets_dir = output / "clips"
    if sheets_dir.is_dir():
        for old_sheet in sheets_dir.glob("CL*.png"):
            if re.fullmatch(r"CL\d{2}\.png", old_sheet.name):
                old_sheet.unlink()
    clips_dir = renders / "clips"
    if not clips_dir.is_dir():
        return []
    clip_videos = [
        path
        for path in sorted(clips_dir.glob("CL*.mp4"))
        if re.fullmatch(r"CL\d{2}\.mp4", path.name)
    ]
    if not clip_videos:
        return []
    entries: list[dict] = []
    for clip_video in clip_videos:
        clip_id = clip_video.stem
        clip_input = clips_dir / f"{clip_id}.render-input.json"
        if clip_input.is_file():
            clip_data = RenderInput.model_validate_json(
                clip_input.read_text(encoding="utf-8")
            )
            clip_samples = sample_keyframes(clip_data, count=CLIP_SHEET_FRAME_COUNT)
            fps = clip_data.fps
            aspect_w, aspect_h = clip_data.width, clip_data.height
        else:
            fps = 30
            aspect_w, aspect_h = 1080, 1920
            clip_samples = [
                FrameSample(clip_id, frame)
                for frame in (0, 15, 30, 45, 60, 75)
            ]
        with TemporaryDirectory(prefix=f".clip-{clip_id}-", dir=output) as clip_temp:
            unique_frames = sorted({sample.frame for sample in clip_samples})
            clip_images = _extract_selected_frames(
                clip_video, unique_frames, Path(clip_temp), runner=runner
            )
            destination = sheets_dir / f"{clip_id}.png"
            _tile_clip_sheet(
                clip_id,
                clip_samples,
                [clip_images[sample.frame] for sample in clip_samples],
                destination,
                width=aspect_w,
                height=aspect_h,
                fps=fps,
            )
        entries.append({"clip_id": clip_id, "path": f"clips/{clip_id}.png"})
    return entries


def sample_frames(
    data: RenderInput,
    *,
    start: float | None = None,
    end: float | None = None,
    every: float | None = None,
) -> list[FrameSample]:
    """Default: scene +9, clamped within that scene. Dense bounds are inclusive seconds."""
    for value in (start, end, every):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError("Sampling seconds must be finite and nonnegative")
    if every is not None and every < 1 / data.fps:
        raise ValueError("--every must be at least one frame (1/30 second)")
    if not data.scenes:
        raise ValueError("Render input has no scenes")
    last = max(s.start_frame + s.duration_frames for s in data.scenes) - 1
    first_frame = math.ceil((start or 0) * data.fps)
    last_frame = min(last, math.floor(end * data.fps) if end is not None else last)
    if first_frame > last_frame:
        raise ValueError("Sampling range is empty or outside the scene timeline")
    if every is None:
        return [
            FrameSample(s.id, frame)
            for s in data.scenes
            if first_frame
            <= (frame := min(s.start_frame + 9, s.start_frame + s.duration_frames - 1))
            <= last_frame
        ]
    count = math.floor((last_frame - first_frame) / (every * data.fps)) + 1
    samples = []
    for i in range(count):
        frame = round(first_frame + i * every * data.fps)
        for scene in data.scenes:
            if scene.start_frame <= frame < scene.start_frame + scene.duration_frames:
                samples.append(FrameSample(scene.id, frame))
                break
    return samples


def timestamp(frame: int, fps: int) -> str:
    tenths = frame * 10 // fps
    return f"{tenths // 600:02}:{tenths // 10 % 60:02}.{tenths % 10}"


def _strip_vietnamese_diacritics(text: str) -> str:
    """Convert Vietnamese text to ASCII (preserving '·') for fallback fonts lacking diacritics."""
    replaced = text.replace("đ", "d").replace("Đ", "D").replace("…", "...")
    normalized = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    return "".join(ch for ch in stripped if ch.isascii() or ch == "·")


def _load_action_cue_font(
    size: int,
    *,
    font_path: Path | None = None,
) -> tuple[ImageFont.ImageFont | ImageFont.FreeTypeFont, bool]:
    """Load Be Vietnam Pro for action-cue labels; return (font, supports_vietnamese)."""
    path = ACTION_CUE_FONT_PATH if font_path is None else font_path
    if path.is_file():
        try:
            return ImageFont.truetype(str(path), size=size), True
        except OSError:
            pass
    return ImageFont.load_default(size=size), False


def _tile_sheet_cells(
    cells: list[_SheetCell],
    output: Path,
    *,
    width: int,
    height: int,
    cols: int,
    rows: int,
    cell_width: int = 360,
    font_size: int = 18,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont | None = None,
    trim_empty_rows: bool = False,
    context: str = "tile_frames",
) -> list[dict]:
    """Render paginated contact sheets with a non-overlapping label strip below every cell."""
    output.mkdir(parents=True, exist_ok=True)
    for old_sheet in output.glob("sheet-*.png"):
        if re.fullmatch(r"sheet-\d{2,}\.png", old_sheet.name):
            old_sheet.unlink()
    frame_height = round(cell_width * height / width)
    cell_height = frame_height + LABEL_STRIP_HEIGHT
    assert_label_outside_frame(frame_height, frame_height, cell_height, context=context)
    resolved_font = font if font is not None else ImageFont.load_default(size=font_size)
    page_capacity = cols * rows
    text_offset_y = 4 if font_size == 18 else max(2, (LABEL_STRIP_HEIGHT - font_size) // 2 - 2)
    entries: list[dict] = []
    for offset in range(0, len(cells), page_capacity):
        page_cells = cells[offset : offset + page_capacity]
        page_rows = math.ceil(len(page_cells) / cols) if trim_empty_rows else rows
        name = f"sheet-{offset // page_capacity + 1:02}.png"
        sheet = Image.new("RGB", (cell_width * cols, cell_height * page_rows), "#151b25")
        sheet_draw = ImageDraw.Draw(sheet)
        for cell_idx, item in enumerate(page_cells):
            with Image.open(item.image) as image:
                tile = ImageOps.pad(
                    image.convert("RGB"), (cell_width, frame_height), color="black"
                )
            x = cell_idx % cols * cell_width
            y = cell_idx // cols * cell_height
            sheet.paste(tile, (x, y))
            sheet_draw.rectangle(
                (x, y + frame_height, x + cell_width, y + cell_height),
                fill="black",
            )
            sheet_draw.text(
                (x + 8, y + frame_height + text_offset_y),
                item.label,
                font=resolved_font,
                fill="white",
            )
            entries.append({**item.entry, "sheet": name, "cell": cell_idx})
        sheet.save(output / name)
    return entries


def _format_action_cue_label(
    scene_id: str,
    cue: str,
    phase_vi: str,
    frame: int,
    fps: int,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
    max_width: int,
    *,
    supports_vietnamese: bool = True,
) -> str:
    if not supports_vietnamese:
        scene_id = _strip_vietnamese_diacritics(scene_id)
        cue = _strip_vietnamese_diacritics(cue)
        phase_vi = _strip_vietnamese_diacritics(phase_vi)
    ellipsis = "…" if supports_vietnamese else "..."
    suffix = f" ({phase_vi}) · khung {frame} · {timestamp(frame, fps)}"
    prefix = f"{scene_id} · "
    full = f"{prefix}{cue}{suffix}"
    if font.getlength(full) <= max_width:
        return full
    trimmed = cue
    while len(trimmed) > 1 and font.getlength(f"{prefix}{trimmed}{ellipsis}{suffix}") > max_width:
        trimmed = trimmed[:-1]
    return f"{prefix}{trimmed}{ellipsis}{suffix}"


def tile_frames(
    samples: list[FrameSample],
    images: list[Path],
    output: Path,
    data: RenderInput,
) -> list[dict]:
    """4 by 2 sheets, 360px wide cells with the target's original aspect ratio."""
    cells: list[_SheetCell] = []
    for sample, path in zip(samples, images, strict=True):
        label = (
            f"{sample.scene_id} [{sample.tag}] {timestamp(sample.frame, data.fps)}"
            if sample.tag
            else f"{sample.scene_id}  {timestamp(sample.frame, data.fps)}"
        )
        entry: dict = {
            "scene_id": sample.scene_id,
            "frame": sample.frame,
            "time": sample.frame / data.fps,
        }
        if sample.tag:
            entry["tag"] = sample.tag
        cells.append(_SheetCell(image=path, label=label, entry=entry))
    return _tile_sheet_cells(
        cells,
        output,
        width=data.width,
        height=data.height,
        cols=4,
        rows=2,
        cell_width=360,
        font_size=18,
        trim_empty_rows=False,
        context="tile_frames",
    )


def tile_action_cue_sheets(
    rows: list[ActionCueRow],
    frame_images: Mapping[int, Path],
    output: Path,
    data: RenderInput,
) -> list[dict]:
    """Row-per-milestone contact sheets: 3 cells per row (before / at / after)."""
    rows_per_sheet = (
        ACTION_CUE_MAX_ROWS_PORTRAIT
        if data.height > data.width
        else ACTION_CUE_MAX_ROWS_LANDSCAPE
    )
    cell_width = 360
    font_size = 13
    font, supports_vietnamese = _load_action_cue_font(font_size)
    cells: list[_SheetCell] = []
    for row_idx, row in enumerate(rows):
        row_on_page = row_idx % rows_per_sheet
        for col_idx, ((phase_key, phase_vi), frame) in enumerate(
            zip(_ACTION_CUE_PHASES, row.frames, strict=True)
        ):
            label = _format_action_cue_label(
                row.scene_id,
                row.cue,
                phase_vi,
                frame,
                data.fps,
                font,
                cell_width - 16,
                supports_vietnamese=supports_vietnamese,
            )
            cells.append(
                _SheetCell(
                    image=frame_images[frame],
                    label=label,
                    entry={
                        "scene_id": row.scene_id,
                        "scene": row.scene_id,
                        "cue": row.cue,
                        "phase": phase_key,
                        "cue_frame": row.at_frame,
                        "frame": frame,
                        "time": frame / data.fps,
                        "row": row_on_page,
                        "col": col_idx,
                    },
                )
            )
    return _tile_sheet_cells(
        cells,
        output,
        width=data.width,
        height=data.height,
        cols=ACTION_CUE_COLS,
        rows=rows_per_sheet,
        cell_width=cell_width,
        font_size=font_size,
        font=font,
        trim_empty_rows=True,
        context="tile_action_cue_sheets",
    )


def target_paths(renders: Path, clip: str | None) -> tuple[Path, Path, Path]:
    if clip is not None and not re.fullmatch(r"CL\d{2}", clip):
        raise ValueError("--clip must be CLxx, for example CL01")
    input_path = renders / (
        f"clips/{clip}.render-input.json" if clip else "render-input.json"
    )
    video = renders / (f"clips/{clip}.mp4" if clip else "video.mp4")
    output = renders / "review-frames" / (clip or "long")
    return input_path, video, output


def _draft_source(data: RenderInput, input_path: Path, renders: Path) -> dict:
    media = {data.audio_file}
    for scene in data.scenes:
        media.update(asset.path for asset in scene.visual_assets)
        if scene.evidence_highlight is not None:
            media.add(scene.evidence_highlight.image)
    if data.youtube_cta is not None:
        media.add(data.youtube_cta.mascot_path)
    hashes = {}
    for relative in sorted(media):
        path = renders / relative
        if not path.resolve().is_relative_to(renders.resolve()):
            raise ValueError(
                "Render media must stay within the render public directory"
            )
        hashes[relative] = sha256_file(path) if path.is_file() else None
    return {
        "input": sha256_file(input_path),
        "media": hashes,
        "renderer": renderer_identity(),
    }


def _extract_selected_frames(
    video: Path,
    selected_frames: list[int],
    temp_dir: Path,
    *,
    runner: RemotionRunner,
) -> dict[int, Path]:
    """Extract frames via FFmpeg select in bounded batches (<=50 terms) to avoid OOM."""
    frame_images: dict[int, Path] = {}
    for batch_index, offset in enumerate(range(0, len(selected_frames), FFMPEG_SELECT_BATCH_SIZE)):
        batch = selected_frames[offset : offset + FFMPEG_SELECT_BATCH_SIZE]
        selection = temp_dir / f"select-{batch_index:03d}.txt"
        terms = [f"eq(n\\,{frame})" for frame in batch]
        selection.write_text("select=" + "+".join(terms), encoding="ascii")
        pattern = temp_dir / f"batch-{batch_index:03d}-%05d.png"
        argv = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(video.resolve()),
            "-filter_script:v",
            str(selection.resolve()),
            "-fps_mode",
            "vfr",
            "-frames:v",
            str(len(batch)),
            "-start_number",
            "0",
            str(pattern.resolve()),
        ]
        if runner(argv) != 0:
            raise RuntimeError("FFmpeg batch frame extraction failed")
        for index, frame in enumerate(batch):
            image = temp_dir / f"batch-{batch_index:03d}-{index:05d}.png"
            if not image.is_file():
                raise RuntimeError(f"FFmpeg extraction failed at frame {frame}")
            frame_images[frame] = image
    return frame_images


def review_frames(
    project_dir: Path,
    *,
    runner: RemotionRunner,
    clip: str | None = None,
    start: float | None = None,
    end: float | None = None,
    every: float | None = None,
    repo: Path | None = None,
) -> Path:
    layout = resolve_project_layout(project_dir)
    if layout.schema_version != "2.0":
        raise ValueError("review frames requires a schema 2.0 active revision")
    renders = layout.artifact_root / "renders"
    input_path, video, output = target_paths(renders, clip)
    data = RenderInput.model_validate_json(input_path.read_text(encoding="utf-8"))
    samples = sample_frames(data, start=start, end=end, every=every)
    if not samples:
        raise ValueError("No scene samples in the requested range; use --every")
    focus_samples = sample_hook_and_transition_frames(data, start=start, end=end)
    keyframe_samples = sample_keyframes(data)
    action_cue_rows = sample_action_cue_rows(data, start=start, end=end)
    output.mkdir(parents=True, exist_ok=True)
    # Invalidate the old QA index before doing work, including on failed retries.
    (output / "index.json").unlink(missing_ok=True)
    (output / "mechanism/index.json").unlink(missing_ok=True)
    (output / "hook-transitions/index.json").unlink(missing_ok=True)
    (output / "action-cues/index.json").unlink(missing_ok=True)
    (output / "unapproved-components.md").unlink(missing_ok=True)
    (output / "mechanism/unapproved-components.md").unlink(missing_ok=True)
    (output / "hook-transitions/unapproved-components.md").unlink(missing_ok=True)
    (output / "action-cues/unapproved-components.md").unlink(missing_ok=True)
    input_hash = sha256_file(input_path)
    if not video.is_file():
        video = output / "draft.mp4"
        source = _draft_source(data, input_path, renders)
        source_path = output / "draft-source.json"
        try:
            previous = json.loads(source_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if not video.is_file() or previous != source:
            source_path.unlink(missing_ok=True)
            video.unlink(missing_ok=True)
            argv = build_render_argv(input_path, video, renders)
            argv.append("--scale=0.5")
            if runner(argv) != 0 or not video.is_file():
                raise RuntimeError("Remotion draft render failed")
            if source != _draft_source(data, input_path, renders):
                raise RuntimeError("Render source changed during draft render; retry")
            source_path.write_text(json.dumps(source), encoding="utf-8")
    video_hash = sha256_file(video)
    with TemporaryDirectory(prefix=".frames-", dir=output) as temp:
        # Decode in batches of <=50 select terms to prevent FFmpeg av_expr_parse OOM.
        selected_frames = sorted(
            {sample.frame for sample in samples}
            | {sample.frame for sample in focus_samples}
            | {sample.frame for sample in keyframe_samples}
            | {frame for row in action_cue_rows for frame in row.frames}
        )
        frame_images = _extract_selected_frames(
            video, selected_frames, Path(temp), runner=runner
        )
        images = [frame_images[sample.frame] for sample in samples]
        entries = tile_frames(samples, images, output, data)
        mechanism_ids = {s.id for s in data.scenes if s.visual in MECHANISM_VISUALS}
        selected = [
            (s, p)
            for s, p in zip(samples, images, strict=True)
            if s.scene_id in mechanism_ids
        ]
        mechanism_entries = tile_frames(
            [s for s, _ in selected],
            [p for _, p in selected],
            output / "mechanism",
            data,
        )
        focus_images = [frame_images[sample.frame] for sample in focus_samples]
        focus_entries = tile_frames(
            focus_samples,
            focus_images,
            output / "hook-transitions",
            data,
        )
        action_cue_entries = tile_action_cue_sheets(
            action_cue_rows,
            frame_images,
            output / "action-cues",
            data,
        )
        keyframe_entries = _write_keyframes_720p(
            keyframe_samples,
            frame_images,
            output,
            data.fps,
        )
    clip_sheet_entries = (
        _build_clip_sheets(renders, output, runner=runner)
        if clip is None
        else []
    )
    if input_hash != sha256_file(input_path) or video_hash != sha256_file(video):
        raise RuntimeError("Render input or video changed during frame review; retry")
    resolved_repo = _resolve_repo_root(project_dir, repo)
    unapproved = unapproved_anatomy_components(data, repo=resolved_repo)
    unapproved_section = render_unapproved_components_section(unapproved)
    metadata = {
        "render_input_sha256": input_hash,
        "video_sha256": video_hash,
        "video": video.relative_to(renders).as_posix(),
        "hook_transitions_index": "hook-transitions/index.json",
        "hook_transition_sheets": list(dict.fromkeys(item["sheet"] for item in focus_entries)),
        "keyframes_720p": keyframe_entries,
        "clip_sheets": clip_sheet_entries,
        "unapproved_components_heading": (
            UNAPPROVED_COMPONENTS_HEADING if unapproved else None
        ),
        "unapproved_components": unapproved,
        "unapproved_components_section": unapproved_section,
    }
    for directory, items in (
        (output, entries),
        (output / "mechanism", mechanism_entries),
        (output / "hook-transitions", focus_entries),
        (output / "action-cues", action_cue_entries),
    ):
        (directory / "index.json").write_text(
            json.dumps({**metadata, "frames": items}, ensure_ascii=False, indent=2)
            + "\n",
            encoding="utf-8",
        )
        if unapproved_section:
            (directory / "unapproved-components.md").write_text(
                unapproved_section + "\n",
                encoding="utf-8",
            )
    return output


def _verified_review_sheets(revision_root: Path, subdir: str) -> list[Path]:
    """Only current, local QA sheets may be attached; missing/stale QA never blocks a gate."""
    renders = revision_root / "renders"
    rev_resolved = revision_root.resolve()
    sheets: list[Path] = []
    for index in sorted((renders / "review-frames").glob(f"*/{subdir}/index.json")):
        target = index.parent.parent.name
        try:
            input_path, video, output = target_paths(
                renders, None if target == "long" else target
            )
            metadata = json.loads(index.read_text(encoding="utf-8"))
            if not video.is_file():
                video = output / "draft.mp4"
            if not input_path.is_file() or not video.is_file():
                continue
            if (
                metadata["render_input_sha256"] != sha256_file(input_path)
                or metadata["video_sha256"] != sha256_file(video)
            ):
                continue
            for name in dict.fromkeys(item["sheet"] for item in metadata["frames"]):
                if isinstance(name, str) and re.fullmatch(r"sheet-\d{2,}\.png", name):
                    path = index.parent / name
                    if path.is_file() and path.resolve().is_relative_to(rev_resolved):
                        sheets.append(path)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sheets


def mechanism_sheets(revision_root: Path) -> list[Path]:
    """Only current, local QA sheets may be attached; missing/stale QA never blocks a gate."""
    return _verified_review_sheets(revision_root, "mechanism")


def action_cue_sheets(revision_root: Path) -> list[Path]:
    """Only current, local action-cue QA sheets may be attached; missing/stale QA never blocks a gate."""
    return _verified_review_sheets(revision_root, "action-cues")
