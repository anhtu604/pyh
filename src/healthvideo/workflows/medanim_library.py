"""Workflow operations and immutable doctor approval for the medical animation library."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from healthvideo.approver_pin import pin_path, verify_pin
from healthvideo.domain.medanim_library import (
    MedAnimApprovalRecord,
    MedAnimEntry,
    MedAnimRejectionRecord,
    validate_safe_relative_path,
)
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.storage.immutable import write_yaml_once
from healthvideo.visuals.medanim_assets import assert_safe_path, load_asset_catalog

_ANIM_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_PREVIEW_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_MEDANIM_LIBRARY_SUBDIR = Path("library") / "medanim"
_PUBLIC_MEDANIM_SUBDIR = Path("video") / "public" / "medanim"


def medanim_library_root(root: Path) -> Path:
    """Return the root directory containing reusable medical animation entries."""
    return root / _MEDANIM_LIBRARY_SUBDIR


def _validate_anim_id(anim_id: str) -> str:
    if not isinstance(anim_id, str) or not _ANIM_ID_RE.fullmatch(anim_id):
        raise LookupError(f"Mã hoạt cảnh không hợp lệ: {anim_id!r}")
    return anim_id


def _assert_inside(base: Path, target: Path) -> Path:
    assert_safe_path(base)
    assert_safe_path(target)
    if target.is_symlink():
        raise ValueError(f"Từ chối liên kết ngoài phạm vi thư viện: {target.name}")
    resolved_base = base.resolve()
    resolved_target = target.resolve(strict=False)
    if not resolved_target.is_relative_to(resolved_base):
        raise ValueError(f"Đường dẫn thoát khỏi thư mục thư viện: {target}")
    return resolved_target


def load_medanim_entry(path: Path, *, raw: dict[str, Any] | None = None) -> MedAnimEntry:
    """Resolve catalog IDs, while keeping inline legacy entries readable."""
    assert_safe_path(path)
    data = read_yaml(path) if raw is None else raw
    assets = data.get("assets")
    if isinstance(assets, list) and any(isinstance(item, str) for item in assets):
        if not all(isinstance(item, str) for item in assets) or len(set(assets)) != len(assets):
            raise ValueError("Asset references must be unique IDs, without inline metadata")
        catalog = {asset.id: asset for asset in load_asset_catalog(path.parent / "assets.yaml")}
        if any(asset_id not in catalog for asset_id in assets):
            raise ValueError("Unknown catalog asset ID")
        data = {**data, "assets": [catalog[asset_id] for asset_id in assets]}
    return MedAnimEntry.model_validate(data)


def _content_sha256(path: Path, *, raw: dict[str, Any] | None = None) -> str:
    """Legacy hashes stay byte-identical; references bind catalog provenance too."""
    assert_safe_path(path)
    if raw is None:
        try:
            raw = read_yaml(path)
        except (ValueError, TypeError, yaml.YAMLError):
            # A doctor can still reject malformed legacy YAML and retain its hash.
            return sha256_file(path)
    assets = raw.get("assets")
    if isinstance(assets, list) and any(isinstance(item, str) for item in assets):
        catalog_path = assert_safe_path(path.parent / "assets.yaml")
        if not catalog_path.is_file():
            return sha256_file(path)
        return hashlib.sha256(
            b"medanim-catalog-v1\0" + path.read_bytes() + b"\0" + catalog_path.read_bytes()
        ).hexdigest()
    return sha256_file(path)


def _entry_dir(root: Path, anim_id: str) -> Path:
    _validate_anim_id(anim_id)
    lib_root = medanim_library_root(root)
    if lib_root.is_symlink():
        raise ValueError("Thư mục library/medanim không được là symlink")
    candidate = lib_root / anim_id
    _assert_inside(lib_root, candidate)
    if not candidate.is_dir():
        raise LookupError(f"Không tìm thấy hoạt cảnh: {anim_id}")
    return candidate


def _asset_candidate_paths(root: Path, entry_dir: Path, anim_id: str, rel_file: str) -> tuple[Path, Path]:
    rel = validate_safe_relative_path(rel_file)
    posix_parts = PurePosixPath(rel).parts
    assets_dir = entry_dir / "assets"
    public_dir = root / _PUBLIC_MEDANIM_SUBDIR / anim_id
    return assets_dir.joinpath(*posix_parts), public_dir.joinpath(*posix_parts)


def verify_entry_assets(
    root: Path,
    entry_dir: Path,
    entry: MedAnimEntry,
) -> tuple[dict[str, str], dict[str, bool], list[str]]:
    """Verify every declared asset exists on disk and matches its declared SHA-256.

    Checks ``library/medanim/<id>/assets/<file>`` and/or
    ``video/public/medanim/<id>/<file>``. If both exist, both must match
    ``asset.sha256``.
    """
    actual_hashes: dict[str, str] = {}
    asset_ok: dict[str, bool] = {}
    errors: list[str] = []
    lib_assets_base = entry_dir / "assets"
    pub_assets_base = root / _PUBLIC_MEDANIM_SUBDIR / entry.id

    for asset in entry.assets:
        lib_path, pub_path = _asset_candidate_paths(root, entry_dir, entry.id, asset.file)
        existing: list[tuple[Path, Path]] = []
        for base, path in ((lib_assets_base, lib_path), (pub_assets_base, pub_path)):
            if path.is_symlink():
                errors.append(f"Asset là symlink không hợp lệ: {asset.file}")
                asset_ok[asset.file] = False
                continue
            try:
                resolved = _assert_inside(base, path)
            except ValueError as exc:
                errors.append(str(exc))
                asset_ok[asset.file] = False
                continue
            if resolved.is_file():
                existing.append((base, resolved))

        if asset.file in asset_ok and not asset_ok[asset.file]:
            continue
        if not existing:
            errors.append(
                f"Thiếu file tài sản {asset.file!r} trong library/medanim/{entry.id}/assets/ "
                f"hoặc video/public/medanim/{entry.id}/"
            )
            asset_ok[asset.file] = False
            continue

        digests = {sha256_file(resolved) for _, resolved in existing}
        if len(digests) != 1:
            errors.append(
                f"File {asset.file!r} giữa assets/ và video/public/medanim/{entry.id}/ không khớp nhau"
            )
            asset_ok[asset.file] = False
            continue

        digest = next(iter(digests))
        actual_hashes[asset.file] = digest
        if digest != asset.sha256:
            errors.append(
                f"SHA-256 không khớp cho {asset.file!r}: khai báo {asset.sha256}, thực tế {digest}"
            )
            asset_ok[asset.file] = False
        else:
            asset_ok[asset.file] = True

    return actual_hashes, asset_ok, errors


def _best_effort_disk_hashes(root: Path, entry_dir: Path, anim_id: str, raw: dict[str, Any]) -> dict[str, str]:
    """Read current disk SHA-256 values for any declared assets without assuming validity."""
    result: dict[str, str] = {}
    assets = raw.get("assets")
    if not isinstance(assets, list):
        return result
    if any(isinstance(item, str) for item in assets):
        try:
            assets = [asset.model_dump() for asset in load_medanim_entry(entry_dir / "animation.yaml").assets]
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            return result
    lib_assets_base = entry_dir / "assets"
    pub_assets_base = root / _PUBLIC_MEDANIM_SUBDIR / anim_id
    for item in assets:
        if not isinstance(item, dict) or not isinstance(item.get("file"), str):
            continue
        try:
            rel = validate_safe_relative_path(item["file"])
        except ValueError:
            continue
        lib_path, pub_path = _asset_candidate_paths(root, entry_dir, anim_id, rel)
        for base, path in ((lib_assets_base, lib_path), (pub_assets_base, pub_path)):
            if not path.is_symlink():
                try:
                    resolved = _assert_inside(base, path)
                except ValueError:
                    continue
                if resolved.is_file():
                    result[rel] = sha256_file(resolved)
                    break
    return result


def _unique_history_path(entry_dir: Path, now: datetime, suffix: str) -> Path:
    reviews_dir = entry_dir / "reviews"
    reviews_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.astimezone().strftime("%Y%m%dT%H%M%S%f")
    candidate = reviews_dir / f"{stamp}-{suffix}.yaml"
    counter = 1
    while candidate.exists():
        candidate = reviews_dir / f"{stamp}-{suffix}-{counter}.yaml"
        counter += 1
    return candidate


def _latest_rejection(entry_dir: Path) -> MedAnimRejectionRecord | None:
    reviews_dir = entry_dir / "reviews"
    if not reviews_dir.is_dir():
        return None
    for path in sorted(reviews_dir.glob("*-rejected*.yaml"), reverse=True):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            return MedAnimRejectionRecord.model_validate(read_yaml(path))
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            continue
    return None


def _preview_items(entry_dir: Path, anim_id: str, preview_frames: list[str]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for rel in preview_frames:
        posix = PurePosixPath(rel)
        target = entry_dir.joinpath(*posix.parts)
        exists = False
        if not target.is_symlink():
            try:
                exists = _assert_inside(entry_dir, target).is_file()
            except ValueError:
                exists = False
        items.append(
            {
                "name": posix.name,
                "path": rel,
                "url": f"/api/medanim/{anim_id}/preview/{rel}",
                "exists": exists,
            }
        )
    return items


def inspect_medanim_entry(root: Path, entry_dir: Path) -> dict[str, Any]:
    """Load, validate, verify asset hashes, and compute approval status for one library entry."""
    anim_id = entry_dir.name
    animation_path = entry_dir / "animation.yaml"
    approval_path = entry_dir / "doctor-approval.yaml"
    if not animation_path.is_file():
        raise LookupError(f"Thiếu animation.yaml trong {entry_dir}")

    content_sha256 = ""
    errors: list[str] = []
    raw_yaml: dict[str, Any] = {}
    entry: MedAnimEntry | None = None

    try:
        raw_yaml = read_yaml(animation_path)
        content_sha256 = _content_sha256(animation_path, raw=raw_yaml)
        entry = load_medanim_entry(animation_path, raw=raw_yaml)
        if entry.id != anim_id:
            raise ValueError(f"animation.yaml id {entry.id!r} không khớp tên thư mục {anim_id!r}")
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        if not content_sha256:
            try:
                content_sha256 = sha256_file(animation_path)
            except OSError:
                content_sha256 = ""
        errors.append(f"animation.yaml không hợp lệ: {exc}")

    approval_record: MedAnimApprovalRecord | None = None
    approval_parse_error: str | None = None
    has_approval_file = approval_path.is_file()
    if has_approval_file:
        try:
            approval_record = MedAnimApprovalRecord.model_validate(read_yaml(approval_path))
        except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
            approval_parse_error = f"doctor-approval.yaml không hợp lệ: {exc}"
            errors.append(approval_parse_error)

    rejection_record = _latest_rejection(entry_dir)

    actual_hashes: dict[str, str] = {}
    asset_ok: dict[str, bool] = {}
    if entry is not None:
        actual_hashes, asset_ok, asset_errors = verify_entry_assets(root, entry_dir, entry)
        errors.extend(asset_errors)
    else:
        actual_hashes = _best_effort_disk_hashes(root, entry_dir, anim_id, raw_yaml)

    reapproval_reasons: list[str] = []
    if has_approval_file:
        if approval_parse_error is not None or approval_record is None:
            status = "needs_reapproval"
            reapproval_reasons.append(approval_parse_error or "Bản duyệt trước không đọc được")
        elif entry is None:
            status = "needs_reapproval"
            reapproval_reasons.append("animation.yaml đã thay đổi hoặc không hợp lệ sau khi duyệt")
        else:
            if approval_record.anim_id != entry.id:
                reapproval_reasons.append("Mã hoạt cảnh không khớp bản duyệt")
            if approval_record.content_sha256 != content_sha256:
                reapproval_reasons.append("animation.yaml đã thay đổi sau khi bác sĩ duyệt")
            if approval_record.asset_sha256 != actual_hashes:
                reapproval_reasons.append("Tài sản hình/SVG đã thay đổi sau khi bác sĩ duyệt")
            if not entry.medical_audit.passed:
                reapproval_reasons.append("medical_audit.passed không còn là true")
            if any(not ok for ok in asset_ok.values()):
                reapproval_reasons.append("Một hoặc nhiều tài sản thiếu hoặc lệch SHA-256")
            status = "approved" if not reapproval_reasons else "needs_reapproval"
    elif errors:
        status = "invalid"
    elif (
        rejection_record is not None
        and rejection_record.content_sha256 == content_sha256
        and rejection_record.asset_sha256 == actual_hashes
    ):
        status = "rejected"
    else:
        status = "pending"

    if entry is not None:
        payload = entry.model_dump(mode="json")
        assets_view = [
            {**asset, "hash_ok": asset_ok.get(asset["file"], False)}
            for asset in payload["assets"]
        ]
        previews = _preview_items(entry_dir, entry.id, entry.preview_frames)
    else:
        payload = {
            "schema_version": str(raw_yaml.get("schema_version") or "1.0"),
            "id": anim_id,
            "title": str(raw_yaml.get("title") or anim_id),
            "category": str(raw_yaml.get("category") or ""),
            "summary": str(raw_yaml.get("summary") or ""),
            "target_duration_seconds": raw_yaml.get("target_duration_seconds") or 0,
            "compositions": raw_yaml.get("compositions") if isinstance(raw_yaml.get("compositions"), dict) else {},
            "sources": raw_yaml.get("sources") if isinstance(raw_yaml.get("sources"), list) else [],
            "steps": raw_yaml.get("steps") if isinstance(raw_yaml.get("steps"), list) else [],
            "medical_audit": raw_yaml.get("medical_audit") if isinstance(raw_yaml.get("medical_audit"), dict) else {},
            "open_issues": raw_yaml.get("open_issues") if isinstance(raw_yaml.get("open_issues"), list) else [],
        }
        assets_view = []
        previews = []

    return {
        **payload,
        "assets": assets_view,
        "preview_frames": previews,
        "status": status,
        "approved": status == "approved",
        "content_sha256": content_sha256,
        "asset_sha256": actual_hashes,
        "approval": approval_record.model_dump(mode="json") if approval_record is not None else None,
        "rejection": rejection_record.model_dump(mode="json") if rejection_record is not None else None,
        "reapproval_reasons": reapproval_reasons,
        "errors": errors,
    }


def list_medanim_library(root: Path) -> list[dict[str, Any]]:
    """List all medical animations in ``library/medanim/`` with live hash and approval status."""
    lib_root = medanim_library_root(root)
    if lib_root.is_symlink() or not lib_root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for child in sorted(lib_root.iterdir(), key=lambda p: p.name):
        if child.is_symlink() or not child.is_dir():
            continue
        if not _ANIM_ID_RE.fullmatch(child.name):
            continue
        try:
            _assert_inside(lib_root, child)
        except ValueError:
            continue
        if (child / "animation.yaml").is_file():
            entries.append(inspect_medanim_entry(root, child))
        elif _is_still_entry_dir(child):
            entries.append(inspect_medanim_still_entry(root, child))
    return entries


def approved_medanim_catalog(root: Path) -> list[dict[str, Any]]:
    """Return only entries whose immutable doctor approval matches current bytes on disk."""
    return [entry for entry in list_medanim_library(root) if entry.get("status") == "approved"]


def resolve_medanim_preview(root: Path, anim_id: str, name: str) -> Path:
    """Resolve a raster preview image inside ``library/medanim/<id>/`` safely."""
    entry_dir = _entry_dir(root, anim_id)
    cleaned = name.strip()
    if not cleaned or "\\" in cleaned or ":" in cleaned or cleaned.startswith("/"):
        raise LookupError("Tên ảnh preview không hợp lệ")
    posix = PurePosixPath(cleaned)
    if not posix.parts or ".." in posix.parts or posix.suffix.lower() not in _PREVIEW_EXTENSIONS:
        raise LookupError("Đường dẫn ảnh preview không hợp lệ")

    candidates: list[Path] = []
    if len(posix.parts) == 1:
        candidates.append(entry_dir / "previews" / posix.name)
        candidates.append(entry_dir / posix.name)
    else:
        candidates.append(entry_dir.joinpath(*posix.parts))

    animation_path = entry_dir / "animation.yaml"
    if animation_path.is_file():
        try:
            raw = read_yaml(animation_path)
            frames = raw.get("preview_frames") if isinstance(raw, dict) else None
            if isinstance(frames, list):
                for rel in frames:
                    if not isinstance(rel, str):
                        continue
                    try:
                        safe_rel = validate_safe_relative_path(rel, allowed_extensions=_PREVIEW_EXTENSIONS)
                    except ValueError:
                        continue
                    if safe_rel == cleaned or PurePosixPath(safe_rel).name == posix.name:
                        candidates.append(entry_dir.joinpath(*PurePosixPath(safe_rel).parts))
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            pass

    for candidate in candidates:
        if candidate.is_symlink():
            continue
        try:
            resolved = _assert_inside(entry_dir, candidate)
        except ValueError:
            continue
        if resolved.is_file() and resolved.suffix.lower() in _PREVIEW_EXTENSIONS:
            return resolved
    raise LookupError(f"Không tìm thấy ảnh preview {name!r} cho hoạt cảnh {anim_id!r}")


def approve_medanim_entry(
    root: Path,
    anim_id: str,
    *,
    reviewer: str,
    pin: str,
    note: str = "",
    pin_file: Path | None = None,
    now: datetime | None = None,
) -> MedAnimApprovalRecord:
    """Approve one medical animation entry once with doctor PIN and immutable hash binding."""
    target_pin_file = pin_path() if pin_file is None else pin_file
    if not verify_pin(pin, path=target_pin_file):
        raise PermissionError("PIN bác sĩ không đúng hoặc chưa được đặt.")

    clean_reviewer = str(reviewer or "").strip()
    if not clean_reviewer:
        raise ValueError("Cần nhập tên bác sĩ duyệt.")

    reviewed_at = (now or datetime.now().astimezone())
    if reviewed_at.utcoffset() is None:
        raise ValueError("Thời điểm duyệt phải có múi giờ.")

    entry_dir = _entry_dir(root, anim_id)
    animation_path = entry_dir / "animation.yaml"
    if _is_still_entry_dir(entry_dir):
        return _approve_still_entry(
            root, entry_dir, reviewer=clean_reviewer, note=note, reviewed_at=reviewed_at,
        )
    if animation_path.is_symlink() or not animation_path.is_file():
        raise LookupError(f"Thiếu animation.yaml cho {anim_id!r}")

    entry = load_medanim_entry(animation_path)
    if entry.id != anim_id:
        raise ValueError(f"animation.yaml id {entry.id!r} không khớp {anim_id!r}")
    if not entry.medical_audit.passed:
        raise ValueError("Không thể duyệt: medical_audit.passed phải là true.")

    actual_hashes, _, asset_errors = verify_entry_assets(root, entry_dir, entry)
    if asset_errors:
        raise ValueError("Không thể duyệt vì kiểm tra tài sản thất bại: " + "; ".join(asset_errors))

    for preview in entry.preview_frames:
        target = entry_dir.joinpath(*PurePosixPath(preview).parts)
        if target.is_symlink() or not _assert_inside(entry_dir, target).is_file():
            raise FileNotFoundError(f"Thiếu ảnh preview đã khai báo: {preview}")

    content_sha256 = _content_sha256(animation_path)
    asset_sha256 = {asset.file: actual_hashes[asset.file] for asset in entry.assets}
    approval_path = entry_dir / "doctor-approval.yaml"

    if approval_path.is_symlink():
        raise ValueError("doctor-approval.yaml không được là symlink")
    if approval_path.exists():
        try:
            existing = MedAnimApprovalRecord.model_validate(read_yaml(approval_path))
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            existing = None
        if (
            existing is not None
            and existing.anim_id == anim_id
            and existing.content_sha256 == content_sha256
            and existing.asset_sha256 == asset_sha256
        ):
            raise FileExistsError(f"Hoạt cảnh {anim_id!r} đã được duyệt cho phiên bản hiện tại.")
        superseded = _unique_history_path(entry_dir, reviewed_at, "superseded-approval")
        os.replace(approval_path, superseded)

    record = MedAnimApprovalRecord(
        anim_id=anim_id,
        reviewer=clean_reviewer,
        reviewed_at=reviewed_at,
        content_sha256=content_sha256,
        asset_sha256=asset_sha256,
        note=str(note or "").strip(),
    )
    write_yaml_once(approval_path, record.model_dump(mode="json"))
    return record


def reject_medanim_entry(
    root: Path,
    anim_id: str,
    *,
    reviewer: str,
    reason: str,
    pin: str,
    pin_file: Path | None = None,
    now: datetime | None = None,
) -> MedAnimRejectionRecord:
    """Reject a medical animation entry with doctor PIN and immutable audit record."""
    target_pin_file = pin_path() if pin_file is None else pin_file
    if not verify_pin(pin, path=target_pin_file):
        raise PermissionError("PIN bác sĩ không đúng hoặc chưa được đặt.")

    clean_reviewer = str(reviewer or "").strip()
    if not clean_reviewer:
        raise ValueError("Cần nhập tên bác sĩ từ chối.")
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise ValueError("Cần nhập lý do từ chối hoặc yêu cầu sửa.")

    reviewed_at = (now or datetime.now().astimezone())
    if reviewed_at.utcoffset() is None:
        raise ValueError("Thời điểm từ chối phải có múi giờ.")

    entry_dir = _entry_dir(root, anim_id)
    animation_path = entry_dir / "animation.yaml"
    if _is_still_entry_dir(entry_dir):
        content_sha256 = sha256_file(entry_dir / _STILL_CATALOG)
        asset_sha256 = _still_disk_hashes(entry_dir)
    else:
        if animation_path.is_symlink() or not animation_path.is_file():
            raise LookupError(f"Thiếu animation.yaml cho {anim_id!r}")
        content_sha256 = _content_sha256(animation_path)
        try:
            raw_yaml = read_yaml(animation_path)
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            raw_yaml = {}
        asset_sha256 = _best_effort_disk_hashes(root, entry_dir, anim_id, raw_yaml)

    approval_path = entry_dir / "doctor-approval.yaml"
    if approval_path.is_symlink():
        raise ValueError("doctor-approval.yaml không được là symlink")
    if approval_path.exists():
        superseded = _unique_history_path(entry_dir, reviewed_at, "superseded-approval")
        os.replace(approval_path, superseded)

    record = MedAnimRejectionRecord(
        anim_id=anim_id,
        reviewer=clean_reviewer,
        reviewed_at=reviewed_at,
        reason=clean_reason,
        content_sha256=content_sha256,
        asset_sha256=asset_sha256,
    )
    rejection_path = _unique_history_path(entry_dir, reviewed_at, "rejected")
    write_yaml_once(rejection_path, record.model_dump(mode="json"))
    return record


# ---------------------------------------------------------------------------
# Bộ ảnh tĩnh có giấy phép: thư mục chỉ có ``assets.yaml`` (vd. hiv-exposure).
# Duyệt bằng đúng cơ chế hoạt cảnh: ``doctor-approval.yaml`` (PIN bác sĩ) gắn
# content_sha256 = SHA-256 của assets.yaml và asset_sha256 = SHA-256 từng ảnh.

_STILL_CATALOG = "assets.yaml"


def _is_still_entry_dir(entry_dir: Path) -> bool:
    """Return True for a licensed still-image set (``assets.yaml`` without ``animation.yaml``)."""
    animation = entry_dir / "animation.yaml"
    catalog = entry_dir / _STILL_CATALOG
    return (
        not animation.exists()
        and not animation.is_symlink()
        and not catalog.is_symlink()
        and catalog.is_file()
    )


def _verify_still_assets(
    entry_dir: Path, records: tuple[Any, ...],
) -> tuple[dict[str, str], dict[str, bool], list[str]]:
    """Check each image next to ``assets.yaml`` exists, stays inside and matches its SHA-256."""
    actual: dict[str, str] = {}
    ok: dict[str, bool] = {}
    errors: list[str] = []
    for record in records:
        target = entry_dir.joinpath(*PurePosixPath(record.file).parts)
        if target.is_symlink():
            errors.append(f"Ảnh là symlink không hợp lệ: {record.file}")
            ok[record.file] = False
            continue
        try:
            resolved = _assert_inside(entry_dir, target)
        except ValueError as exc:
            errors.append(str(exc))
            ok[record.file] = False
            continue
        if not resolved.is_file():
            errors.append(f"Thiếu file ảnh {record.file!r} trong library/medanim/{entry_dir.name}/")
            ok[record.file] = False
            continue
        digest = sha256_file(resolved)
        actual[record.file] = digest
        ok[record.file] = digest == record.sha256
        if not ok[record.file]:
            errors.append(f"SHA-256 không khớp cho {record.file!r}: khai báo {record.sha256}, thực tế {digest}")
        if record.retrieved_at is None:
            errors.append(f"Ảnh {record.id} thiếu retrieved_at (ngày lấy)")
    return actual, ok, errors


def _still_disk_hashes(entry_dir: Path) -> dict[str, str]:
    """Best-effort current hashes of files declared by ``assets.yaml`` (for rejection records)."""
    try:
        raw = read_yaml(entry_dir / _STILL_CATALOG)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return {}
    items = raw.get("assets") if isinstance(raw, dict) else None
    result: dict[str, str] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("file"), str):
            continue
        try:
            rel = validate_safe_relative_path(item["file"])
            target = entry_dir.joinpath(*PurePosixPath(rel).parts)
            if target.is_symlink():
                continue
            resolved = _assert_inside(entry_dir, target)
        except ValueError:
            continue
        if resolved.is_file():
            result[rel] = sha256_file(resolved)
    return result


def inspect_medanim_still_entry(root: Path, entry_dir: Path) -> dict[str, Any]:
    """Validate a still-image set and compute its doctor approval status like an animation entry."""
    del root  # Still images live next to assets.yaml; no video/public mirror is involved.
    anim_id = entry_dir.name
    catalog_path = entry_dir / _STILL_CATALOG
    approval_path = entry_dir / "doctor-approval.yaml"
    errors: list[str] = []
    try:
        content_sha256 = sha256_file(catalog_path)
    except OSError as exc:
        content_sha256 = ""
        errors.append(f"Không đọc được assets.yaml: {exc}")
    records: tuple[Any, ...] = ()
    try:
        records = load_asset_catalog(catalog_path)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        errors.append(f"assets.yaml không hợp lệ: {exc}")
    if records:
        actual_hashes, asset_ok, asset_errors = _verify_still_assets(entry_dir, records)
        errors.extend(asset_errors)
    else:
        actual_hashes, asset_ok = _still_disk_hashes(entry_dir), {}

    approval_record: MedAnimApprovalRecord | None = None
    approval_parse_error: str | None = None
    has_approval_file = approval_path.is_file()
    if has_approval_file:
        try:
            approval_record = MedAnimApprovalRecord.model_validate(read_yaml(approval_path))
        except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
            approval_parse_error = f"doctor-approval.yaml không hợp lệ: {exc}"
            errors.append(approval_parse_error)
    rejection_record = _latest_rejection(entry_dir)

    reapproval_reasons: list[str] = []
    if has_approval_file:
        if approval_parse_error is not None or approval_record is None:
            reapproval_reasons.append(approval_parse_error or "Bản duyệt trước không đọc được")
        elif not records:
            reapproval_reasons.append("assets.yaml đã thay đổi hoặc không hợp lệ sau khi duyệt")
        else:
            if approval_record.anim_id != anim_id:
                reapproval_reasons.append("Mã thư mục ảnh không khớp bản duyệt")
            if approval_record.content_sha256 != content_sha256:
                reapproval_reasons.append("assets.yaml đã thay đổi sau khi bác sĩ duyệt")
            if approval_record.asset_sha256 != actual_hashes:
                reapproval_reasons.append("Ảnh đã thay đổi sau khi bác sĩ duyệt")
            if errors:
                reapproval_reasons.append("Một hoặc nhiều ảnh thiếu, lệch SHA-256 hoặc thiếu ngày lấy")
        status = "approved" if not reapproval_reasons else "needs_reapproval"
    elif errors:
        status = "invalid"
    elif (
        rejection_record is not None
        and rejection_record.content_sha256 == content_sha256
        and rejection_record.asset_sha256 == actual_hashes
    ):
        status = "rejected"
    else:
        status = "pending"

    raster = [
        record.file for record in records
        if PurePosixPath(record.file).suffix.lower() in _PREVIEW_EXTENSIONS
    ]
    return {
        "schema_version": "1.0",
        "kind": "still_assets",
        "id": anim_id,
        "title": anim_id,
        "category": "",
        "summary": f"Bộ {len(records)} ảnh tĩnh có giấy phép (assets.yaml), không có hoạt cảnh.",
        "target_duration_seconds": 0,
        "compositions": {},
        "sources": [],
        "steps": [],
        "medical_audit": None,
        "open_issues": [],
        "assets": [
            {**record.model_dump(mode="json"), "hash_ok": asset_ok.get(record.file, False)}
            for record in records
        ],
        "preview_frames": _preview_items(entry_dir, anim_id, raster),
        "status": status,
        "approved": status == "approved",
        "content_sha256": content_sha256,
        "asset_sha256": actual_hashes,
        "approval": approval_record.model_dump(mode="json") if approval_record is not None else None,
        "rejection": rejection_record.model_dump(mode="json") if rejection_record is not None else None,
        "reapproval_reasons": reapproval_reasons,
        "errors": errors,
    }


def _approve_still_entry(
    root: Path,
    entry_dir: Path,
    *,
    reviewer: str,
    note: str,
    reviewed_at: datetime,
) -> MedAnimApprovalRecord:
    """Doctor approval (PIN already verified) bound to assets.yaml bytes and every image hash."""
    del root
    anim_id = entry_dir.name
    records = load_asset_catalog(entry_dir / _STILL_CATALOG)
    actual_hashes, _, asset_errors = _verify_still_assets(entry_dir, records)
    if asset_errors:
        raise ValueError("Không thể duyệt vì kiểm tra ảnh thất bại: " + "; ".join(asset_errors))
    content_sha256 = sha256_file(entry_dir / _STILL_CATALOG)
    asset_sha256 = {record.file: actual_hashes[record.file] for record in records}
    approval_path = entry_dir / "doctor-approval.yaml"
    if approval_path.is_symlink():
        raise ValueError("doctor-approval.yaml không được là symlink")
    if approval_path.exists():
        try:
            existing = MedAnimApprovalRecord.model_validate(read_yaml(approval_path))
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            existing = None
        if (
            existing is not None
            and existing.anim_id == anim_id
            and existing.content_sha256 == content_sha256
            and existing.asset_sha256 == asset_sha256
        ):
            raise FileExistsError(f"Bộ ảnh {anim_id!r} đã được duyệt cho phiên bản hiện tại.")
        superseded = _unique_history_path(entry_dir, reviewed_at, "superseded-approval")
        os.replace(approval_path, superseded)
    record = MedAnimApprovalRecord(
        anim_id=anim_id,
        reviewer=reviewer,
        reviewed_at=reviewed_at,
        content_sha256=content_sha256,
        asset_sha256=asset_sha256,
        note=str(note or "").strip(),
    )
    write_yaml_once(approval_path, record.model_dump(mode="json"))
    return record


# ---------------------------------------------------------------------------
# Phân cảnh dùng ảnh có nguồn: khớp chủ đề, dàn ảnh đã duyệt, báo thiếu ảnh.

MEDANIM_LIBRARY_REPORT = "reviews/medanim-library.yaml"

# Từ khóa khớp chủ đề theo từng token trong mã thư mục/ảnh (tiếng Anh -> lời đọc tiếng Việt).
_TERMS_BY_TOKEN: dict[str, tuple[str, ...]] = {
    "hiv": ("hiv",),
    "exposure": ("phơi nhiễm",),
    "kidney": ("thận",),
    "liver": ("gan",),
    "enzyme": ("men gan", "alt", "ast"),
    "alveolar": ("phế nang", "phổi"),
    "alveoli": ("phế nang",),
    "lung": ("phổi",),
    "gas": ("trao đổi khí",),
    "atherosclerotic": ("xơ vữa",),
    "plaque": ("mảng xơ vữa",),
    "macrophage": ("đại thực bào",),
    "phagocytosis": ("thực bào",),
    "skin": ("da", "biểu bì", "trung bì"),
    "epidermis": ("biểu bì",),
    "dermis": ("trung bì",),
    "syringe": ("kim tiêm", "ống tiêm"),
    "mucosa": ("niêm mạc",),
    "epithelium": ("biểu mô", "niêm mạc"),
    "squamous": ("biểu mô lát",),
    "columnar": ("biểu mô trụ",),
    "goblet": ("tế bào đài",),
    "virion": ("virus", "vi rút"),
    "blood": ("máu",),
    "vessel": ("mạch máu",),
    "red": ("hồng cầu",),
    "lobule": ("tiểu thùy",),
    "gallbladder": ("túi mật",),
    "bile": ("mật",),
    "digestive": ("tiêu hóa",),
    "hepatocyte": ("tế bào gan",),
    "hepatic": ("gan",),
    "mitochondria": ("ty thể",),
    "heart": ("tim",),
    "muscle": ("cơ vân",),
    "platelet": ("tiểu cầu",),
    "monocyte": ("bạch cầu đơn nhân",),
    "capillary": ("mao mạch",),
    "erythrocyte": ("hồng cầu",),
}
_GENERIC_TOKENS = frozenset({
    "anatomy", "exchange", "leak", "rupture", "cell", "section", "cross", "system",
    "overview", "human", "niaid", "servier", "dbcls", "reactome", "bioicons", "assets",
})


def _norm_text(text: object) -> str:
    return unicodedata.normalize("NFC", str(text or "")).casefold()


def _has_term(normalized_text: str, term: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", normalized_text) is not None


def _token_terms(identifier: str, *, raw_fallback: bool) -> tuple[str, ...]:
    terms: list[str] = []
    for token in str(identifier or "").casefold().split("-"):
        if token in _TERMS_BY_TOKEN:
            terms.extend(_TERMS_BY_TOKEN[token])
        elif raw_fallback and token not in _GENERIC_TOKENS and len(token) >= 4 and token.isalpha():
            terms.append(token)
    return tuple(dict.fromkeys(_norm_text(term) for term in terms))


def entry_topic_terms(entry_id: str) -> tuple[str, ...]:
    """Keywords/organs (Vietnamese) a script must mention for a library entry to be relevant."""
    return _token_terms(entry_id, raw_fallback=True)


def revision_topic_text(revision_root: Path) -> str:
    """Topic title/question and every narration line of the revision's script."""
    parts: list[str] = []
    for rel, keys in (("topic/card.yaml", ("title", "question")), ("script/script.yaml", ("title",))):
        path = revision_root / rel
        if not path.is_file():
            continue
        try:
            data = read_yaml(path)
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        parts.extend(str(data.get(key) or "") for key in keys)
        for line in data.get("lines") or []:
            if isinstance(line, dict):
                parts.append(str(line.get("text") or ""))
    return "\n".join(part for part in parts if part)


_MATCH_ASSET_FIELDS = (
    "id", "file", "attribution", "role", "author", "license", "license_url", "source_page", "retrieved_at",
)


def _match_item(root: Path, entry: dict[str, Any], hits: list[str], normalized: str) -> dict[str, Any]:
    entry_id = str(entry.get("id"))
    catalog = medanim_library_root(root) / entry_id / _STILL_CATALOG
    assets = []
    for asset in entry.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        key = str(asset.get("id") or PurePosixPath(str(asset.get("file") or "")).stem)
        assets.append({
            **{name: asset.get(name) for name in _MATCH_ASSET_FIELDS},
            "matched_terms": [t for t in _token_terms(key, raw_fallback=False) if _has_term(normalized, t)],
        })
    return {
        "id": entry_id,
        "kind": entry.get("kind") or "animation",
        "status": entry.get("status"),
        "matched_terms": hits,
        "catalog": f"library/medanim/{entry_id}/{_STILL_CATALOG}" if catalog.is_file() else None,
        "compositions": entry.get("compositions") or {},
        "assets": assets,
    }


def match_library_entries(
    root: Path, text: str, *, entries: list[dict[str, Any]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Split topic-matched library entries into doctor-approved and not-approved (unusable)."""
    entries = list_medanim_library(root) if entries is None else entries
    normalized = _norm_text(text)
    approved: list[dict[str, Any]] = []
    unapproved: list[dict[str, Any]] = []
    for entry in entries:
        hits = [term for term in entry_topic_terms(str(entry.get("id"))) if _has_term(normalized, term)]
        if not hits:
            continue
        item = _match_item(root, entry, hits, normalized)
        (approved if entry.get("status") == "approved" else unapproved).append(item)

    def order(item: dict[str, Any]) -> tuple[int, str]:
        return -len(item["matched_terms"]), item["id"]

    return {"approved": sorted(approved, key=order), "unapproved": sorted(unapproved, key=order)}


def _unapproved_assets_in_use(revision_root: Path, approved_sha: set[str]) -> list[dict[str, Any]]:
    """Catalog images used by storyboard shots whose bytes are not in any approved library entry."""
    board_path = revision_root / "storyboard/storyboard.yaml"
    catalog_path = revision_root / "assets/r5/catalog.yaml"
    if not board_path.is_file() or not catalog_path.is_file():
        return []
    try:
        board = read_yaml(board_path)
        catalog = read_yaml(catalog_path)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return []
    scenes_by_path: dict[str, list[str]] = {}
    scenes = board.get("scenes") if isinstance(board, dict) else None
    records = catalog.get("assets") if isinstance(catalog, dict) else None
    for scene in scenes if isinstance(scenes, list) else []:
        if not isinstance(scene, dict):
            continue
        for shot in scene.get("shots") or []:
            for path in (shot.get("asset_paths") or []) if isinstance(shot, dict) else []:
                if isinstance(path, str) and str(scene.get("id")) not in scenes_by_path.setdefault(path, []):
                    scenes_by_path[path].append(str(scene.get("id")))
    result = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or record.get("file") not in scenes_by_path:
            continue
        if record.get("sha256") in approved_sha:
            continue
        result.append({
            "id": record.get("id"),
            "file": record.get("file"),
            "author": record.get("author"),
            "license": record.get("license"),
            "scenes": scenes_by_path[record["file"]],
        })
    return result


def build_library_report(
    root: Path,
    revision_root: Path,
    *,
    revision: str | None = None,
    entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Approved/unapproved topic matches, missing-image flag and unapproved images in use."""
    entries = list_medanim_library(root) if entries is None else entries
    matches = match_library_entries(root, revision_topic_text(revision_root), entries=entries)
    approved_sha = {
        str(asset.get("sha256"))
        for entry in entries if entry.get("status") == "approved"
        for asset in entry.get("assets") or [] if isinstance(asset, dict) and asset.get("sha256")
    }
    missing = not matches["approved"]
    in_use = _unapproved_assets_in_use(revision_root, approved_sha)
    notes: list[str] = []
    if missing:
        pending = ", ".join(item["id"] for item in matches["unapproved"])
        notes.append(
            "Chủ đề chưa có ảnh thư viện được bác sĩ duyệt"
            + (f" (khớp nhưng chưa duyệt: {pending})" if pending else "")
            + "; cần luồng tìm ảnh mới có giấy phép mở và bác sĩ duyệt danh sách trước khi dùng."
        )
    if in_use:
        notes.append(
            "Storyboard đang dùng ảnh không thuộc mục thư viện đã duyệt: "
            + ", ".join(str(item["id"]) for item in in_use)
        )
    return {
        "schema_version": "1.0",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "revision": revision or revision_root.name,
        "approved_matches": matches["approved"],
        "unapproved_matches": matches["unapproved"],
        "missing_images": missing,
        "unapproved_in_use": in_use,
        "staged": [],
        "notes": notes,
    }


def prepare_storyboard_library(root: Path, project_dir: Path, *, stage: bool = True) -> dict[str, Any]:
    """Stage approved, topic-matched library images into ``assets/r5/catalog.yaml`` and write the report.

    Staging reuses ``stage_r5_assets`` (license/provenance/SHA-256 checks, catalog merge)
    so the catalog keeps its existing schema. Unapproved entries are never staged.
    """
    from healthvideo.storage.project_layout import resolve_project_layout
    from healthvideo.workflows.adopt_r5 import r5_active, stage_r5_assets
    from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT

    layout = resolve_project_layout(project_dir)
    revision_root = layout.artifact_root
    report = build_library_report(root, revision_root, revision=layout.manifest.active_revision)
    staged: list[dict[str, Any]] = []
    notes: list[str] = list(report["notes"])
    if stage and report["approved_matches"]:
        if not r5_active(revision_root):
            notes.append("Revision không dùng chuẩn R5: không dàn assets/r5/catalog.yaml, chỉ liệt kê ảnh đã duyệt.")
        elif (revision_root / MEDICAL_APPROVAL_ARTIFACT).exists():
            notes.append("Revision đã duyệt y khoa: không dàn thêm ảnh (cần mở lại cổng hoặc revision mới).")
        else:
            for item in report["approved_matches"]:
                if not item["catalog"]:
                    notes.append(f"{item['id']}: hoạt cảnh không có assets.yaml để dàn ảnh; dùng composition của mục.")
                    continue
                ids = [a["id"] for a in item["assets"] if a.get("id") and a.get("retrieved_at")]
                if not ids:
                    continue
                try:
                    result = stage_r5_assets(root, project_dir, catalog=Path(item["catalog"]), asset_ids=ids)
                except (OSError, ValueError) as exc:
                    notes.append(f"Không dàn được ảnh {item['id']}: {exc}")
                    continue
                staged.extend({**row, "library_entry": item["id"]} for row in result["staged"])
    report["staged"] = staged
    report["notes"] = notes
    write_yaml_atomic(revision_root / MEDANIM_LIBRARY_REPORT, report)
    return report


def _credit_line(asset: dict[str, Any]) -> str:
    bits = [str(asset.get("author") or "?"), str(asset.get("license") or "?")]
    if asset.get("retrieved_at"):
        bits.append(f"lấy ngày {asset['retrieved_at']}")
    return " · ".join(bits)


def library_prompt_block(report: dict[str, Any]) -> str:
    """Markdown block for the storyboard_design agent: approved images, unusable entries, gaps."""
    staged = {row.get("id"): row.get("file") for row in report.get("staged") or []}
    rows = ["## Thư viện ảnh giải phẫu có nguồn (library/medanim) cho chủ đề này"]
    approved = report.get("approved_matches") or []
    if approved:
        rows.append(
            "Ảnh dưới đây đã được bác sĩ duyệt. Cảnh cơ chế/giải phẫu ưu tiên dùng các ảnh này, không dùng FLUX. "
            "Tác giả, giấy phép, ngày lấy chỉ lấy từ catalog; không tự gõ credit."
        )
        for item in approved:
            terms = ", ".join(item.get("matched_terms") or [])
            rows.append(f"- Mục `{item['id']}` (khớp: {terms})")
            for asset in item.get("assets") or []:
                path = staged.get(asset.get("id"))
                where = f"`{path}`" if path else f"`library/medanim/{item['id']}/{asset.get('file')}` (chưa dàn)"
                name = asset.get("attribution") or asset.get("id") or asset.get("file")
                hit = f" — khớp lời: {', '.join(asset['matched_terms'])}" if asset.get("matched_terms") else ""
                rows.append(f"  - {where}: {name} — {_credit_line(asset)}{hit}. Dùng cho: {asset.get('role') or '—'}")
    else:
        rows.append(
            "Chưa có mục thư viện nào được bác sĩ duyệt khớp chủ đề. Không tự chọn ảnh thư viện chưa duyệt; "
            "xưởng đã ghi thiếu ảnh vào `" + MEDANIM_LIBRARY_REPORT + "`."
        )
    unapproved = report.get("unapproved_matches") or []
    if unapproved:
        rows.append(
            "Mục khớp chủ đề nhưng CHƯA được bác sĩ duyệt (KHÔNG dùng): "
            + ", ".join(f"`{item['id']}` ({item.get('status')})" for item in unapproved)
        )
    for note in report.get("notes") or []:
        rows.append(f"- Ghi chú xưởng: {note}")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    """``python -m healthvideo.workflows.medanim_library <project>``: stage approved images, print block."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("Cách dùng: python -m healthvideo.workflows.medanim_library <thư mục project>", file=sys.stderr)
        return 2
    project_dir = Path(args[0]).resolve()
    if project_dir.parent.name != "projects" or not (project_dir / "project.yaml").is_file():
        print(f"Không phải thư mục project: {project_dir}", file=sys.stderr)
        return 2
    report = prepare_storyboard_library(project_dir.parent.parent, project_dir)
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8")
    print(library_prompt_block(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
