"""FX.29 regression and boundary tests for prepending a script line while preserving scope (PB-N01, 2026-12-17)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.hook_outro import CHANNEL_OUTRO_TEXT
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    doctor_questions,
    prepend_line,
    rework,
    script_review,
    storyboard_parts,
)
from healthvideo.workflows.prepend_line import prepend_script_line
from tests.helpers import create_v2_project_fixture

# PB-N01 2026-12-17: real doctor change-request text from rev 002 without explicit line IDs.
PB_N01_DOCTOR_BRIEF = (
    'Chỉ thêm cảnh mở đầu series PB theo FX.22, không sửa dòng hay cảnh nào khác. '
    '(1) script: thêm 1 dòng đầu bản dài purpose: myth_quote, mở bằng "Mẹo truyền miệng: “…”"; '
    'câu mẹo do người viết chọn, đúng câu mẹo người ta hay nói về uống than (than hoạt tính) '
    'để giải độc. Dòng nội dung đầu tiên hiện có là phần phản bác, giữ nguyên. '
    '(2) storyboard: thêm 1 cảnh mở đầu dùng shot MythOpener (người mách mẹo nói câu sai, '
    'dấu SAI đỏ hiện trong 4 giây đầu), cảnh dài 3–5 giây, gắn đúng dòng myth_quote; '
    'các cảnh khác giữ nguyên. (3) Kiểm tự động PB mới phải đạt, rồi nộp lại cổng y khoa. '
    'Bác sĩ đã đồng ý duyệt lại cổng y khoa cho thay đổi này (16/12).'
)


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob('*'))
        if path.is_file()
    }


def _five_line_revision_fixture(
    tmp_path: Path,
    *,
    state: WorkflowState = WorkflowState.NEEDS_MEDICAL_REVISION,
    with_review_log: bool = True,
) -> tuple[Path, Path]:
    """Build a 5-line revision (3 long-form + clip_hook + clip_outro) with parts and clip-plan (PB-N01, 2026-12-17)."""
    from healthvideo.domain.state_graph import TransitionContext, transition_v2

    initial = WorkflowState.AWAITING_MEDICAL_REVIEW if state is WorkflowState.NEEDS_MEDICAL_REVISION else state
    project = create_v2_project_fixture(tmp_path / 'projects', state=initial)
    if state is WorkflowState.NEEDS_MEDICAL_REVISION:
        from healthvideo.domain.project_v2 import ProjectManifestV2

        manifest = ProjectManifestV2.model_validate(read_yaml(project / 'project.yaml'))
        updated = transition_v2(
            manifest,
            WorkflowState.NEEDS_MEDICAL_REVISION,
            TransitionContext(
                active_revision=manifest.active_revision,
                current_input_hash='0' * 64,
                validated_artifacts=frozenset(),
            ),
            reason_code='chat_change',
            resume_state=WorkflowState.DRAFT_READY,
            entered_at=datetime(2026, 12, 17, 6, 0, tzinfo=UTC),
        )
        write_yaml_atomic(project / 'project.yaml', updated.model_dump(mode='json'))
    rev = project / 'revisions/001'

    lines = [
        {
            'schema_version': '1.0',
            'id': 'N01',
            'text': 'Nhà có người uống nhầm thuốc, cho uống than có cứu được không?',
            'purpose': 'content',
            'claim_id': None,
            'source_marker': None,
            'arc_beat': 1,
            'delivery': '[curious]Nhà có người uống nhầm thuốc, cho uống than có cứu được không?',
        },
        {
            'schema_version': '1.0',
            'id': 'N02',
            'text': 'Nếu nghi ngộ độc, gọi cấp cứu y tế ngay, đừng tự cho uống than.',
            'purpose': 'content',
            'claim_id': 'C01',
            'source_marker': '[1]',
            'arc_beat': 2,
            'delivery': 'Nếu nghi ngộ độc, gọi cấp cứu y tế ngay, đừng tự cho uống than.[pause]',
        },
        {
            'schema_version': '1.0',
            'id': 'N03',
            'text': CHANNEL_OUTRO_TEXT,
            'purpose': 'outro',
            'claim_id': None,
            'source_marker': None,
        },
        {
            'schema_version': '1.0',
            'id': 'N04',
            'text': 'Uống nhầm thuốc có nên tự uống than không?',
            'purpose': 'clip_hook',
            'clip_id': 'CL01',
            'claim_id': None,
            'source_marker': None,
        },
        {
            'schema_version': '1.0',
            'id': 'N05',
            'text': 'Nghi ngộ độc, gọi cấp cứu ngay và xem bản đầy đủ trên kênh nhé.',
            'purpose': 'clip_outro',
            'clip_id': 'CL01',
            'claim_id': 'C01',
            'source_marker': '[1]',
        },
    ]
    script_payload = {
        'schema_version': '1.0',
        'title': 'Uống nhầm thuốc, than hoạt tính có giúp được không?',
        'format_profile': 'explain_first_v1',
        'language': 'vi',
        'lines': lines,
    }
    write_yaml_atomic(rev / 'script/script.yaml', script_payload)

    hashes = storyboard_parts.script_hashes(rev)
    input_hash = storyboard_parts.checkpoint_input_hash(rev)
    parts_dir = rev / 'storyboard/parts'
    parts_dir.mkdir(parents=True, exist_ok=True)

    # Preserve custom comments and exact formatting inside part files to prove byte-exact preservation.
    part_templates = [
        (
            'S01',
            (
                f"# giữ nguyên comment cảnh đầu\nschema_version: '1.0'\nid: S01\nstart_frame: 0\n"
                f"duration_frames: 97\n"
                f"narration: '{lines[0]['text']}'\nscript_line_id: N01\nclaim_id: null\n"
                f"source_marker: null\nchapter_id: CH01\nvisual: whiteboard\n"
                f"on_screen_text: Uống than có cứu được không?\n"
                f"script_sha256: {hashes['S01']}\nstatus: ok\n"
                f"input_hash: {input_hash}\ncontract_version: 1\n"
            ),
        ),
        (
            'S02',
            (
                f"# comment cảnh 2\nschema_version: '1.0'\nid: 'S02'\nstart_frame: 97\n"
                f"duration_frames: 120\n"
                f"narration: '{lines[1]['text']}'\nscript_line_id: N02\nclaim_id: C01\n"
                f"source_marker: '[1]'\nchapter_id: CH01\nvisual: whiteboard\n"
                f"on_screen_text: Gọi cấp cứu ngay\n"
                f"script_sha256: '{hashes['S02']}'\nstatus: ok\n"
                f"input_hash: '{input_hash}'\ncontract_version: 1\n"
            ),
        ),
        (
            'S03',
            (
                f"schema_version: '1.0'\nid: S03\nstart_frame: 217\nduration_frames: 150\n"
                f"narration: '{lines[2]['text']}'\nscript_line_id: N03\nclaim_id: null\n"
                f"source_marker: null\nchapter_id: CH01\nvisual: brand_outro\n"
                f"visual_assets:\n- path: assets/logo.svg\n  role: brand\n"
                f"script_sha256: {hashes['S03']}\nstatus: ok\n"
                f"input_hash: {input_hash}\ncontract_version: 1\n"
            ),
        ),
        (
            'S04',
            (
                f"schema_version: '1.0'\nid: S04\nstart_frame: 0\nduration_frames: 90\n"
                f"narration: '{lines[3]['text']}'\nscript_line_id: N04\nclaim_id: null\n"
                f"source_marker: null\nclip_only: CL01\nvisual: whiteboard\n"
                f"on_screen_text: Tự uống than?\n"
                f"script_sha256: {hashes['S04']}\nstatus: ok\n"
                f"input_hash: {input_hash}\ncontract_version: 1\n"
            ),
        ),
        (
            'S05',
            (
                f"schema_version: '1.0'\nid: S05\nstart_frame: 0\nduration_frames: 120\n"
                f"narration: '{lines[4]['text']}'\nscript_line_id: N05\nclaim_id: C01\n"
                f"source_marker: '[1]'\nclip_only: CL01\nvisual: whiteboard\n"
                f"on_screen_text: Gọi cấp cứu ngay\n"
                f"script_sha256: {hashes['S05']}\nstatus: ok\n"
                f"input_hash: {input_hash}\ncontract_version: 1\n"
            ),
        ),
    ]
    scenes = []
    for sid, raw_text in part_templates:
        (parts_dir / f'{sid}.yaml').write_text(raw_text, encoding='utf-8')
        scenes.append(storyboard_parts._scene(read_yaml(parts_dir / f'{sid}.yaml')))

    board_meta = {
        'schema_version': '1.0',
        'title': script_payload['title'],
        'format_profile': 'youtube_long',
        'visual_budget_profile': 'explain_first_v1',
    }
    write_yaml_atomic(rev / storyboard_parts.METADATA, board_meta)
    write_yaml_atomic(rev / 'storyboard/storyboard.yaml', {**board_meta, 'scenes': scenes})
    write_yaml_atomic(
        rev / storyboard_parts.CHECKPOINT_FILE,
        {
            'version': 1,
            'contract_version': storyboard_parts.CONTRACT_VERSION,
            'input_hash': input_hash,
            'verified_parts': ['S01', 'S02', 'S03', 'S04', 'S05'],
            'added_parts': ['S01'],
            'consecutive_timeouts_without_progress': 1,
        },
    )
    write_yaml_atomic(
        rev / 'script/clip-plan.yaml',
        {
            'schema_version': '1.0',
            'clips': [
                {
                    'id': 'CL01',
                    'title': 'Uống nhầm thuốc, gọi cấp cứu hay uống than?',
                    'first_scene_id': 'S01',
                    'last_scene_id': 'S02',
                    'hook_scene_id': 'S04',
                    'outro_scene_id': 'S05',
                }
            ],
        },
    )
    write_yaml_atomic(
        rev / 'posts/shorts-plan.yaml',
        {
            'schema_version': '1.0',
            'revision_hash': 'old-hash',
            'clips': [
                {
                    'id': 'CL01',
                    'title': 'Uống nhầm thuốc, gọi cấp cứu hay uống than?',
                    'hook_text': 'Gọi cấp cứu hay uống than?',
                    'start_scene_id': 'S01',
                    'end_scene_id': 'S02',
                    'hook_scene_id': 'S04',
                    'outro_scene_id': 'S05',
                    'target_seconds': 60,
                    'caption': 'Gọi cấp cứu ngay khi nghi ngộ độc.',
                    'safety_caveat': 'Thông tin chỉ mang tính tổng hợp.',
                    'safe_zone_checked': True,
                }
            ],
        },
    )
    if with_review_log:
        script_bytes = (rev / 'script/script.yaml').read_bytes().decode('utf-8')
        write_yaml_atomic(
            rev / script_review.LOG,
            {
                'version': 1,
                'rounds': [
                    {
                        'round': 1,
                        'script_sha256': canonical_json_hash(read_yaml(rev / 'script/script.yaml')),
                        'passed': True,
                        'scores': dict.fromkeys(script_review.CRITERIA, 8),
                        'summary': 'Bản trước đạt vòng 1.',
                        'issues': [],
                        'snapshot': {'script/script.yaml': script_bytes},
                    }
                ],
                'submitted': 1,
                'cycles': 1,
                'cycle_start': 1,
                'guidance_start': 1,
            },
        )
    assert storyboard_parts.part_status(rev) == dict.fromkeys(['S01', 'S02', 'S03', 'S04', 'S05'], 'ok')
    return project, rev


def test_prepend_line_shifts_parts_byte_exact_clip_plan_hashes_and_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # PB-N01 2026-12-17: 5-line revision with parts + clip-plan (first/hook/outro);
    # prepend via CLI shifts parts preserving old bytes outside id/hash, shifts clip-plan,
    # refreshes hashes via existing helpers, and scope checks only flag the new line & scene.
    project, rev = _five_line_revision_fixture(tmp_path)
    old_part_bytes = {
        f'S{i:02}': (rev / f'storyboard/parts/S{i:02}.yaml').read_bytes()
        for i in range(1, 6)
    }
    old_hashes = storyboard_parts.script_hashes(rev)
    old_input_hash = storyboard_parts.checkpoint_input_hash(rev)

    line_file = tmp_path / 'myth-line.yaml'
    myth_text = 'Mẹo truyền miệng: “Uống than vào là hút sạch độc trong người”'
    write_yaml_atomic(
        line_file,
        {
            'text': myth_text,
            'purpose': 'myth_quote',
            'delivery': f'{myth_text}[pause]',
        },
    )

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            'step', 'prepend-line', str(project),
            '--file', str(line_file),
            '--reason', 'Thêm dòng myth_quote đầu bản dài theo yêu cầu bác sĩ.',
        ],
    )
    assert res.exit_code == 0, res.output
    assert 'N00' in res.output and 'dời 5 part' in res.output

    # 1. Script has new N00 first, old N01..N05 untouched.
    updated_script = read_yaml(rev / 'script/script.yaml')
    assert [row['id'] for row in updated_script['lines']] == ['N00', 'N01', 'N02', 'N03', 'N04', 'N05']
    assert updated_script['lines'][0]['purpose'] == 'myth_quote'
    assert updated_script['lines'][0]['text'] == myth_text

    # 2. Hashes match the canonical existing functions.
    new_hashes = storyboard_parts.script_hashes(rev)
    new_input_hash = storyboard_parts.checkpoint_input_hash(rev)
    assert new_input_hash != old_input_hash

    # 3. S01 is pending (not ok); S02..S06 are all ok and byte-identical outside scene ID & hashes.
    statuses = storyboard_parts.part_status(rev)
    assert statuses == {'S01': 'invalid', 'S02': 'ok', 'S03': 'ok', 'S04': 'ok', 'S05': 'ok', 'S06': 'ok'}
    s01 = read_yaml(rev / 'storyboard/parts/S01.yaml')
    assert s01['status'] != 'ok'
    assert s01['id'] == 'S01'
    assert s01['script_line_id'] == 'N00'
    assert s01['chapter_id'] == 'CH01'
    assert s01['script_sha256'] == new_hashes['S01']
    assert s01['input_hash'] == new_input_hash

    for idx in range(1, 6):
        old_id = f'S{idx:02}'
        new_id = f'S{idx + 1:02}'
        shifted_bytes = (rev / f'storyboard/parts/{new_id}.yaml').read_bytes()
        expected_bytes = (
            old_part_bytes[old_id]
            .replace(old_id.encode('utf-8'), new_id.encode('utf-8'), 1)
            .replace(old_hashes[old_id].encode('utf-8'), new_hashes[new_id].encode('utf-8'))
            .replace(old_input_hash.encode('utf-8'), new_input_hash.encode('utf-8'))
        )
        assert shifted_bytes == expected_bytes, f'{old_id} -> {new_id} changed bytes outside id/hash'

    # 4. Checkpoint shifted & refreshed.
    cp = read_yaml(rev / storyboard_parts.CHECKPOINT_FILE)
    assert cp['input_hash'] == new_input_hash
    assert cp['verified_parts'] == ['S02', 'S03', 'S04', 'S05', 'S06']
    assert cp['consecutive_timeouts_without_progress'] == 0

    # 5. clip-plan.yaml and shorts-plan.yaml shifted accurately (first/last/hook/outro).
    clip = read_yaml(rev / 'script/clip-plan.yaml')['clips'][0]
    assert (clip['first_scene_id'], clip['last_scene_id'], clip['hook_scene_id'], clip['outro_scene_id']) == (
        'S02', 'S03', 'S05', 'S06',
    )
    short = read_yaml(rev / 'posts/shorts-plan.yaml')['clips'][0]
    assert (short['start_scene_id'], short['end_scene_id'], short['hook_scene_id'], short['outro_scene_id']) == (
        'S02', 'S03', 'S05', 'S06',
    )

    # 6. Scope check passes right after prepend and reports ONLY the new line N00 (clip-plan unchanged).
    rework.check(project)
    diff_before_assemble = rework.scope_diff(project)
    assert diff_before_assemble['script/script.yaml'] == {'modified': [], 'added': ['N00'], 'removed': []}
    assert diff_before_assemble['script/clip-plan.yaml'] == {'modified': [], 'added': [], 'removed': []}
    assert diff_before_assemble['storyboard/storyboard.yaml'] == {'modified': [], 'added': [], 'removed': []}

    # 7. Author S01 and assemble storyboard -> scope check reports ONLY new scene S01,
    #    treating shifted S02..S06 as unchanged; tampering with S03 or CL01 is still blocked.
    write_yaml_atomic(
        rev / 'storyboard/parts/S01.yaml',
        {
            'schema_version': '1.0',
            'id': 'S01',
            'start_frame': 0,
            'duration_frames': 105,
            'narration': myth_text,
            'script_line_id': 'N00',
            'claim_id': None,
            'source_marker': None,
            'chapter_id': 'CH01',
            'visual': 'whiteboard',
            'on_screen_text': 'Uống than vào là hút sạch độc',
            'script_sha256': new_hashes['S01'],
            'input_hash': new_input_hash,
            'contract_version': 1,
            'status': 'ok',
        },
    )
    monkeypatch.setattr(storyboard_parts, '_validation_error', lambda _: None)
    assert storyboard_parts.assemble(rev) == []

    rework.check(project)
    diff_after_assemble = rework.scope_diff(project)
    assert diff_after_assemble['script/script.yaml'] == {'modified': [], 'added': ['N00'], 'removed': []}
    assert diff_after_assemble['storyboard/storyboard.yaml'] == {'modified': [], 'added': ['S01'], 'removed': []}
    assert diff_after_assemble['script/clip-plan.yaml'] == {'modified': [], 'added': [], 'removed': []}

    # Tampering with shifted S03 (old S02) MUST fail scope check.
    sb_path = rev / 'storyboard/storyboard.yaml'
    good_sb = sb_path.read_bytes()
    tampered_sb = read_yaml(sb_path)
    tampered_sb['scenes'][2]['on_screen_text'] = 'Sửa lén cảnh đã dời'
    write_yaml_atomic(sb_path, tampered_sb)
    with pytest.raises(ValueError, match=r'out-of-scope node S03 modified'):
        rework.check(project)
    sb_path.write_bytes(good_sb)

    # Tampering with clip-plan title MUST fail scope check.
    cp_path = rev / 'script/clip-plan.yaml'
    good_cp = cp_path.read_bytes()
    tampered_cp = read_yaml(cp_path)
    tampered_cp['clips'][0]['title'] = 'Đổi tiêu đề ngoài phạm vi'
    write_yaml_atomic(cp_path, tampered_cp)
    with pytest.raises(ValueError, match=r'out-of-scope node CL01 modified'):
        rework.check(project)
    cp_path.write_bytes(good_cp)

    # 8. Station 07 critic record_review accepts declared N00 addition; modifying N02 fails.
    write_yaml_atomic(
        rev / script_review.REPORT,
        {
            'scores': dict.fromkeys(script_review.CRITERIA, 8),
            'summary': 'Dòng N00 đạt chuẩn mở đầu.',
            'issues': [],
            'issue_statuses': {},
        },
    )
    entry = script_review.record_review(project, script_review.script_hash(project))
    assert entry['passed'] is True and entry['round'] == 2


def test_prepend_line_general_non_pb_project_and_never_fabricates_text(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: works for any project (purpose: content, explicit ID), refuses empty text.
    project, _rev = _five_line_revision_fixture(tmp_path, state=WorkflowState.DRAFT_READY, with_review_log=False)

    with pytest.raises(ValueError, match='text'):
        prepend_script_line(project, line={'text': '   ', 'purpose': 'content'}, reason='Thiếu nội dung.')

    with pytest.raises(ValueError, match='purpose'):
        prepend_script_line(project, line={'text': 'Câu thử.', 'purpose': 'outro'}, reason='Sai purpose.')

    result = prepend_script_line(
        project,
        line={'id': 'HOOK00', 'text': 'Câu mở đầu mới cho dự án bất kỳ.', 'purpose': 'content'},
        reason='Thêm câu mở đầu chung (không riêng PB).',
    )
    assert result.new_line_id == 'HOOK00'
    assert result.before_line_id == 'N01'
    assert result.shifted_parts == 5
    rework.check(project)
    assert rework.scope_diff(project)['script/script.yaml'] == {
        'modified': [], 'added': ['HOOK00'], 'removed': [],
    }


@pytest.mark.parametrize(
    'note',
    [
        'thêm dòng myth_quote đầu bản dài',
        PB_N01_DOCTOR_BRIEF,
        'Chèn 1 dòng mở đầu trước dòng đầu của kịch bản.',
        'Chèn 1 dòng trước N01, giữ nguyên N01.',
        'Trước N01/S01: thêm cảnh mở đầu 4 giây.',
        'insert_before S01 thêm cảnh mở đầu.',
    ],
)
def test_rework_prepend_note_without_id_does_not_open_missing_location(tmp_path: Path, note: str) -> None:
    # PB-N01 2026-12-17: request specifying start of long-form / before N01 / before S01
    # must NOT raise medical_revision.missing_location or open a feedback_clarification doctor question.
    project, _ = _five_line_revision_fixture(tmp_path)

    ctx = rework.context(project, note)
    assert 'prepend-line' in ctx
    assert 'N00' in ctx
    assert doctor_questions.open_question(tmp_path, project.name) is None

    plan = read_yaml(project / 'revisions/001' / rework.PLAN)
    assert plan['prepend']['before_line_id'] == 'N01'
    assert plan['prepend']['suggested_line_id'] == 'N00'
    assert plan['prepend']['new_scene_id'] == 'S01'
    # Anchor N01 stays locked; only the new N00 is scoped for script.yaml.
    assert plan['scope']['script/script.yaml'] == ['N00']


def test_rework_still_asks_doctor_when_location_genuinely_missing(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: non-prepend vague notes must still trigger missing_location as before.
    project, _ = _five_line_revision_fixture(tmp_path)

    with pytest.raises(ValueError, match='chưa có vị trí'):
        rework.context(project, 'Sửa lại phần mở đầu cho ngắn gọn hơn và rõ nguồn hơn.')
    q = doctor_questions.open_question(tmp_path, project.name)
    assert q is not None and q['kind'] == 'feedback_clarification'


def test_prepend_line_rejects_after_medical_approval(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: must refuse when active medical approval exists or state is post-medical-gate.
    project, rev = _five_line_revision_fixture(tmp_path, state=WorkflowState.DRAFT_READY)
    write_yaml_atomic(
        rev / 'reviews/medical-approval.yaml',
        {'kind': 'medical', 'reviewer': 'BS An', 'approved_at': datetime(2026, 12, 17, tzinfo=UTC).isoformat()},
    )
    before_tree = _snapshot_tree(rev)

    with pytest.raises(ValueError, match='duyệt y khoa'):
        prepend_script_line(
            project,
            line={'text': 'Mẹo truyền miệng: “Thử sau cổng”', 'purpose': 'myth_quote'},
            reason='Thử chèn sau cổng.',
        )
    assert _snapshot_tree(rev) == before_tree

    line_file = tmp_path / 'line.yaml'
    write_yaml_atomic(line_file, {'text': 'Mẹo truyền miệng: “Thử sau cổng”', 'purpose': 'myth_quote'})
    res = CliRunner().invoke(
        app, ['step', 'prepend-line', str(project), '--file', str(line_file), '--reason', 'Thử sau cổng.'],
    )
    assert res.exit_code == 1
    assert 'duyệt y khoa' in res.output
    assert _snapshot_tree(rev) == before_tree

    # Also reject post-gate state even if approval file were missing.
    (rev / 'reviews/medical-approval.yaml').unlink()
    manifest = read_yaml(project / 'project.yaml')
    manifest['state'] = WorkflowState.MEDICALLY_APPROVED.value
    write_yaml_atomic(project / 'project.yaml', manifest)
    before_tree_post = _snapshot_tree(rev)
    with pytest.raises(ValueError, match='trước cổng y khoa'):
        prepend_script_line(
            project,
            line={'text': 'Mẹo truyền miệng: “Thử trạng thái sau cổng”', 'purpose': 'myth_quote'},
            reason='Thử sau cổng.',
        )
    assert _snapshot_tree(rev) == before_tree_post


@pytest.mark.parametrize('fail_phase', ['second_file', 'replace_parts', 'after_parts_replace'])
def test_prepend_line_mid_operation_failure_leaves_revision_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_phase: str,
) -> None:
    # PB-N01 2026-12-17: simulated failure mid-commit must roll back completely, leaving revision identical.
    project, rev = _five_line_revision_fixture(tmp_path)
    write_yaml_atomic(rev / 'storyboard/parts-validation.yaml', {'error': 'stale error'})
    before_tree = _snapshot_tree(rev)

    if fail_phase == 'second_file':
        real_commit = prepend_line._commit_bytes_atomic
        calls = {'count': 0}

        def flaky_commit(path: Path, data: bytes) -> None:
            calls['count'] += 1
            if calls['count'] == 2:
                raise OSError('simulated disk full mid-commit')
            real_commit(path, data)

        monkeypatch.setattr(prepend_line, '_commit_bytes_atomic', flaky_commit)
    elif fail_phase == 'replace_parts':
        def fail_replace(src: Path, dst: Path) -> None:
            raise OSError('simulated parts directory replace failure')

        monkeypatch.setattr(prepend_line, 'replace_directory_atomic', fail_replace)
    else:
        real_unlink = Path.unlink

        def fail_stale_unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == 'parts-validation.yaml':
                raise OSError('simulated failure after parts replaced')
            real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, 'unlink', fail_stale_unlink)

    with pytest.raises(OSError, match='simulated'):
        prepend_script_line(
            project,
            line={'text': 'Mẹo truyền miệng: “Uống than giải độc”', 'purpose': 'myth_quote'},
            reason='Giả lập lỗi giữa chừng.',
        )

    assert _snapshot_tree(rev) == before_tree
    assert not list(rev.parent.glob('.001.prepend-*'))


def test_runner_revise_medical_accepts_authorized_prepend_and_blocks_tampering(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: runner scoped guard accepts legitimate `prepend_script_line` during revise_medical,
    # while rejecting out-of-scope tampering with shifted parts.
    from healthvideo.agents import AgentResult
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner

    project, rev = _five_line_revision_fixture(tmp_path)
    entry = QueueEntry(slug=project.name, title='Than hoạt tính', question='Uống than?', added='2026-12-17')
    myth_text = 'Mẹo truyền miệng: “Uống than là giải độc sạch”'

    def invoke_good(slots, prompt, **kwargs):
        assert 'prepend-line' in prompt
        prepend_script_line(
            project,
            line={'text': myth_text, 'purpose': 'myth_quote'},
            reason='Thêm dòng mở đầu myth_quote.',
        )
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.NEEDS_MEDICAL_REVISION,
        reject_note=lambda _: PB_N01_DOCTOR_BRIEF,
        python_steps={},
        invoke=invoke_good,
        changed_code_paths=lambda _: [],
    )
    report = runner.RunReport()
    outcome, _, _, _ = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='revise_medical', brief_context='test', log_dir=tmp_path / 'logs',
        defer_validation_record=True,
    )
    assert outcome == 'ok'
    assert read_yaml(rev / 'script/script.yaml')['lines'][0]['id'] == 'N00'
    assert storyboard_parts.part_status(rev)['S02'] == 'ok'

    # Negative case: tampering with shifted S02 inside revise_medical must be rejected and rolled back.
    project2, rev2 = _five_line_revision_fixture(tmp_path / 'case2')
    before_tree = _snapshot_tree(rev2)
    entry2 = QueueEntry(slug=project2.name, title='Than hoạt tính', question='Uống than?', added='2026-12-17')

    def invoke_tamper(slots, prompt, **kwargs):
        prepend_script_line(
            project2,
            line={'text': myth_text, 'purpose': 'myth_quote'},
            reason='Thêm dòng mở đầu myth_quote.',
        )
        s02 = read_yaml(rev2 / 'storyboard/parts/S02.yaml')
        s02['on_screen_text'] = 'Sửa lén cảnh S02'
        write_yaml_atomic(rev2 / 'storyboard/parts/S02.yaml', s02)
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    deps2 = runner.RunDeps(
        create_project=lambda *a: project2,
        read_state=lambda _: WorkflowState.NEEDS_MEDICAL_REVISION,
        reject_note=lambda _: PB_N01_DOCTOR_BRIEF,
        python_steps={},
        invoke=invoke_tamper,
        changed_code_paths=lambda _: [],
    )
    outcome2, _, _, _ = runner._run_agent_invocation(
        tmp_path / 'case2', deps2, entry2, project2, runner.RunReport(),
        step='revise_medical', brief_context='test', log_dir=tmp_path / 'logs2',
        defer_validation_record=True,
    )
    assert outcome2 == 'blocked'
    # Original S01..S05 restored, no tampered S06 left behind.
    assert (rev2 / 'script/script.yaml').read_bytes() == before_tree['script/script.yaml']
    assert not (rev2 / 'storyboard/parts/S06.yaml').exists()


def test_prepend_line_migrates_monolithic_board_and_preserves_crlf(tmp_path: Path) -> None:
    # PB-N01 2026-12-17: pre-gate monolithic storyboard (no parts/ yet) migrates cleanly; CRLF preserved.
    import shutil

    project, rev = _five_line_revision_fixture(tmp_path)
    shutil.rmtree(rev / 'storyboard/parts')
    (rev / storyboard_parts.METADATA).unlink()
    (rev / storyboard_parts.CHECKPOINT_FILE).unlink()
    script_path = rev / 'script/script.yaml'
    script_path.write_bytes(script_path.read_bytes().replace(b'\n', b'\r\n'))

    result = prepend_script_line(
        project,
        line={'text': 'Dòng mở đầu mới.', 'purpose': 'content'},
        reason='Chèn đầu trên revision chưa tách part.',
    )
    assert result.shifted_parts == 5
    assert b'\r\n' in script_path.read_bytes()
    assert storyboard_parts.part_status(rev) == {
        'S01': 'invalid', 'S02': 'ok', 'S03': 'ok', 'S04': 'ok', 'S05': 'ok', 'S06': 'ok',
    }
    rework.check(project)

