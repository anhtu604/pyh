"""Ensure every git-tracked YAML file under profiles/ parses with yaml.safe_load."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _tracked_profile_yamls() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", "profiles"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    )
    paths: list[Path] = []
    for raw in result.stdout.decode("utf-8").split("\0"):
        if not raw:
            continue
        rel = Path(raw)
        if rel.parent == Path("profiles") and rel.suffix.lower() in {".yaml", ".yml"}:
            paths.append(REPO_ROOT / rel)
    return sorted(paths)


TRACKED_PROFILE_YAMLS = _tracked_profile_yamls()


def test_tracked_profile_yamls_exist() -> None:
    assert TRACKED_PROFILE_YAMLS, "expected at least one tracked YAML file in profiles/"


@pytest.mark.parametrize(
    "profile_path",
    TRACKED_PROFILE_YAMLS,
    ids=lambda path: path.name,
)
def test_profile_yaml_safe_load(profile_path: Path) -> None:
    parsed = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    assert parsed is not None
