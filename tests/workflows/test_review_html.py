import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from healthvideo.domain.explainer import Explainer
from healthvideo.domain.storyboard import Storyboard
from healthvideo.domain.visual_budget import calculate_visual_budget
from healthvideo.storage.explainer import write_explainer
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows.review_html import render_medical_packet, render_video_packet
from tests.helpers import advance_v2_project_to_video_review, create_v2_project_fixture


def test_video_packet_shows_visual_review(tmp_path):
    revision = create_v2_project_fixture(tmp_path) / 'revisions/001'
    write_yaml_atomic(revision / 'reviews/visual/candidates.yaml', {'assets': [{
        'scenes': ['S01'], 'selected': 'reviews/visual/asset-00/round-0/candidate-2.png',
    }], 'contact_sheet': {'path': 'reviews/visual/contact-sheet.jpg'}})
    write_yaml_atomic(revision / 'reviews/visual-review.yaml', {'scenes': [{
        'scene': 'S01', 'reason': 'swollen toe matches approved narration',
        'layout_issues': ['title overlaps <img>'],
    }]})
    html = render_video_packet(revision)
    assert 'visual-review.yaml' in html
    assert 'candidate-2.png' in html
    assert 'contact-sheet.jpg' in html
    assert 'swollen toe matches approved narration' in html
    assert 'title overlaps &lt;img&gt;' in html


def test_video_packet_lists_pronunciations_needing_doctor_review(tmp_path, monkeypatch):
    from healthvideo.tts import pronunciation

    profile = tmp_path / 'pronunciation.vi.yaml'
    write_yaml_atomic(profile, {
        'schema_version': '1.0', 'language': 'vi', 'version': 'test',
        'entries': [{'written': 'NLRP3', 'spoken': 'en-en-rờ-pê ba',
                     'needs_doctor_review': True, 'note': 'Bác sĩ nghe lại'}],
    })
    monkeypatch.setattr(pronunciation, 'PRONUNCIATION_PROFILE_PATH', profile)
    project = create_v2_project_fixture(tmp_path / 'projects')
    html = render_video_packet(project / 'revisions/001')
    assert 'Phát âm cần bác sĩ kiểm tra' in html
    assert 'NLRP3' in html and 'en-en-rờ-pê ba' in html


@pytest.mark.parametrize("with_explainer", [False, True])
def test_mechanism_packet_groups_claims_sources_and_all_referencing_layers(
    tmp_path: Path, with_explainer: bool,
) -> None:
    revision = create_v2_project_fixture(tmp_path) / "revisions/001"
    ledger_path = revision / "evidence/ledger.yaml"
    ledger = read_yaml(ledger_path)
    ledger["records"].append({
        "id": "R-TEST-01", "title": "Nguồn thử <b>&</b>",
        "retraction_status": "clean", "synthetic_test_record": True,
    })
    ledger["claims"].extend([{
        "id": claim_id, "type": "mechanism", "text_public": text,
        "text_technical": "Synthetic model.", "sources": ["R-TEST-01"],
    } for claim_id, text in [
        ("M-TEST-01", "Mô hình <script> & thử."), ("M-TEST-02", "Mô hình thứ hai."),
    ]])
    write_yaml_atomic(ledger_path, ledger)
    if with_explainer:
        write_explainer(revision, Explainer.model_validate({
            "topic_question": "Mô hình thử?", "organ_system": "synthetic",
            "layers": [{
                "id": f"L-TEST-{index}", "layer": layer,
                "concept": f"Khái niệm <{index}> & thử", "plain_explanation": "Minh họa.",
                "visual": {"kind": "comparison", "subject": "synthetic",
                           "motion": f"Chuyển động <{index}> & thử"},
                "claim_ids": ["M-TEST-01"] if index < 3 else ["M-TEST-02"],
            } for index, layer in enumerate(
                ["anatomy", "physiology", "pathophysiology", "pathology"], 1
            )],
        }))
    html = render_medical_packet(revision)
    before, group = html.split("<h2>Cơ chế — cần kiểm độ đúng giải phẫu</h2>")
    group = group.split("</section>")[0]
    assert "M-TEST-01" not in before and "M-TEST-02" not in before
    assert "Mô hình &lt;script&gt; &amp; thử." in group
    assert "Mô hình thứ hai." in group
    assert "R-TEST-01" in group and "Nguồn thử &lt;b&gt;&amp;&lt;/b&gt;" in group
    assert "<script>" not in html
    if with_explainer:
        first, second = group.split("<td>M-TEST-02</td>")
        for index, layer in enumerate(
            ["anatomy", "physiology", "pathophysiology", "pathology"], 1
        ):
            target, other = (first, second) if index < 3 else (second, first)
            assert layer in target
            assert f"Khái niệm &lt;{index}&gt; &amp; thử" in target
            assert f"Chuyển động &lt;{index}&gt; &amp; thử" in target
            assert f"Chuyển động &lt;{index}&gt; &amp; thử" not in other
    else:
        assert "Chuyển động" not in group


def _enable_packet_budget(project_dir: Path, *, override: bool = False) -> None:
    storyboard_path = project_dir / "revisions/001/storyboard/storyboard.yaml"
    board = read_yaml(storyboard_path)
    board["visual_budget_profile"] = "m6_5_v1"
    highlight = deepcopy(board["scenes"][0])
    board["scenes"] = [
        {
            "id": "S01",
            "start_frame": 0,
            "duration_frames": 900,
            "narration": "Visual whiteboard synthetic.",
            "claim_id": "C01",
            "source_marker": "[1]",
            "visual": "whiteboard", "on_screen_text": "Synthetic illustration.",
        },
        {
            **highlight,
            "id": "S02",
            "start_frame": 900,
            "duration_frames": 300,
        },
    ]
    if override:
        board["visual_budget_override"] = {
            "rationale": "Cần <b>chart</b> cho fixture & review.",
            "whiteboard_svg": {"min_percent": 70, "max_percent": 80},
            "chart_crop": {"min_percent": 20, "max_percent": 30},
        }
    write_yaml_atomic(storyboard_path, board)


def test_medical_packet_shows_public_and_technical_claim_text_escaped(
    tmp_path: Path,
) -> None:
    project_dir = create_v2_project_fixture(tmp_path)
    revision_root = project_dir / "revisions" / "001"

    html = render_medical_packet(revision_root)

    assert "Giảm muối giúp hạ huyết áp ở nhiều người." in html
    assert "Giảm natri ăn vào liên quan tới hạ huyết áp." in html
    assert "Bản ghi tổng hợp cho test: giảm muối và huyết áp" in html
    assert "<script>" not in html


def test_medical_packet_notes_fields_the_model_does_not_carry_yet(
    tmp_path: Path,
) -> None:
    project_dir = create_v2_project_fixture(tmp_path)
    html = render_medical_packet(project_dir / "revisions" / "001")
    assert "chưa có trong hệ thống" in html


def test_video_packet_references_the_mp4_by_relative_path_not_embedded(
    tmp_path: Path,
) -> None:
    project_dir = create_v2_project_fixture(tmp_path)
    advance_v2_project_to_video_review(
        project_dir, now=datetime(2026, 9, 11, 9, 0, tzinfo=UTC)
    )

    html = render_video_packet(project_dir / "revisions" / "001")

    assert "renders/video.mp4" in html
    assert len(html.encode("utf-8")) < 5000


@pytest.mark.parametrize("suffix, warning_count", [(".svg", 1), (".png", 0)])
@pytest.mark.parametrize("target", ["main", "clip_scene", "clip_cta"])
def test_video_packet_warns_from_recorded_mascot_not_current_storyboard(
    tmp_path: Path, suffix: str, warning_count: int, target: str,
) -> None:
    from healthvideo.render.input import build_render_input
    from healthvideo.workflows.gate_review import (
        hash_reviewed_artifacts,
        video_reviewed_paths,
    )

    project = create_v2_project_fixture(tmp_path)
    advance_v2_project_to_video_review(
        project, now=datetime(2026, 9, 11, 9, 0, tzinfo=UTC)
    )
    revision = project / "revisions/001"
    renders = revision / "renders"
    board = Storyboard.model_validate(read_yaml(revision / "storyboard/storyboard.yaml"))
    data = build_render_input(board, "audio/narration.wav").model_dump(
        mode="json"
    )
    # Other SVGs, including an unused placeholder, must not trigger the warning.
    data["scenes"][0]["visual_assets"] = [{"path": "assets/logo.svg", "role": "brand"}]
    (renders / "unused-placeholder.svg").write_text("<svg/>", encoding="utf-8")
    if target == "clip_cta":
        data["youtube_cta"] = {"text": "Synthetic CTA", "mascot_path": f"clips/cta/welcome{suffix}"}
    else:
        data["scenes"][0]["visual_assets"].extend([
            {"path": f"assets/guide-{pose}{suffix}", "role": "mascot", "pose": pose}
            for pose in ("welcome", "explain")
        ])
    input_path = renders / (
        "render-input.json" if target == "main" else "clips/CL01.render-input.json"
    )
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_text(json.dumps(data), encoding="utf-8")
    if target != "main":
        manifest_path = renders / "render-manifest.json"
        manifest = read_yaml(manifest_path)
        manifest["clips"] = {"CL01": "clips/CL01.mp4"}
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        (renders / "clips/CL01.mp4").write_bytes(b"synthetic-mp4")
    # The editable storyboard now says the opposite of what was rendered.
    current = board.model_dump(mode="json")
    current["scenes"][0]["visual_assets"] = [{
        "path": "assets/current.png" if suffix == ".svg" else "assets/current.svg",
        "role": "mascot", "pose": "welcome",
    }]
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", current)
    before = hash_reviewed_artifacts(video_reviewed_paths(revision))

    html = render_video_packet(revision)

    assert html.count("mascot đang dùng hình tạm") == warning_count
    if warning_count:
        assert '<p role="status">mascot đang dùng hình tạm</p>' in html
    assert hash_reviewed_artifacts(video_reviewed_paths(revision)) == before


def test_video_packet_ignores_mascot_in_unreferenced_clip_input(tmp_path: Path) -> None:
    project = create_v2_project_fixture(tmp_path)
    revision = project / "revisions/001"
    clip_input = revision / "renders/clips/CL99.render-input.json"
    clip_input.parent.mkdir(parents=True, exist_ok=True)
    clip_input.write_text(json.dumps({
        "youtube_cta": {"mascot_path": "clips/cta/welcome.svg"},
    }), encoding="utf-8")

    assert "mascot đang dùng hình tạm" not in render_video_packet(revision)


def test_medical_packet_renders_certainty_and_population_when_present(
    tmp_path: Path,
) -> None:
    from healthvideo.storage.files import read_yaml, write_yaml_atomic

    project_dir = create_v2_project_fixture(tmp_path)
    ledger_path = project_dir / "revisions" / "001" / "evidence" / "ledger.yaml"
    ledger = read_yaml(ledger_path)
    ledger["claims"][0]["certainty"] = "moderate"
    ledger["claims"][0]["population"] = "Người trưởng thành"
    write_yaml_atomic(ledger_path, ledger)

    html = render_medical_packet(project_dir / "revisions" / "001")
    assert "moderate" in html
    assert "Người trưởng thành" in html


def test_medical_packet_shows_cropped_highlight_provenance_without_source_url(
    tmp_path: Path,
) -> None:
    project_dir = create_v2_project_fixture(tmp_path)
    revision = project_dir / "revisions/001"
    storyboard_path = revision / "storyboard/storyboard.yaml"
    storyboard = read_yaml(storyboard_path)
    highlight = next(
        scene["evidence_highlight"]
        for scene in storyboard["scenes"]
        if scene["visual"] == "evidence_highlight"
    )
    highlight.update(
        {
            "source_id": "R01",
            "page": 3,
            "quote": "<script>alert(1)</script>",
            "image": "assets/paper-crop.png",
        }
    )
    write_yaml_atomic(storyboard_path, storyboard)
    html = render_medical_packet(revision)
    assert "R01" in html and "paper-crop.png" in html and "[1]" in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>" not in html
    assert "example.invalid" not in html


def test_medical_packet_shows_deterministic_m6_5_visual_budget(
    tmp_path: Path,
) -> None:
    project_dir = create_v2_project_fixture(tmp_path)
    _enable_packet_budget(project_dir)

    html = render_medical_packet(project_dir / "revisions/001")

    assert "Ngân sách visual M6.5" in html
    assert "m6_5_v1" in html
    assert "1200" in html
    assert "whiteboard_svg" in html and "900" in html and "7500 bp" in html
    assert "chart_crop" in html and "300" in html and "2500 bp" in html
    assert "65–75%" in html and "15–25%" in html
    assert "Override: không" in html and "Kết quả: đạt" in html


def test_medical_packet_escapes_override_rationale(tmp_path: Path) -> None:
    project_dir = create_v2_project_fixture(tmp_path)
    _enable_packet_budget(project_dir, override=True)

    html = render_medical_packet(project_dir / "revisions/001")

    assert "Override: có" in html
    assert "Cần &lt;b&gt;chart&lt;/b&gt; cho fixture &amp; review." in html
    assert "<b>chart</b>" not in html


@pytest.mark.parametrize(
    ("qa_budget", "status"),
    [
        ("recomputed", "QA production: khớp report tái tính"),
        ("tampered", "QA production: không khớp report tái tính"),
        ("missing", "QA production: thiếu visual_budget"),
    ],
)
def test_video_packet_shows_recomputed_m6_5_budget_against_recorded_qa(
    tmp_path: Path, qa_budget: str, status: str
) -> None:
    project_dir = create_v2_project_fixture(tmp_path)
    _enable_packet_budget(project_dir)
    revision = project_dir / "revisions/001"
    board = Storyboard.model_validate(read_yaml(revision / "storyboard/storyboard.yaml"))
    recorded = calculate_visual_budget(board).model_dump(mode="json")
    if qa_budget == "tampered":
        recorded["override_active"] = 0
    qa = {"input_hash": "0" * 64}
    if qa_budget != "missing":
        qa["visual_budget"] = recorded
    (revision / "reviews").mkdir(parents=True, exist_ok=True)
    (revision / "reviews/video-qa.json").write_text(json.dumps(qa), encoding="utf-8")

    html = render_video_packet(revision)

    assert "Ngân sách visual M6.5" in html
    assert "7500 bp" in html and "2500 bp" in html and "Kết quả: đạt" in html
    assert status in html


def test_video_packet_attaches_action_cue_sheets_when_current_without_changing_gate_hashes(
    tmp_path: Path,
) -> None:
    import re

    from PIL import Image

    from healthvideo.domain.storyboard import Scene
    from healthvideo.render.input import RenderInput
    from healthvideo.workflows import review_frames as frames
    from healthvideo.workflows.gate_review import (
        hash_reviewed_artifacts,
        video_reviewed_paths,
    )

    project = tmp_path / "synthetic-action-cues"
    write_yaml_atomic(
        project / "project.yaml",
        {
            "schema_version": "2.0",
            "slug": "synthetic-action-cues",
            "active_revision": "001",
        },
    )
    revision = project / "revisions/001"
    renders = revision / "renders"
    renders.mkdir(parents=True, exist_ok=True)
    cue_scene = Scene(
        id="S21",
        start_frame=0,
        duration_frames=90,
        narration="Hạt than có lỗ xốp giúp chất bám lại.",
        visual="anatomy_animation",
        anatomy={
            "subject": "activated_charcoal_adsorption",
            "state": "normal",
            "severity": 0,
            "motion": "Static cue progression",
            "cues": [
                {"word": "lỗ xốp", "action": "pores", "start_frame": 15},
                {"word": "chất bám", "action": "bind", "start_frame": 45},
            ],
        },
    )
    data = RenderInput(
        title="Synthetic Action Cues HTML",
        audio_file="audio/narration.wav",
        scenes=(cue_scene,),
    )
    (renders / "render-input.json").write_text(data.model_dump_json(), encoding="utf-8")
    (renders / "video.mp4").write_bytes(b"fake-video-bytes")
    (renders / "render-manifest.json").write_text("{}", encoding="utf-8")
    write_yaml_atomic(revision / "assets/asset-manifest.yaml", {"assets": []})
    write_yaml_atomic(
        revision / "storyboard/storyboard.yaml",
        {
            "title": data.title,
            "scenes": [s.model_dump(mode="json") for s in data.scenes],
        },
    )

    before_hashes = hash_reviewed_artifacts(video_reviewed_paths(revision))
    assert "action-cues/sheet-01.png" not in render_video_packet(revision)

    def runner(argv):
        if argv[0] == "ffmpeg":
            selection = Path(argv[argv.index("-filter_script:v") + 1]).read_text(encoding="ascii")
            for idx, _ in enumerate(re.findall(r"eq\(n\\,\d+\)", selection)):
                Image.new("RGB", (54, 96), "navy").save(argv[-1] % idx)
        return 0

    frames.review_frames(project, runner=runner)
    html = render_video_packet(revision)
    assert "Action-cue contact sheets (QA)" in html
    assert "review-frames/long/action-cues/sheet-01.png" in html
    assert "review-frames/long/mechanism/sheet-01.png" in html
    assert hash_reviewed_artifacts(video_reviewed_paths(revision)) == before_hashes

    # Stale video hash or missing video omits action-cue sheets and never raises.
    (renders / "video.mp4").write_bytes(b"changed-video-bytes")
    assert "action-cues/sheet-01.png" not in render_video_packet(revision)
    (renders / "video.mp4").unlink()
    assert "action-cues/sheet-01.png" not in render_video_packet(revision)
