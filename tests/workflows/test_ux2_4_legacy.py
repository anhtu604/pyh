"""Khóa hồi quy trước/sau trên gói thật cũ, chạy khi có checkout dữ liệu."""

import json
import os
from contextlib import nullcontext
from pathlib import Path

import pytest

from healthvideo.domain.project_v2 import ProjectManifestV2
from healthvideo.storage.files import canonical_json_hash, read_yaml, sha256_file
from healthvideo.workflows import (
    channel_publishing,
    gate_review,
    long_form,
    shorts_plan,
)
from healthvideo.workflows.create_project_v2 import project_distribution


def test_packaged_fishbone_keeps_yaml_gates_clip_renderer_and_receipt(monkeypatch):
    # Hash đo ngày 2026-12-13 trước khi sửa, worktree feat/ux2-4 tại 25df463.
    main = os.environ.get("PYH_UX24_PACKAGED_BASELINE")
    if not main:
        pytest.skip("Cần checkout dữ liệu thật trong PYH_UX24_PACKAGED_BASELINE")
    root = Path(main)
    slug = "hoc-xuong-ca-nuot-ngay-nam-com-to-cach-chua-meo-hay-tu-day-x"
    project = root / "projects" / slug
    manifest_path = project / "project.yaml"
    manifest = ProjectManifestV2.model_validate(read_yaml(manifest_path))
    assert manifest.active_revision == "002"
    revision = project / "revisions/002"
    assert project_distribution(project) == "youtube_clips"
    monkeypatch.setattr(long_form, "revision_tx_lock", nullcontext)
    monkeypatch.setattr(shorts_plan, "revision_tx_lock", nullcontext)
    plan, _ = long_form._resolve_effective_clip_plan(revision, require_medical_approval=False)
    render_path = revision / "renders/render-manifest.json"
    render = json.loads(render_path.read_bytes())
    key = "f967c81e95773d5b992d578f6f3ba94261972d27d802321f726dd64b4a607834"
    receipt_path = root / "topics/channel-publications" / f"{key}.json"
    receipt = json.loads(receipt_path.read_bytes())
    identity = {name: receipt[name] for name in ("account", "platform", "slug", "revision", "clip_id", "sha256")}

    assert sha256_file(manifest_path) == "99fe556d55bddb61fac3fe4b661a4b4a117b12a4d411aa95780dec3a164966d6"
    assert canonical_json_hash(manifest.model_dump(mode="json")) == (
        "e1df1ac1720b896d65d038544409670fe6f52691609d75cf229d8edc69e06f28"
    )
    for paths, expected in (
        (gate_review.medical_reviewed_paths, "58c4596bcc777d530ef9d471a276d4ad1aab4f960884481b3091124fb46db9c0"),
        (gate_review.video_reviewed_paths, "102a86e83836ba483e1e1cd148243a72e29e91346005af89c3e0fb5af3c5eaac"),
    ):
        hashes = gate_review.hash_reviewed_artifacts(paths(revision), revision_root=revision)
        assert canonical_json_hash(hashes) == expected
    assert canonical_json_hash(plan.model_dump(mode="json")) == (
        "11d804a5ec84fe3df28cade50f2cfc304a0f16a15fa20151be47f3d4d861b144"
    )
    assert sha256_file(revision / "script/clip-plan.yaml") == (
        "acdadb2cc677140763de66e424380756a70be5b61653011632a9a551a632f671"
    )
    assert render["input_hash"] == "a95cc3f98deb3c4eac416be1da355768a4b6d34177c00a94d3d4f959e5b598f4"
    assert sha256_file(render_path) == "b1f3a1895a0936aa9ad29a124f5b2424544d13ea1bff1721a669e90ee3d810f0"
    assert sha256_file(receipt_path) == "4fe97aa258d62c4e3552b8d0be90c1af584d6ba910116e49e22196f56a5cf08a"
    assert channel_publishing._receipt_key(identity) == key
    assert channel_publishing._prior_receipt(root, identity) == receipt
