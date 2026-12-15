"""2026-12-15 PB-N01: produce failed with WinError 3 because staged asset paths passed MAX_PATH."""

from pathlib import Path

from healthvideo.workflows import produce
from healthvideo.workflows.project_progress import _find_tts_subprogress

SLUG = "dung-than-de-giai-doc-chua-benh-khi-nao-than-hoat-tinh-moi-co-ich"
LONGEST = "assets/illustrations/healthy-volunteer-vs-various-pill-bottles.png"


# PB-N01's real revision root; staging_path_errors only measures the string, nothing is created.
REAL_ROOT = Path("E:/Protect Your Health/projects") / SLUG / "revisions" / "002"


def test_old_slug_prefix_overflowed_and_new_prefix_fits() -> None:
    root = REAL_ROOT
    old_staged = len(str(root.resolve())) + 1 + len(f".{SLUG}.produce-") + 8 + 1 + len(LONGEST)
    assert old_staged >= 260  # the PB-N01 failure: shutil.copy2 -> WinError 3
    assert produce.STAGING_PREFIX == ".produce-"
    assert produce.staging_path_errors(root, [LONGEST]) == []


def test_overlong_asset_name_is_named_before_staging() -> None:
    root = REAL_ROOT
    too_long = "assets/illustrations/" + "x" * 90 + ".png"
    errors = produce.staging_path_errors(root, [LONGEST, too_long])
    assert len(errors) == 1 and too_long in errors[0] and "trước cổng y khoa" in errors[0]


def test_staging_directory_name_has_no_slug(tmp_path: Path) -> None:
    staged = produce._create_staging_directory(tmp_path / "renders", SLUG)
    assert staged.name.startswith(".produce-") and SLUG not in staged.name


def test_app_progress_still_sees_tts_in_new_staging_dir(tmp_path: Path) -> None:
    lines = tmp_path / ".produce-ab12cd34" / "audio" / "lines"
    lines.mkdir(parents=True)
    (lines / "N01.wav").write_bytes(b"RIFF")
    found = _find_tts_subprogress(tmp_path, SLUG, total_lines=4)
    assert found is not None and found[:2] == (1, 4)
