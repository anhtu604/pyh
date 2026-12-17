import getpass
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any

import click
import typer
import yaml

from healthvideo import __version__
from healthvideo.approver_pin import PinError, pin_path, set_pin, verify_pin
from healthvideo.commands import operator
from healthvideo.discovery import reddit, trends, youtube
from healthvideo.discovery.cards import build_card, collect, write_discovered
from healthvideo.discovery.models import SourceFailure
from healthvideo.domain.evidence import (
    EvidenceClaim,
    EvidenceQuestion,
    SourceRecord,
    SourceSelection,
)
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import (
    DEFAULT_DISTRIBUTION,
    Distribution,
    QueueEntry,
    QueueError,
)
from healthvideo.domain.state_graph import SIDE_EXIT_RULES
from healthvideo.env import hide_child_consoles, load_dotenv
from healthvideo.evidence import elsevier
from healthvideo.evidence.clients import EuropePMCClient, PubMedClient
from healthvideo.process import prepare_subprocess_argv, resolve_pnpm_argv
from healthvideo.project_codes import project_codes
from healthvideo.qa.script import lint_project_script
from healthvideo.render.remotion import build_render_argv
from healthvideo.render.run import (
    PRODUCTION_ARTIFACT,
    RENDER_INPUT_NAME,
)
from healthvideo.storage.files import read_yaml
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.storage.queue import add_to_queue, load_queue
from healthvideo.storage.revisions import create_revision
from healthvideo.tts.base import TTSProvider
from healthvideo.tts.command import CommandTTS
from healthvideo.tts.normalize import NormalizedTTS
from healthvideo.tts.silent import SilentTTS
from healthvideo.workflows import doctor_questions, factory, factory_deps, rework
from healthvideo.workflows.doctor import (
    check_environment,
    has_mandatory_failure,
    run_command,
)
from healthvideo.workflows.evidence import (
    build_evidence_ledger,
    record_question,
    record_source_selections,
    search_literature,
)
from healthvideo.workflows.factory_deps import default_run_deps
from healthvideo.workflows.gate_review import (
    approve_gate,
    check_revision_posts,
    reject_gate,
    reopen_gate,
    resume_gate,
)
from healthvideo.workflows.hook_outro import author_hook_outro
from healthvideo.workflows.package import package_project
from healthvideo.workflows.produce import (
    ProduceResult,
    produce_project,
    produce_project_with_status,
    sync_presentation_before_produce,
)

_DEFAULT_PRODUCE_PROJECT = produce_project
from healthvideo.workflows.review_frames import review_frames as create_review_frames
from healthvideo.workflows.review_html import render_medical_packet, render_video_packet
from healthvideo.workflows.runner import next_step, run_queue
from healthvideo.workflows.screening import screen_candidates

CONFIRMATION = "APPROVE"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TTS_PYTHON = REPO_ROOT / "cache" / "tts-venv" / "Scripts" / "python.exe"
VIENEU_WRAPPER = REPO_ROOT / "tools" / "tts" / "vieneu_synth.py"


def build_vieneu_tts(*, python: Path, voice: str, precision: str) -> NormalizedTTS:
    """VieNeu v3 Turbo through the local wrapper, then FFmpeg loudnorm; no paths in identity."""
    voice_alias = re.sub(r"[^A-Za-z0-9._-]", "-", voice).strip("-").lower() or "voice"
    inner = CommandTTS(
        executable=str(python),
        arguments=(
            str(VIENEU_WRAPPER), "--input", "{input}", "--output", "{output}",
            "--backend", "onnx", "--voice", voice, "--precision", precision,
        ),
        model_id="vieneu-v3-turbo",
        voice_id=voice_alias,
        runtime_id=f"onnx-cpu-{precision}",
    )
    return NormalizedTTS(inner)


# Configure before Typer handles eager options such as --help, including when
# Python's UTF-8 mode is disabled on Windows. Captured streams may lack this API.
for _stream in (sys.stdout, sys.stderr):
    if callable(getattr(_stream, "reconfigure", None)):
        _stream.reconfigure(encoding="utf-8")

app = typer.Typer(no_args_is_help=True)
review_app = typer.Typer(no_args_is_help=True)
topic_app = typer.Typer(no_args_is_help=True)
project_app = typer.Typer(no_args_is_help=True, help="Thao tác chuyển đổi hoặc quản lý project.")
channel_app = typer.Typer(no_args_is_help=True, help="Chỉ số hiệu quả kênh & báo cáo phân tích.")
telegram_app = typer.Typer(no_args_is_help=True, help="Bot Telegram điều khiển Trưởng nhóm Điều phối.")
step_app = typer.Typer(no_args_is_help=True)
evidence_app = typer.Typer(no_args_is_help=True, help="Tra cứu Elsevier qua API chính thức.")
ticket_app = typer.Typer(no_args_is_help=True, help="Quản lý phiếu kỹ thuật của xưởng.")
incidents_app = typer.Typer(no_args_is_help=True, help="Quản lý sự cố đã ghi nhận trong xưởng.")
research_app = typer.Typer(no_args_is_help=True, help="Nghiên cứu và chấm điểm ưu tiên đề tài.")
quota_app = typer.Typer(no_args_is_help=True, help="Quản lý thời gian nghỉ do hết quota agent.")
analytics_app = typer.Typer(no_args_is_help=True, help="Phân tích đường giữ chân từ CSV YouTube Studio.")
app.add_typer(review_app, name="review")
app.add_typer(topic_app, name="topic")
app.add_typer(project_app, name="project")
app.add_typer(channel_app, name="channel")
app.add_typer(telegram_app, name="telegram")
app.add_typer(step_app, name="step", hidden=True)
app.add_typer(evidence_app, name="evidence")
app.add_typer(ticket_app, name="ticket")
app.add_typer(incidents_app, name="incidents")
app.add_typer(research_app, name="research")
app.add_typer(quota_app, name="quota")
app.add_typer(analytics_app, name="analytics")
step_app.command("new")(operator.new)
step_app.command("select")(operator.select)
step_app.command("draft")(operator.draft)
step_app.command("draft-script")(operator.draft_script)
step_app.command("storyboard")(operator.storyboard)
step_app.command("voice-prep")(operator.voice_prep)
step_app.command("shorts-plan")(operator.shorts_plan)
step_app.command("submit-medical")(operator.submit_medical)


def _echo_error(error: BaseException) -> None:
    typer.echo("\n".join([str(error), *getattr(error, "__notes__", [])]))


@step_app.command("lint")
def script_lint(project_dir: Annotated[Path, typer.Argument(help="Thư mục dự án")]) -> None:
    """Lint the active script; warnings do not cause a failing exit status."""
    try:
        issues = lint_project_script(project_dir)
    except (OSError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    for issue in issues:
        typer.echo(f"{issue.severity}: {issue.code} [{issue.line_id}] {issue.message}")
    if any(issue.severity == "error" for issue in issues):
        raise typer.Exit(code=1)


@step_app.command("posts-check")
def posts_check(project_dir: Annotated[Path, typer.Argument(help="Thư mục dự án")]) -> None:
    """Kiểm tra bài đăng đa kênh trong revisions/<rev>/posts/posts.yaml."""
    try:
        layout = resolve_project_layout(project_dir)
        errors = check_revision_posts(layout.artifact_root)
    except (OSError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    for err in errors:
        typer.echo(err)
    if errors:
        raise typer.Exit(code=1)


@step_app.command("outro-author")
def outro_author(
    project_dir: Annotated[Path, typer.Argument(help="Thư mục dự án v2")],
    duration_frames: Annotated[int, typer.Option("--duration-frames", help="Số frame của câu kết")],
) -> None:
    """Thêm câu kết PYH cố định trước cổng duyệt y khoa."""
    try:
        author_hook_outro(project_dir, duration_frames=duration_frames)
    except (OSError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo("Đã chuẩn bị câu kết để duyệt y khoa.")


@step_app.command("record-script-edit")
def record_script_edit(
    project: Annotated[Path, typer.Argument(help="Thư mục dự án (hoặc slug dưới projects/)")],
    lines: Annotated[
        str,
        typer.Option("--lines", help="Danh sách ID dòng đã sửa, cách nhau bằng dấu phẩy (vd: N17,N30)"),
    ],
    reason: Annotated[str, typer.Option("--reason", help="Lý do sửa kịch bản (một câu)")],
) -> None:
    """Ghi nhận sửa kịch bản trực tiếp trước cổng y khoa để lượt chấm lại chấp nhận đúng phạm vi."""
    from healthvideo.workflows.script_review import record_coordinator_edit

    target = project
    if (
        target.parent == Path(".")
        and not (target / "project.yaml").is_file()
        and (Path("projects") / target.name / "project.yaml").is_file()
    ):
        target = Path("projects") / target.name
    line_ids = [part.strip() for part in lines.split(",") if part.strip()]
    try:
        entry = record_coordinator_edit(target, line_ids, reason)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Đã ghi nhận sửa kịch bản ({len(entry['lines'])} dòng: {', '.join(entry['lines'])}; "
        f"base_round={entry['base_round']}; sha256={entry['script_sha256'][:12]})."
    )


@step_app.command("prepend-line")
def prepend_line(
    project: Annotated[Path, typer.Argument(help="Thư mục dự án (hoặc slug dưới projects/)")],
    file: Annotated[
        Path,
        typer.Option("--file", "--line", help="Tệp YAML chứa dòng mới cần chèn ở đầu kịch bản"),
    ],
    reason: Annotated[
        str,
        typer.Option("--reason", help="Lý do chèn dòng đầu (mặc định lấy từ tệp hoặc yêu cầu bác sĩ)"),
    ] = "",
) -> None:
    """Chèn 1 dòng trước dòng đầu, dời part S01…Sn → S02…Sn+1, dời clip-plan và làm mới hash."""
    from pydantic import ValidationError

    from healthvideo.workflows.prepend_line import prepend_script_line

    target = project
    if (
        target.parent == Path(".")
        and not (target / "project.yaml").is_file()
        and (Path("projects") / target.name / "project.yaml").is_file()
    ):
        target = Path("projects") / target.name
    try:
        result = prepend_script_line(target, line_file=file, reason=reason)
    except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Đã chèn dòng {result.new_line_id} trước {result.before_line_id} "
        f"(cảnh mới {result.new_scene_id}; dời {result.shifted_parts} part; "
        f"sha256={result.script_sha256[:12]})."
    )


ProjectDir = Annotated[Path, typer.Argument(help="Thư mục dự án")]
Reviewer = Annotated[str, typer.Option("--reviewer", help="Tên bác sĩ duyệt")]
Note = Annotated[str, typer.Option("--note", help="Ghi chú của người duyệt")]
SkipConfirmation = Annotated[
    bool, typer.Option("--yes", help=f"Bỏ qua xác nhận gõ {CONFIRMATION}")
]
REJECT_CONFIRMATION = "REJECT"
REOPEN_CONFIRMATION = "REOPEN"
Gate = Annotated[GateKind, typer.Option("--gate", help="medical hoặc video")]
Reason = Annotated[str, typer.Option("--reason", help="Lý do từ chối")]
ResumeTo = Annotated[
    str,
    typer.Option(
        "--resume-to",
        help="Trạng thái nối lại sau khi sửa ("
        + "; ".join(
            f"{gate}: " + "|".join(sorted(
                target.value for source, target in SIDE_EXIT_RULES if source is side
            ))
            for gate, side in (
                ("medical", WorkflowState.NEEDS_MEDICAL_REVISION),
                ("video", WorkflowState.NEEDS_PRODUCTION_REVISION),
            )
        )
        + ")",
    ),
]
ResumeTarget = Annotated[str, typer.Option("--to", help="Trạng thái muốn quay lại")]
ReasonClass = Annotated[
    str | None,
    typer.Option(
        "--reason-class",
        help='Bắt buộc là "semantic_issue" khi resume video về draft_ready',
    ),
]

_RENDER_PACKET = {
    GateKind.MEDICAL: render_medical_packet,
    GateKind.VIDEO: render_video_packet,
}


@app.callback()
def main() -> None:
    """Các lệnh healthvideo."""
    hide_child_consoles()
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8")
    dotenv_path = Path.cwd() / ".env"
    if dotenv_path.is_file():
        load_dotenv(dotenv_path)


@step_app.command()
def version() -> None:
    """In phiên bản healthvideo."""
    typer.echo(__version__)


@app.command()
def notify_test() -> None:
    """Gửi một tin Telegram thử; không in thông tin bí mật."""
    from healthvideo.workflows.factory import notify

    ok = notify('Kiểm tra thông báo', 'tin thử')
    typer.echo('Telegram: thành công' if ok else 'Telegram: thất bại hoặc chưa cấu hình')
    if not ok:
        raise typer.Exit(code=1)


@app.command()
def notify_setup() -> None:
    """Hướng dẫn cấu hình Telegram, tìm chat_id; không ghi .env."""
    from healthvideo.workflows.telegram import setup

    setup(echo=typer.echo)


@app.command()
def doctor() -> None:
    """Kiểm tra dependency của toolchain local."""
    results = check_environment(run_command)
    from healthvideo.anatomy3d.catalog import load_catalog, missing_asset_files
    from healthvideo.anatomy3d.run import blender_version, find_blender
    from healthvideo.render.openmontage import renderer_identity as openmontage_identity

    try:
        blender = find_blender()
        version = blender_version(blender) if blender else ""
        if version.split()[:2] == ["Blender", "5.3"] or version.startswith("Blender 5.3."):
            typer.echo(f"OK Blender 5.3 (optional): {version}")
        else:
            typer.echo(f"WARN Blender 5.3 (optional): {version or 'not found'}")
    except (OSError, subprocess.SubprocessError) as error:
        typer.echo(f"WARN Blender 5.3 (optional): {error}")

    try:
        catalog = load_catalog(REPO_ROOT / "profiles" / "anatomy3d.yaml")
        missing = missing_asset_files(REPO_ROOT / "cache" / "anatomy3d", catalog)
        if missing:
            typer.echo(
                f"WARN cache/anatomy3d (optional): {len(missing)} missing, including {missing[0]}. "
                "Run install/install.ps1."
            )
        else:
            typer.echo("OK cache/anatomy3d (optional): catalog assets present")
    except (OSError, ValueError, yaml.YAMLError) as error:
        typer.echo(f"WARN cache/anatomy3d (optional): {error}")

    try:
        identity = openmontage_identity()
        typer.echo(f"INFO OpenMontage (optional): {identity['commit']} / {identity['hyperframes_version']}")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        typer.echo(f"WARN OpenMontage (optional): {error}")
    for result in results:
        status = (
            "OK" if result.ok else "WARN" if result.required == "optional" else "FAIL"
        )
        typer.echo(
            f"{status} {result.name}: {result.detected} (requires {result.required})"
        )
        if not result.ok:
            typer.echo(f"  Remedy: {result.remedy}")
    if has_mandatory_failure(results):
        raise typer.Exit(code=1)


@app.command(hidden=True)
def openmontage_install() -> None:
    """Cài checkout OpenMontage ghim commit và HyperFrames tùy chọn."""
    from healthvideo.render.openmontage import install

    try:
        typer.echo(f"OpenMontage installed: {install()}")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error


def run_render_argv(argv: list[str]) -> int:
    """Run a render/concat argv without a shell; pnpm goes through its resolver."""
    if argv[1:3] == ['-m', 'healthvideo.render.openmontage']:
        from healthvideo.render.openmontage import run_render_argv as run_openmontage

        return run_openmontage(argv)
    resolved = (
        resolve_pnpm_argv(argv[1:]) if argv[0] == "pnpm" else prepare_subprocess_argv(argv)
    )
    return subprocess.run(resolved, check=False, shell=False).returncode


@app.command()
def preview(
    project_dir: Annotated[Path, typer.Argument(help="Thư mục dự án có render")],
    port: Annotated[int, typer.Option("--port", min=1, max=65535)] = 3000,
    print_only: Annotated[
        bool, typer.Option("--print-only", help="Chỉ in lệnh và URL, không mở Studio")
    ] = False,
) -> None:
    """Xem video trong Remotion Studio; không ghi thay đổi hoặc duyệt video."""
    try:
        layout = resolve_project_layout(project_dir.resolve())
        input_hash = layout.manifest.artifact_hashes.get(PRODUCTION_ARTIFACT)
        run_dir = (layout.artifact_root / "renders").resolve()
        if not run_dir.is_relative_to(layout.artifact_root.resolve()):
            raise ValueError("Production run phải nằm trong thư mục dự án")
        props = run_dir / RENDER_INPUT_NAME
        if not input_hash or not props.is_file():
            typer.echo(
                "Chưa có render hiện hành; xem preview sau khi chạy produce "
                "(produce yêu cầu duyệt y khoa)."
            )
            raise typer.Exit(code=1)
        render_input = json.loads(props.read_text(encoding="utf-8"))
        composition = (
            "LongForm (16:9)" if render_input.get("format_profile") == "youtube_long"
            else "VerticalFull (9:16)" if render_input.get("format_profile") == "vertical_full"
            else "VerticalClip (9:16)"
        )
        argv = resolve_pnpm_argv([
            "--dir", str(REPO_ROOT / "video"), "exec", "remotion", "studio", "src/index.ts",
            "--props", str(props), "--port", str(port),
            "--public-dir", str(run_dir), "--no-open",
        ])
        typer.echo(f"http://localhost:{port}")
        typer.echo(f"Composition: {composition}; HealthVideo dùng cùng props.")
        typer.echo("Studio chỉ để xem; thay đổi không lưu vào dự án và không duyệt video.")
        if print_only:
            typer.echo(subprocess.list2cmdline(argv))
            return
        result = subprocess.run(argv, check=False, shell=False)
    except KeyboardInterrupt:
        return
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    raise typer.Exit(code=result.returncode)


@app.command()
def produce(
    project_dir: Annotated[
        Path, typer.Argument(help="Thư mục dự án đã duyệt kịch bản")
    ],
    tts: Annotated[str, typer.Option("--tts", help="Nhà cung cấp TTS: silent | auto | vibi | vieneu")] = "silent",
    voice: Annotated[
        str | None, typer.Option("--voice", help="Preset voice VieNeu do bác sĩ chọn")
    ] = None,
    tts_python: Annotated[
        Path, typer.Option("--tts-python", help="Python của môi trường TTS riêng")
    ] = DEFAULT_TTS_PYTHON,
    precision: Annotated[str, typer.Option("--precision", help="fp32 | int8")] = "fp32",
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run", help="In lệnh render, không ghi artifact hoặc đổi state"
        ),
    ] = False,
    no_music: Annotated[bool, typer.Option("--no-music", help="Disable background music")] = False,
) -> None:
    """Tạo video từ script/storyboard đã duyệt y khoa."""
    if tts in {'auto', 'vibi'}:
        try:
            provider: TTSProvider = factory_deps.build_tts_provider(
                tts=tts, voice=voice, tts_python=tts_python, precision=precision,
            )
        except (OSError, ValueError) as error:
            typer.echo(str(error))
            raise typer.Exit(code=1) from error
    elif tts == "silent":
        provider = SilentTTS()
    elif tts == "vieneu":
        if not voice:
            typer.echo("--tts vieneu cần --voice <preset> do bác sĩ chọn")
            raise typer.Exit(code=1)
        try:
            provider = build_vieneu_tts(python=tts_python, voice=voice, precision=precision)
        except ValueError as error:
            typer.echo(str(error))
            raise typer.Exit(code=1) from error
    else:
        typer.echo(f"Unsupported TTS provider: {tts}")
        raise typer.Exit(code=1)

    try:
        if not dry_run:
            sync_outcome = sync_presentation_before_produce(project_dir)
            if sync_outcome.get("status") == "synced":
                changed = ", ".join(sync_outcome.get("changed_artifacts") or ())
                typer.echo(f"Synced presentation approval hashes: {changed}")
        if produce_project is not _DEFAULT_PRODUCE_PROJECT:
            out = produce_project(
                project_dir, provider, run_render_argv, dry_run=dry_run, music=not no_music,
            )
            result = ProduceResult(output=out, rendered=not dry_run, reason="dry_run" if dry_run else "rendered")
        else:
            result = produce_project_with_status(
                project_dir, provider, run_render_argv, dry_run=dry_run, music=not no_music,
            )
    except (FileNotFoundError, RuntimeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    output = result.output
    if dry_run:
        from healthvideo.render.openmontage import selected_renderer

        renderer = selected_renderer()
        if renderer.__name__.endswith('.openmontage'):
            typer.echo(subprocess.list2cmdline(renderer.build_render_argv(
                output.parent / "render-input.json", output, output.parent,
            )))
            return
        logical = build_render_argv(
            output.parent / "render-input.json", output, output.parent, stage_fonts=False
        )
        typer.echo(subprocess.list2cmdline(resolve_pnpm_argv(logical[1:])))
        return
    if result.archived_candidates is not None:
        typer.echo(f"Archived stale visual candidates: {result.archived_candidates}")
    if result.rendered:
        typer.echo(f"Rendered video: {output}")
    elif result.reason == "pending_visual_review":
        typer.echo(
            f"Skipped render (pending visual review): {output} — "
            "reviews/visual/candidates.yaml đang chờ duyệt hình cho đúng đầu vào hiện tại."
        )
    elif result.reason in {"cache_hit", "awaiting_video_review"}:
        typer.echo(
            f"Skipped render ({result.reason}): {output} — "
            "bản dựng hiện tại đã khớp đầu vào."
        )
    else:
        typer.echo(f"Skipped render ({result.reason}): {output}")


@app.command()
def package(
    project_dir: Annotated[Path, typer.Argument(help="Thư mục dự án đã duyệt video")],
) -> None:
    """Đóng gói video đã duyệt thành thư mục publish để đăng thủ công."""
    try:
        output = package_project(project_dir)
    except (FileNotFoundError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(f"Packaged: {output}")


@review_app.command("approve")
def review_approve(
    project_dir: ProjectDir,
    gate: Gate,
    reviewer: Reviewer,
    note: Note = "",
) -> None:
    """Duyệt cổng bằng PIN do bác sĩ gõ trực tiếp trong terminal."""
    approval_pin = _require_approval_pin()
    try:
        record = approve_gate(
            project_dir,
            gate,
            reviewer=reviewer,
            note=note,
            now=datetime.now().astimezone(),
            doctor_pin=approval_pin,
            pin_file=pin_path(),
        )
    except (FileNotFoundError, FileExistsError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(f"Đã duyệt {gate.value}: {record.reviewed_at.isoformat()}")


@review_app.command("reject")
def review_reject(
    project_dir: ProjectDir,
    gate: Gate,
    reviewer: Reviewer,
    reason: Reason,
    resume_to: ResumeTo,
    line_id: Annotated[list[str] | None, typer.Option("--line-id", help="Line ID in script.yaml")] = None,
    scene_id: Annotated[list[str] | None, typer.Option("--scene-id", help="Scene ID in storyboard.yaml")] = None,
    yes: SkipConfirmation = False,
) -> None:
    """Từ chối cổng y khoa hoặc video, ghi lý do và điểm nối lại."""
    if not yes:
        typed = typer.prompt(f"Gõ {REJECT_CONFIRMATION} để từ chối {gate.value}")
        if typed.strip() != REJECT_CONFIRMATION:
            typer.echo(f"Đã hủy: cần gõ {REJECT_CONFIRMATION} để xác nhận.")
            raise typer.Exit(code=1)
    try:
        resume_state = WorkflowState(resume_to)
        manifest = read_yaml(project_dir / "project.yaml")
        active_revision = str(manifest["active_revision"])
        revision_root = project_dir / "revisions" / active_revision
        validated = rework.validate_gate_feedback_locations(
            revision_root,
            gate=gate,
            reason=reason,
            line_ids=line_id,
            scene_ids=scene_id,
            require_location=True,
        )
        full_reason = rework.attach_locations_to_reason(
            reason, validated["line_ids"], validated["scene_ids"],
        )
    except (FileNotFoundError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    _require_approval_pin()
    try:
        reject_gate(
            project_dir,
            gate,
            reviewer=reviewer,
            reason=full_reason,
            resume_state=resume_state,
            now=datetime.now().astimezone(),
        )
    except (FileNotFoundError, FileExistsError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(f"Đã từ chối {gate.value}, nối lại tại {resume_state.value}")


@review_app.command("reopen")
def review_reopen(
    project_dir: ProjectDir,
    gate: Gate,
    reviewer: Reviewer,
    reason: Reason,
    changed: Annotated[list[str], typer.Option("--changed", help="Revision-relative POSIX path")],
    resume_to: Annotated[str, typer.Option("--resume-to", help="draft_ready|research_in_progress")],
    yes: SkipConfirmation = False,
) -> None:
    """Mở lại cổng y khoa khi artifact đã duyệt cần thay đổi."""
    if not yes:
        typed = typer.prompt(f"Gõ {REOPEN_CONFIRMATION} để mở lại {gate.value}")
        if typed.strip() != REOPEN_CONFIRMATION:
            typer.echo(f"Đã hủy: cần gõ {REOPEN_CONFIRMATION} để xác nhận.")
            raise typer.Exit(code=1)
    try:
        record = reopen_gate(
            project_dir, gate, reviewer=reviewer, reason=reason, changed=changed,
            resume_state=WorkflowState(resume_to), now=datetime.now().astimezone(),
        )
    except (FileNotFoundError, FileExistsError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Đã mở lại cổng {gate.value} ({record.from_state.value} → needs_medical_revision), "
        f"nối lại tại {record.resume_state.value}"
    )


@step_app.command("review-frames")
def review_frames(
    project_dir: ProjectDir,
    clip: Annotated[str | None, typer.Option(help="Clip ID, e.g. CL01; default: long video")] = None,
    start: Annotated[float | None, typer.Option("--from", help="Start time in seconds")] = None,
    end: Annotated[float | None, typer.Option("--to", help="Inclusive end time in seconds")] = None,
    every: Annotated[float | None, typer.Option(help="Sample interval in seconds")] = None,
) -> None:
    """Create 4x2 QA contact sheets; read-only project state, writes render artifacts."""
    try:
        output = create_review_frames(
            project_dir, runner=run_render_argv, clip=clip, start=start, end=end, every=every,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(str(output))


@review_app.command("open")
def review_open(project_dir: ProjectDir, gate: Gate) -> None:
    """In gói HTML duyệt hiện tại ra stdout, không ghi vào dự án."""
    try:
        from healthvideo.workflows import product_review, script_review

        manifest = ProjectManifestV2.model_validate(
            read_yaml(project_dir / "project.yaml")
        )
        script_review.require_passed_review(project_dir)
        if gate is GateKind.VIDEO:
            product_review.require_passed_review(project_dir)
        revision_root = project_dir / "revisions" / manifest.active_revision
        html = _RENDER_PACKET[gate](revision_root)
    except (FileNotFoundError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(html)


@step_app.command("resume")
def review_resume(
    project_dir: ProjectDir,
    gate: Gate,
    to: ResumeTarget,
    reason_class: ReasonClass = None,
) -> None:
    """Thoát needs_medical_revision/needs_production_revision về trạng thái chính."""
    try:
        target = WorkflowState(to)
        new_state = resume_gate(
            project_dir,
            gate,
            target=target,
            reason_code=reason_class,
            now=datetime.now().astimezone(),
        )
    except (FileNotFoundError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(f"Trạng thái mới: {new_state.value}")


Root = Annotated[Path, typer.Option("--root", help="Thư mục gốc xưởng")]


@incidents_app.command("reclassify")
def incidents_reclassify(
    root: Root = Path("."),
    dry_run: Annotated[bool, typer.Option("--dry-run/--apply", help="Xem trước hoặc ghi thay đổi.")] = True,
) -> None:
    """Phân lại các sự cố quy trình từng bị gắn nhãn chờ bác sĩ."""
    from collections import Counter

    from healthvideo.workflows.incidents import reclassify_doctor_incidents

    try:
        changes = reclassify_doctor_incidents(root, dry_run=dry_run)
    except (OSError, ValueError, RuntimeError) as error:
        _echo_error(error)
        raise typer.Exit(1) from error
    summary = "Sẽ phân lại" if dry_run else "Đã phân lại"
    typer.echo(f"{summary} {len(changes)} sự cố.")
    for (code, klass), count in sorted(Counter((row["code"], row["new_klass"]) for row in changes).items()):
        typer.echo(f"  {count:3}  {code} → {klass}")


@ticket_app.command("list")
def ticket_list(root: Root = Path(".")) -> None:
    from healthvideo.workflows.incidents import open_tickets

    for ticket in open_tickets(root):
        typer.echo(f"{ticket['id']}  {ticket.get('slug', '')}  {ticket.get('cause', '')}")


@ticket_app.command("open")
def ticket_open(slug: str, *, root: Root = Path(".")) -> None:
    """Mở phiếu kỹ thuật cho hold sự cố hiện hành của dự án khi quyết định là ticket."""
    from healthvideo.workflows.incidents import open_ticket_for_hold

    try:
        ticket_id = open_ticket_for_hold(root, slug)
    except (OSError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(1) from None
    typer.echo(ticket_id)


@ticket_app.command("close")
def ticket_close(ticket_id: str, *, commit: Annotated[str | None, typer.Option("--commit")] = None,
                 assets: Annotated[bool, typer.Option("--assets", help="Dùng hình mới để đóng phiếu dựng hình")] = False,
                 env: Annotated[bool, typer.Option(
                     "--env", help="Môi trường đã sửa (cài lại thư viện...), thử lại không cần commit mới",
                 )] = False,
                 root: Root = Path(".")) -> None:
    from healthvideo.workflows.incidents import close_ticket

    try:
        close_ticket(root, ticket_id, commit=commit, assets=assets, env=env)
    except (OSError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(1) from None
    typer.echo(f"Đã đóng phiếu {ticket_id} ({'env' if env else 'assets' if assets else commit}).")


@ticket_app.command("requeue-assets")
def ticket_requeue_assets(ticket_id: str, *, root: Root = Path(".")) -> None:
    """Nạp lại hình thay thế theo SHA từ bằng chứng của phiếu dựng hình đã đóng."""
    from healthvideo.workflows.incidents import requeue_ticket_assets

    try:
        requeued = requeue_ticket_assets(root, ticket_id)
    except (OSError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(1) from error
    typer.echo(f"Đã nạp lại hình thay thế cho phiếu {ticket_id}: {', '.join(requeued)}.")


def _nonempty_prompt(label: str) -> str:
    while True:
        value = typer.prompt(label).strip()
        if value:
            return value
        typer.echo("Vui lòng nhập nội dung.")


@app.command()
def duyet(root: Root = Path('.')) -> None:
    """Đọc gói duyệt, chọn A/R/B và nhập PIN trực tiếp trong TTY."""

    from healthvideo.storage.files import write_yaml_atomic

    try:
        pending = [
            (p, m, gate_name)
            for p, m in factory.projects(root)
            if (gate_name := factory.gate_for_project(p, m)) is not None
        ]
        if pending:
            _require_tty()
            config = pin_path().parent / 'operator.yaml'
            reviewer = str(read_yaml(config).get('reviewer', '')).strip() if config.exists() else ''
            if not reviewer:
                reviewer = _nonempty_prompt('Tên bác sĩ duyệt (lưu cho lần sau)')
                write_yaml_atomic(config, {'reviewer': reviewer})
            for project_dir, project, gate_name in pending:
                gate = GateKind(gate_name)
                revision = project_dir / 'revisions' / project.active_revision
                packet = factory.write_review_packet(root, project_dir, project)
                factory.open_packet(packet)
                typer.echo(f'Chủ đề: {factory.project_title(project_dir, project)}')
                typer.echo(f'Cổng: {gate.value} — revision {project.active_revision}')
                if gate is GateKind.MEDICAL:
                    ledger = read_yaml(revision / 'evidence/ledger.yaml')
                    typer.echo(f"Claim: {len(ledger.get('claims', []))}; nguồn: {len(ledger.get('records', []))}")
                else:
                    render_input = revision / 'renders/render-input.json'
                    timeline = read_yaml(render_input if render_input.exists() else revision / 'storyboard/storyboard.yaml')
                    frames = max((s['start_frame'] + s['duration_frames'] for s in timeline.get('scenes', [])), default=0)
                    frames += (timeline.get('youtube_cta') or {}).get('duration_frames', 0)
                    manifest = revision / 'renders/render-manifest.json'
                    clips = read_yaml(manifest).get('clips', {}) if manifest.exists() else {}
                    typer.echo(f"Thời lượng: {frames / timeline.get('fps', 30):.1f}s; clip: {len(clips)}")
                    qa = revision / 'reviews/video-qa.json'
                    report = read_yaml(qa) if qa.exists() else {}
                    warnings = [*report.get('warnings', []), *report.get('errors', [])]
                    warnings.extend(key for key, ok in report.get('checks', {}).items() if ok is False)
                    typer.echo(f'QA: {warnings or report.get("status", "chưa có báo cáo")}')
                typer.echo(f'Gói duyệt: {packet}')
                choices = ['A', 'R', 'B']
                prompt = '[A] Duyệt  [R] Từ chối  [B] Bỏ qua'
                if gate is GateKind.VIDEO:
                    choices.append('P')
                    prompt += '  [P] Đã nghe, chấp nhận phát âm và duyệt'
                action = typer.prompt(prompt, type=click.Choice(choices, case_sensitive=False)).upper()
                if action == 'B':
                    continue
                if action in {'A', 'P'}:
                    note = typer.prompt('Ghi chú (Enter để bỏ qua)', default='', show_default=False)
                    approval_pin = _require_approval_pin()
                    approve_gate(project_dir, gate, reviewer=reviewer, note=note,
                                 doctor_pin=approval_pin,
                                 accept_pronunciation=action == 'P',
                                 pronunciation_pin=approval_pin if action == 'P' else None,
                                 pin_file=pin_path(),
                                 now=datetime.now().astimezone())
                    typer.echo(f'Đã duyệt {gate.value}.')
                else:
                    reason = _nonempty_prompt('Lý do từ chối')
                    if gate is GateKind.MEDICAL:
                        typer.echo('1. Sửa kịch bản/storyboard\n2. Tìm thêm bằng chứng')
                        targets = [WorkflowState.DRAFT_READY, WorkflowState.RESEARCH_IN_PROGRESS]
                    else:
                        typer.echo('1. Chỉ dựng/render lại\n2. Sai nội dung, quay lại kịch bản')
                        targets = [WorkflowState.PRODUCTION_IN_PROGRESS, WorkflowState.DRAFT_READY]
                    choice = typer.prompt('Nơi làm lại', default=1, type=click.IntRange(1, 2))
                    _require_approval_pin()
                    reject_gate(project_dir, gate, reviewer=reviewer, reason=reason,
                                resume_state=targets[choice - 1], now=datetime.now().astimezone(),
                                reason_code='semantic_issue' if gate is GateKind.VIDEO and choice == 2 else None)
                    typer.echo(f'Đã từ chối {gate.value}.')
        else:
            typer.echo('Không có project đang chờ bác sĩ.')
        if factory.running_pid(root) is None and typer.confirm('Chạy tiếp xưởng ngay?', default=True):
            typer.echo(f'Xưởng đang chạy (PID {factory.start_background(root)}).')
    except (OSError, TypeError, ValueError, RuntimeError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


@app.command()
def xuong(
    root: Root = Path('.'),
    interval: Annotated[float, typer.Option('--interval', min=1)] = 120,
    once: Annotated[bool, typer.Option('--once')] = False,
    background: Annotated[bool, typer.Option('--background')] = False,
    stop: Annotated[bool, typer.Option('--stop')] = False,
) -> None:
    """Chạy xưởng liên tục, tự đóng gói sau cổng video; Ctrl+C để dừng."""
    if sum([once, background, stop]) > 1:
        raise typer.BadParameter('Chỉ chọn một trong --once, --background, --stop')
    from healthvideo.workflows import repair_service, telegram_bot

    try:
        if stop:
            pid = factory.stop_background(root)
            repair_pid = repair_service.stop_background(root)
            typer.echo(f'Đã dừng xưởng PID {pid}.' if pid else 'Xưởng không chạy.')
            if repair_pid is not None:
                typer.echo(f'Đã dừng tiến trình sửa lỗi PID {repair_pid}.')
        elif background:
            typer.echo(f'Xưởng đang chạy (PID {factory.start_background(root, interval)}).')
            telegram_bot.ensure_background(root)
            repair_service.ensure_background(root)
        else:
            from healthvideo import omniroute

            # 3D.56: roles call agy/codex directly; only start the router when a role still uses it.
            if omniroute.needed_by_agents(root):
                omniroute.ensure_ready(root)
            if not once:
                telegram_bot.ensure_background(root)
                repair_service.ensure_background(root)
            factory.run_factory(root, default_run_deps(root), interval=interval, once=once, echo=typer.echo)
    except factory.FactoryAlreadyRunning as error:
        typer.echo(str(error))
    except (OSError, TypeError, ValueError, RuntimeError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


@app.command("dev-loop")
def dev_loop_cmd(
    root: Root = Path("."),
    once: Annotated[bool, typer.Option("--once", help="Chạy một lượt vòng dev lead tự động")] = False,
    status: Annotated[bool, typer.Option("--status", help="In sổ và trạng thái dev-loop")] = False,
    install_schedule: Annotated[
        bool,
        typer.Option("--install-schedule", help="Cài lịch Windows Task Scheduler chạy mỗi 60 phút"),
    ] = False,
    uninstall_schedule: Annotated[
        bool,
        typer.Option("--uninstall-schedule", help="Gỡ lịch Windows Task Scheduler"),
    ] = False,
) -> None:
    """Điều khiển vòng dev lead tự động xử lý phiếu code_defect."""
    if sum([once, status, install_schedule, uninstall_schedule]) != 1:
        raise typer.BadParameter(
            "Chỉ chọn đúng một trong --once, --status, --install-schedule, --uninstall-schedule."
        )
    from healthvideo.workflows import dev_loop

    try:
        if once:
            outcome = dev_loop.run_once(root)
            summary = f"{outcome.action}: {outcome.ticket_id or ''} {outcome.commit or ''} {outcome.reason}".strip()
            typer.echo(summary)
            if outcome.action in {"error", "restart_failed"}:
                raise typer.Exit(code=1)
        elif status:
            typer.echo(dev_loop.format_status(root))
        elif install_schedule:
            res = dev_loop.install_schedule(root)
            msg = (res.get("stdout") or res.get("stderr") or "").strip()
            typer.echo(
                msg
                or (
                    f"Đã cài lịch {res['task_name']}."
                    if res["ok"]
                    else f"Cài lịch thất bại (mã {res.get('returncode')})."
                )
            )
            if not res["ok"]:
                raise typer.Exit(code=1)
        else:
            res = dev_loop.uninstall_schedule()
            msg = (res.get("stdout") or res.get("stderr") or "").strip()
            typer.echo(
                msg
                or (
                    f"Đã gỡ lịch {res['task_name']}."
                    if res["ok"]
                    else f"Gỡ lịch thất bại (mã {res.get('returncode')})."
                )
            )
            if not res["ok"]:
                raise typer.Exit(code=1)
    except dev_loop.DevLoopAlreadyRunning as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    except (OSError, ValueError, RuntimeError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


@app.command("audit")
def audit_cmd(
    root: Root = Path("."),
    shadow: Annotated[
        Path | None,
        typer.Option("--shadow", help="Chạy khô mã worktree trên bản sao dữ liệu thật và so với master"),
    ] = None,
    recurrence: Annotated[
        bool,
        typer.Option("--recurrence", help="Gom lỗi lặp 7 ngày theo lớp và mở phiếu hệ thống"),
    ] = False,
    days: Annotated[
        int,
        typer.Option("--days", min=1, help="Số ngày gom lỗi lặp cho --recurrence"),
    ] = 7,
    min_count: Annotated[
        int,
        typer.Option("--min-count", min=2, help="Ngưỡng số lần gặp để mở phiếu hệ thống"),
    ] = 2,
    repeat_threshold: Annotated[
        int,
        typer.Option("--repeat-threshold", min=2, help="Ngưỡng lặp cùng lỗi trong 24 giờ"),
    ] = 3,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Chỉ đọc (với --recurrence: không mở phiếu hệ thống)"),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Xuất JSON")] = False,
) -> None:
    """Kiểm bất biến trên trạng thái sống, chạy khô worktree hoặc gom lỗi lặp theo lớp."""
    if shadow is not None and recurrence:
        raise typer.BadParameter("Không kết hợp --shadow với --recurrence.")
    from dataclasses import replace

    from healthvideo.workflows import audit

    try:
        if shadow is not None:
            result = audit.run_shadow_audit(root, shadow)
            if as_json:
                typer.echo(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                typer.echo(audit.format_shadow_result(result))
            if not result.ok:
                raise typer.Exit(code=1)
        elif recurrence:
            rec_report = audit.collect_recurrence(root, days=days, min_count=min_count)
            opened = () if dry_run else tuple(p.stem for p in audit.open_systemic_tickets(root, rec_report))
            rec_report = replace(rec_report, opened_tickets=opened)
            if as_json:
                typer.echo(json.dumps(rec_report.to_dict(), ensure_ascii=False, indent=2))
            else:
                typer.echo(audit.format_recurrence_report(rec_report))
        else:
            report = audit.audit_root(root, repeat_threshold=repeat_threshold)
            if as_json:
                typer.echo(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            else:
                typer.echo(audit.format_audit_report(report))
            if not report.ok:
                raise typer.Exit(code=1)
    except (OSError, ValueError, RuntimeError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


@telegram_app.command('status')
def telegram_status(root: Root = Path('.')) -> None:
    """Xem trạng thái bot Telegram kết nối Trưởng nhóm Điều phối."""
    from healthvideo.workflows import telegram_bot

    info = telegram_bot.bot_status(root)
    state_txt = f"đang chạy (PID {info['pid']})" if info['running'] else 'đang tắt'
    cfg_txt = 'đã cấu hình' if info['configured'] else 'chưa cấu hình'
    scope_txt = info['active_slug'] or 'Toàn xưởng'
    typer.echo(f"Telegram bot ({cfg_txt}): {state_txt} · Ngữ cảnh: {scope_txt}")
    if info.get('last_poll_at'):
        typer.echo(f"Lần poll gần nhất: {info['last_poll_at']}")
    if info.get('last_error'):
        typer.echo(f"Lỗi gần nhất: {info['last_error']}")


@telegram_app.command('start')
def telegram_start(
    root: Root = Path('.'),
    poll_timeout: Annotated[int, typer.Option('--poll-timeout', min=1, max=50)] = 25,
) -> None:
    """Chạy nền bot Telegram nối với Trưởng nhóm Điều phối."""
    from healthvideo.workflows import telegram_bot

    try:
        pid = telegram_bot.start_background(root, poll_timeout=poll_timeout)
        typer.echo(f'Telegram bot đang chạy (PID {pid}).')
    except (OSError, TypeError, ValueError, RuntimeError, telegram_bot.TelegramBotAlreadyRunning) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


@telegram_app.command('stop')
def telegram_stop(root: Root = Path('.')) -> None:
    """Dừng bot Telegram đang chạy nền."""
    from healthvideo.workflows import telegram_bot

    pid = telegram_bot.stop_background(root)
    typer.echo(f'Đã dừng Telegram bot PID {pid}.' if pid else 'Telegram bot không chạy.')


@telegram_app.command('run')
def telegram_run(
    root: Root = Path('.'),
    poll_timeout: Annotated[int, typer.Option('--poll-timeout', min=1, max=50)] = 25,
    max_polls: Annotated[int | None, typer.Option('--max-polls', min=1)] = None,
) -> None:
    """Chạy trực tiếp vòng lặp long-polling của bot Telegram (dùng Ctrl+C để dừng)."""
    from healthvideo.workflows import telegram_bot

    try:
        telegram_bot.run_bot(root, poll_timeout=poll_timeout, max_polls=max_polls, echo=typer.echo)
    except (OSError, TypeError, ValueError, RuntimeError, telegram_bot.TelegramBotAlreadyRunning) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


@app.command('app')
def app_command(
    root: Root = Path('.'),
    port: Annotated[int, typer.Option('--port', min=1024, max=65535)] = 8765,
    shortcut: Annotated[bool, typer.Option('--shortcut', help='Tạo biểu tượng "Xưởng video" trên Desktop')] = False,
    no_browser: Annotated[bool, typer.Option('--no-browser')] = False,
) -> None:
    """Mở app điều khiển xưởng trong trình duyệt (chỉ trên máy này; không tự duyệt)."""
    from healthvideo.workflows import dashboard

    try:
        if shortcut:
            typer.echo(f'Đã tạo lối tắt: {dashboard.install_shortcut(root)}')
            return
        dashboard.serve(root, port=port, open_browser=not no_browser, echo=typer.echo)
    except (OSError, RuntimeError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


def _gate_for_project(project_dir: Path) -> str | None:
    manifest_path = project_dir / "project.yaml"
    if manifest_path.is_file():
        try:
            manifest = ProjectManifestV2.model_validate(read_yaml(manifest_path))
            return factory.gate_for_project(project_dir, manifest)
        except (OSError, TypeError, ValueError):
            pass
    return None


@app.command()
def run(
    root: Root = Path("."),
    once: Annotated[
        bool, typer.Option("--once", help="Chỉ chạy tối đa một bước rồi dừng")
    ] = False,
) -> None:
    """Chạy hàng đợi chủ đề tự động tới cổng duyệt tiếp theo."""
    try:
        report = run_queue(root, default_run_deps(root), once=once)
    except (OSError, QueueError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error

    advanced_text = ", ".join(report.advanced) if report.advanced else "không có"
    typer.echo(f"Chủ đề đã tiến: {advanced_text}")

    gate_lines = [
        f"Chủ đề đang chờ cổng: {slug} — healthvideo review open {root / 'projects' / slug} --gate {gate}"
        for slug in report.at_gate
        if (gate := _gate_for_project(root / "projects" / slug)) is not None
    ]
    if gate_lines:
        for line in gate_lines:
            typer.echo(line)
    else:
        typer.echo("Chủ đề đang chờ cổng: không có")

    if report.blocked:
        for slug in report.blocked:
            blocked_path = (root / "topics" / "logs" / slug / "blocked.txt").as_posix()
            typer.echo(f"Chủ đề bị chặn: {slug} ({blocked_path})")
    else:
        typer.echo("Chủ đề bị chặn: không có")

    if report.code_changes:
        changed_list = ", ".join(path.as_posix() for path in report.code_changes)
        review_file = (root / "topics" / "code-review.yaml").as_posix()
        typer.echo(f"File code cần rà ({review_file}): {changed_list}")

    if report.waiting_model:
        typer.echo(f"Chủ đề chờ model (hết lượt): {', '.join(report.waiting_model)} — chạy lại sau.")
        raise typer.Exit(code=3)


def _queue_table(root: Path, *, include_next: bool) -> None:
    try:
        codes = project_codes(root)
        rows = []
        for entry in load_queue(root):
            manifest_path = root / "projects" / entry.slug / "project.yaml"
            project = ProjectManifestV2.model_validate(read_yaml(manifest_path)) if manifest_path.exists() else None
            state = project.state if project else None
            label = state.value if state is not None else "chưa bắt đầu"
            is_paused = factory.is_paused(root, entry.slug)
            open_q = doctor_questions.open_question(root, entry.slug)
            if is_paused:
                label = f"{label} [tạm dừng]"
            if open_q is not None:
                label = f"{label} [chờ ý kiến bác sĩ]"
            following = next_step(state)
            if state in {WorkflowState.AWAITING_MEDICAL_REVIEW, WorkflowState.AWAITING_VIDEO_REVIEW}:
                following = f"chờ cổng {state.value}"
            elif open_q is not None:
                following = f"chờ ý kiến bác sĩ ({open_q.get('id', '')})"
            rows.append([codes.get(entry.slug, "—"), entry.slug, entry.title, label, following or "—"])
    except (OSError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    columns = ["code", "slug", "title", "state", "next_step"] if include_next else ["code", "slug", "title", "state"]
    # Plain tabular output stays readable in terminals and captured logs.
    typer.echo(" | ".join(columns))
    for row in rows:
        typer.echo(" | ".join(row[:len(columns)]))


@app.command()
def status(
    project_dir: Annotated[Path | None, typer.Argument(help="Thư mục project")] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    root: Root = Path("."),
) -> None:
    """Xem hàng đợi hoặc bước kế tiếp của một project."""
    if project_dir is not None:
        if project_dir.parent == Path('.') and not (project_dir / 'project.yaml').is_file():
            slug = project_dir.name
            queued_project = root / 'projects' / slug
            if (queued_project / 'project.yaml').is_file():
                project_dir = queued_project
            else:
                for position, entry in enumerate(load_queue(root), start=1):
                    if entry.slug == slug:
                        if json_output:
                            typer.echo(json.dumps({'slug': slug, 'queue_position': position, 'has_project': False}))
                        else:
                            typer.echo(f'{slug}: vị trí {position} trong hàng đợi; chưa có project.')
                        return
        operator.status(project_dir, json_output=json_output)
    else:
        _queue_table(root, include_next=True)
        pid = factory.running_pid(root)
        typer.echo(f'Xưởng nền: PID {pid}' if pid else 'Xưởng nền: không chạy')
        waiting = factory.waiting_doctor_count(root)
        typer.echo(f'Đang chờ bác sĩ: {waiting}')


@quota_app.command('restore')
def quota_restore(cli: str, *, root: Root = Path('.')) -> None:
    """Gỡ dấu nghỉ toàn CLI sau khi bác sĩ khôi phục quota."""
    from healthvideo.agents import AGENT_CLIS, QUOTA_FILE, QuotaBook
    from healthvideo.workflows import holds

    if cli not in AGENT_CLIS:
        raise typer.BadParameter(f'CLI không hợp lệ: {", ".join(sorted(AGENT_CLIS))}')
    deadlines = QuotaBook(root / QUOTA_FILE).restore(cli)
    cleared = holds.clear_quota_waits(root, cli, deadlines)
    typer.echo(f'Đã khôi phục quota cho {cli}; gỡ chờ model của {cleared} dự án.')


@step_app.command("revision-create")
def revision_create(
    project_dir: ProjectDir,
    reason: Annotated[str, typer.Option("--reason", help="Lý do tạo revision mới")],
) -> None:
    """Tạo một revision workflow mới, bất biến, từ revision đang active."""
    try:
        revision = create_revision(project_dir, reason, now=datetime.now().astimezone())
    except (FileNotFoundError, FileExistsError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(f"Created revision: {revision}")


@app.command('import-revision')
def import_external_revision(
    slug: Annotated[str, typer.Argument(help='Slug dự án nhận bản dựng ngoài')],
    source: Annotated[Path, typer.Option('--from', help='Thư mục hồ sơ nhập')],
    reason: Annotated[str, typer.Option('--reason', help='Lý do tạo revision')],
    root: Root = Path('.'),
) -> None:
    """Nhập bản dựng ngoài thành revision mới, chờ bác sĩ duyệt y khoa."""
    from healthvideo.workflows.adopt_r5 import _resolve_project_dir_by_slug
    from healthvideo.workflows.external_revision import import_revision

    try:
        revision = import_revision(_resolve_project_dir_by_slug(root, slug), source, reason=reason)
    except (OSError, TypeError, ValueError) as exc:
        _echo_error(exc)
        raise typer.Exit(code=1) from exc
    typer.echo(f'Đã nhập revision {revision}: awaiting_medical_review; cần critic lời trước PIN y khoa.')


@project_app.command("set-distribution")
def project_set_distribution(
    slug: Annotated[str, typer.Argument(help="Slug dự án cần đổi dạng phân phối")],
    distribution: Annotated[
        Distribution,
        typer.Argument(help="Dạng phân phối mới (youtube_clips | youtube_tiktok_series | tiktok_full)"),
    ],
    root: Root = Path("."),
) -> None:
    """Đổi dạng phân phối của dự án đã có theo đúng quy tắc bảo toàn cổng duyệt."""
    from healthvideo.workflows.create_project_v2 import set_project_distribution

    try:
        result = set_project_distribution(root, slug, distribution)
    except (FileNotFoundError, OSError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Đã đổi dạng phân phối {result['slug']}: "
        f"{result['from_distribution']} → {result['distribution']} "
        f"(trạng thái: {result['state']})."
    )


@project_app.command("adopt-r5")
def project_adopt_r5(
    slug: Annotated[str, typer.Argument(help="Slug dự án cần chuyển sang chuẩn R5")],
    reason: Annotated[str, typer.Option("--reason", help="Lý do làm lại theo chuẩn R5")],
    recover: Annotated[
        bool,
        typer.Option("--recover", help="Khôi phục idempotent nếu lượt chuyển trước bị gián đoạn"),
    ] = False,
    root: Root = Path("."),
) -> None:
    """Tạo revision mới ghim chuẩn R5 (r5_v1), đưa về bước viết lời; yêu cầu PIN bác sĩ."""
    from healthvideo.workflows.adopt_r5 import adopt_r5_project

    pin = _require_approval_pin()
    try:
        result = adopt_r5_project(
            root,
            slug,
            reason=reason,
            pin=pin,
            now=datetime.now().astimezone(),
            recover=recover,
        )
    except (FileNotFoundError, FileExistsError, PinError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Đã chuyển {result['slug']} sang chuẩn {result['quality_profile']} "
        f"(revision {result['parent_revision']} -> {result['revision']}, state: {result['state']})."
    )


@step_app.command("stage-r5-assets")
def step_stage_r5_assets(
    slug: Annotated[str, typer.Argument(help="Slug hoặc đường dẫn thư mục dự án")],
    catalog: Annotated[
        Path,
        typer.Option("--catalog", help="Đường dẫn tới library/medanim/<chủ đề>/assets.yaml trong repo"),
    ],
    ids: Annotated[
        str,
        typer.Option("--ids", help="Danh sách asset ID cách nhau bằng dấu phẩy"),
    ],
    root: Root = Path("."),
) -> None:
    """Chép asset có phép từ thư viện repo và ghi assets/r5/catalog.yaml vào revision hiện hành."""
    from healthvideo.workflows.adopt_r5 import stage_r5_assets

    asset_ids = [item.strip() for item in ids.split(",") if item.strip()]
    try:
        result = stage_r5_assets(root, slug, catalog=catalog, asset_ids=asset_ids)
    except (FileNotFoundError, OSError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


def _require_tty() -> None:
    if not sys.stdin.isatty():
        typer.echo("Cần terminal TTY của bác sĩ để nhập PIN.")
        raise typer.Exit(code=1)


def _require_approval_pin() -> str:
    _require_tty()
    try:
        path = pin_path()
        if not path.is_file():
            raise PinError("Chưa đặt PIN; chạy healthvideo review set-pin trong terminal.")
        pin = getpass.getpass("PIN duyệt: ")
        if not verify_pin(pin, path=path):
            raise PinError("PIN không đúng.")
        return pin
    except (OSError, EOFError, PinError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error


@review_app.command("set-pin")
def review_set_pin() -> None:
    """Đặt hoặc đổi PIN duyệt trong terminal của bác sĩ."""
    _require_tty()
    try:
        path = pin_path()
        old = getpass.getpass("PIN cũ: ") if path.exists() else None
        new = getpass.getpass("PIN mới: ")
        confirmation = getpass.getpass("Nhập lại PIN mới: ")
        if new != confirmation:
            raise PinError("Hai PIN mới không khớp.")
        set_pin(new, old_pin=old, path=path)
    except (OSError, EOFError, PinError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo("Đã đặt PIN.")


def get_default_clients() -> list[Any]:
    clients: list[Any] = [PubMedClient(), EuropePMCClient()]
    scopus_client = elsevier.ElsevierClient()
    if scopus_client.available():
        clients.append(elsevier.ScopusProvider(scopus_client))
    return clients


@topic_app.command("list")
def topic_list(root: Root = Path(".")) -> None:
    """Liệt kê các thẻ trong hàng đợi."""
    _queue_table(root, include_next=False)


@topic_app.command("add")
def topic_add(
    slug: Annotated[str, typer.Option("--slug")],
    title: Annotated[str, typer.Option("--title")],
    question: Annotated[str, typer.Option("--question")],
    note: Annotated[str | None, typer.Option("--note")] = None,
    root: Root = Path("."),
    distribution: Annotated[Distribution, typer.Option("--distribution")] = DEFAULT_DISTRIBUTION,
) -> None:
    """Thêm chủ đề vào hàng đợi; không ghi đè project đã có."""
    try:
        add_to_queue(root, QueueEntry(
            slug=slug, title=title, question=question, doctor_note=note, distribution=distribution,
            added=date.today(),  # noqa: DTZ011 — queue uses the local calendar date.
        ))
    except (OSError, QueueError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(f"Đã thêm: {slug}")


@topic_app.command("discover")
def topic_discover(
    query: Annotated[str, typer.Option("--query")],
    title: Annotated[str | None, typer.Option("--title")] = None,
    question: Annotated[str | None, typer.Option("--question")] = None,
    layers: Annotated[str, typer.Option("--layers")] = "",
    root: Root = Path("."),
) -> None:
    """Tìm tín hiệu thật và lưu thẻ gợi ý để bác sĩ chọn."""
    signals, failures = collect(query, fetchers={
        "youtube": lambda q: youtube.fetch_signals(q, api_key=os.environ.get("YOUTUBE_API_KEY")),
        "trends": lambda q: [signal for signal in trends.fetch_signals() if q.casefold() in signal.text.casefold()],
        "reddit": reddit.fetch_signals,
    })
    try:
        pubmed_count = PubMedClient().count(query)
    except (OSError, RuntimeError, TypeError, ValueError, KeyError) as error:
        pubmed_count = None
        failures.append(SourceFailure(source="pubmed", reason=str(error)))
    try:
        card = build_card(title or query, question or query, signals,
                          layers=[layer.strip() for layer in layers.split(",") if layer.strip()],
                          pubmed_count=pubmed_count)
        output = write_discovered(root, [card], failures, today=date.today())  # noqa: DTZ011 — discovery files use the local date.
    except (OSError, TypeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(str(output))
    for failure in failures:
        typer.echo(f"{failure.source}: {failure.reason}")


@topic_app.command("sync-sheet")
def topic_sync_sheet(
    sheet: Annotated[str | None, typer.Option("--sheet", help="ID hoặc URL Google Sheet tham khảo")] = None,
    tab: Annotated[str | None, typer.Option("--tab", help="Các tab cần đồng bộ, cách nhau dấu phẩy")] = None,
    max_rows: Annotated[int, typer.Option("--max-rows", min=1, max=500)] = 60,
    root: Root = Path("."),
) -> None:
    """Đồng bộ & chấm điểm 100 từ Google Sheet tham khảo vào Topic Inbox."""
    from healthvideo.workflows import researcher

    tabs = tuple(t.strip() for t in tab.split(",") if t.strip()) if tab else None
    try:
        summary = researcher.sync_reference_sheet(
            root,
            sheet_id_or_url=sheet,
            tabs=tabs,
            max_rows=max_rows,
        )
    except (OSError, RuntimeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))


@topic_app.command("discover-ai")
def topic_discover_ai(
    query: Annotated[str, typer.Option("--query", help="Hướng chủ đề cần tìm")] = "",
    max_topics: Annotated[int, typer.Option("--max-topics", min=1, max=10)] = 4,
    root: Root = Path("."),
) -> None:
    """Cho Researcher chủ động đề xuất & chấm điểm chủ đề mới vào Topic Inbox."""
    from healthvideo.workflows import researcher

    try:
        summary = researcher.discover_topics_with_agent(
            root, query=query or "phòng bệnh thường gặp tại Việt Nam", max_topics=max_topics
        )
    except (OSError, RuntimeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))


@research_app.command("rescore")
def research_rescore(
    all_topics: Annotated[
        bool,
        typer.Option("--all", help="Chấm lại toàn bộ đề tài todo kể cả đề tài còn mới"),
    ] = False,
    slug: Annotated[
        list[str] | None,
        typer.Option("--slug", help="Chỉ chấm các slug được chỉ định (có thể lặp lại)"),
    ] = None,
    root: Root = Path("."),
) -> None:
    """Chấm điểm ưu tiên 0–100 cho các đề tài chưa làm trong hộp đề tài."""
    from healthvideo.workflows import topic_priority

    try:
        summary = topic_priority.rescore_inbox(
            root,
            slugs=slug or None,
            only_stale=not all_topics,
        )
    except (LookupError, OSError, RuntimeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))


@step_app.command("evidence-search")
def evidence_search(
    project_dir: ProjectDir,
    query: Annotated[list[str] | None, typer.Option("--query", help="English search query; repeatable")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, help="Maximum results per query and provider")] = 10,
) -> None:
    """Search literature and preserve each query and provider outcome."""
    try:
        manifest = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
        ev_dir = project_dir / "revisions" / manifest.active_revision / "evidence"
        q_file = ev_dir / "question.yaml"
        if q_file.is_file():
            question = EvidenceQuestion.model_validate(read_yaml(q_file))
        else:
            card_file = project_dir / "revisions" / manifest.active_revision / "topic/card.yaml"
            fallback = read_yaml(card_file).get("question", "health") if card_file.is_file() else "health"
            question = EvidenceQuestion(
                patient_population="general", intervention="; ".join(query or [fallback]),
                outcome="health", search_keywords=query or [fallback],
            )
        record_question(project_dir, question)
        log = search_literature(project_dir, question, clients=get_default_clients(), queries=query or (), limit=limit)
    except (OSError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(f"Tìm thấy {log.retrieved_count} tài liệu ứng viên.")
    failed = [outcome for outcome in log.provider_outcomes if outcome.status == "failed"]
    for outcome in failed:
        typer.echo(f"{outcome.provider} ({outcome.query_id}): {outcome.failure_class}: {outcome.error_summary}")
    if log.provider_outcomes and len(failed) == len(log.provider_outcomes):
        raise typer.Exit(code=1)


@step_app.command("evidence-screen")
def evidence_screen(
    project_dir: ProjectDir,
    criteria: Annotated[Path, typer.Option("--criteria", help="Screening criteria YAML")],
    input_path: Annotated[Path, typer.Option("--input", help="Evidence candidates JSONL")],
) -> None:
    """Write advisory abstract screening for human review; no ledger selection."""
    try:
        output = screen_candidates(project_dir, criteria, input_path)
    except (OSError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(f"Advisory screening for human review: {output}")


@step_app.command("evidence-ingest")
def evidence_ingest(
    project_dir: ProjectDir,
    file: Annotated[
        Path | None,
        typer.Option("--file", help="File YAML chứa danh sách lựa chọn tài liệu"),
    ] = None,
    source_id: Annotated[
        str | None, typer.Option("--source-id", help="ID tài liệu ứng viên")
    ] = None,
    decision: Annotated[
        str, typer.Option("--decision", help="included hoặc excluded")
    ] = "included",
    rationale: Annotated[
        str, typer.Option("--rationale", help="Lý do lựa chọn hoặc loại trừ")
    ] = "",
) -> None:
    """Ghi nhận các tài liệu ứng viên được lựa chọn hoặc loại trừ."""
    selections: list[SourceSelection] = []
    try:
        if file is not None and file.is_file():
            data = read_yaml(file)
            raw_items = data.get("sources", data) if isinstance(data, dict) else data
            if isinstance(raw_items, list):
                selections = [
                    SourceSelection.model_validate(item) for item in raw_items
                ]
        elif source_id:
            selections = [
                SourceSelection(
                    source_id=source_id, decision=decision, reason=rationale
                )
            ]
        else:
            typer.echo("Cần cung cấp --file hoặc --source-id.")
            raise typer.Exit(code=1)

        inc, exc = record_source_selections(project_dir, selections)
    except (FileNotFoundError, TypeError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Đã nạp {len(selections)} lựa chọn bằng chứng ({inc.name}, {exc.name})."
    )


@step_app.command("fulltext")
def fulltext_acquire(project_dir: ProjectDir) -> None:
    """Lấy toàn văn OA hoặc PDF bác sĩ tự tải; chỉ báo nguồn thiếu."""
    from healthvideo.evidence.fulltext import CACHE_DIR
    from healthvideo.workflows.fulltext import acquire_fulltext

    try:
        rows = acquire_fulltext(project_dir)
    except (OSError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    for row in rows:
        typer.echo(f"{row['source_id']}: {row['origin']} — {row['license'] or 'license unknown'}")
        if row['origin'] == 'missing':
            typer.echo(f"  {row['doi_url'] or 'DOI unavailable'}")
            for name in row['inbox_filenames']:
                typer.echo(f"  PDF: {CACHE_DIR / 'inbox' / name}")
        if row.get('warning'):
            typer.echo(f"  {row['warning']}")


@step_app.command("fulltext-search")
def fulltext_search(
    project_dir: ProjectDir,
    source: Annotated[str, typer.Option("--source")],
    query: Annotated[str, typer.Option("--query")],
) -> None:
    """Tìm tối đa 5 đoạn toàn văn, mỗi đoạn tối đa 600 ký tự."""
    from healthvideo.evidence.fulltext import load_fulltext, search_fulltext
    from healthvideo.workflows.fulltext import project_sources

    try:
        _, records = project_sources(project_dir)
        record = next((r for r in records if r.id == source), None)
        if record is None:
            raise ValueError(f"Unknown source: {source}")
        if load_fulltext(source, record) is None:
            typer.echo(f"{source}: missing; run step fulltext")
            return
        for match in search_fulltext(source, query):
            typer.echo(f"[{source}; {match['locator']}] {match['text']}")
    except (OSError, ValueError) as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error


@step_app.command("build-ledger")
def evidence_build_ledger(project_dir: ProjectDir) -> None:
    """Tổng hợp evidence ledger từ nguồn tài liệu và claims đã kiểm chứng."""
    try:
        manifest = ProjectManifestV2.model_validate(
            read_yaml(project_dir / "project.yaml")
        )
        ev_dir = project_dir / "revisions" / manifest.active_revision / "evidence"
        ledger_path = ev_dir / "ledger.yaml"
        claims_path = ev_dir / "claims.yaml"
        sources_path = ev_dir / "records.yaml"

        claims: list[EvidenceClaim] = []
        sources: list[SourceRecord] = []

        if claims_path.is_file() and sources_path.is_file():
            c_data = read_yaml(claims_path)
            s_data = read_yaml(sources_path)
            claims = [
                EvidenceClaim.model_validate(c)
                for c in (
                    c_data.get("claims", c_data) if isinstance(c_data, dict) else c_data
                )
            ]
            sources = [
                SourceRecord.model_validate(r)
                for r in (
                    s_data.get("records", s_data)
                    if isinstance(s_data, dict)
                    else s_data
                )
            ]
        elif ledger_path.is_file():
            data = read_yaml(ledger_path)
            claims = [EvidenceClaim.model_validate(c) for c in data.get("claims", [])]
            sources = [SourceRecord.model_validate(r) for r in data.get("records", [])]
        else:
            typer.echo(f"Không tìm thấy file bằng chứng tại: {ledger_path}")
            raise typer.Exit(code=1)

        built_path, new_manifest = build_evidence_ledger(
            project_dir, claims=claims, sources=sources
        )
    except (FileNotFoundError, TypeError, ValueError) as error:
        typer.echo(f"Lỗi: {error}")
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Đã tổng hợp ledger: {built_path} (Trạng thái mới: {new_manifest.state.value})"
    )


def _elsevier_json(call: Any) -> None:
    """Run an Elsevier client call and print JSON; the API key is never printed."""
    from healthvideo.evidence import elsevier

    try:
        result = call(elsevier.ElsevierClient())
    except ValueError as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@evidence_app.command("elsevier-search")
def elsevier_search(
    query: Annotated[str, typer.Argument(help="Truy vấn Scopus (tiếng Anh)")],
    count: Annotated[int, typer.Option("--count", min=1, max=25, help="Số kết quả tối đa")] = 25,
) -> None:
    """Tìm Scopus qua API chính thức (cần ELSEVIER_API_KEY); in JSON metadata."""
    _elsevier_json(lambda client: client.search(query, count=count))


@evidence_app.command("elsevier-abstract")
def elsevier_abstract(
    doi: Annotated[str, typer.Argument(help="DOI của bài báo")],
) -> None:
    """Lấy tóm tắt theo DOI qua Abstract Retrieval API; in JSON."""
    _elsevier_json(lambda client: client.abstract(doi))


@channel_app.command("sync-sheet")
def channel_sync_sheet(
    sheet: Annotated[str | None, typer.Option("--sheet", help="ID hoặc URL Google Sheet chỉ số kênh")] = None,
    tab: Annotated[str, typer.Option("--tab", help="Tên tab chỉ số kênh")] = "KET_QUA_KENH",
    root: Root = Path("."),
) -> None:
    """Đồng bộ chỉ số hiệu quả video từ Google Sheet (mặc định tab KET_QUA_KENH)."""
    from healthvideo.workflows import channel_analytics

    try:
        result = channel_analytics.sync_channel_sheet(root, sheet_id_or_url=sheet, tab=tab)
    except (OSError, RuntimeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@channel_app.command("import-csv")
def channel_import_csv(
    csv_file: Annotated[Path, typer.Argument(help="File CSV xuất từ YouTube Studio hoặc TikTok")],
    platform: Annotated[str, typer.Option("--platform", help="Nền tảng mặc định (youtube/tiktok/facebook)")] = "youtube",
    root: Root = Path("."),
) -> None:
    """Nạp file CSV hiệu quả video vào bộ nhớ phân tích kênh."""
    from healthvideo.workflows import channel_analytics

    try:
        text = csv_file.read_text(encoding="utf-8-sig")
        result = channel_analytics.import_channel_csv(root, text, platform=platform)
    except (OSError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@channel_app.command("analyze")
def channel_analyze(
    question: Annotated[str | None, typer.Option("--question", help="Câu hỏi trọng tâm bác sĩ muốn phân tích")] = None,
    root: Root = Path("."),
) -> None:
    """Cho Researcher phân tích hiệu quả các video đã đăng và đề xuất cải thiện."""
    from healthvideo.workflows import channel_analytics

    try:
        result = channel_analytics.analyze_channel_performance(root, question=question)
    except (OSError, RuntimeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("validate", hidden=True)
def validate_step(
    slug: Annotated[str, typer.Argument(help="Mã dự án (slug)")],
    *,
    step: Annotated[str, typer.Option("--step", help="Tên bước cần kiểm (ví dụ revise_medical, revise_product)")],
    root: Root = Path("."),
) -> None:
    """Chạy chỉ đọc các bộ kiểm mà runner dùng cho bước trước khi bàn giao."""
    from healthvideo.workflows.runner import validate_step_outputs

    try:
        errors = validate_step_outputs(root, slug, step)
    except (OSError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    if errors:
        for err in errors:
            typer.echo(err)
        raise typer.Exit(code=1)
    typer.echo(f"Đạt kiểm tra bước {step} cho {slug}.")


@channel_app.command("create-sheet")
def channel_create_sheet(
    title: Annotated[str, typer.Option("--title", help="Tiêu đề Google Sheet mới")] = "PYH - Theo dõi Hiệu quả Kênh",
    root: Root = Path("."),
) -> None:
    """Tạo Google Sheet riêng có quyền ghi qua gsheets CLI để lưu tab KET_QUA_KENH."""
    from healthvideo.workflows import channel_analytics

    try:
        result = channel_analytics.create_channel_sheet(root, title=title)
    except (OSError, RuntimeError, ValueError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@analytics_app.command("retention")
def analytics_retention(
    project: Annotated[Path, typer.Argument(help="Thư mục dự án hoặc slug dưới projects/")],
    csv_file: Annotated[Path, typer.Argument(help="File CSV 'Audience retention' xuất từ YouTube Studio")],
    root: Root = Path("."),
    report_date: Annotated[
        str | None,
        typer.Option("--date", help="Ngày ghi báo cáo YYYY-MM-DD (mặc định hôm nay)"),
    ] = None,
) -> None:
    """Đọc CSV đường giữ chân YouTube Studio, ánh xạ về dòng lời và lưu analytics/retention-<ngày>.yaml."""
    from healthvideo.workflows.retention_curve import (
        analyze_project_retention,
        format_retention_report,
    )

    target = project
    if (
        not (target / "project.yaml").is_file()
        and (root / "projects" / project / "project.yaml").is_file()
    ):
        target = root / "projects" / project
    try:
        parsed_date = date.fromisoformat(report_date) if report_date is not None else None
        report, output_path = analyze_project_retention(
            target,
            csv_file,
            report_date=parsed_date,
        )
    except (OSError, ValueError, TypeError, yaml.YAMLError) as error:
        _echo_error(error)
        raise typer.Exit(code=1) from error
    typer.echo(format_retention_report(report, output_path=output_path))
