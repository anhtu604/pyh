"""2026-12-15 PB-N01: produce failed "chương cuối ... chỉ dài -68.2 s".

The thumbnail step validates posts against the rendered duration (FX.10), but produce called it before
sync_revision_post_chapters, so the description still carried pre-gate estimates that ran past the end.
"""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from healthvideo import cli
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.posts import extract_youtube_chapters, validate_youtube_chapters
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import gate_review, produce
from tests.workflows.test_3d38_factory_parity import (
    NOW,
    _r5_alignment,
    _seed_pyh001_real_project,
)

FIXTURES = Path(__file__).parents[1] / "fixtures/3d60"


def _rev_with_render(tmp_path: Path) -> Path:
    rev = tmp_path / "rev"
    for sub in ("posts", "script", "storyboard", "renders"):
        (rev / sub).mkdir(parents=True)
    shutil.copyfile(FIXTURES / "posts.yaml", rev / "posts/posts.yaml")
    shutil.copyfile(FIXTURES / "outline.yaml", rev / "script/outline.yaml")
    shutil.copyfile(FIXTURES / "chapter-scenes.yaml", rev / "storyboard/storyboard.yaml")
    shutil.copyfile(FIXTURES / "scene-timing.json", rev / "renders/scene-timing.json")
    return rev


def test_estimated_last_chapter_past_the_end_is_fixed_by_sync(tmp_path: Path) -> None:
    rev = _rev_with_render(tmp_path)
    duration = gate_review._revision_video_duration_seconds(rev)
    assert duration
    posts = read_yaml(rev / "posts/posts.yaml")
    raw_ts, _start, title = extract_youtube_chapters(posts["youtube_description"])[-1]
    # Move the estimated last chapter 68 s past the real end, as PB-N01's estimate did.
    late = int(duration) + 68
    posts["youtube_description"] = posts["youtube_description"].replace(
        f"{raw_ts} {title}", f"{late // 60:02d}:{late % 60:02d} {title}", 1)
    write_yaml_atomic(rev / "posts/posts.yaml", posts)

    stale = read_yaml(rev / "posts/posts.yaml")["youtube_description"]
    assert any("chương cuối" in e for e in validate_youtube_chapters(stale, video_duration_seconds=duration))

    assert gate_review.sync_revision_post_chapters(rev) is True
    synced = read_yaml(rev / "posts/posts.yaml")["youtube_description"]
    assert not any("chương cuối" in e for e in validate_youtube_chapters(synced, video_duration_seconds=duration))


def test_produce_syncs_chapters_before_the_thumbnail_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _rev = _seed_pyh001_real_project(tmp_path, monkeypatch)
    gate_review.approve_gate(project, GateKind.MEDICAL, reviewer="BS Duyệt", now=NOW)

    from healthvideo.workflows import voice_prep

    monkeypatch.setattr(voice_prep, "narration_pronunciation_candidates", lambda *a, **k: {"terms": []})
    _r5_alignment(monkeypatch)
    monkeypatch.setattr(produce, "mix_sfx", lambda voice, events, *, out, **k: out.parent.mkdir(parents=True, exist_ok=True) or out.write_bytes(voice.read_bytes()) and out)
    monkeypatch.setattr(produce, "_is_real_render_runner", lambda *_: False)
    monkeypatch.setattr(produce, "_measure_production_frame_qa", lambda *a, **k: {"long": None, "clips": {}})
    monkeypatch.setattr(produce, "validate_r5_render_report", lambda *a, **k: None)
    calls: list[str] = []
    monkeypatch.setattr(produce, "sync_revision_post_chapters", lambda *a, **k: calls.append("sync") or False)
    monkeypatch.setattr(produce, "render_optional_thumbnail", lambda *a, **k: calls.append("thumbnail"))

    def fake_render(argv: list[str]) -> int:
        out = Path(argv[argv.index("--output") + 1]) if "--output" in argv else Path(argv[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"synthetic-mp4")
        return 0

    monkeypatch.setattr(cli, "run_render_argv", fake_render)
    res = CliRunner().invoke(cli.app, ["produce", str(project), "--tts", "silent", "--no-music"])
    assert res.exit_code == 0, res.output
    assert "thumbnail" in calls
    assert calls.index("sync") < calls.index("thumbnail"), calls
