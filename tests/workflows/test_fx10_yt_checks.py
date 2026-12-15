"""Tests for FX.10 YouTube packaging warnings, chapter rules, and retention curve analysis.

# 2026-12-15 FX.10
"""

from __future__ import annotations

import json
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.posts import (
    THUMBNAIL_MAX_WORDS,
    PostSet,
    packaging_warnings,
    validate_posts,
    validate_youtube_chapters,
)
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.workflows import dashboard, gate_review, package, review_html
from healthvideo.workflows.retention_curve import (
    LineTiming,
    analyze_retention_curve,
    parse_retention_csv,
)
from tests.helpers import (
    advance_v2_project_to_video_review,
    create_v2_project_fixture,
    write_posts_fixture,
)

NOW = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)
APPROVED_CLAIMS = {"C01", "C02"}
SOURCES = ("Tạp chí Tim mạch Việt Nam",)
CHAPTERS = ("Mở đầu", "Cơ chế tăng huyết áp", "Khi nào cần đi khám")


def _sample_posts(**overrides: object) -> PostSet:
    data: dict[str, object] = {
        "youtube_titles": [
            "Ăn mặn và huyết áp: cơ chế cần biết ngay",  # 40 chars
            "Giảm muối giúp mạch máu bớt áp lực hơn?",  # 39 chars
        ],
        "youtube_description": (
            "Tìm hiểu tác động của muối đến thành mạch.\n"
            "00:00 Mở đầu\n"
            "00:45 Cơ chế tăng huyết áp\n"
            "02:10 Khi nào cần đi khám\n"
            "Nguồn tham khảo: Tạp chí Tim mạch Việt Nam"
        ),
        "youtube_tags": ["tăng huyết áp", "ăn mặn"],
        "clip_captions": {},
        "facebook_post": "Giảm ăn mặn giúp bảo vệ mạch máu lâu dài.",
        "youtube_community": "Bạn có hay đọc lượng natri trên nhãn thực phẩm không?",
    }
    data.update(overrides)
    return PostSet.model_validate(data)


# 2026-12-15 FX.10: Part 1 — Vietnamese title length (61 / 41 / 40) & thumbnail word overlap
def test_packaging_warnings_title_lengths_61_and_41_vietnamese() -> None:
    title_61 = "Vì sao tăng huyết áp âm thầm làm tổn thương thành mạch của ta"
    title_41 = "Vì sao ăn mặn dễ làm tăng huyết áp ở nhà?"
    title_40 = "Ăn mặn và huyết áp: cơ chế cần biết ngay"
    assert len(unicodedata.normalize("NFC", title_61)) == 61
    assert len(unicodedata.normalize("NFC", title_41)) == 41
    assert len(unicodedata.normalize("NFC", title_40)) == 40
    assert THUMBNAIL_MAX_WORDS == 4

    # 100-character Pydantic limit stays intact.
    posts_100 = _sample_posts(youtube_titles=["a" * 100, title_40])
    assert len(posts_100.youtube_titles[0]) == 100

    posts = _sample_posts(youtube_titles=[title_61, title_41, title_40])
    warnings = packaging_warnings(posts)

    # 61 chars -> desktop (>60) AND mobile (>40) warnings, both with word-boundary previews.
    desktop_w = [w for w in warnings if w.startswith("youtube_titles[0]:") and "desktop" in w]
    mobile_w0 = [w for w in warnings if w.startswith("youtube_titles[0]:") and "mobile" in w]
    assert len(desktop_w) == 1
    assert "61 ký tự" in desktop_w[0]
    assert "Vì sao tăng huyết áp âm thầm làm tổn thương thành mạch của…" in desktop_w[0]
    assert len(mobile_w0) == 1
    assert 'mobile chỉ hiện khoảng "Vì sao tăng huyết áp âm thầm làm tổn…"' in mobile_w0[0]

    # 41 chars -> mobile (>40) warning ONLY, cut cleanly at a word boundary (no desktop warning).
    desktop_w1 = [w for w in warnings if w.startswith("youtube_titles[1]:") and "desktop" in w]
    mobile_w1 = [w for w in warnings if w.startswith("youtube_titles[1]:") and "mobile" in w]
    assert desktop_w1 == []
    assert len(mobile_w1) == 1
    assert "41 ký tự" in mobile_w1[0]
    assert '"Vì sao ăn mặn dễ làm tăng huyết áp ở…"' in mobile_w1[0]

    # 40 chars -> no warnings at all.
    assert not any(w.startswith("youtube_titles[2]:") for w in warnings)

    # Warnings never become blocking errors in validate_posts.
    assert (
        validate_posts(
            posts,
            approved_claim_ids=APPROVED_CLAIMS,
            chapter_titles=CHAPTERS,
            source_labels=SOURCES,
        )
        == []
    )


def test_packaging_warnings_thumbnail_vietnamese_diacritics_overlap_and_stopwords() -> None:
    # 2026-12-15 FX.10: NFC/NFD Vietnamese matching + [claim:…] stripping + stopword filtering
    nfd_headline = unicodedata.normalize("NFD", "Huyết áp tăng [claim:C01]")
    posts_overlap = _sample_posts(
        youtube_titles=[
            "Vì sao huyết áp tăng buổi sáng?",
            "Mỡ máu cao có liên quan tới gan không?",
        ],
        thumbnail={
            "headline": nfd_headline,
            "background_prompt": "flat medical diagram",
            "seed": 42,
        },
    )
    warnings = packaging_warnings(posts_overlap)
    overlap_t0 = [w for w in warnings if w.startswith("youtube_titles[0] / thumbnail.headline:")]
    overlap_t1 = [w for w in warnings if w.startswith("youtube_titles[1] / thumbnail.headline:")]
    assert len(overlap_t0) == 1
    assert "áp" in overlap_t0[0]
    assert "huyết" in overlap_t0[0]
    assert "tăng" in overlap_t0[0]
    assert "claim" not in overlap_t0[0].lower()
    assert "c01" not in overlap_t0[0].lower()
    assert overlap_t1 == []

    # Only Vietnamese stopwords overlap, and accented vs unaccented words stay distinct (gan != gần).
    posts_no_overlap = _sample_posts(
        youtube_titles=[
            "Bạn và mình có nên kiểm tra men gan sớm?",
            "Những điều cần chú ý khi đo tại nhà",
        ],
        thumbnail={
            "headline": "Bạn và mình ở gần [claim:C01]",
            "background_prompt": "flat medical diagram",
            "seed": 43,
        },
    )
    overlap_warnings = [w for w in packaging_warnings(posts_no_overlap) if "thumbnail.headline" in w]
    assert overlap_warnings == []


def test_packaging_warnings_wired_to_gate_review_html_dashboard_and_package(
    tmp_path: Path,
) -> None:
    # 2026-12-15 FX.10: surface packaging warnings in video gate / app / package without blocking
    projects_root = tmp_path / "projects"
    project_dir = create_v2_project_fixture(projects_root)
    advance_v2_project_to_video_review(project_dir, now=NOW)
    rev = project_dir / "revisions" / "001"
    posts_path = rev / "posts" / "posts.yaml"
    write_posts_fixture(rev)
    posts_data = read_yaml(posts_path)
    posts_data["youtube_titles"] = [
        "Ăn mặn và tăng huyết áp âm thầm làm tổn thương thành mạch ra sao?",
        "Vì sao giảm muối giúp hạ huyết áp ở người trưởng thành?",
    ]
    posts_data["thumbnail"] = {
        "headline": "Giảm muối ngay!",
        "background_prompt": "flat 2D off-white diagram",
        "seed": 7,
    }
    write_yaml_atomic(posts_path, posts_data)
    (rev / "posts/thumbnail.png").write_bytes(b"png")
    (rev / "posts/thumbnail-background.png").write_bytes(b"png")
    write_yaml_atomic(rev / "posts/license-ledger.yaml", {"revision": "001", "entries": []})

    # Non-blocking: check_revision_posts returns no errors.
    assert gate_review.check_revision_posts(rev) == []
    pkg_warnings = gate_review.revision_packaging_warnings(rev)
    assert any("desktop" in w for w in pkg_warnings)
    assert any("mobile" in w for w in pkg_warnings)
    assert any("trùng từ" in w and "muối" in w for w in pkg_warnings)

    # Video review HTML packet displays the warnings clearly.
    html = review_html.render_video_packet(rev)
    assert "Cảnh báo tiêu đề &amp; thumbnail (không chặn)" in html
    assert "desktop có thể cắt" in html

    # Dashboard snapshot, overview, and review_bundle expose packaging_warnings for the doctor.
    snap = dashboard.snapshot(tmp_path, agents=list)
    snap_proj = next(p for p in snap["projects"] if p["slug"] == project_dir.name)
    assert snap_proj["gate"] == "video"
    assert snap_proj["packaging_warnings"] == pkg_warnings

    ov = dashboard.overview(tmp_path)
    ov_proj = next(p for p in ov["projects"] if p["slug"] == project_dir.name)
    assert ov_proj["packaging_warnings"] == pkg_warnings

    manifest_model = ProjectManifestV2.model_validate(read_yaml(project_dir / "project.yaml"))
    bundle = dashboard.review_bundle(tmp_path, project_dir, manifest_model)
    assert bundle["packaging_warnings"] == pkg_warnings

    app_html = (Path(dashboard.__file__).with_name("dashboard.html")).read_text(encoding="utf-8")
    assert 'id="dlg-packaging-warnings"' in app_html
    assert "renderPackagingWarnings" in app_html

    # Prepare render-input.json bound to render-manifest.json so package_project runs end-to-end.
    render_input_data = {
        "schema_version": "1.0",
        "title": "Ăn mặn và tăng huyết áp",
        "audio_file": "audio/narration.wav",
        "format_profile": "vertical_clip",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {
                "id": "S01",
                "start_frame": 0,
                "duration_frames": 90,
                "narration": "Ăn mặn có thể làm huyết áp tăng.",
                "visual": "whiteboard",
                "on_screen_text": "Tóm tắt",
                "visual_assets": [],
            }
        ],
    }
    (rev / "renders/render-input.json").write_text(
        json.dumps(render_input_data, ensure_ascii=False), encoding="utf-8"
    )
    (rev / "renders/render-manifest.json").write_text(
        json.dumps(
            {
                "provider": "silent",
                "frames": 225,
                "render_input_sha256": canonical_json_hash(render_input_data),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    proj_raw = read_yaml(project_dir / "project.yaml")
    proj_raw["artifact_hashes"][package.PRODUCTION_ARTIFACT] = "1" * 64
    write_yaml_atomic(project_dir / "project.yaml", proj_raw)
    from tests.helpers import write_critic_review_fixture

    write_critic_review_fixture(project_dir, product=True)

    # Video gate approval and package_project still succeed despite packaging warnings (non-blocking).
    approved = gate_review.approve_gate(project_dir, GateKind.VIDEO, reviewer="BS Test", now=NOW)
    assert approved.kind is GateKind.VIDEO
    assert read_yaml(project_dir / "project.yaml")["state"] == WorkflowState.VIDEO_APPROVED.value

    publish_dir = package.package_project(project_dir)
    assert read_yaml(project_dir / "project.yaml")["state"] == WorkflowState.PACKAGED.value
    manifest_json = json.loads((publish_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_json["packaging_warnings"] == pkg_warnings


# 2026-12-15 FX.10: Part 2 — YouTube chapter rules (00:00 start, >=3 chapters, >=10s, ascending)
def test_youtube_chapter_rules_errors_and_valid() -> None:
    # 1. Missing 00:00 on first chapter
    missing_zero = _sample_posts(
        youtube_description=(
            "00:05 Mở đầu\n"
            "00:45 Cơ chế tăng huyết áp\n"
            "02:10 Khi nào cần đi khám\n"
            "Nguồn tham khảo: Tạp chí Tim mạch Việt Nam"
        )
    )
    errs_zero = validate_posts(
        missing_zero,
        approved_claim_ids=APPROVED_CLAIMS,
        chapter_titles=CHAPTERS,
        source_labels=SOURCES,
    )
    assert any("00:00" in e and "Mở đầu" in e and "00:05" in e for e in errs_zero)

    # 2. Only 2 chapters (< 3 -> YouTube will not show chapters)
    two_chapters = _sample_posts(
        youtube_description=(
            "00:00 Mở đầu\n"
            "01:00 Cơ chế tăng huyết áp\n"
            "Nguồn tham khảo: Tạp chí Tim mạch Việt Nam"
        )
    )
    errs_two = validate_posts(
        two_chapters,
        approved_claim_ids=APPROVED_CLAIMS,
        chapter_titles=("Mở đầu", "Cơ chế tăng huyết áp"),
        source_labels=SOURCES,
    )
    assert any("3 chương" in e and "YouTube sẽ không hiện chương" in e for e in errs_two)

    # 3. Chapter duration 9 s (< 10 s minimum)
    short_9s = _sample_posts(
        youtube_description=(
            "00:00 Mở đầu\n"
            "00:09 Cơ chế tăng huyết áp\n"
            "01:30 Khi nào cần đi khám\n"
            "Nguồn tham khảo: Tạp chí Tim mạch Việt Nam"
        )
    )
    errs_9s = validate_posts(
        short_9s,
        approved_claim_ids=APPROVED_CLAIMS,
        chapter_titles=CHAPTERS,
        source_labels=SOURCES,
    )
    assert any("Mở đầu" in e and "9 s" in e and "10 s" in e for e in errs_9s)

    # 4. Non-increasing order (decreasing and duplicate timestamps)
    bad_order = (
        "00:00 Mở đầu\n"
        "01:30 Cơ chế tăng huyết áp\n"
        "01:10 Khi nào cần đi khám\n"
    )
    errs_order = validate_youtube_chapters(bad_order)
    assert any("không tăng dần" in e and "Khi nào cần đi khám" in e for e in errs_order)

    # 5. Last chapter shorter than 10 s when video duration is known
    errs_last_short = validate_youtube_chapters(
        "00:00 Mở đầu\n00:20 Cơ chế tăng huyết áp\n00:45 Khi nào cần đi khám\n",
        video_duration_seconds=54.0,
    )
    assert any("Khi nào cần đi khám" in e and "9 s" in e for e in errs_last_short)

    # 6. Valid 3-chapter block with exact 10 s boundary passes
    ok_errors = validate_youtube_chapters(
        "00:00 Mở đầu\n00:10 Cơ chế tăng huyết áp\n00:20 Khi nào cần đi khám\n",
        video_duration_seconds=30.0,
    )
    assert ok_errors == []


def test_check_revision_posts_blocks_short_final_chapter_from_scene_timing(
    tmp_path: Path,
) -> None:
    # 2026-12-15 FX.10: check_revision_posts uses renders/scene-timing.json duration for last chapter >= 10s
    project_dir = create_v2_project_fixture(tmp_path / "projects")
    rev = project_dir / "revisions" / "001"
    write_posts_fixture(rev)
    posts_path = rev / "posts" / "posts.yaml"
    posts_data = read_yaml(posts_path)
    posts_data["youtube_description"] = (
        "00:00 Mở đầu\n"
        "00:20 Cơ chế\n"
        "00:45 Kết luận\n"
        "Nguồn tham khảo: Bản ghi tổng hợp cho test: giảm muối và huyết áp"
    )
    write_yaml_atomic(posts_path, posts_data)
    (rev / "renders").mkdir(parents=True, exist_ok=True)
    # Total video duration = 53 s -> last chapter (00:45..00:53) is 8 s (< 10 s)
    (rev / "renders/scene-timing.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "fps": 30,
                "scenes": [
                    {"scene_id": "S01", "script_line_id": "L01", "start_frame": 0, "duration_frames": 1590}
                ],
                "audio_alignment": [{"scene_id": "S01", "audio_start_ms": 0, "video_start_ms": 0}],
            }
        ),
        encoding="utf-8",
    )
    errors = gate_review.check_revision_posts(rev)
    assert any("Kết luận" in err and "8 s" in err for err in errors)


# 2026-12-15 FX.10: Part 3 — Retention curve CSV (Vietnamese + decimal comma) mapped to 5 lines
def test_retention_curve_vietnamese_csv_decimal_comma_maps_cliff_to_exact_line() -> None:
    timings = [
        LineTiming("N01", "Mở đầu về chuyện uống nước chanh sáng sớm.", 0.0, 15.0, ("S01",)),
        LineTiming("N02", "Axit dịch vị trong dạ dày mạnh hơn nước chanh nhiều.", 15.0, 30.0, ("S02",)),
        LineTiming("N03", "Cơ chế lớp nhầy bảo vệ niêm mạc dạ dày.", 30.0, 50.0, ("S03",)),
        LineTiming("N04", "Đoạn giải thích hóa sinh quá dài dễ làm người xem rời đi.", 50.0, 75.0, ("S04",)),
        LineTiming("N05", "Tóm gọn ba lưu ý an toàn khi uống vào buổi sáng.", 75.0, 100.0, ("S05",)),
    ]
    # Vietnamese Studio headers + semicolon delimiter + decimal comma + ratio 0..1
    vi_csv = (
        "Tỷ lệ thời gian video đã trôi qua;Tỷ lệ giữ chân người xem (%)\n"
        "0,00;100,0\n"
        "0,10;94,5\n"
        "0,20;88,0\n"
        "0,30;82,5\n"
        "0,40;81,0\n"
        "0,50;79,5\n"
        "0,55;79,0\n"
        "0,60;61,2\n"
        "0,70;60,5\n"
        "0,80;59,8\n"
        "0,90;59,0\n"
        "1,00;58,2\n"
    )

    parsed = parse_retention_csv(vi_csv)
    assert parsed.delimiter == ";"
    assert parsed.points[0] == (0.0, 100.0)
    assert parsed.points[7] == (0.6, 61.2)

    report = analyze_retention_curve(vi_csv, timings, total_duration_s=100.0, source_csv="studio-vi.csv")
    assert report["time_unit"] == "ratio"
    # Hook leak in first 30s: 100.0 -> 82.5 = 17.5% (< 25% -> healthy)
    assert report["hook"]["leak_pct"] == 17.5
    assert report["hook"]["verdict"] == "healthy"
    assert report["hook"]["line_ids"] == ["N01", "N02"]

    # Steepest cliff is 55s -> 60s (-17.8%), right inside N04 (50..75s)!
    assert report["cliffs"], report
    top_cliff = report["cliffs"][0]
    assert top_cliff["line_id"] == "N04"
    assert top_cliff["from_s"] == 55.0
    assert top_cliff["to_s"] == 60.0
    assert top_cliff["lost_pct"] == 17.8
    assert "hóa sinh quá dài" in top_cliff["line_text"]

    # Conclusion selects that exact cliff at N04 with a single recommended change.
    assert report["conclusion"]["leak_type"] == "cliff"
    assert report["conclusion"]["line_id"] == "N04"
    assert "N04" in report["conclusion"]["biggest_leak"]
    assert "N04" in report["conclusion"]["recommended_change"]

    # Quoted comma-delimited CSV with decimal commas parses identically.
    quoted_csv = (
        '"Tỷ lệ thời gian video","Tỷ lệ giữ chân người xem (%)"\n'
        '"0,00","100,0"\n'
        '"0,30","82,5"\n'
        '"0,55","79,0"\n'
        '"0,60","61,2"\n'
        '"1,00","58,2"\n'
    )
    quoted_report = analyze_retention_curve(quoted_csv, timings, total_duration_s=100.0)
    assert quoted_report["cliffs"][0]["line_id"] == "N04"
    assert quoted_report["cliffs"][0]["lost_pct"] == 17.8


def test_retention_curve_english_seconds_hook_leak_and_slide() -> None:
    # 2026-12-15 FX.10: English Studio CSV with seconds & decimal dot
    timings = [
        LineTiming("N01", "Xin chào các bạn hôm nay chúng ta nói chung về sức khỏe.", 0.0, 15.0, ("S01",)),
        LineTiming("N02", "Trước hết hãy cùng điểm qua định nghĩa trong sách giáo khoa.", 15.0, 30.0, ("S02",)),
        LineTiming("N03", "Cơ chế chính bắt đầu từ đây.", 30.0, 60.0, ("S03",)),
        LineTiming("N04", "Ví dụ thực tế trên bệnh nhân.", 60.0, 90.0, ("S04",)),
        LineTiming("N05", "Kết luận ngắn gọn.", 90.0, 120.0, ("S05",)),
    ]
    hook_bad_csv = (
        "Time (seconds),Audience retention (%)\n"
        "0,100.0\n"
        "10,78.0\n"
        "20,66.0\n"
        "30,62.0\n"
        "60,59.0\n"
        "90,57.0\n"
        "120,55.0\n"
    )
    report_hook = analyze_retention_curve(hook_bad_csv, timings, total_duration_s=120.0)
    assert report_hook["time_unit"] == "seconds"
    assert report_hook["hook"]["leak_pct"] == 38.0
    assert report_hook["hook"]["verdict"] == "leaking"
    assert report_hook["conclusion"]["leak_type"] == "hook"
    assert report_hook["conclusion"]["line_id"] == "N01"
    assert "25%" in report_hook["conclusion"]["recommended_change"]

    # Flat mid-video slide (no cliff > 0.8%, healthy hook < 25%)
    slide_csv = (
        "Time (seconds),Audience retention (%)\n"
        "0,100.0\n"
        "10,99.5\n"
        "20,99.0\n"
        "30,98.5\n"
        "40,98.0\n"
        "50,97.5\n"
        "60,97.0\n"
        "70,96.5\n"
        "80,96.0\n"
        "90,95.5\n"
        "100,95.0\n"
        "110,94.5\n"
        "120,94.0\n"
    )
    report_slide = analyze_retention_curve(slide_csv, timings, total_duration_s=120.0)
    assert report_slide["hook"]["verdict"] == "healthy"
    assert report_slide["cliffs"] == []
    assert report_slide["mid_slide"]["pct_per_s"] > 0.0
    assert report_slide["conclusion"]["leak_type"] == "slide"
    assert "nhịp độ" in report_slide["conclusion"]["recommended_change"]


def test_cli_analytics_retention_writes_yaml_and_maps_real_revision_timing(
    tmp_path: Path,
) -> None:
    # 2026-12-15 FX.10: CLI `healthvideo analytics retention <project> <file.csv>`
    projects_root = tmp_path / "projects"
    project_dir = create_v2_project_fixture(projects_root)
    rev = project_dir / "revisions" / "001"

    # Seed 5 lines N01..N05 and measured post-TTS scene-timing.json (30 fps, 100 s total)
    lines = [
        {"id": "N01", "text": "Mở đầu về muối và huyết áp.", "delivery": {"intent": "explain"}},
        {"id": "N02", "text": "Natri giữ nước trong lòng mạch.", "delivery": {"intent": "explain"}},
        {"id": "N03", "text": "Áp lực tăng dần lên thành động mạch.", "delivery": {"intent": "explain"}},
        {"id": "N04", "text": "Bảng số liệu dài dòng khiến khán giả thoát ra.", "delivery": {"intent": "explain"}},
        {"id": "N05", "text": "Ba bước giảm mặn đơn giản tại nhà.", "delivery": {"intent": "explain"}},
    ]
    script_data = read_yaml(rev / "script/script.yaml")
    script_data["lines"] = lines
    write_yaml_atomic(rev / "script/script.yaml", script_data)

    (rev / "renders").mkdir(parents=True, exist_ok=True)
    # 30 fps: N01=0..15s (0..450), N02=15..30s (450..900), N03=30..50s (900..1500),
    #         N04=50..75s (1500..2250), N05=75..100s (2250..3000)
    spans = [
        ("S01", "N01", 0, 450),
        ("S02", "N02", 450, 450),
        ("S03", "N03", 900, 600),
        ("S04", "N04", 1500, 750),
        ("S05", "N05", 2250, 750),
    ]
    timing_payload = {
        "schema_version": "1.0",
        "fps": 30,
        "pad_frames": 9,
        "scenes": [
            {
                "scene_id": sid,
                "script_line_id": lid,
                "storyboard_start_frame": sf,
                "storyboard_duration_frames": df,
                "audio_ms": round((df - 9) * 1000 / 30),
                "start_frame": sf,
                "duration_frames": df,
            }
            for sid, lid, sf, df in spans
        ],
        "audio_alignment": [
            {
                "scene_id": sid,
                "audio_start_ms": round(sf * 1000 / 30),
                "video_start_ms": round(sf * 1000 / 30),
                "speech_end_ms": round((sf + df - 9) * 1000 / 30),
            }
            for sid, _lid, sf, df in spans
        ],
    }
    (rev / "renders/scene-timing.json").write_text(
        json.dumps(timing_payload, ensure_ascii=False), encoding="utf-8"
    )

    csv_path = tmp_path / "audience-retention-vi.csv"
    csv_path.write_text(
        "Tỷ lệ thời gian video;Tỷ lệ giữ chân người xem (%)\n"
        "0,00;100,0\n"
        "0,15;91,0\n"
        "0,30;84,0\n"
        "0,50;80,0\n"
        "0,60;63,5\n"
        "0,75;62,0\n"
        "1,00;60,0\n",
        encoding="utf-8-sig",
    )

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "analytics",
            "retention",
            project_dir.name,
            str(csv_path),
            "--root",
            str(tmp_path),
            "--date",
            "2026-12-15",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "KẾT LUẬN" in result.stdout
    assert "N04" in result.stdout
    assert "Bảng số liệu dài dòng" in result.stdout

    yaml_out = rev / "analytics" / "retention-2026-12-15.yaml"
    assert yaml_out.is_file()
    saved = read_yaml(yaml_out)
    assert saved["analyzed_date"] == "2026-12-15"
    assert saved["project_slug"] == "muoi-va-huyet-ap"
    assert saved["revision"] == "001"
    assert saved["hook"]["verdict"] == "healthy"
    assert saved["cliffs"][0]["line_id"] == "N04"
    assert saved["conclusion"]["line_id"] == "N04"
    assert len(saved["lines"]) == 5
