from pathlib import Path

import pytest
import yaml

CATALOGS = sorted(Path(__file__).resolve().parents[2].glob("library/medanim/*/assets.yaml"))


@pytest.mark.parametrize("catalog", CATALOGS, ids=lambda p: p.parent.name)
def test_library_assets_record_retrieval_date(catalog: Path) -> None:
    # PYH-007 2026-12-12: stage-r5-assets copied a library entry with retrieved_at: null and
    # step preflight blocked storyboard_design overnight. Every library asset must carry the
    # date its bytes were verified against original_url.
    assets = yaml.safe_load(catalog.read_text(encoding="utf-8"))["assets"]
    missing = [row.get("id") for row in assets if not str(row.get("retrieved_at") or "").strip()]
    assert missing == []


def test_library_catalogs_exist() -> None:
    assert CATALOGS
