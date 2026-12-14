"""Licensed still-image sets in library/medanim and their use by storyboard_design (FX2 việc 3)."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from healthvideo.approver_pin import set_pin
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.visuals.medanim_assets import load_asset_catalog
from healthvideo.workflows import storyboard_design
from healthvideo.workflows.factory_standards import pin_standards
from healthvideo.workflows.medanim_library import (
    MEDANIM_LIBRARY_REPORT,
    approve_medanim_entry,
    approved_medanim_catalog,
    build_library_report,
    entry_topic_terms,
    library_prompt_block,
    list_medanim_library,
    match_library_entries,
    prepare_storyboard_library,
    reject_medanim_entry,
    resolve_medanim_preview,
)

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
PIN = "918273"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _asset(asset_id: str, data: bytes, *, retrieved_at: str | None = "2026-12-13") -> dict:
    return {
        "id": asset_id,
        "file": f"{asset_id}.png",
        "source_page": f"https://smart.servier.com/smart_image/{asset_id}/",
        "original_url": f"https://smart.servier.com/wp-content/uploads/2016/10/{asset_id}.png",
        "author": "Servier Medical Art (Laboratoires Servier)",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "attribution": f"Ảnh {asset_id}",
        "sha256": hashlib.sha256(data).hexdigest(),
        "role": "Mặt cắt dùng cho cảnh cơ chế",
        "retrieved_at": retrieved_at,
        "transformations": None,
        "license_evidence": None,
    }


def _still_entry(root: Path, entry_id: str, asset_ids: tuple[str, ...], **kwargs) -> Path:
    entry_dir = root / "library" / "medanim" / entry_id
    entry_dir.mkdir(parents=True, exist_ok=True)
    records = []
    for asset_id in asset_ids:
        data = f"\x89PNG\r\n\x1a\n{asset_id}".encode()
        (entry_dir / f"{asset_id}.png").write_bytes(data)
        records.append(_asset(asset_id, data, **kwargs))
    write_yaml_atomic(entry_dir / "assets.yaml", {"assets": records})
    return entry_dir


def _pin(root: Path) -> Path:
    pin_file = root / "config" / "approver-pin.json"
    set_pin(PIN, path=pin_file)
    return pin_file


def _approve(root: Path, entry_id: str, pin_file: Path):
    return approve_medanim_entry(root, entry_id, reviewer="BS An", pin=PIN, pin_file=pin_file, now=NOW)


def _project(root: Path, text: str, *, slug: str = "phoi-nhiem-hiv", r5: bool = True) -> Path:
    project_dir = root / "projects" / slug
    rev = project_dir / "revisions" / "001"
    for sub in ("topic", "evidence", "script", "storyboard", "assets", "reviews", "workflow"):
        (rev / sub).mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(rev / "topic" / "card.yaml", {"slug": slug, "title": "Phơi nhiễm", "question": "Làm gì?"})
    write_yaml_atomic(rev / "evidence" / "ledger.yaml", {"claims": [{"id": "C01"}], "records": []})
    write_yaml_atomic(rev / "script" / "script.yaml", {
        "schema_version": "2.0", "title": "Kịch bản",
        "lines": [{"id": "N01", "text": text, "claim_id": "C01"}],
    })
    manifest = ProjectManifestV2(slug=slug, state=WorkflowState.DRAFT_READY, active_revision="001")
    write_yaml_atomic(project_dir / "project.yaml", manifest.model_dump(mode="json"))
    if r5:
        pin_standards(root, project_dir, quality_profile="r5_v1")
    else:
        pin_standards(root, project_dir)
    return project_dir


# --- Bộ ảnh tĩnh: liệt kê, duyệt bằng PIN, mất hiệu lực khi đổi byte -----------------


def test_still_asset_set_is_listed_and_approved_with_doctor_pin(tmp_path: Path) -> None:
    entry_dir = _still_entry(tmp_path, "hiv-exposure", ("servier-skin", "servier-hiv-virion"))
    pin_file = _pin(tmp_path)

    (item,) = list_medanim_library(tmp_path)
    assert item["kind"] == "still_assets"
    assert item["status"] == "pending", item["errors"]
    assert item["medical_audit"] is None
    assert [p["name"] for p in item["preview_frames"]] == ["servier-skin.png", "servier-hiv-virion.png"]
    assert resolve_medanim_preview(tmp_path, "hiv-exposure", "servier-skin.png") == (
        entry_dir / "servier-skin.png").resolve()
    assert approved_medanim_catalog(tmp_path) == []

    with pytest.raises(PermissionError):
        approve_medanim_entry(tmp_path, "hiv-exposure", reviewer="BS An", pin="000000", pin_file=pin_file, now=NOW)
    record = _approve(tmp_path, "hiv-exposure", pin_file)
    assert record.content_sha256 == sha256_file(entry_dir / "assets.yaml")
    assert record.asset_sha256 == {
        "servier-skin.png": sha256_file(entry_dir / "servier-skin.png"),
        "servier-hiv-virion.png": sha256_file(entry_dir / "servier-hiv-virion.png"),
    }
    assert [entry["id"] for entry in approved_medanim_catalog(tmp_path)] == ["hiv-exposure"]
    with pytest.raises(FileExistsError):
        _approve(tmp_path, "hiv-exposure", pin_file)

    # Editing provenance in assets.yaml revokes the approval.
    raw = read_yaml(entry_dir / "assets.yaml")
    raw["assets"][0]["attribution"] = "Đổi tên thẻ nguồn"
    write_yaml_atomic(entry_dir / "assets.yaml", raw)
    assert list_medanim_library(tmp_path)[0]["status"] == "needs_reapproval"
    assert approved_medanim_catalog(tmp_path) == []

    _approve(tmp_path, "hiv-exposure", pin_file)
    assert list((entry_dir / "reviews").glob("*-superseded-approval*.yaml"))
    assert approved_medanim_catalog(tmp_path)

    # Changing image bytes revokes it too.
    (entry_dir / "servier-skin.png").write_bytes(b"\x89PNG\r\n\x1a\nchanged")
    assert list_medanim_library(tmp_path)[0]["status"] == "needs_reapproval"
    assert approved_medanim_catalog(tmp_path) == []


def test_still_asset_set_without_retrieval_date_cannot_be_approved(tmp_path: Path) -> None:
    _still_entry(tmp_path, "kidney-anatomy", ("servier-kidney",), retrieved_at=None)
    pin_file = _pin(tmp_path)
    item = list_medanim_library(tmp_path)[0]
    assert item["status"] == "invalid"
    assert any("retrieved_at" in error for error in item["errors"])
    with pytest.raises(ValueError, match="retrieved_at"):
        _approve(tmp_path, "kidney-anatomy", pin_file)
    assert not (tmp_path / "library/medanim/kidney-anatomy/doctor-approval.yaml").exists()


def test_still_asset_set_rejection_binds_current_hashes(tmp_path: Path) -> None:
    entry_dir = _still_entry(tmp_path, "liver-anatomy", ("servier-liver",))
    pin_file = _pin(tmp_path)
    _approve(tmp_path, "liver-anatomy", pin_file)
    before = list_medanim_library(tmp_path)[0]
    rejected = reject_medanim_entry(
        tmp_path, "liver-anatomy", reviewer="BS An", reason="Ảnh chưa đúng", pin=PIN, pin_file=pin_file, now=NOW,
    )
    assert rejected.content_sha256 == before["content_sha256"]
    assert rejected.asset_sha256 == before["asset_sha256"]
    assert not (entry_dir / "doctor-approval.yaml").exists()
    assert list_medanim_library(tmp_path)[0]["status"] == "rejected"


def test_real_still_sets_have_valid_provenance_and_are_not_auto_approved() -> None:
    items = {item["id"]: item for item in list_medanim_library(REPO_ROOT)}
    for entry_id in ("hiv-exposure", "kidney-anatomy", "liver-anatomy"):
        item = items[entry_id]
        assert item["kind"] == "still_assets"
        assert item["errors"] == []
        # Only a doctor PIN approval may flip this; the factory never writes it.
        assert item["status"] in {"pending", "approved", "rejected", "needs_reapproval"}
        assert all(asset["author"] and asset["license"] and asset["retrieved_at"] for asset in item["assets"])
    hiv = items["hiv-exposure"]
    assert len(hiv["assets"]) == 10
    assert all(asset["attribution"] for asset in hiv["assets"])


# --- Khớp chủ đề, dàn ảnh đã duyệt, báo thiếu ảnh -------------------------------------


def test_topic_terms_and_matching_only_offer_approved_entries(tmp_path: Path) -> None:
    assert entry_topic_terms("hiv-exposure") == ("hiv", "phơi nhiễm")
    assert entry_topic_terms("kidney-anatomy") == ("thận",)
    assert "men gan" in entry_topic_terms("liver-enzyme-leak")

    _still_entry(tmp_path, "hiv-exposure", ("servier-skin",))
    _still_entry(tmp_path, "kidney-anatomy", ("servier-kidney",))
    pin_file = _pin(tmp_path)
    _approve(tmp_path, "kidney-anatomy", pin_file)

    text = "Phơi nhiễm HIV qua vết trầy ở da. Thận không liên quan? Có, thận lọc máu."
    result = match_library_entries(tmp_path, text)
    assert [item["id"] for item in result["approved"]] == ["kidney-anatomy"]
    assert [item["id"] for item in result["unapproved"]] == ["hiv-exposure"]
    assert result["unapproved"][0]["matched_terms"] == ["hiv", "phơi nhiễm"]
    assert result["unapproved"][0]["assets"][0]["matched_terms"] == ["da"]
    # Word boundaries: "dạ dày" must not match "da"; "gan dạ" absent here.
    assert match_library_entries(tmp_path, "Đau dạ dày")["approved"] == []


def test_prepare_stages_only_approved_matches_into_r5_catalog(tmp_path: Path) -> None:
    _still_entry(tmp_path, "hiv-exposure", ("servier-skin", "servier-hiv-virion"))
    _still_entry(tmp_path, "kidney-anatomy", ("servier-kidney",))
    pin_file = _pin(tmp_path)
    _approve(tmp_path, "hiv-exposure", pin_file)
    project_dir = _project(tmp_path, "Nghi phơi nhiễm HIV sau khi dẫm kim tiêm; thận không liên quan.")
    rev = project_dir / "revisions" / "001"

    report = prepare_storyboard_library(tmp_path, project_dir)

    assert report["missing_images"] is False
    assert [item["id"] for item in report["approved_matches"]] == ["hiv-exposure"]
    assert [item["id"] for item in report["unapproved_matches"]] == ["kidney-anatomy"]
    assert {row["id"] for row in report["staged"]} == {"servier-skin", "servier-hiv-virion"}
    records = load_asset_catalog(rev / "assets/r5/catalog.yaml", verify_base=rev)
    assert {record.file for record in records} == {
        "assets/r5/servier-skin.png", "assets/r5/servier-hiv-virion.png",
    }
    by_id = {record.id: record for record in records}
    assert by_id["servier-skin"].author == "Servier Medical Art (Laboratoires Servier)"
    assert by_id["servier-skin"].retrieved_at == date(2026, 12, 13)
    assert not (rev / "assets/r5/servier-kidney.png").exists()
    assert read_yaml(rev / MEDANIM_LIBRARY_REPORT)["staged"] == report["staged"]

    block = library_prompt_block(report)
    assert "`assets/r5/servier-skin.png`" in block
    assert "Servier Medical Art (Laboratoires Servier) · CC BY 4.0 · lấy ngày 2026-12-13" in block
    assert "không dùng FLUX" in block
    assert "CHƯA được bác sĩ duyệt (KHÔNG dùng): `kidney-anatomy` (pending)" in block


def test_prepare_records_missing_images_when_nothing_approved(tmp_path: Path) -> None:
    _still_entry(tmp_path, "hiv-exposure", ("servier-skin",))
    project_dir = _project(tmp_path, "Phơi nhiễm HIV: cần làm gì trong 72 giờ?")
    rev = project_dir / "revisions" / "001"

    context = storyboard_design.medanim_library_prompt_context(project_dir)

    report = read_yaml(rev / MEDANIM_LIBRARY_REPORT)
    assert report["missing_images"] is True
    assert report["staged"] == []
    assert any("hiv-exposure" in note for note in report["notes"])
    assert not (rev / "assets/r5/catalog.yaml").exists()
    assert "Chưa có mục thư viện nào được bác sĩ duyệt" in context
    assert "`hiv-exposure` (pending)" in context


def test_prepare_does_not_stage_into_legacy_revision(tmp_path: Path) -> None:
    _still_entry(tmp_path, "hiv-exposure", ("servier-skin",))
    _approve(tmp_path, "hiv-exposure", _pin(tmp_path))
    project_dir = _project(tmp_path, "Phơi nhiễm HIV", r5=False)
    report = prepare_storyboard_library(tmp_path, project_dir)
    assert report["staged"] == []
    assert any("không dùng chuẩn R5" in note for note in report["notes"])
    assert not (project_dir / "revisions/001/assets/r5/catalog.yaml").exists()


def test_report_flags_storyboard_images_outside_approved_library(tmp_path: Path) -> None:
    _still_entry(tmp_path, "hiv-exposure", ("servier-skin",))
    project_dir = _project(tmp_path, "Phơi nhiễm HIV")
    rev = project_dir / "revisions" / "001"
    write_yaml_atomic(rev / "assets/r5/catalog.yaml", {"assets": [{
        **_asset("servier-skin", b"other bytes"), "file": "assets/r5/servier-skin.png",
    }]})
    write_yaml_atomic(rev / "storyboard/storyboard.yaml", {"scenes": [
        {"id": "S03", "shots": [{"asset_paths": ["assets/r5/servier-skin.png"]}]},
    ]})
    report = build_library_report(tmp_path, rev)
    assert report["unapproved_in_use"] == [{
        "id": "servier-skin", "file": "assets/r5/servier-skin.png",
        "author": "Servier Medical Art (Laboratoires Servier)", "license": "CC BY 4.0", "scenes": ["S03"],
    }]


def test_storyboard_submit_hook_writes_report_and_only_warns(tmp_path: Path) -> None:
    _still_entry(tmp_path, "hiv-exposure", ("servier-skin",))
    project_dir = _project(tmp_path, "Phơi nhiễm HIV")
    rev = project_dir / "revisions" / "001"
    write_yaml_atomic(rev / MEDANIM_LIBRARY_REPORT, {"staged": [{"id": "earlier"}]})

    class _Scene:
        id = "S01"

    class _Board:
        scenes = (_Scene(),)

    issues = storyboard_design._record_medanim_library(project_dir, rev, _Board(), "001")

    assert [(i.line_id, i.rule, i.severity) for i in issues] == [("S01", "medanim_library_missing", "warn")]
    report = read_yaml(rev / MEDANIM_LIBRARY_REPORT)
    assert report["missing_images"] is True and report["revision"] == "001"
    assert report["staged"] == [{"id": "earlier"}]

    # Legacy revisions are untouched.
    legacy = _project(tmp_path, "Phơi nhiễm HIV", slug="legacy-hiv", r5=False)
    assert storyboard_design._record_medanim_library(
        legacy, legacy / "revisions/001", _Board(), "001") == []
    assert not (legacy / "revisions/001" / MEDANIM_LIBRARY_REPORT).exists()


def test_dashboard_still_assets_ui_and_api_approve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from healthvideo.workflows import dashboard, medanim_library

    _still_entry(tmp_path, "hiv-exposure", ("servier-skin", "servier-hiv-virion"))
    pin_file = _pin(tmp_path)
    monkeypatch.setattr(dashboard, "pin_path", lambda: pin_file)
    monkeypatch.setattr(dashboard, "_operator_config", lambda: tmp_path / "config/operator.yaml")
    monkeypatch.setattr(medanim_library, "pin_path", lambda: pin_file)

    html = (REPO_ROOT / "src/healthvideo/workflows/dashboard.html").read_text(encoding="utf-8")
    assert "it.kind === 'still_assets'" in html
    assert "a.retrieved_at" in html
    assert "lấy ngày" in html
    assert "Duyệt bộ ảnh · PIN" in html
    assert "/api/medanim/${encodeURIComponent(id)}/approve" in html

    payload = dashboard.medanim_catalog_payload(tmp_path)
    (item,) = payload["items"]
    assert item["kind"] == "still_assets"
    assert item["medical_audit"] is None
    assert item["status"] == "pending"
    assert item["errors"] == []

    res = dashboard.medanim_decide(
        tmp_path, "hiv-exposure", "approve",
        {"pin": PIN, "reviewer": "BS An", "note": "Đã xem đủ tác giả và ngày lấy"},
        limiter=dashboard.PinLimiter(),
    )
    assert res["approval"]["anim_id"] == "hiv-exposure"
    assert res["approval"]["reviewer"] == "BS An"
    after = dashboard.medanim_catalog_payload(tmp_path)
    assert after["items"][0]["status"] == "approved"


def test_fx2_factory_standard_reaches_product_review_and_revise_product() -> None:
    from healthvideo.workflows import standards

    for step in ("storyboard_design", "visual_review", "product_review", "revise_product"):
        block = standards.prompt_block(REPO_ROOT, step=step)
        assert "Chuẩn hình FX2" in block, f"missing FX2 standard for step {step}"
        assert "library/medanim/" in block, f"missing 2a library rule for step {step}"
