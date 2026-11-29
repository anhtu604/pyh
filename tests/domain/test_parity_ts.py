"""Python <-> TypeScript schema parity tests against the real Node validator CLI."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from healthvideo.domain.storyboard import Storyboard
from healthvideo.render.input import RenderInput, validate_render_inputs
from healthvideo.storage.files import read_yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
HAS_NODE_MODULES = (REPO_ROOT / "video" / "node_modules" / "zod").exists()


def _base_render_payload() -> dict:
    return {
        "schema_version": "1.0",
        "title": "Parity test",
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
                "narration": "Lời thoại thử nghiệm.",
                "visual": "whiteboard",
                "on_screen_text": "Nhãn thử nghiệm",
                "visual_assets": [],
            }
        ],
    }


def _r5_render_payload(*, license_url: str | None, asset_path: str = "assets/cell.svg") -> dict:
    payload = _base_render_payload()
    payload["quality_profile"] = "r5_v1"
    payload["r5_contract"] = {
        "questions": [
            {"id": "Q1", "text": "Q1", "hook_line_id": "L1", "answer_line_ids": ["L1"]},
            {"id": "Q2", "text": "Q2", "hook_line_id": "L1", "answer_line_ids": ["L1"]},
        ],
        "blocks": [
            {
                "id": "B1",
                "line_ids": ["L1"],
                "question_ids": ["Q1", "Q2"],
                "takeaway_line_id": "L1",
                "professional_update": True,
            }
        ],
    }
    payload["r5_assets"] = [
        {
            "id": "cell",
            "path": asset_path,
            "title": "Cell",
            "author": "Author",
            "repository": "servier",
            "license": "CC BY 4.0",
            "license_url": license_url,
            "source_page": "https://smart.servier.com/cell/",
            "sha256": "a" * 64,
        }
    ]
    payload["scenes"][0]["resolved_shots"] = [
        {
            "id": "SH1",
            "kind": "recap",
            "tier": "cell",
            "component": "ScaleChain",
            "asset_paths": [],
            "question_ids": ["Q1"],
            "start_frame": 0,
            "end_frame": 90,
            "actions": [],
            "text_windows": [],
        }
    ]
    return payload


def _source_card_payload(**overrides: object) -> dict:
    payload = _base_render_payload()
    card: dict[str, object] = {
        "source_id": "R01",
        "title": "Synthetic study",
        "journal": "Lancet",
        "year": 2024,
        "pmid": "12345678",
        "doi": "10.1000/example",
        "interpretation": "Synthetic interpretation.",
    }
    card.update(overrides)
    payload["scenes"][0].update(
        visual="source_card",
        claim_id="C01",
        source_marker="[1]",
        source_card=card,
    )
    payload["scenes"][0].pop("on_screen_text", None)
    return payload


def _stat_gauge_payload(value: object) -> dict:
    payload = _base_render_payload()
    payload["scenes"][0].update(
        visual="stat_gauge",
        claim_id="C01",
        stat_gauge={"value": value, "unit": "mg/dL", "label": "Ngưỡng"},
    )
    payload["scenes"][0].pop("on_screen_text", None)
    return payload


def _visual_asset_payload(path: str) -> dict:
    payload = _base_render_payload()
    payload["scenes"][0]["visual_assets"] = [{"path": path, "role": "whiteboard"}]
    return payload


def _cta_payload(*, mascot_path: str = "clips/cta/welcome.svg", logo_path: str = "clips/cta/logo.svg") -> dict:
    payload = _base_render_payload()
    payload["scenes"][0]["duration_frames"] = 1710
    payload["youtube_cta"] = {
        "text": "Xem bản đầy đủ trên YouTube",
        "mascot_path": mascot_path,
        "logo_path": logo_path,
        "duration_frames": 90,
    }
    return payload


def _takeaway_alias_payload(**fields: object) -> dict:
    payload = copy.deepcopy(_base_render_payload())
    payload["scenes"][0].update(fields)
    return payload


PARITY_CASES = [
    pytest.param(_source_card_payload(year=2024), True, id="source_card_year_positive"),
    pytest.param(_source_card_payload(year=0), False, id="source_card_year_zero"),
    pytest.param(_source_card_payload(year=-5), False, id="source_card_year_negative"),
    pytest.param(_source_card_payload(pmid=None), True, id="source_card_pmid_none"),
    pytest.param(_source_card_payload(pmid=""), False, id="source_card_pmid_empty"),
    pytest.param(_source_card_payload(pmid="   "), False, id="source_card_pmid_blank"),
    pytest.param(_source_card_payload(doi=None), True, id="source_card_doi_none"),
    pytest.param(_source_card_payload(doi=""), False, id="source_card_doi_empty"),
    pytest.param(_source_card_payload(doi=" \t "), False, id="source_card_doi_blank"),
    pytest.param(_visual_asset_payload("assets/board.svg"), True, id="visual_asset_valid"),
    pytest.param(_visual_asset_payload("assets/my board.svg"), False, id="visual_asset_whitespace"),
    pytest.param(_r5_render_payload(license_url="https://creativecommons.org/licenses/by/4.0/", asset_path="assets/my cell.svg"), False, id="r5_asset_path_whitespace"),
    pytest.param(_cta_payload(mascot_path="clips/cta/my welcome.svg"), False, id="cta_mascot_whitespace"),
    pytest.param(_cta_payload(logo_path="clips/cta/my logo.svg"), False, id="cta_logo_whitespace"),
    pytest.param(_r5_render_payload(license_url="https://creativecommons.org/licenses/by/4.0/"), True, id="r5_license_url_valid"),
    pytest.param(_r5_render_payload(license_url="https://"), False, id="r5_license_url_scheme_only"),
    pytest.param(_r5_render_payload(license_url="https://creativecommons.org/licenses/by/4.0/ "), False, id="r5_license_url_whitespace"),
    pytest.param(_stat_gauge_payload("6.8"), True, id="stat_gauge_ascii_digit"),
    pytest.param(_stat_gauge_payload("²"), False, id="stat_gauge_unicode_superscript_digit"),
    pytest.param(_stat_gauge_payload("٠"), False, id="stat_gauge_arabic_indic_digit"),
    pytest.param(_takeaway_alias_payload(visual_takeaway="Ý nghĩa hợp lệ.", visualTakeaway=""), False, id="both_keys_empty_camel_fails"),
    pytest.param(_takeaway_alias_payload(visual_takeaway="", visualTakeaway="Ý nghĩa hợp lệ."), True, id="both_keys_valid_camel_wins"),
    pytest.param(_takeaway_alias_payload(visual_takeaway="Ý nghĩa hợp lệ.", visualTakeaway=None), False, id="both_keys_null_camel_fails"),
]


@pytest.mark.parametrize(("payload", "expected_valid"), PARITY_CASES)
def test_parity_cases(tmp_path: Path, payload: dict, expected_valid: bool) -> None:
    if not HAS_NODE_MODULES:
        pytest.skip("video/node_modules missing; real Node TS validator CLI unavailable")

    py_valid = True
    try:
        RenderInput.model_validate(payload)
    except (ValidationError, ValueError):
        py_valid = False

    json_path = tmp_path / "input.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    ts_incidents = validate_render_inputs([json_path], project_root=REPO_ROOT)
    ts_valid = len(ts_incidents) == 0

    assert py_valid is expected_valid, f"Python mismatch for {payload}"
    assert ts_valid is expected_valid, f"TS mismatch ({ts_incidents}) for {payload}"
    assert py_valid == ts_valid


def test_legacy_approved_storyboard_still_loads() -> None:
    fixture = (
        REPO_ROOT
        / "tests/fixtures/golden-project-v2/revisions/001/storyboard/storyboard.yaml"
    )
    board = Storyboard.model_validate(read_yaml(fixture))
    assert board.title == "Ăn mặn và tăng huyết áp"
    assert len(board.scenes) == 7

    # Legacy approved storyboards carrying previously accepted values still load with legacy context.
    legacy_payload = {
        "title": "Legacy approved",
        "scenes": [
            {
                "id": "S01",
                "start_frame": 0,
                "duration_frames": 90,
                "narration": "Nguồn cũ.",
                "visual": "source_card",
                "claim_id": "C01",
                "source_marker": "[1]",
                "source_card": {
                    "source_id": "R01",
                    "title": "Old source",
                    "journal": "",
                    "year": 0,
                    "pmid": "",
                    "doi": "  ",
                    "interpretation": "Old interpretation",
                },
                "visual_assets": [{"path": "assets/legacy board.svg", "role": "whiteboard"}],
            },
            {
                "id": "S02",
                "start_frame": 90,
                "duration_frames": 90,
                "narration": "Chỉ số cũ.",
                "visual": "stat_gauge",
                "claim_id": "C01",
                "stat_gauge": {"value": "²", "unit": "đơn vị", "label": "Chỉ số"},
            },
        ],
    }
    legacy_board = Storyboard.model_validate(
        legacy_payload, context={"allow_legacy_render_parity": True}
    )
    assert legacy_board.scenes[0].source_card.year == 0
    assert legacy_board.scenes[1].stat_gauge.value == "²"
