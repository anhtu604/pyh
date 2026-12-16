import json
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from healthvideo.domain.asset_manifest import AssetKind, AssetManifest
from healthvideo.domain.clip_plan import CTA_FRAMES
from healthvideo.domain.format_profile import (
    FORMAT_SPECS,
    FormatProfile,
    is_vertical_format,
)
from healthvideo.domain.long_form import long_form_storyboard
from healthvideo.domain.quality_standards import (
    QualityProfile,
    R5Contract,
    R5Shot,
    ResolvedR5Shot,
)
from healthvideo.domain.storyboard import (
    Anatomy3DRenderProps,
    Scene,
    Storyboard,
    VisualAssetRef,
    VisualStyle,
)
from healthvideo.domain.visual_budget import VisualBudgetProfile
from healthvideo.process import prepare_subprocess_argv, run_bounded
from healthvideo.workflows.incidents import Incident, Klass, Target

FRAMES_PER_SECOND = 30
MIN_DURATION_FRAMES = 45 * FRAMES_PER_SECOND
MAX_DURATION_FRAMES = 180 * FRAMES_PER_SECOND
MAX_TRAILING_VISUAL_MS = 1500
MAX_SCENE_DRIFT_MS = 120
CREDIT_CARD_MISSING_ASSETS = "component.CreditCard.missing_assets"
ILLUSTRATION_DIR = "assets/illustrations/"


def is_illustration_shot(shot: R5Shot | ResolvedR5Shot) -> bool:
    return shot.kind != "mechanism" and shot.component in {"StoryShot", "TakeawayCard"}


def with_shot_illustrations(board: Storyboard, manifest: AssetManifest | None) -> Storyboard:
    """Project used FLUX records into the scene asset metadata consumed by Remotion."""
    if board.quality_profile != "r5_v1" or manifest is None:
        return board
    paths = {a.path for a in manifest.assets if a.kind is AssetKind.ILLUSTRATION}
    scenes = []
    for scene in board.scenes:
        refs = {ref.path: ref.role for ref in scene.visual_assets}
        additions = {}
        for shot in scene.shots or scene.resolved_shots:
            for path in shot.asset_paths:
                if path not in paths:
                    continue
                if not is_illustration_shot(shot) or refs.get(path, "whiteboard") != "whiteboard":
                    raise ValueError(f"Scene {scene.id} shot {shot.id}: FLUX illustration is only for a stage visual: {path}")
                if path not in refs:
                    additions[path] = VisualAssetRef(path=path, role="whiteboard")
        scenes.append(scene.model_copy(update={"visual_assets": (*scene.visual_assets, *additions.values())})
                      if additions else scene)
    return board.model_copy(update={"scenes": tuple(scenes)})


class R5RevisionAsset(BaseModel):
    """Verified, revision-local provenance, shared with the R5 renderer."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"\S")
    path: str
    title: str = Field(pattern=r"\S")
    author: str = Field(pattern=r"\S")
    repository: str = Field(pattern=r"\S")
    license: Literal["Public Domain", "CC0", "CC BY 3.0", "CC BY 4.0"]
    license_url: str | None
    source_page: str = Field(pattern=r"^https://\S+$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def safe_provenance(self) -> "R5RevisionAsset":
        _validate_relative_posix_path(self.path, "R5 asset")
        if self.license_url is not None and not re.fullmatch(r"https://\S+", self.license_url):
            raise ValueError("R5 asset license_url requires HTTPS")
        if self.license.startswith("CC BY") and not self.license_url:
            raise ValueError("R5 attribution license requires license_url")
        return self


class YouTubeCTA(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(pattern=r"\S")
    mascot_path: str = "clips/cta/welcome.svg"
    logo_path: str = "clips/cta/logo.svg"
    duration_frames: Literal[90] = CTA_FRAMES

    @model_validator(mode="after")
    def validate_path(self) -> "YouTubeCTA":
        _validate_relative_posix_path(self.mascot_path, "YouTube CTA")
        _validate_relative_posix_path(self.logo_path, "YouTube CTA logo")
        return self


class IllustrationVariant(BaseModel):
    """3D.57 side images of one illustration, each bound to its bytes for render caching."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    hd: str | None = Field(default=None, exclude_if=lambda v: v is None)
    hd_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda v: v is None)
    cutout: str | None = Field(default=None, exclude_if=lambda v: v is None)
    cutout_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def paired_hashes(self) -> "IllustrationVariant":
        if (self.hd is None) != (self.hd_sha256 is None) or (self.cutout is None) != (self.cutout_sha256 is None):
            raise ValueError("Illustration variant paths require their sha256")
        if self.hd is None and self.cutout is None:
            raise ValueError("Illustration variant must name hd or cutout")
        return self


def variant_path(path: str, kind: Literal["hd", "cutout"]) -> str:
    """``assets/illustrations/x.png`` -> ``assets/illustrations/x.hd.png`` / ``x.cutout.png``."""
    return f"{path.removesuffix('.png')}.{kind}.png"


def _render_input_paths(scenes: Sequence[Scene]) -> set[str]:
    paths = set()
    for scene in scenes:
        paths.update(PurePosixPath(ref.path).as_posix() for ref in scene.visual_assets)
        for shot in (*scene.shots, *scene.resolved_shots):
            paths.update(PurePosixPath(path).as_posix() for path in shot.asset_paths)
    return paths


def with_illustration_variants(
    render_input: "RenderInput", variants: Mapping[str, Mapping[str, str]] | None,
) -> "RenderInput":
    """Attach the side images of illustrations this render input actually shows."""
    if not variants:
        return render_input
    used = _render_input_paths(render_input.scenes)
    selected = {path: entry for path, entry in sorted(variants.items()) if path in used}
    if not selected:
        return render_input
    # model_copy keeps the already validated scenes byte-for-byte; check the new field explicitly.
    updated = render_input.model_copy(update={"illustration_variants": {
        path: IllustrationVariant.model_validate(entry) for path, entry in selected.items()
    }})
    return updated.validate_illustration_variants()


class RenderInput(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        json_schema_extra={
            "x-invariants": {
                "m6_5_chart_ref": (
                    "m6_5_v1 chart scenes contain exactly one role=chart asset"
                ),
            }
        },
    )

    schema_version: str = "1.0"
    title: str
    quality_profile: QualityProfile | None = Field(default=None, exclude_if=lambda v: v is None)
    r5_contract: R5Contract | None = Field(default=None, exclude_if=lambda v: v is None)
    r5_assets: tuple[R5RevisionAsset, ...] = Field(default=(), exclude_if=lambda v: not v)
    # 3D.57: original illustration path -> sharpened/cut-out side images Remotion may show instead.
    illustration_variants: dict[str, IllustrationVariant] = Field(default_factory=dict, exclude_if=lambda v: not v)
    visual_style: VisualStyle | None = Field(default=None, exclude_if=lambda v: v is None)
    youtube_cta: YouTubeCTA | None = None
    audio_file: str
    scenes: tuple[Scene, ...] = Field(default_factory=tuple)
    visual_budget_profile: VisualBudgetProfile = "explain_first_v1"
    format_profile: FormatProfile = "vertical_clip"
    width: Literal[1080, 1920] = 1080
    height: Literal[1920, 1080] = 1920
    fps: Literal[30] = FRAMES_PER_SECOND

    @model_validator(mode="after")
    def validate_illustration_variants(self) -> "RenderInput":
        for path, variant in self.illustration_variants.items():
            _validate_relative_posix_path(path, "illustration variant")
            if not path.startswith(ILLUSTRATION_DIR) or not path.endswith(".png"):
                raise ValueError(f"Illustration variant key must be {ILLUSTRATION_DIR}<name>.png: {path}")
            for kind in ("hd", "cutout"):
                value = getattr(variant, kind)
                if value is not None and value != variant_path(path, kind):
                    raise ValueError(f"Illustration variant {kind} for {path} must be {variant_path(path, kind)}")
        return self

    @model_validator(mode="after")
    def validate_r5_activation(self) -> "RenderInput":
        if self.quality_profile is None and (
            self.r5_contract is not None or self.r5_assets or any(s.shots or s.resolved_shots for s in self.scenes)
        ):
            raise ValueError("R5 data requires quality_profile=r5_v1")
        if self.quality_profile == "r5_v1" and self.r5_contract is None:
            raise ValueError("quality_profile=r5_v1 requires r5_contract")
        if self.quality_profile == "r5_v1":
            by_path = {asset.path: asset for asset in self.r5_assets}
            if len(by_path) != len(self.r5_assets) or len({a.id for a in self.r5_assets}) != len(self.r5_assets):
                raise ValueError("R5 asset metadata requires unique id/path")
            for scene in self.scenes:
                if scene.visual == "anatomy_3d":
                    continue
                if not scene.resolved_shots:
                    raise ValueError(f"Scene {scene.id}: R5 requires resolved shots")
                stage_paths = {ref.path for ref in scene.visual_assets if ref.role == "whiteboard"
                               and ref.path.startswith(ILLUSTRATION_DIR) and ref.path.endswith(".png")}
                for shot in scene.resolved_shots:
                    for path in shot.asset_paths:
                        if path not in by_path and not (is_illustration_shot(shot) and path in stage_paths):
                            raise ValueError(f"Scene {scene.id} shot {shot.id} asset {path}: missing metadata")
        return self

    @model_validator(mode="after")
    def validate_m6_5_chart_refs(self) -> "RenderInput":
        from healthvideo.render.beats import visual_rhythm_qa
        from healthvideo.render.word_timing import entrance_timing_qa

        for scene in self.scenes:
            if scene.visual == "anatomy_3d":
                if not isinstance(scene.anatomy3d, Anatomy3DRenderProps):
                    raise ValueError(f"Scene {scene.id}: render input requires anatomy3d clip metadata")
                _validate_relative_posix_path(scene.anatomy3d.clipSrc, scene.id)
                continue
            entrance_timing_qa(scene)
            if self.quality_profile is None:
                visual_rhythm_qa(scene)
        spec = FORMAT_SPECS[self.format_profile]
        if (self.width, self.height) != (spec.width, spec.height):
            raise ValueError(
                f"{self.format_profile} requires {spec.width}x{spec.height}"
            )
        if self.youtube_cta is not None:
            final_frame = max(
                (scene.start_frame + scene.duration_frames for scene in self.scenes), default=0
            ) + self.youtube_cta.duration_frames
            max_cta_frames = spec.max_frames
            if (
                not is_vertical_format(self.format_profile)
                or final_frame <= self.youtube_cta.duration_frames
                or final_frame > max_cta_frames
            ):
                raise ValueError(
                    f"YouTube CTA clip duration must be at most {max_cta_frames} frames "
                    "with non-empty clip content"
                )
        if self.visual_budget_profile != "m6_5_v1":
            return self
        for scene in self.scenes:
            if scene.visual == "chart" and sum(
                asset.role == "chart" for asset in scene.visual_assets
            ) != 1:
                raise ValueError(
                    f"Scene {scene.id}: M6.5 chart scene requires exactly one chart asset"
                )
        return self


def build_render_input(
    storyboard: Storyboard,
    audio_file: str,
    *,
    r5_assets: tuple[R5RevisionAsset, ...] | list[dict[str, Any]] = (),
    asset_manifest: AssetManifest | None = None,
) -> RenderInput:
    _validate_relative_posix_path(audio_file, "audio")
    storyboard = with_shot_illustrations(long_form_storyboard(storyboard), asset_manifest)

    expected_start = 0
    for scene in storyboard.scenes:
        if scene.start_frame != expected_start:
            if scene.start_frame < expected_start:
                raise ValueError(f"Scene {scene.id}: overlaps the previous scene")
            raise ValueError(f"Scene {scene.id}: must start at frame {expected_start}")
        if scene.evidence_highlight is not None:
            _validate_relative_posix_path(scene.evidence_highlight.image, scene.id)
        for asset in scene.visual_assets:
            _validate_relative_posix_path(asset.path, scene.id)
        expected_start += scene.duration_frames

    if not storyboard.scenes:
        raise ValueError("Scene <none>: storyboard must contain at least one scene")
    spec = FORMAT_SPECS[storyboard.format_profile]
    if (
        storyboard.format_profile in {"youtube_long", "vertical_full"}
        and not spec.min_frames <= expected_start <= spec.max_frames
    ):
        raise ValueError(
            f"Scene {storyboard.scenes[-1].id}: total duration must be between "
            f"{spec.min_frames} and {spec.max_frames} frames"
        )

    from healthvideo.render.beats import resolve_scene_beats

    return RenderInput(
        title=storyboard.title,
        quality_profile=storyboard.quality_profile,
        r5_contract=storyboard.r5_contract,
        r5_assets=r5_assets,
        visual_style=storyboard.visual_style,
        audio_file=audio_file,
        scenes=(storyboard.scenes if storyboard.quality_profile == "r5_v1"
                else tuple(resolve_scene_beats(scene) for scene in storyboard.scenes)),
        visual_budget_profile=storyboard.visual_budget_profile,
        format_profile=storyboard.format_profile,
        width=spec.width,
        height=spec.height,
    )


def audio_timing_qa(
    audio_duration_ms: int, final_frame: int, *,
    timing_record: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """Refuse narration beyond the last reviewed frame; report measured tail."""
    if audio_duration_ms < 0 or final_frame <= 0:
        raise ValueError("audio duration and final frame must be positive")
    if 30 * audio_duration_ms > 1000 * (final_frame + 1):
        raise ValueError("narration WAV exceeds reviewed storyboard timeline")
    composition_ms = (1000 * final_frame + 29) // 30
    trailing_ms = max(0, composition_ms - audio_duration_ms)
    drift_ms = 0
    if timing_record is not None:
        alignment = timing_record["audio_alignment"]
        if not alignment:
            raise ValueError("Scene audio alignment is required")
        speech_ends: list[int] = []
        for item in alignment:
            audio_start, video_start = item["audio_start_ms"], item["video_start_ms"]
            if any(type(value) is not int or value < 0 for value in (audio_start, video_start)):
                raise ValueError("Invalid scene audio alignment")
            drift_ms = max(drift_ms, abs(audio_start - video_start))
            speech_end = item["speech_end_ms"]
            if speech_end is not None:
                if type(speech_end) is not int or speech_end < video_start or speech_end > audio_duration_ms:
                    raise ValueError("Invalid scene speech end")
                speech_ends.append(speech_end)
        intentional_frames = timing_record.get("intentional_tail_frames", 0)
        if type(intentional_frames) is not int or not 0 <= intentional_frames <= final_frame:
            raise ValueError("Invalid intentional tail frames")
        trailing_ms = max(0, composition_ms - max(speech_ends, default=0)
                          - round(intentional_frames * 1000 / 30))
    if trailing_ms > MAX_TRAILING_VISUAL_MS:
        raise ValueError(f"trailing visual silence {trailing_ms} ms exceeds {MAX_TRAILING_VISUAL_MS} ms")
    if drift_ms > MAX_SCENE_DRIFT_MS:
        raise ValueError(f"scene audio drift {drift_ms} ms exceeds {MAX_SCENE_DRIFT_MS} ms")
    return {
        "audio_duration_ms": audio_duration_ms,
        "composition_duration_ms": composition_ms,
        "trailing_visual_ms": trailing_ms,
        "max_scene_drift_ms": drift_ms,
    }


def _validate_relative_posix_path(path: str, location: str) -> None:
    normalized = PurePosixPath(path)
    parts = normalized.parts
    if (
        not path
        or path in {".", "./"}
        or any(c.isspace() for c in path)
        or not parts
        or "\\" in path
        or normalized.is_absolute()
        or ".." in parts
        or ":" in parts[0]
    ):
        raise ValueError(f"Scene {location}: media path must be relative POSIX")


def validate_render_inputs(
    paths: Sequence[Path],
    *,
    revision: str = "",
    station: str = "storyboard_design",
    input_hash: str = "",
    project_root: Path | None = None,
) -> list[Incident]:
    """Validate render-input JSON files with the TypeScript Zod/component CLI."""
    if not paths:
        return []
    root = (project_root or Path(__file__).resolve().parents[3]).resolve()
    script = root / "video" / "scripts" / "validate-render-input.ts"
    if not script.is_file():
        return [
            Incident(
                revision=revision,
                station=station,
                code="io.missing_validator",
                target=Target(file="video/scripts/validate-render-input.ts"),
                input_hash=input_hash,
                klass="code_defect",
                message=f"TS validator script not found: {script}",
            )
        ]

    try:
        argv = prepare_subprocess_argv(
            ["node", "--experimental-strip-types", str(script), *(str(p) for p in paths)]
        )
    except OSError as error:
        return [
            Incident(
                revision=revision,
                station=station,
                code="io.validator_exec",
                target=Target(file="video/scripts/validate-render-input.ts"),
                input_hash=input_hash,
                klass="code_defect",
                message=str(error),
            )
        ]

    with tempfile.TemporaryDirectory(prefix="pyh-ts-validate-") as tmp_dir:
        tmp = Path(tmp_dir)
        stdout_path = tmp / "stdout.json"
        stderr_path = tmp / "stderr.log"
        try:
            with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
                completed = run_bounded(
                    argv,
                    timeout=60,
                    cwd=str(root),
                    stdout=out_f,
                    stderr=err_f,
                    check=False,
                )
        except subprocess.TimeoutExpired as error:
            return [
                Incident(
                    revision=revision,
                    station=station,
                    code="io.validator_timeout",
                    target=Target(file="video/scripts/validate-render-input.ts"),
                    input_hash=input_hash,
                    klass="code_defect",
                    message=f"TS validator timed out after {error.timeout}s",
                )
            ]
        except OSError as error:
            return [
                Incident(
                    revision=revision,
                    station=station,
                    code="io.validator_exec",
                    target=Target(file="video/scripts/validate-render-input.ts"),
                    input_hash=input_hash,
                    klass="code_defect",
                    message=str(error),
                )
            ]
        stdout_text = stdout_path.read_text(encoding="utf-8", errors="replace").strip()
        stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace").strip()

    try:
        payload = json.loads(stdout_text) if stdout_text else None
    except json.JSONDecodeError:
        payload = None

    def _validator_protocol_error(reason: str) -> list[Incident]:
        detail = stderr_text or stdout_text
        message = f"{reason}: {detail}" if detail else reason
        return [
            Incident(
                revision=revision,
                station=station,
                code="io.validator_error",
                target=Target(file="video/scripts/validate-render-input.ts"),
                input_hash=input_hash,
                klass="code_defect",
                message=message[:500],
            )
        ]

    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("ok"), bool)
        or not isinstance(payload.get("issues"), list)
        or not all(isinstance(raw_issue, dict) for raw_issue in payload["issues"])
    ):
        return _validator_protocol_error(
            f"TS validator returned invalid protocol payload (exit code {completed.returncode})"
        )

    ok: bool = payload["ok"]
    raw_issues: list[dict[str, Any]] = payload["issues"]

    if completed.returncode == 0:
        if ok and not raw_issues:
            return []
        return _validator_protocol_error(
            f"TS validator exit code 0 contradicted protocol payload "
            f"(ok={ok}, issues={len(raw_issues)})"
        )

    if completed.returncode not in (1, 2) or ok or not raw_issues:
        return _validator_protocol_error(
            f"TS validator exit code {completed.returncode} contradicted protocol payload "
            f"(ok={ok}, issues={len(raw_issues)})"
        )

    incidents: list[Incident] = []
    for raw_issue in raw_issues:
        code = str(raw_issue.get("code") or "zod.custom")
        is_io = completed.returncode == 2 or code.startswith("io.")
        klass: Klass = "code_defect" if is_io else "deterministic_data"
        message = str(raw_issue.get("message") or code)
        file = str(raw_issue["file"]) if raw_issue.get("file") else None
        scene = str(raw_issue["scene_id"]) if raw_issue.get("scene_id") else None
        shot = str(raw_issue["shot_id"]) if raw_issue.get("shot_id") else None
        if not is_io and code == CREDIT_CARD_MISSING_ASSETS:
            code = "needs_asset.credit_card"
            klass = "content_quality"
            file = "storyboard/storyboard.yaml"
            location = " / ".join(filter(None, (scene, shot)))
            message = f"{code} {location}: {message}"
        incidents.append(
            Incident(
                revision=revision,
                station=station,
                code=code,
                target=Target(
                    file=file,
                    scene=scene,
                    shot=shot,
                    clip=str(raw_issue["clip_id"]) if raw_issue.get("clip_id") else None,
                    field=str(raw_issue["path"]) if raw_issue.get("path") else None,
                ),
                input_hash=input_hash,
                klass=klass,
                message=message,
            )
        )
    return incidents
