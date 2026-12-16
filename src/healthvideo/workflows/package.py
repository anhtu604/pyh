"""Assemble a reviewed video's upload payload and audit manifest.

Packaging is the last step before a human uploads the video by hand: it copies
the approved MP4 next to the caption, the full source list and an audit
manifest. It never calls a publishing API; v2 advances to ``packaged`` only
after the payload directory is atomically promoted.
"""

import hashlib
import json
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, TypeVar

from pydantic import BaseModel

from healthvideo.domain.clip_plan import ClipSpec, series_render_plan
from healthvideo.domain.evidence import EvidenceClaim, SourceRecord
from healthvideo.domain.gate_review import GateApprovalRecord, GateKind
from healthvideo.domain.posts import (
    CLAIM_REF,
    PostSet,
    packaging_warnings,
    validate_style_a_thumbnail,
)
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
from healthvideo.domain.script import Script
from healthvideo.domain.state_graph import TransitionContext, transition_v2
from healthvideo.domain.storyboard import Storyboard
from healthvideo.render.input import RenderInput
from healthvideo.render.run import (
    OUTPUT_NAME,
    PRODUCTION_ARTIFACT,
    RENDER_INPUT_NAME,
)
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    replace_directory_atomic,
    sha256_file,
    write_text_atomic,
    write_yaml_atomic,
)
from healthvideo.storage.project_layout import ProjectLayout, resolve_project_layout
from healthvideo.workflows.citations import resolve_citations
from healthvideo.workflows.create_project_v2 import revision_distribution
from healthvideo.workflows.factory_standards import style_a_active
from healthvideo.workflows.gate_review import (
    POSTS_ARTIFACT,
    require_current_approval,
)
from healthvideo.workflows.subtitles import SUBTITLES_NAME, render_subtitles

LedgerEntry = TypeVar("LedgerEntry", bound=BaseModel)

PUBLISH_DIRECTORY = "publish"
CAPTION_NAME = "caption.txt"
SOURCES_NAME = "sources.md"
POSTS_YAML_NAME = "posts.yaml"
POSTS_MD_NAME = "posts.md"
PACKAGE_MANIFEST_NAME = "manifest.json"
SERIES_PACKAGE_NAME = "series.yaml"
PROJECT_MANIFEST_NAME = "project.yaml"
DISCLAIMER = (
    "Nội dung chỉ mang tính thông tin chung, không thay thế khám, chẩn đoán "
    "hoặc điều trị y khoa. Hãy trao đổi với bác sĩ của bạn trước khi thay đổi "
    "chế độ ăn hoặc thuốc."
)


def package_project(project_dir: Path) -> Path:
    """Publish `publish/` for a project whose video approval is still current.

    Returns the published directory. Refuses a project that has not passed the
    video gate, and refuses an approval that is missing or stale, so no package
    leaves the machine without an auditable doctor approval behind it.
    """
    layout = resolve_project_layout(project_dir)
    return _package_v2(layout)


def _package_v2(layout: ProjectLayout) -> Path:
    from healthvideo.workflows.external_revision import is_external

    if is_external(layout.artifact_root):
        return _package_external(layout)
    project = layout.manifest
    assert isinstance(project, ProjectManifestV2)
    if project.state is not WorkflowState.VIDEO_APPROVED:
        raise ValueError(
            "Packaging requires v2 project state video_approved, "
            f"not {project.state.value}"
        )

    medical_approval = _ensure_v2_gate_approval(
        layout.artifact_root, GateKind.MEDICAL
    )
    video_approval = _ensure_v2_gate_approval(
        layout.artifact_root, GateKind.VIDEO
    )
    ledger, script, _storyboard = _approved_v2_medical_snapshots(
        layout.artifact_root, medical_approval
    )

    posts_path = layout.artifact_root / POSTS_ARTIFACT
    if not posts_path.is_file():
        raise FileNotFoundError(f"Approved posts are missing: {posts_path}")
    posts_data = read_yaml(posts_path)
    _require_approved_hash(
        video_approval,
        POSTS_ARTIFACT,
        canonical_json_hash(posts_data),
    )
    posts = PostSet.model_validate(posts_data)
    if posts.thumbnail is not None and style_a_active(layout.artifact_root):
        thumb_errors = validate_style_a_thumbnail(posts.thumbnail)
        if thumb_errors:
            raise ValueError(
                "Thumbnail không đạt chuẩn phong cách A: " + "; ".join(thumb_errors)
            )

    renders_dir = layout.artifact_root / "renders"
    video = renders_dir / OUTPUT_NAME
    render_input_path = renders_dir / RENDER_INPUT_NAME
    render_manifest_path = renders_dir / "render-manifest.json"
    if not video.is_file():
        raise FileNotFoundError(f"Approved video is missing: {video}")
    if not render_input_path.is_file():
        raise FileNotFoundError(
            f"Approved render input is missing: {render_input_path}"
        )
    render_manifest = json.loads(
        render_manifest_path.read_text(encoding="utf-8")
    )
    distribution = revision_distribution(layout.artifact_root)
    series = series_render_plan(render_manifest)
    if bool(series) != (distribution == SERIES_DISTRIBUTION):
        raise ValueError("Kế hoạch bản dựng không khớp dạng phân phối đã duyệt")
    if distribution == TIKTOK_FULL_DISTRIBUTION and (
        render_manifest.get("format_profile") != "vertical_full" or render_manifest.get("clips")
    ):
        raise ValueError("Bản dựng TikTok dọc trọn bộ phải có format_profile=vertical_full và không có clip cắt")
    if series:
        _require_approved_hash(
            video_approval, "renders/render-manifest.json", canonical_json_hash(render_manifest),
        )
    render_input_data = json.loads(
        render_input_path.read_text(encoding="utf-8")
    )
    approved_render_input_hash = render_manifest.get("render_input_sha256")
    if approved_render_input_hash != canonical_json_hash(render_input_data):
        raise ValueError(
            "render input does not match the approved video render manifest"
        )
    render_input = RenderInput.model_validate(render_input_data)
    if distribution == TIKTOK_FULL_DISTRIBUTION and render_input.format_profile != "vertical_full":
        raise ValueError("Bản dựng TikTok dọc trọn bộ phải có render-input format_profile=vertical_full")
    citations = _citations(script, ledger, render_input)
    subtitles = None
    if render_input.format_profile == 'youtube_long':
        timing_path = renders_dir / 'scene-timing.json'
        # The current video approval binds render-manifest.json, including this hash.
        timing_bytes = timing_path.read_bytes()
        if hashlib.sha256(timing_bytes).hexdigest() != render_manifest.get('scene_timing_sha256'):
            raise ValueError('subtitle timing does not match the approved render manifest')
        subtitles = render_subtitles(script, render_input, json.loads(timing_bytes))

    publish_dir = layout.artifact_root / PUBLISH_DIRECTORY
    staging_dir = Path(
        mkdtemp(
            prefix=f".{project.slug}.package-", dir=layout.artifact_root
        )
    )
    try:
        shutil.copy2(video, staging_dir / OUTPUT_NAME)
        shutil.copy2(render_input_path, staging_dir / RENDER_INPUT_NAME)
        shutil.copy2(posts_path, staging_dir / POSTS_YAML_NAME)
        standards_snapshot = layout.artifact_root / 'workflow/standards.yaml'
        if standards_snapshot.is_file():
            target = staging_dir / 'workflow/standards.yaml'
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(standards_snapshot, target)
            _require_approved_hash(video_approval, 'workflow/standards.yaml',
                                   canonical_json_hash(read_yaml(target)), staged=True)
        if render_manifest.get('sfx'):
            for name in ('sfx.json', 'license-ledger.yaml'):
                target = staging_dir / 'audio' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(renders_dir / name, target)
                _require_approved_hash(video_approval, f'renders/{name}',
                                       canonical_json_hash(json.loads(target.read_text(encoding='utf-8'))
                                                           if target.suffix == '.json' else read_yaml(target)), staged=True)
        if posts.thumbnail is not None:
            for name in ("thumbnail.png", "thumbnail-background.png", "license-ledger.yaml"):
                target = staging_dir / name
                shutil.copy2(layout.artifact_root / "posts" / name, target)
                digest = (canonical_json_hash(read_yaml(target))
                          if target.suffix == ".yaml" else sha256_file(target))
                _require_approved_hash(video_approval, f"posts/{name}", digest, staged=True)
        _validate_staged_v2_video_artifacts(
            staging_dir, video_approval, approved_render_input_hash
        )
        write_text_atomic(staging_dir / CAPTION_NAME, _caption(script, citations))
        write_text_atomic(staging_dir / SOURCES_NAME, _sources(script, citations))
        write_text_atomic(staging_dir / POSTS_MD_NAME, _posts_markdown(posts))
        if subtitles is not None:
            write_text_atomic(staging_dir / SUBTITLES_NAME, subtitles)
        parts = {clip.id: clip for clip in series.clips} if series else {}
        if series:
            write_yaml_atomic(staging_dir / SERIES_PACKAGE_NAME, {
                "distribution": series.distribution,
                "parts": [
                    {
                        "clip_id": clip.id,
                        "series_index": clip.series_index,
                        "series_total": clip.series_total,
                        "asset": render_manifest["clips"][clip.id],
                        **series_part_copy(posts, clip),
                    }
                    for clip in series.clips
                ],
            })
        for clip_id, relative in render_manifest.get("clips", {}).items():
            # Gate 2 freshness above binds these final MP4 bytes.
            clip_dir = staging_dir / "clips"
            clip_dir.mkdir(exist_ok=True)
            shutil.copy2(renders_dir / relative, clip_dir / f"{clip_id}.mp4")
            if sha256_file(clip_dir / f"{clip_id}.mp4") != video_approval.artifact_hashes.get(
                f"renders/{relative}"
            ):
                raise ValueError("packaged clip does not match current video approval")
            part_copy = series_part_copy(posts, parts[clip_id]) if clip_id in parts else None
            write_text_atomic(
                clip_dir / f"{clip_id}.caption.txt",
                f"{part_copy['title']}\n\n{part_copy['caption']}\n" if part_copy
                else _caption(script, citations) + "\n<YOUTUBE_URL>\n",
            )
        write_text_atomic(
            staging_dir / PACKAGE_MANIFEST_NAME,
            _manifest_json(
                project=project,
                script=script,
                posts=posts,
                medical_approval=medical_approval,
                video_approval=video_approval,
                staging_dir=staging_dir,
                citations=citations,
                distribution=distribution,
            ),
        )
        replace_directory_atomic(staging_dir, publish_dir)
        package_manifest = json.loads(
            (publish_dir / PACKAGE_MANIFEST_NAME).read_text(encoding="utf-8")
        )
        context = TransitionContext(
            active_revision=project.active_revision,
            current_input_hash=canonical_json_hash(package_manifest),
            validated_artifacts=frozenset({"publish/manifest.json"}),
        )
        changed = transition_v2(project, WorkflowState.PACKAGED, context)
        write_yaml_atomic(
            layout.project_dir / PROJECT_MANIFEST_NAME,
            changed.model_dump(mode="json"),
        )
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    return publish_dir


def _package_external(layout: ProjectLayout) -> Path:
    """Package imported media using the same approval freshness and publisher bindings."""
    from healthvideo.workflows.external_revision import validate_render

    project = layout.manifest
    revision = layout.artifact_root
    if project.state is not WorkflowState.VIDEO_APPROVED:
        raise ValueError('Packaging requires v2 project state video_approved')
    medical = _ensure_v2_gate_approval(revision, GateKind.MEDICAL)
    video = _ensure_v2_gate_approval(revision, GateKind.VIDEO)
    validate_render(revision)
    posts = PostSet.model_validate(read_yaml(revision / POSTS_ARTIFACT))
    render = json.loads((revision / 'renders/render-manifest.json').read_text(encoding='utf-8'))
    staging = Path(mkdtemp(prefix='.external-package-', dir=revision))
    publish = revision / PUBLISH_DIRECTORY
    try:
        shutil.copy2(revision / 'renders/video.mp4', staging / OUTPUT_NAME)
        _require_approved_hash(video, 'renders/video.mp4', sha256_file(staging / OUTPUT_NAME), staged=True)
        for clip_id, relative in render['clips'].items():
            target = staging / 'clips' / f'{clip_id}.mp4'
            target.parent.mkdir(exist_ok=True)
            shutil.copy2(revision / 'renders' / relative, target)
            _require_approved_hash(video, f'renders/{relative}', sha256_file(target), staged=True)
        shutil.copy2(revision / POSTS_ARTIFACT, staging / POSTS_YAML_NAME)
        _require_approved_hash(video, POSTS_ARTIFACT, canonical_json_hash(read_yaml(staging / POSTS_YAML_NAME)), staged=True)
        thumbnail = revision / 'posts/thumbnail.png'
        if thumbnail.is_file():
            shutil.copy2(thumbnail, staging / 'thumbnail.png')
            _require_approved_hash(video, 'posts/thumbnail.png', sha256_file(staging / 'thumbnail.png'), staged=True)
        ledger = read_yaml(revision / 'evidence/ledger.yaml')
        script = Script.model_validate(read_yaml(revision / 'script/script.yaml'))
        write_text_atomic(staging / CAPTION_NAME, posts.youtube_description)
        write_text_atomic(staging / POSTS_MD_NAME, _posts_markdown(posts))
        write_text_atomic(staging / SOURCES_NAME, '\n\n'.join(
            r.title + '\n' + '\n'.join(_source_fields(r))
            for r in [SourceRecord.model_validate(item) for item in ledger['records']]))
        manifest = {
            'schema_version': '1.0', 'slug': project.slug, 'language': project.language,
            'title': script.title, 'production_mode': 'external', 'approval_stale': False,
            'production_input_hash': render['input_hash'],
            'approval_bindings': {'medical': _approval_binding(medical), 'video': _approval_binding(video)},
            'payload_sha256': {p.relative_to(staging).as_posix(): sha256_file(p)
                               for p in sorted(staging.rglob('*')) if p.is_file()},
            'packaging_warnings': packaging_warnings(posts),
        }
        write_text_atomic(staging / PACKAGE_MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        # Recheck approvals after copying so edits during packaging fail closed.
        _ensure_v2_gate_approval(revision, GateKind.MEDICAL)
        _ensure_v2_gate_approval(revision, GateKind.VIDEO)
        replace_directory_atomic(staging, publish)
        changed = transition_v2(project, WorkflowState.PACKAGED, TransitionContext(
            active_revision=project.active_revision, current_input_hash=canonical_json_hash(manifest),
            validated_artifacts=frozenset({'publish/manifest.json'})))
        write_yaml_atomic(layout.project_dir / PROJECT_MANIFEST_NAME, changed.model_dump(mode='json'))
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return publish


def _ensure_v2_gate_approval(
    revision_root: Path, kind: GateKind
) -> GateApprovalRecord:
    return require_current_approval(
        revision_root,
        kind,
        missing_error=f"Packaging requires a {kind.value} approval record for the active revision",
        kind_error=f"Packaging requires a {kind.value} approval record",
        stale_error=f"Packaging requires a current {kind.value} approval",
        missing_exc=FileNotFoundError,
    )


def _approved_v2_medical_snapshots(
    revision_root: Path, approval: GateApprovalRecord
) -> tuple[dict[str, Any], Script, Storyboard]:
    ledger = read_yaml(revision_root / "evidence" / "ledger.yaml")
    script_data = read_yaml(revision_root / "script" / "script.yaml")
    storyboard_data = read_yaml(
        revision_root / "storyboard" / "storyboard.yaml"
    )
    for name, data in (
        ("evidence/ledger.yaml", ledger),
        ("script/script.yaml", script_data),
        ("storyboard/storyboard.yaml", storyboard_data),
    ):
        _require_approved_hash(approval, name, canonical_json_hash(data))
    return (
        ledger,
        Script.model_validate(script_data),
        Storyboard.model_validate(storyboard_data),
    )


def _validate_staged_v2_video_artifacts(
    staging_dir: Path,
    approval: GateApprovalRecord,
    approved_render_input_hash: str,
) -> None:
    _require_approved_hash(
        approval,
        "renders/video.mp4",
        sha256_file(staging_dir / OUTPUT_NAME),
        staged=True,
    )
    _require_approved_hash(
        approval,
        POSTS_ARTIFACT,
        canonical_json_hash(read_yaml(staging_dir / POSTS_YAML_NAME)),
        staged=True,
    )
    staged_render_input = json.loads(
        (staging_dir / RENDER_INPUT_NAME).read_text(encoding="utf-8")
    )
    if canonical_json_hash(staged_render_input) != approved_render_input_hash:
        raise ValueError(
            "staged render_input does not match the approved video render manifest"
        )


def _require_approved_hash(
    approval: GateApprovalRecord,
    name: str,
    actual_hash: str,
    *,
    staged: bool = False,
) -> None:
    expected = approval.artifact_hashes.get(name)
    if expected != actual_hash:
        prefix = "staged " if staged else ""
        raise ValueError(
            f"{prefix}{name} does not match the approved {approval.kind.value} artifact"
        )


def _citations(
    script: Script, ledger: Mapping[str, Any], render_input: RenderInput
) -> dict[str, list[SourceRecord]]:
    """Resolve each on-screen marker to the evidence records standing behind it.

    Markers appear in the video as bare `[n]`, so every one of them must name at
    least one record here; a marker no record backs is refused rather than
    published as evidence.
    """
    if script.format_profile == "hook_outro_v1":
        return resolve_citations(
            script, ledger, render_input.scenes, strict_line_ids=True
        )
    records = {
        record.id: record
        for record in _validated(SourceRecord, ledger.get("records", []))
    }
    claims = {
        claim.id: claim for claim in _validated(EvidenceClaim, ledger.get("claims", []))
    }
    citations: dict[str, list[SourceRecord]] = {}
    for scene in render_input.scenes:
        marker = scene.source_marker
        if marker is None:
            continue
        matching_line = next(
            (
                line
                for line in script.lines
                if line.source_marker == marker and line.claim_id == scene.claim_id
            ),
            None,
        )
        if matching_line is None:
            raise ValueError(
                f"Render scene {scene.id} shows {marker} without a script claim/source "
                "mapping"
            )
        claim = claims.get(matching_line.claim_id or "")
        if claim is None:
            raise ValueError(
                f"Render scene {scene.id} shows {marker} through script line "
                f"{matching_line.id} and undefined claim {matching_line.claim_id!r}"
            )
        cited = [
            _record(records, record_id, matching_line.id) for record_id in claim.sources
        ]
        if not cited:
            raise ValueError(
                f"Render scene {scene.id} shows {marker} but claim {claim.id} "
                f"({claim.type}) lists no source"
            )
        existing = citations.get(marker)
        if existing is not None and [record.id for record in existing] != [
            record.id for record in cited
        ]:
            raise ValueError(
                f"Render scene {scene.id} reuses {marker} for a different source "
                "mapping"
            )
        citations[marker] = cited
    return citations


def _validated(model: type[LedgerEntry], items: Any) -> list[LedgerEntry]:
    if not isinstance(items, list):
        raise TypeError(f"Evidence ledger {model.__name__} section must be a list")
    return [model.model_validate(item) for item in items]


def _record(
    records: Mapping[str, SourceRecord], record_id: str, line_id: str
) -> SourceRecord:
    record = records.get(record_id)
    if record is None:
        raise ValueError(
            f"Script line {line_id} cites source {record_id}, "
            "which the evidence ledger does not define"
        )
    return record


def _caption(script: Script, citations: Mapping[str, list[SourceRecord]]) -> str:
    """Write the upload caption: a short hook, the disclaimer and the sources."""
    from healthvideo.domain.long_form import long_form_lines

    lines = long_form_lines(script)
    hook = lines[0].text if lines else script.title
    blocks = [script.title, hook, DISCLAIMER]
    if citations:
        sources = "\n".join(
            f"{marker} " + "; ".join(_short_citation(record) for record in records)
            for marker, records in citations.items()
        )
        blocks.append(f"Nguồn:\n{sources}")
    return "\n\n".join(blocks) + "\n"


def _short_citation(record: SourceRecord) -> str:
    parts = [record.title]
    if record.authors:
        parts.append(", ".join(record.authors))
    if record.year is not None:
        parts.append(str(record.year))
    if record.doi is not None:
        parts.append(f"DOI: {record.doi}")
    elif record.pmid is not None:
        parts.append(f"PMID: {record.pmid}")
    elif record.url is not None:
        parts.append(record.url)
    return ". ".join(parts)


def _sources(script: Script, citations: Mapping[str, list[SourceRecord]]) -> str:
    """Write the full source list the video only hints at with `[n]`."""
    lines = [f"# Nguồn tham khảo — {script.title}", ""]
    if not citations:
        lines.append("Video này không hiển thị dấu trích dẫn nào.")
        return "\n".join(lines) + "\n"
    for marker, records in citations.items():
        lines.append(f"## {marker}")
        lines.append("")
        for record in records:
            lines.append(f"### {record.id} — {record.title}")
            lines.append("")
            lines.extend(_source_fields(record))
            lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def _source_fields(record: SourceRecord) -> list[str]:
    fields: list[tuple[str, Any]] = [
        ("Tác giả", ", ".join(record.authors) if record.authors else None),
        ("Năm", record.year),
        ("Thiết kế nghiên cứu", record.study_design or None),
        ("Cỡ mẫu", record.sample_size),
        ("DOI", record.doi),
        ("PMID", record.pmid),
        ("URL", record.url),
    ]
    return [f"- {label}: {value}" for label, value in fields if value is not None]


def series_part_title(title: str, clip: ClipSpec) -> str:
    suffix = f" (Phần {clip.series_index}/{clip.series_total})"
    base = CLAIM_REF.sub("", title).strip()
    limit = 100 - len(suffix)
    if len(base) > limit:
        boundary = base.rfind(" ", 0, limit + 1)
        base = base[:boundary if boundary > 0 else limit].rstrip()
    return base + suffix


def series_part_copy(posts: PostSet, clip: ClipSpec, title_index: int = 0) -> dict[str, str]:
    """Tạo tiêu đề và chú thích dùng chung từ bài đăng đã duyệt."""
    title = series_part_title(posts.youtube_titles[title_index], clip)
    description = CLAIM_REF.sub("", posts.youtube_description).strip()
    # Giữ nguyên câu/đoạn hoàn chỉnh để phần rút gọn không cắt mất điều kiện của câu.
    paragraphs = re.split(r"\n\s*\n", description)
    caption = paragraphs[0].strip()
    cap = 2200 - len(title) - 2  # TikTok nhận tiêu đề và chú thích trong cùng trường.
    if len(caption) > cap:
        sentences = re.split(r"(?<=[.!?…])\s+", caption)
        caption = ""
        for sentence in sentences:
            candidate = f"{caption} {sentence}".strip()
            if len(candidate) > cap:
                break
            caption = candidate
    if not caption:
        caption = title.rsplit(" (Phần ", 1)[0]
    return {"title": title, "caption": caption}


def tiktok_full_copy(posts: PostSet, title_index: int = 0) -> dict[str, str]:
    """Tạo tiêu đề và chú thích TikTok trọn bộ từ bài đăng đã duyệt."""
    title = CLAIM_REF.sub("", posts.youtube_titles[title_index]).strip()
    description = CLAIM_REF.sub("", posts.youtube_description).strip()
    paragraphs = re.split(r"\n\s*\n", description)
    caption = paragraphs[0].strip()
    cap = 2200 - len(title) - 2
    if len(caption) > cap:
        sentences = re.split(r"(?<=[.!?…])\s+", caption)
        caption = ""
        for sentence in sentences:
            candidate = f"{caption} {sentence}".strip()
            if len(candidate) > cap:
                break
            caption = candidate
    if not caption:
        caption = title
    return {"title": title, "caption": caption}


def _posts_markdown(posts: PostSet) -> str:
    """Write a readable Markdown summary of the approved multi-channel posts."""
    lines: list[str] = [
        "# Bài đăng đa kênh",
        "",
        "## Tiêu đề YouTube",
        "",
        *(f"- {title}" for title in posts.youtube_titles),
        "",
        "## Mô tả YouTube",
        "",
        posts.youtube_description,
        "",
        "## Tag YouTube",
        "",
        ", ".join(posts.youtube_tags) if posts.youtube_tags else "(không có)",
        "",
    ]
    if posts.clip_captions:
        lines.extend(["## Caption clip", ""])
        for clip_id, captions in sorted(posts.clip_captions.items()):
            lines.extend(
                [
                    f"### {clip_id}",
                    "",
                    f"- **TikTok:** {captions.tiktok}",
                    f"- **Shorts:** {captions.shorts}",
                    f"- **Reels:** {captions.reels}",
                    "",
                ]
            )
    lines.extend(
        [
            "## Facebook",
            "",
            posts.facebook_post,
            "",
            "## YouTube Community",
            "",
            posts.youtube_community,
            "",
        ]
    )
    if posts.thumbnail is not None:
        lines.extend(["## Thumbnail", "", f"- **Headline:** {posts.thumbnail.headline}"])
        if posts.thumbnail.mascot_pose is not None:
            lines.append(f"- **Mascot pose:** {posts.thumbnail.mascot_pose.value}")
        if posts.thumbnail.mechanism_visual is not None:
            lines.append(f"- **Hình cơ chế:** {posts.thumbnail.mechanism_visual}")
        if posts.thumbnail.background_theme is not None:
            lines.append(f"- **Nền:** {posts.thumbnail.background_theme}")
        if posts.thumbnail.font_family is not None or posts.thumbnail.font_weight is not None:
            font = posts.thumbnail.font_family or "Be Vietnam Pro"
            weight = posts.thumbnail.font_weight or 800
            lines.append(f"- **Font:** {font} {weight}")
        lines.append("")
    # posts.yaml keeps [claim:…] for audit; the paste-ready copy must not show them.
    return re.sub(r"[ \t]*" + CLAIM_REF.pattern, "", "\n".join(lines))


def _manifest_json(
    *,
    project: ProjectManifestV2,
    script: Script,
    posts: PostSet | None = None,
    medical_approval: GateApprovalRecord,
    video_approval: GateApprovalRecord,
    staging_dir: Path,
    citations: Mapping[str, list[SourceRecord]],
    distribution: str | None = None,
) -> str:
    """Describe the package: what was approved, by whom, and the file hashes."""
    manifest = {
        "schema_version": "1.0",
        "slug": project.slug,
        "language": project.language,
        "title": script.title,
        **(
            {
                "distribution": TIKTOK_FULL_DISTRIBUTION,
                "format_profile": "vertical_full",
                "target_platform": "tiktok",
            }
            if distribution == TIKTOK_FULL_DISTRIBUTION
            else {}
        ),
        "production_input_hash": project.artifact_hashes[PRODUCTION_ARTIFACT],
        "approval_stale": False,
        "approval_bindings": {
            "medical": _approval_binding(medical_approval),
            "video": _approval_binding(video_approval),
        },
        "payload_sha256": {
            **({SERIES_PACKAGE_NAME: sha256_file(staging_dir / SERIES_PACKAGE_NAME)}
               if (staging_dir / SERIES_PACKAGE_NAME).is_file() else {}),
            **({SUBTITLES_NAME: sha256_file(staging_dir / SUBTITLES_NAME)}
               if (staging_dir / SUBTITLES_NAME).is_file() else {}),
            **({'workflow/standards.yaml': sha256_file(staging_dir / 'workflow/standards.yaml')}
               if (staging_dir / 'workflow/standards.yaml').is_file() else {}),
            **{path.relative_to(staging_dir).as_posix(): sha256_file(path)
               for path in sorted((staging_dir / 'audio').glob('*')) if path.is_file()},
            **{
                name: sha256_file(staging_dir / name)
                for name in ("thumbnail.png", "thumbnail-background.png", "license-ledger.yaml")
                if (staging_dir / name).is_file()
            },
            **{
                path.relative_to(staging_dir).as_posix(): sha256_file(path)
                for path in sorted((staging_dir / "clips").glob("*")) if path.is_file()
            },
            CAPTION_NAME: sha256_file(staging_dir / CAPTION_NAME),
            OUTPUT_NAME: sha256_file(staging_dir / OUTPUT_NAME),
            POSTS_MD_NAME: sha256_file(staging_dir / POSTS_MD_NAME),
            POSTS_YAML_NAME: sha256_file(staging_dir / POSTS_YAML_NAME),
            SOURCES_NAME: sha256_file(staging_dir / SOURCES_NAME),
            RENDER_INPUT_NAME: sha256_file(staging_dir / RENDER_INPUT_NAME),
        },
        "source_markers": {
            marker: [record.id for record in records]
            for marker, records in citations.items()
        },
        "packaging_warnings": packaging_warnings(posts) if posts is not None else [],
    }
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _approval_binding(
    approval: GateApprovalRecord,
) -> dict[str, Any]:
    """Make approval identity distinct from hashes of package payload bytes."""
    binding = {
        "approval_sha256": canonical_json_hash(approval.model_dump(mode="json")),
        "reviewer": approval.reviewer,
        "reviewed_at": approval.reviewed_at.isoformat(),
        "artifact_hashes": approval.artifact_hashes,
    }
    return binding
