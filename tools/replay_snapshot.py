"""Capture one live factory project for offline replay in this checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
import re
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml

CASES = Path(__file__).resolve().parents[1] / "tests/replay/cases"
TEXT = {".yaml", ".yml", ".json", ".md", ".txt", ".jsonl"}
MEDIA = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".mp4", ".wav", ".mp3", ".webm", ".mov"}
SKIP_DIRS = {"audio", "cache", "renders", "render-chunks", "renders-cache", "publish",
             "source-documents", "source-cache", "fulltext", "full-text", "staged-ai-clips"}
EVIDENCE = {"candidates.jsonl", "claims.yaml", "criteria.yaml", "excluded-sources.yaml",
            "expert-brief.md", "fulltext-index.yaml", "included-sources.yaml", "ledger.yaml",
            "question.yaml", "records.yaml", "research-method.md", "search-log.yaml",
            "selections.yaml", "source-verification.yaml", "validation-report.yaml"}
CONFIG = ("video/src/anatomy/library.json",)
CODE_DIRS = (".agents/skills", "profiles", "src/healthvideo", "tools", "video/src")
CODE_TEXT = TEXT | {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".css", ".svg"}
RENDER_METADATA = ("render-manifest.json", "render-input.json", "quality-report.json",
                   "pronunciation-qa.json", "sfx.json", "license-ledger.yaml")
MAX_CASE_BYTES = 2_000_000
COMPRESS_BYTES = 16_000


def parse(body: bytes):
    return yaml.load(body, Loader=yaml.CSafeLoader)


def safe_name(value: str, label: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", value):
        raise ValueError(f"invalid {label} name: {value!r}")
    return value


def signature(path: Path) -> tuple[int, int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ino


def regular(path: Path, root: Path) -> bool:
    return path.is_file() and path.resolve() == path and path.is_relative_to(root)


def walk(start: Path, root: Path, *, skip_dirs=SKIP_DIRS):
    for directory, dirs, files in os.walk(start):
        base = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith(".")
                         and (base / d).resolve() == base / d)
        for name in sorted(files):
            path = base / name
            if (not name.startswith((".", "client_secret")) and regular(path, root)):
                yield path


def members(root: Path, slug: str) -> dict[Path, str]:
    project = root / "projects" / slug
    logs = root / "topics/logs" / slug
    files = {project / "project.yaml": "text", root / "topics/queue.yaml": "queue"}
    for path in walk(project / "revisions", root):
        relative = path.relative_to(project / "revisions")
        if len(relative.parts) < 2:
            continue
        section = relative.parts[1]
        if section == "evidence" and (len(relative.parts) != 3 or path.name not in EVIDENCE):
            continue
        if path.suffix.lower() in MEDIA and section in {"assets", "posts", "reviews", "storyboard"}:
            files[path] = "stub"
        elif path.suffix.lower() in TEXT:
            files[path] = "text"
    for revision in sorted((project / "revisions").glob("[0-9][0-9][0-9]")):
        board = revision / "storyboard/storyboard.yaml"
        if board in files and (parse(board.read_bytes()) or {}).get("quality_profile") == "r5_v1":
            # The R5 gate byte-hashes every evidence file. Keep only a digest for
            # excluded evidence, including any source documents found there.
            for path in walk(revision / "evidence", root, skip_dirs=()):
                files.setdefault(path, "stub")
        render = revision / "renders"
        for name in RENDER_METADATA:
            if regular(render / name, root):
                files[render / name] = "render"
        manifest = render / "render-manifest.json"
        candidates = [render / "video.mp4"]
        if manifest in files:
            layout = json.loads(manifest.read_bytes())
            candidates.extend(render / name for name in layout.get("clips", {}).values())
        for path in candidates:
            if regular(path, root) and path.is_relative_to(render) and path.suffix.lower() in MEDIA:
                files[path] = "stub"
    for path in walk(logs, root):
        if path.suffix.lower() in {".yaml", ".yml", ".txt", ".jsonl"}:
            files[path] = "text"
    config = [*(root / "profiles").glob("*.yaml"), *(root / p for p in CONFIG),
              *(root / "library/medanim").glob("*/assets.yaml")]
    tickets = sorted((root / "topics/dev-tickets").glob(f"{slug}-*.yaml"))
    for path in (*config, *tickets):
        if regular(path, root):
            files[path] = "text"
    wanted_shas: set[str] = set()
    for path in tickets:
        if not regular(path, root):
            continue
        ticket = parse(path.read_bytes()) or {}
        fixed_by = str(ticket.get("fixed_by") or "")
        if fixed_by.startswith("assets:"):
            wanted_shas.update(s for s in fixed_by.removeprefix("assets:").split(",")
                               if re.fullmatch(r"[0-9a-f]{64}", s))
        for row in (ticket.get("asset_fix_evidence") or {}).values():
            if isinstance(row, dict) and re.fullmatch(r"[0-9a-f]{64}", str(row.get("png") or "")):
                wanted_shas.add(str(row["png"]))
    if wanted_shas and (root / "cache/flux-retry").is_dir():
        for path in walk(root / "cache/flux-retry", root, skip_dirs=()):
            if path.suffix.lower() == ".png":
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() in wanted_shas:
                        files[path] = "stub"
    return files


def _mixed_newlines(data: bytes) -> bool:
    without_crlf = data.replace(b"\r\n", b"")
    return (b"\r\n" in data and b"\n" in without_crlf) or b"\r" in without_crlf


def write_member(path: Path, data: bytes, *, compress: bool = True) -> None:
    if path.suffix in {".yaml", ".yml"}:
        parse(data)
    elif path.suffix == ".json":
        json.loads(data)
    elif path.suffix == ".jsonl":
        for line in data.splitlines():
            if line.strip():
                json.loads(line)
    else:
        data.decode("utf-8")
    if compress and (len(data) >= COMPRESS_BYTES or _mixed_newlines(data)):
        path = path.with_suffix(path.suffix + ".xz")
        data = lzma.compress(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def code_digests(root: Path) -> dict[str, tuple[str, str]]:
    """Record source byte hashes for replay and their newline-normalized counterparts."""
    digests = {}
    for folder in CODE_DIRS:
        for path in walk(root / folder, root, skip_dirs=SKIP_DIRS - {"audio"}):
            if path.suffix.lower() not in CODE_TEXT:
                continue
            raw = path.read_bytes()
            digests[path.relative_to(root).as_posix()] = (
                hashlib.sha256(raw).hexdigest(),
                hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest(),
            )
    return digests


def _project_activity(data: bytes, slug: str, since: datetime, until: datetime) -> bytes:
    rows = []
    # A concurrent append can leave a partial last line in this read.
    for line in data.splitlines(keepends=True):
        if not line.endswith(b"\n") or not line.strip():
            continue
        row = json.loads(line)
        if row.get("slug") == slug and since <= datetime.fromisoformat(row["at"]) <= until:
            rows.append(line)
    return b"".join(rows)


def _capture(root: Path, slug: str, stage: Path, commit: str,
             activity_window: tuple[datetime, datetime] | None, agent_logs: tuple[str, ...]) -> None:
    captured_at = datetime.now(UTC).isoformat()
    files = members(root, slug)
    for name in agent_logs:
        if not re.fullmatch(r"\d{8}T\d{12}-(?:agy|claude|codex|omniroute)\.log", name):
            raise ValueError(f"invalid agent summary name: {name!r}")
        files[root / "topics/logs" / slug / name] = "text"
    if any(not regular(path, root) for path in files):
        raise ValueError("source project or queue is missing, or uses a symlink")
    before = {path: signature(path) for path in files}
    metadata = {"captured_at": captured_at, "code_version": commit,
                "source_root": str(root), "stubs": {}, "digests": {}, "mtimes_ns": {},
                "stored_as": {}, "code_digests": code_digests(root)}
    for path, kind in files.items():
        relative = path.relative_to(root)
        key = relative.as_posix()
        metadata["mtimes_ns"][key] = before[path][1]
        if kind == "stub":
            with path.open("rb") as stream:
                metadata["stubs"][key] = hashlib.file_digest(stream, "sha256").hexdigest()
            continue
        data = path.read_bytes()
        if kind == "queue":
            queue = parse(data)
            queue["entries"] = [entry for entry in queue["entries"] if entry["slug"] == slug]
            if len(queue["entries"]) != 1:
                raise ValueError(f"expected exactly one queue entry for {slug}")
            data = yaml.safe_dump(queue, allow_unicode=True, sort_keys=False).encode("utf-8")
        metadata["digests"][key] = hashlib.sha256(data).hexdigest()
        if kind == "render":
            relative = Path("render-metadata") / relative
        if len(relative.as_posix()) > 130:
            name = hashlib.sha256(key.encode()).hexdigest()
            relative = Path("long-paths") / (name + path.suffix)
        if relative.as_posix() != key:
            metadata["stored_as"][key] = relative.as_posix()
        write_member(stage / relative, data, compress=relative.name != "project.yaml")
    if activity_window:
        relative = Path("topics/logs/activity.jsonl")
        source = root / relative
        if not regular(source, root):
            raise ValueError("activity log is missing or uses a symlink")
        with source.open("rb") as stream:
            # Preserve the sampled prefix while the live factory continues appending.
            info = os.fstat(stream.fileno())
            data = _project_activity(stream.read(info.st_size), slug, *activity_window)
        key = relative.as_posix()
        metadata["digests"][key] = hashlib.sha256(data).hexdigest()
        metadata["mtimes_ns"][key] = info.st_mtime_ns
        metadata["activity_window"] = [bound.isoformat() for bound in activity_window]
        write_member(stage / relative, data)
    if ({path: kind for path, kind in files.items() if path.name not in agent_logs} != members(root, slug)
            or before != {path: signature(path) for path in files}):
        raise OSError("factory files changed during capture")
    (stage / "replay.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    project = parse((stage / "projects" / slug / "project.yaml").read_bytes())
    blocked = stage / "topics/logs" / slug / "blocked.txt"
    detail = blocked.read_text(encoding="utf-8").strip() if blocked.is_file() else ""
    symptom = " ".join(detail.split()) or f"Trạng thái ghi trong project.yaml là {project.get('state', 'chưa rõ')}."
    (stage / "SNAPSHOT.md").write_text(
        f"# Ảnh chụp {slug}\n\n"
        f"- Slug `{slug}`, revision `{project['active_revision']}`\n"
        f"- Thời điểm `{captured_at}`, commit `{commit}`\n\n"
        f"{symptom}\n\n"
        "File văn bản giữ nguyên byte, trừ hàng đợi được lọc theo slug. File lớn dùng XZ. "
        "Chỉ mục dựng và đường dẫn dài dùng tên lưu riêng trong replay.json. "
        "Replay khôi phục mtime và tạo stub rỗng cho media và tệp evidence chỉ lưu digest. Hàm SHA-256 trong "
        "test trả digest đo tại nguồn cho đúng stub còn nguyên. "
        "Hồ sơ duyệt và các phép đối chiếu digest giữ nguyên.\n",
        encoding="utf-8",
    )
    size = sum(path.stat().st_size for path in stage.rglob("*") if path.is_file())
    if size > MAX_CASE_BYTES:
        raise ValueError(f"snapshot is {size:,} bytes (limit {MAX_CASE_BYTES:,})")


def capture(root: Path, slug: str, destination: Path, *, commit: str,
            activity_window: tuple[datetime, datetime] | None = None, agent_logs: tuple[str, ...] = ()) -> None:
    root = root.resolve()
    safe_name(slug, "slug")
    if activity_window and (any(bound.utcoffset() is None for bound in activity_window)
                            or activity_window[0] > activity_window[1]):
        raise ValueError("activity window needs ordered timezone-aware timestamps")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(destination)
    for attempt in range(3):
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".capture-") as tmp:
            stage = Path(tmp) / "case"
            stage.mkdir()
            try:
                _capture(root, slug, stage, commit, activity_window, agent_logs)
            except (OSError, yaml.YAMLError, json.JSONDecodeError):
                if attempt == 2:
                    raise
                time.sleep(0.15)
            else:
                stage.rename(destination)
                return


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slug")
    parser.add_argument("--case", required=True)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--activity-window", nargs=2, type=datetime.fromisoformat, metavar=("SINCE", "UNTIL"))
    parser.add_argument("--agent-log", action="append", default=[], help="Include one named agent summary.")
    args = parser.parse_args()
    try:
        destination = CASES / safe_name(args.case, "case")
        safe_name(args.slug, "slug")
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=args.root, check=True, capture_output=True, text=True,
        ).stdout.strip()
        activity_window = tuple(args.activity_window) if args.activity_window else None
        capture(args.root, args.slug, destination, commit=commit, activity_window=activity_window,
                agent_logs=tuple(args.agent_log))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    print(destination)


if __name__ == "__main__":
    main()
