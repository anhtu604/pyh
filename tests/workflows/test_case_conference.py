"""Tests for the deterministic case-conference contract, validator, loader, and prompts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from healthvideo.workflows import case_conference as cc
from healthvideo.workflows import doctor_questions, incidents

REPO_ROOT = Path(__file__).resolve().parents[2]


def _base_request(**overrides) -> cc.ConferenceRequest:
    payload = {
        "slug": "an-com-trang-duong-huyet",
        "revision": "001",
        "trigger": "repeat_issue",
        "issue": {
            "issue_id": "PR-S03",
            "at": "S03@00:24",
            "criterion": "hinh_ro",
            "problem": "Nhãn tiếng Việt chồng lên viền sơ đồ ở 720p",
            "requested_fix": "Dời nhãn ra vùng trống hoặc chỉnh bố cục cảnh S03",
        },
        "requester_role": "product_critic",
        "roles": {
            "editor": {
                "can_edit": ["video/src/components/**/*.tsx", "posts/posts.yaml"],
                "can_generate": False,
            },
            "storyboard_director": {
                "can_edit": ["storyboard/storyboard.yaml", "assets/asset-manifest.yaml"],
                "can_generate": True,
            },
        },
        "locked": [
            "script/script.yaml",
            "evidence/**",
            "storyboard/storyboard.yaml:narration",
            "storyboard/storyboard.yaml:claim_id",
        ],
        "history": [
            "Vòng 1: editor thu nhỏ cỡ chữ nhưng nhãn vẫn đè đường viền",
        ],
    }
    payload.update(overrides)
    return cc.ConferenceRequest(**payload)


def _base_positions(request: cc.ConferenceRequest) -> list[cc.Position]:
    return [
        cc.Position(
            role=request.requester_role,
            can_do=["Kiểm lại keyframes 720p của cảnh S03 sau khi sửa"],
            cannot_do=["Không tự sửa file TSX hay storyboard"],
            proposal="Dời nhãn sang phải hoặc tách bố cục để không đè viền sơ đồ",
            needs=["Khung hình S03 mới không chồng chữ"],
        ),
        cc.Position(
            role="editor",
            can_do=["Chỉnh vị trí nhãn trong video/src/components/r5/SceneS03.tsx"],
            cannot_do=["Không sửa storyboard/storyboard.yaml", "Không sinh ảnh mới"],
            proposal="Dời nhãn sang vùng trống bên phải trong SceneS03.tsx",
            needs=[],
        ),
        cc.Position(
            role="storyboard_director",
            can_do=["Đổi bố cục shot S03 trong storyboard/storyboard.yaml"],
            cannot_do=["Không đổi narration hay claim_id đã khóa"],
            proposal="Giữ nguyên storyboard nếu editor dời được nhãn trong TSX",
            needs=[],
        ),
    ]


def test_conference_id_is_deterministic_and_sensitive_to_inputs() -> None:
    req1 = _base_request()
    req2 = _base_request()
    diff_slug = _base_request(slug="chu-de-khac")
    diff_rev = _base_request(revision="002")
    diff_issue = _base_request(
        issue={
            **req1.issue.model_dump(),
            "issue_id": "PR-S04",
        }
    )

    assert req1.conference_id == req2.conference_id
    assert req1.conference_id == cc.conference_id_for(
        req1.slug, req1.revision, req1.issue.issue_id
    )
    assert len(req1.conference_id) == 16
    assert req1.conference_id != diff_slug.conference_id
    assert req1.conference_id != diff_rev.conference_id
    assert req1.conference_id != diff_issue.conference_id


def test_should_convene_repeat_out_of_scope_and_already_held() -> None:
    cid = cc.conference_id_for("an-com", "001", "PR-01")
    r1 = {
        "slug": "an-com",
        "revision": "001",
        "issues": [{"issue_id": "PR-01", "kind": "defect"}],
        "issue_statuses": {"PR-01": "still_open"},
    }
    r2_open = {
        "slug": "an-com",
        "revision": "001",
        "issues": [{"issue_id": "PR-01", "kind": "defect"}],
        "issue_statuses": {"PR-01": "still_open"},
    }
    r2_resolved = {
        "slug": "an-com",
        "revision": "001",
        "issues": [],
        "issue_statuses": {"PR-01": "resolved"},
    }

    # Empty or single round without out_of_scope -> False
    assert cc.should_convene([], out_of_scope=False, already_held=set()) is False
    assert cc.should_convene([], out_of_scope=True, already_held=set()) is False
    assert cc.should_convene([r1], out_of_scope=False, already_held=set()) is False

    # Out of scope on first round -> True
    assert cc.should_convene([r1], out_of_scope=True, already_held=set()) is True

    # Repeated across 2 consecutive rounds -> True
    held: set[str] = set()
    rounds = [r1, r2_open]
    assert cc.should_convene(rounds, out_of_scope=False, already_held=held) is True
    assert held == set()  # pure: no mutation

    # Already held for this conference_id -> False even if repeated or out_of_scope
    assert cc.should_convene([r1, r2_open], out_of_scope=False, already_held={cid}) is False
    assert cc.should_convene([r1], out_of_scope=True, already_held={cid}) is False

    # Resolved on round 2, or non-consecutive (open -> resolved -> open) -> False
    assert cc.should_convene([r1, r2_resolved], out_of_scope=False, already_held=set()) is False
    assert (
        cc.should_convene([r1, r2_resolved, r2_open], out_of_scope=False, already_held=set())
        is False
    )

    # Per-issue round dicts & independent second issue check
    cid_2 = cc.conference_id_for("an-com", "001", "PR-02")
    mixed_r1 = {
        "slug": "an-com",
        "revision": "001",
        "issue_statuses": {"PR-01": "still_open"},
    }
    mixed_r2 = {
        "slug": "an-com",
        "revision": "001",
        "issue_statuses": {"PR-01": "still_open", "PR-02": "still_open"},
    }
    # PR-01 already held, PR-02 only open 1 round -> False
    assert (
        cc.should_convene([mixed_r1, mixed_r2], out_of_scope=False, already_held={cid})
        is False
    )
    # Third round: PR-02 now open 2 consecutive rounds and not in already_held -> True
    assert (
        cc.should_convene(
            [mixed_r1, mixed_r2, mixed_r2], out_of_scope=False, already_held={cid}
        )
        is True
    )
    assert (
        cc.should_convene(
            [mixed_r1, mixed_r2, mixed_r2],
            out_of_scope=False,
            already_held={cid, cid_2},
        )
        is False
    )


def test_validate_record_valid_assign_ask_doctor_and_consented_drop() -> None:
    request = _base_request()
    positions = _base_positions(request)

    assign_record = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action="Dời nhãn sang phải trong SceneS03.tsx",
            targets=["video/src/components/r5/SceneS03.tsx"],
            close_criteria=["Nhãn S03 không chạm đường viền ở 720p"],
        ),
    )
    assert cc.validate_record(request, assign_record) == []

    ask_record = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="ask_doctor",
            question="Cảnh S03 chật nhãn ở 720p, bác sĩ chọn phương án nào?",
            options=[
                cc.DecisionOption(
                    label="Tách S03 thành 2 shot liên tiếp",
                    effect="Mỗi shot ít chữ hơn, nhịp nhanh hơn",
                ),
                cc.DecisionOption(
                    label="Giữ 1 shot và rút gọn nhãn phụ",
                    effect="Không đổi thời lượng shot",
                ),
            ],
        ),
    )
    assert ask_record.decision.recommended == ask_record.decision.options[0]
    assert cc.validate_record(request, ask_record) == []

    consented_positions = [
        cc.Position(
            role=request.requester_role,
            can_do=[],
            cannot_do=["Chưa kiểm được chi tiết này bằng khung tĩnh hiện có"],
            proposal="Điểm này chưa kiểm được khách quan ở bước hiện tại, đồng ý bỏ",
            needs=[],
        ),
        *positions[1:],
    ]
    drop_record = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=consented_positions,
        decision=cc.Decision(
            kind="drop_issue",
            reason="Người chấm xác nhận điều kiện chưa kiểm được bằng công cụ hiện hành",
        ),
    )
    assert cc.validate_record(request, drop_record) == []


def test_validate_record_rejects_each_rule_violation() -> None:
    request = _base_request()
    positions = _base_positions(request)

    # 1. conference_id mismatch
    bad_id = cc.ConferenceRecord(
        conference_id="0000000000000000",
        positions=positions,
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action="Sửa nhãn",
            targets=["video/src/components/r5/SceneS03.tsx"],
            close_criteria=["Không chồng chữ"],
        ),
    )
    assert any("conference_id" in err for err in cc.validate_record(request, bad_id))

    # 2. owner_role outside roles or out-of-scope target
    unknown_owner = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="assign",
            owner_role="writer",
            action="Sửa kịch bản",
            targets=["posts/posts.yaml"],
            close_criteria=["Xong"],
        ),
    )
    assert any("owner_role" in err for err in cc.validate_record(request, unknown_owner))

    out_of_can_edit = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action="Sửa trực tiếp storyboard",
            targets=["storyboard/storyboard.yaml"],
            close_criteria=["Xong"],
        ),
    )
    assert any("can_edit" in err for err in cc.validate_record(request, out_of_can_edit))

    # 3. locked target (whole file, glob, and field lock vs editable field)
    locked_file_req = _base_request(
        roles={
            "editor": {
                "can_edit": ["script/**", "evidence/**", "storyboard/**"],
                "can_generate": False,
            },
            "storyboard_director": {
                "can_edit": ["storyboard/**"],
                "can_generate": True,
            },
        }
    )
    for locked_target in (
        "script/script.yaml",
        "evidence/claims.yaml",
        "storyboard/storyboard.yaml:S03.narration",
        "storyboard/storyboard.yaml#claim_id",
        "storyboard/storyboard.yaml/narration",
    ):
        rec_locked = cc.ConferenceRecord(
            conference_id=locked_file_req.conference_id,
            positions=_base_positions(locked_file_req),
            decision=cc.Decision(
                kind="assign",
                owner_role="editor",
                action="Chạm vùng khóa",
                targets=[locked_target],
                close_criteria=["Xong"],
            ),
        )
        errs = cc.validate_record(locked_file_req, rec_locked)
        assert any("locked" in err for err in errs), locked_target

    # Editable non-locked field on storyboard is allowed
    rec_editable_field = cc.ConferenceRecord(
        conference_id=locked_file_req.conference_id,
        positions=_base_positions(locked_file_req),
        decision=cc.Decision(
            kind="assign",
            owner_role="storyboard_director",
            action="Chỉnh shots của S03",
            targets=["storyboard/storyboard.yaml:S03.shots"],
            close_criteria=["S03 không chồng chữ"],
        ),
    )
    assert cc.validate_record(locked_file_req, rec_editable_field) == []

    # 4. needs_new_visual assigned to role with can_generate=False
    visual_req = _base_request(trigger="needs_new_visual")
    no_gen_rec = cc.ConferenceRecord(
        conference_id=visual_req.conference_id,
        positions=_base_positions(visual_req),
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action=" Đổi zoom ảnh cũ trong TSX",
            targets=["video/src/components/r5/SceneS03.tsx"],
            close_criteria=["Đổi góc nhìn"],
        ),
    )
    assert any("can_generate" in err for err in cc.validate_record(visual_req, no_gen_rec))

    # 5. empty close_criteria
    empty_criteria_rec = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action="Dời nhãn",
            targets=["video/src/components/r5/SceneS03.tsx"],
            close_criteria=[],
        ),
    )
    assert any(
        "close_criteria" in err for err in cc.validate_record(request, empty_criteria_rec)
    )

    # 6. ask_doctor wrong option count (1 and 4) or wrong recommended
    one_opt = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="ask_doctor",
            question="Chọn phương án?",
            options=[cc.DecisionOption(label="Chỉ 1", effect="Không đủ lựa chọn")],
        ),
    )
    assert any("2 đến 3" in err for err in cc.validate_record(request, one_opt))

    four_opts = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="ask_doctor",
            question="Chọn phương án?",
            options=[
                cc.DecisionOption(label=f"Phương án {i}", effect=f"Hệ quả {i}")
                for i in range(1, 5)
            ],
        ),
    )
    assert any("2 đến 3" in err for err in cc.validate_record(request, four_opts))

    wrong_rec = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="ask_doctor",
            question="Chọn phương án?",
            options=[
                cc.DecisionOption(label="Phương án 1", effect="Hệ quả 1"),
                cc.DecisionOption(label="Phương án 2", effect="Hệ quả 2"),
            ],
            recommended=cc.DecisionOption(label="Phương án 2", effect="Hệ quả 2"),
        ),
    )
    assert any("options[0]" in err for err in cc.validate_record(request, wrong_rec))

    # 7. duplicate role in positions (second round smuggled into one record)
    dup_pos = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=[*positions, positions[1]],
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action="Dời nhãn",
            targets=["video/src/components/r5/SceneS03.tsx"],
            close_criteria=["Xong"],
        ),
    )
    assert any("một vòng" in err for err in cc.validate_record(request, dup_pos))

    # 8. drop_issue without critic agreement (even if owner says "không cần")
    owner_says_no_need = [
        positions[0],
        cc.Position(
            role="editor",
            can_do=[],
            cannot_do=[],
            proposal="Theo tôi chi tiết này không cần sửa",
            needs=[],
        ),
        positions[2],
    ]
    unconsented_drop = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=owner_says_no_need,
        decision=cc.Decision(kind="drop_issue", reason="Tự ý bỏ lỗi của người chấm"),
    )
    assert any("drop_issue" in err for err in cc.validate_record(request, unconsented_drop))


def test_load_record_returns_valid_and_raises_typed_incidents(tmp_path: Path) -> None:
    request = _base_request()
    missing_path = tmp_path / "missing-record.yaml"

    with pytest.raises(incidents.IncidentError) as missing_exc:
        cc.load_record(missing_path, request)
    inc_missing = missing_exc.value.incident
    assert inc_missing.code == "conference.missing"
    assert inc_missing.klass == "transient"
    assert inc_missing.revision == request.revision
    assert inc_missing.target == incidents.Target(file=missing_path.as_posix())

    # Malformed YAML -> conference.invalid + deterministic_data
    bad_yaml_path = tmp_path / "bad-syntax.yaml"
    bad_yaml_path.write_text("conference_id: [unclosed\n", encoding="utf-8")
    with pytest.raises(incidents.IncidentError) as syntax_exc:
        cc.load_record(bad_yaml_path, request)
    inc_syntax = syntax_exc.value.incident
    assert inc_syntax.code == "conference.invalid"
    assert inc_syntax.klass == "deterministic_data"
    assert inc_syntax.target == incidents.Target(file=bad_yaml_path.as_posix())

    # Rule violation in YAML -> conference.invalid + deterministic_data
    invalid_rule_path = tmp_path / "invalid-rule.yaml"
    invalid_payload = {
        "conference_id": request.conference_id,
        "positions": [p.model_dump() for p in _base_positions(request)],
        "decision": {
            "kind": "assign",
            "owner_role": "editor",
            "action": "Dời nhãn",
            "targets": ["video/src/components/r5/SceneS03.tsx"],
            "close_criteria": [],
        },
    }
    invalid_rule_path.write_text(
        yaml.safe_dump(invalid_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    with pytest.raises(incidents.IncidentError) as rule_exc:
        cc.load_record(invalid_rule_path, request)
    assert rule_exc.value.incident.code == "conference.invalid"
    assert rule_exc.value.incident.klass == "deterministic_data"
    assert rule_exc.value.incident.target == incidents.Target(
        file=invalid_rule_path.as_posix()
    )

    # Valid YAML -> returns parsed ConferenceRecord
    valid_path = tmp_path / "valid-record.yaml"
    valid_payload = {
        **invalid_payload,
        "decision": {
            **invalid_payload["decision"],
            "close_criteria": ["Nhãn S03 đọc rõ ở 720p, không cắt nét"],
        },
    }
    valid_path.write_text(
        yaml.safe_dump(valid_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    loaded = cc.load_record(valid_path, request)
    assert loaded.conference_id == request.conference_id
    assert loaded.decision.kind == "assign"


def test_to_doctor_question_matches_doctor_questions_ask_contract(tmp_path: Path) -> None:
    long_problem = "Nhãn giải phẫu bị tràn khỏi khung an toàn ở nhiều vị trí. " * 6
    request = _base_request(
        issue={
            "issue_id": "PR-S03",
            "at": "S03@00:24",
            "criterion": "hinh_ro",
            "problem": long_problem,
            "requested_fix": "Tách cảnh hoặc rút gọn nhãn",
        }
    )
    record = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=_base_positions(request),
        decision=cc.Decision(
            kind="ask_doctor",
            question="Cảnh S03 nhiều nhãn giải phẫu không vừa 1 khung, bác sĩ chọn hướng nào?",
            options=[
                cc.DecisionOption(
                    label="Tách S03 thành 2 shot nối tiếp (Đề xuất)",
                    effect="Giữ đủ nhãn tiếng Việt đọc rõ ở 720p, không đổi lời đọc",
                ),
                cc.DecisionOption(
                    label="Giữ 1 shot và chỉ hiện 3 nhãn chính",
                    effect="Khung gọn ngay nhưng bớt chú thích phụ",
                ),
                cc.DecisionOption(
                    label="Giữ nguyên bản dựng hiện tại để xem ở cổng video",
                    effect="Không dựng lại, bác sĩ quyết định trực tiếp trên MP4",
                ),
            ],
        ),
    )

    payload = cc.to_doctor_question(request, record)
    # Pure builder: must not write doctor-question.yaml on its own
    assert doctor_questions.open_question(tmp_path, request.slug) is None
    assert payload["slug"] == request.slug
    assert payload["station"] == "12"
    assert payload["kind"] == "case_conference"
    assert payload["fingerprint"] == request.conference_id
    assert len(payload["options"]) == 3
    assert payload["options"][0]["label"].startswith("Tách S03")
    assert payload["options"][0]["detail"].startswith("Giữ đủ nhãn")
    assert len(payload["context"][0]["summary"]) <= doctor_questions.MAX_SUMMARY_CHARS

    # Verify compatibility by invoking doctor_questions.ask with unpacked payload
    created = doctor_questions.ask(tmp_path, **payload)
    assert created["status"] == "open"
    assert created["question"] == record.decision.question
    assert [opt["label"] for opt in created["options"]] == [
        opt.label for opt in record.decision.options
    ]

    # Non-ask_doctor record must raise ValueError
    assign_record = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=_base_positions(request),
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action="Dời nhãn",
            targets=["video/src/components/r5/SceneS03.tsx"],
            close_criteria=["Xong"],
        ),
    )
    with pytest.raises(ValueError, match="ask_doctor"):
        cc.to_doctor_question(request, assign_record)


def test_render_prompt_and_coordinator_senior_skill_contract() -> None:
    request = _base_request()
    positions = _base_positions(request)[:2]

    for kind in ("critic", "owner", "chair"):
        rendered = cc.render_prompt(
            kind,
            request,
            positions,
            output_path=f"reviews/conferences/{request.conference_id}/{kind}.yaml",
            role="editor" if kind == "owner" else None,
        )
        assert request.conference_id in rendered
        assert request.slug in rendered
        assert request.issue.issue_id in rendered
        assert request.issue.problem in rendered
        assert "storyboard/storyboard.yaml:narration" in rendered
        assert f"reviews/conferences/{request.conference_id}/{kind}.yaml" in rendered
        assert "SceneS03.tsx" in rendered  # from positions YAML

        raw_template = (cc.PROMPTS_DIR / f"case_conference_{kind}.md").read_text(
            encoding="utf-8"
        )
        yaml_sample = raw_template.split("```yaml\n", 1)[1].split("```", 1)[0]
        parsed_sample = yaml.safe_load(yaml_sample)
        assert isinstance(parsed_sample, dict)

    with pytest.raises(ValueError, match="không hợp lệ"):
        cc.render_prompt("invalid_kind", request)  # type: ignore[arg-type]

    skill_path = REPO_ROOT / ".agents/skills/pyh-coordinator-senior/SKILL.md"
    skill_text = skill_path.read_text(encoding="utf-8")
    assert "## Chủ trì hội chẩn" in skill_text
    section = "## Chủ trì hội chẩn" + skill_text.split("## Chủ trì hội chẩn", 1)[1]
    section_lines = [line for line in section.strip().splitlines() if line.strip()]
    assert 8 <= len(section_lines) <= 15
    assert "prompts/case_conference_chair.md" in section

    lock_data = json.loads((REPO_ROOT / "skills-lock.json").read_text(encoding="utf-8"))
    expected_hash = hashlib.sha256(
        skill_path.read_bytes().replace(b"\r\n", b"\n")
    ).hexdigest()
    assert lock_data["skills"]["pyh-coordinator-senior"]["computedHash"] == expected_hash


def test_real_case_s01_rice_bowl_hook_shared_visual_conference(tmp_path: Path) -> None:
    """Real reproduction: S01 hook keeps the same rice-bowl image across 0–12s
    and shares that image asset with S20/S48/S52 (`needs_new_visual`).
    """
    request = cc.ConferenceRequest(
        slug="an-gao-lut-thay-com-trang",
        revision="002",
        trigger="needs_new_visual",
        issue={
            "issue_id": "PR-S01-HOOK",
            "at": "S01@00:00-00:12",
            "criterion": "mo_ket",
            "problem": "S01 hook cùng hình bát cơm 0–12 giây, shot S01 dùng chung ảnh với S20/S48/S52",
            "requested_fix": "Tách ảnh riêng cho S01 hook và đổi khung hình mở đầu thay vì dùng lại ảnh chung",
        },
        requester_role="product_critic",
        roles={
            "editor": {
                "can_edit": ["video/src/components/**/*.tsx", "video/src/scenes/**/*.tsx"],
                "can_generate": False,
            },
            "storyboard_director": {
                "can_edit": ["storyboard/storyboard.yaml", "assets/asset-manifest.yaml"],
                "can_generate": True,
            },
        },
        locked=[
            "script/script.yaml",
            "evidence/**",
            "storyboard/storyboard.yaml:narration",
            "storyboard/storyboard.yaml:claim_id",
        ],
        history=[
            "Vòng 1: editor chỉnh hiệu ứng pan/zoom nhưng S01 vẫn giữ cùng hình bát cơm 0–12 giây",
            "Vòng 2: không thể ghi đè file ảnh hiện có vì S20, S48 và S52 đang dùng chung asset đó",
        ],
    )

    positions = [
        cc.Position(
            role="product_critic",
            can_do=["Kiểm lại hook-transitions 0–12 giây của S01 và các cảnh S20/S48/S52"],
            cannot_do=["Không tự sinh hình mới hay sửa storyboard"],
            proposal="Cần sinh và gắn asset hình riêng cho S01 hook, không ảnh hưởng S20/S48/S52",
            needs=["Asset hình mới riêng cho S01"],
        ),
        cc.Position(
            role="editor",
            can_do=["Chỉnh chuyển động camera trong component TSX"],
            cannot_do=[
                "Không có quyền can_generate để sinh ảnh mới",
                "Không sửa được storyboard/storyboard.yaml hay assets/asset-manifest.yaml",
            ],
            proposal="Chuyển storyboard_director tách asset riêng cho S01 thay vì chọn lại ảnh cũ",
            needs=["Asset hình riêng cho S01 từ storyboard_director"],
        ),
        cc.Position(
            role="storyboard_director",
            can_do=[
                "Khai báo asset hình mới riêng cho S01 trong assets/asset-manifest.yaml",
                "Cập nhật shot S01 trong storyboard/storyboard.yaml, giữ nguyên ảnh của S20/S48/S52",
            ],
            cannot_do=["Không sửa narration hay claim_id đã qua cổng duyệt y khoa"],
            proposal="Sinh ảnh mới riêng cho S01 hook và tách khỏi asset dùng chung với S20/S48/S52",
            needs=["Chạy lại bước sinh hình và render cảnh S01"],
        ),
    ]

    # 1. REJECTED: assigning editor to re-pick old image (lacks can_generate, and/or out of scope)
    bad_editor_reselect = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="assign",
            owner_role="editor",
            action="Chọn lại ảnh cũ có sẵn trong dự án và đổi hiệu ứng zoom cho S01",
            targets=["video/src/scenes/HookScene.tsx"],
            close_criteria=["S01 đổi zoom từ 0–12 giây"],
        ),
    )
    editor_errors = cc.validate_record(request, bad_editor_reselect)
    assert editor_errors
    assert any("can_generate" in err for err in editor_errors)

    bad_path = tmp_path / "bad-s01-editor.yaml"
    bad_path.write_text(
        yaml.safe_dump(bad_editor_reselect.model_dump(mode="json"), allow_unicode=True),
        encoding="utf-8",
    )
    with pytest.raises(incidents.IncidentError) as exc_info:
        cc.load_record(bad_path, request)
    assert exc_info.value.incident.code == "conference.invalid"

    # 2. ACCEPTED: assigning storyboard_director (can_generate=True) to split & generate dedicated S01 image
    valid_assign_generator = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="assign",
            owner_role="storyboard_director",
            action="Sinh ảnh mới riêng cho S01 hook và tách khỏi ảnh bát cơm dùng chung với S20/S48/S52",
            targets=["storyboard/storyboard.yaml", "assets/asset-manifest.yaml"],
            close_criteria=[
                "S01 dùng mã asset hình riêng, không trùng asset của S20/S48/S52",
                "Hook 0–12 giây đổi khung hình đúng nhịp và giữ nguyên narration đã duyệt",
            ],
        ),
    )
    assert cc.validate_record(request, valid_assign_generator) == []

    # 3. ACCEPTED: ask_doctor with 2–3 options (recommended first)
    valid_ask_doctor = cc.ConferenceRecord(
        conference_id=request.conference_id,
        positions=positions,
        decision=cc.Decision(
            kind="ask_doctor",
            question="Cảnh mở đầu S01 (0–12 giây) đang dùng chung một hình bát cơm với S20/S48/S52. Bác sĩ chọn phương án nào?",
            options=[
                cc.DecisionOption(
                    label="Sinh thêm hình mới riêng cho S01 hook",
                    effect="Tách S01 khỏi ảnh dùng chung với S20/S48/S52 rồi dựng lại video, giữ nguyên lời đọc",
                ),
                cc.DecisionOption(
                    label="Giữ hình hiện tại và xem trực tiếp ở cổng duyệt video",
                    effect="Không sinh thêm ảnh mới, chuyển sang cổng video để bác sĩ quyết định",
                ),
            ],
        ),
    )
    assert cc.validate_record(request, valid_ask_doctor) == []
    dq_payload = cc.to_doctor_question(request, valid_ask_doctor)
    assert dq_payload["options"][0]["label"] == "Sinh thêm hình mới riêng cho S01 hook"
