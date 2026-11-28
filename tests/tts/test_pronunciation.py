import pytest

from healthvideo.domain.pronunciation import PronunciationLexicon
from healthvideo.tts.pronunciation import apply_pronunciation, pronunciation_hash


def test_repository_lexicon_has_medical_terms_and_review_flags() -> None:
    from healthvideo.tts.pronunciation import (
        PRONUNCIATION_PROFILE_PATH,
        load_pronunciation_lexicon,
    )

    lexicon = load_pronunciation_lexicon(PRONUNCIATION_PROFILE_PATH)
    assert apply_pronunciation("Gout và monosodium urat, acid uric.", lexicon) == (
        "gút và mô-nô-sô-đi-um u-rát, a-xít u-ríc."
    )
    assert apply_pronunciation("ALT, AST, INR.", lexicon) == "ây-eo-ti, ây-ét-ti, ai-en-a."
    by_written = {entry.written: entry for entry in lexicon.entries}
    for confirmed in (
        "gout", "urat", "acid uric", "axit uric", "monosodium urat",
        "NLRP3", "IL-1β", "MSU", "colchicine", "allopurinol", "NSAID",
        "ALT", "AST", "INR",
    ):
        assert by_written[confirmed].needs_doctor_review is False
    for entry in lexicon.entries:
        if entry.needs_doctor_review:
            assert entry.note.strip()

    pending = PronunciationLexicon(
        schema_version="1.0",
        language="vi",
        version="test-pending",
        entries=[{"written": "uric", "spoken": "u-ríc", "needs_doctor_review": True}],
    )
    assert any(entry.needs_doctor_review for entry in pending.entries)


def test_literal_longest_complete_occurrence() -> None:
    lexicon = PronunciationLexicon(
        schema_version="1.0", language="vi", version="test-1",
        entries=[
            {"written": "AB", "spoken": "a bê"},
            {"written": "AB CD", "spoken": "a bê xê đê"},
        ],
    )
    source = "AB CD, AB; XAB ABX"
    assert apply_pronunciation(source, lexicon) == "a bê xê đê, a bê; XAB ABX"
    assert source == "AB CD, AB; XAB ABX"
    assert pronunciation_hash(lexicon) != pronunciation_hash(
        lexicon.model_copy(update={"version": "test-2"})
    )


@pytest.mark.parametrize("field", ["version", "written", "spoken"])
def test_rejects_blank_values(field: str) -> None:
    payload = {"schema_version": "1.0", "language": "vi", "version": "test",
               "entries": [{"written": "AB", "spoken": "a bê"}]}
    if field == "version":
        payload["version"] = "  "
    else:
        payload["entries"][0][field] = "  "
    with pytest.raises(ValueError):
        PronunciationLexicon.model_validate(payload)


def test_rejects_duplicate_normalized_written_terms() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        PronunciationLexicon(
            schema_version="1.0", language="vi", version="test",
            entries=[{"written": "AB", "spoken": "a bê"},
                     {"written": " ab ", "spoken": "a bê khác"}],
        )


def test_pronunciation_hash_covers_only_synthesized_text(tmp_path) -> None:
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.tts.pronunciation import (
        used_pronunciation_entries,
        used_pronunciation_hash,
    )

    lexicon_path = tmp_path / "profiles/pronunciation.vi.yaml"
    write_yaml_atomic(
        lexicon_path,
        {
            "schema_version": "1.0",
            "language": "vi",
            "version": "3",
            "entries": [
                {"written": "MetadataTerm", "spoken": "mê-ta"},
                {"written": "HBsAg", "spoken": "hát bê"},
                {"written": "ClipTerm", "spoken": "cờ-líp"},
                {"written": "OutroTerm", "spoken": "ao-trô"},
            ],
        },
    )
    rev = tmp_path / "revisions/001"
    script_path = rev / "script/script.yaml"
    write_yaml_atomic(
        script_path,
        {
            "schema_version": "1.0",
            "title": "MetadataTerm only in title",
            "lines": [
                {
                    "id": "MetadataTerm",
                    "text": "Xét nghiệm [pause] HBsAg.",
                    "delivery": {"intent": "MetadataTerm"},
                }
            ],
        },
    )
    write_yaml_atomic(
        rev / "storyboard/storyboard.yaml",
        {
            "schema_version": "1.0",
            "title": "MetadataTerm",
            "scenes": [
                {
                    "id": "S01",
                    "narration": "Xét nghiệm HBsAg.",
                    "on_screen_text": "MetadataTerm visual only",
                    "outro_text": "Nhớ OutroTerm nhé.",
                }
            ],
        },
    )
    write_yaml_atomic(
        rev / "posts/shorts-plan.yaml",
        {
            "schema_version": "1.0",
            "clips": [
                {
                    "id": "CL01",
                    "title": "MetadataTerm",
                    "hook_text": "Lưu ý ClipTerm ngay!",
                    "start_scene_id": "S01",
                    "end_scene_id": "S01",
                    "target_seconds": 60,
                    "caption": "MetadataTerm caption",
                    "safety_caveat": "MetadataTerm caveat",
                    "safe_zone_checked": True,
                }
            ],
        },
    )

    used = used_pronunciation_entries(lexicon_path, script_path, revision_root=rev)
    assert [item["written"] for item in used] == ["ClipTerm", "HBsAg", "OutroTerm"]
    before_hash = used_pronunciation_hash(lexicon_path, script_path, revision_root=rev)

    # Changing a metadata-only entry must NOT change the spoken pronunciation hash.
    write_yaml_atomic(
        lexicon_path,
        {
            "schema_version": "1.0",
            "language": "vi",
            "version": "3",
            "entries": [
                {"written": "MetadataTerm", "spoken": "mê-ta-khác"},
                {"written": "HBsAg", "spoken": "hát bê"},
                {"written": "ClipTerm", "spoken": "cờ-líp"},
                {"written": "OutroTerm", "spoken": "ao-trô"},
            ],
        },
    )
    assert used_pronunciation_hash(lexicon_path, script_path, revision_root=rev) == before_hash

    # Changing a clip hook entry DOES change the hash.
    write_yaml_atomic(
        lexicon_path,
        {
            "schema_version": "1.0",
            "language": "vi",
            "version": "3",
            "entries": [
                {"written": "MetadataTerm", "spoken": "mê-ta-khác"},
                {"written": "HBsAg", "spoken": "hát bê"},
                {"written": "ClipTerm", "spoken": "cờ-líp-mới"},
                {"written": "OutroTerm", "spoken": "ao-trô"},
            ],
        },
    )
    assert used_pronunciation_hash(lexicon_path, script_path, revision_root=rev) != before_hash
