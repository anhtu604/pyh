"""Regression and boundary tests for FX.9 coordinator script edit scope."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.storage.files import canonical_json_hash, read_yaml, write_yaml_atomic
from healthvideo.workflows import review_budget, scoped_review, script_review
from tests.helpers import create_v2_project_fixture

# PB-N01 2026-12-15: exact line IDs from dung-than-de-giai-doc-chua-benh-khi-nao-than-hoat-tinh-moi-co-ich
PB_N01_ISSUE_LINE = 'N21'
PB_N01_RELATED_LINES = ['N13', 'N14', 'N15', 'N16', 'N18', 'N20', 'N22', 'N23', 'N26']
PB_N01_MARKER_EDITS = [
    'N16', 'N17', 'N18', 'N19',
    'N30', 'N31', 'N32', 'N33', 'N35',
    'N36', 'N38', 'N39', 'N41', 'N42', 'N43', 'N44', 'N47',
    'N68', 'N70',
]
PB_N01_ALL_CHANGED = [*PB_N01_MARKER_EDITS, 'N76']
PB_N01_OUT_OF_SCOPE_CHANGED = [
    line_id for line_id in PB_N01_ALL_CHANGED
    if line_id not in {PB_N01_ISSUE_LINE, *PB_N01_RELATED_LINES}
]


def _pb_n01_script_dict(*, edited: bool) -> dict:
    lines = []
    for idx in range(1, 77):
        line_id = f'N{idx:02}'
        if line_id == 'N76':
            text = (
                'Nghi ngộ độc, gọi cấp cứu y tế ngay, đừng tự cho uống than. '
                'Xem bản đầy đủ trên kênh để biết khi nào bác sĩ cân nhắc dùng than '
                'và vì sao tự uống ở nhà dễ rắc rối nhé.'
                if edited
                else 'Nghi ngộ độc, gọi cấp cứu y tế ngay, đừng tự cho uống than. '
                     'Xem bản đầy đủ trên kênh để biết thuốc đi đâu, khi nào bác sĩ cân nhắc dùng than '
                     'và tự uống ở nhà dễ vướng rắc rối gì nhé.'
            )
            lines.append({
                'schema_version': '1.0',
                'id': line_id,
                'text': text,
                'purpose': 'clip_outro',
                'clip_id': 'CL01',
                'claim_id': 'C04',
                'source_marker': '[6, 13]',
                'delivery': text + '[pause]',
            })
            continue
        marker = '[11]' if line_id in {'N16', 'N17', 'N18'} else '[4]' if line_id == 'N19' else '[12]'
        if edited and line_id in PB_N01_MARKER_EDITS:
            marker = '[11, 4]' if line_id in {'N16', 'N17', 'N18', 'N19'} else '[12, 1]'
        text = f'Lời thoại dòng {line_id} về cơ chế than hoạt tính.'
        lines.append({
            'schema_version': '1.0',
            'id': line_id,
            'text': text,
            'purpose': 'content',
            'claim_id': 'M02' if idx <= 19 else 'M03',
            'source_marker': marker,
            'delivery': text + '[pause]',
        })
    return {
        'schema_version': '1.0',
        'title': 'Dùng than để giải độc chữa bệnh: khi nào than hoạt tính mới có ích?',
        'format_profile': 'explain_first_v1',
        'language': 'vi',
        'lines': lines,
    }


def _pb_n01_project(tmp_path: Path, *, with_r5_budget: bool = False) -> Path:
    # PB-N01 2026-12-15: minimal faithful copy of round-6 snapshot + edited script in tmp_path.
    project = create_v2_project_fixture(tmp_path / 'projects')
    rev = project / 'revisions/001'
    snapshot_dict = _pb_n01_script_dict(edited=False)
    current_dict = _pb_n01_script_dict(edited=True)
    snapshot_text = yaml.safe_dump(snapshot_dict, allow_unicode=True, sort_keys=False)
    current_text = yaml.safe_dump(current_dict, allow_unicode=True, sort_keys=False)
    (rev / 'script/script.yaml').write_bytes(current_text.encode('utf-8'))

    scores_fail = {**dict.fromkeys(script_review.CRITERIA, 8), 'khong_lap_y': 7, 'hinh_anh': 6}
    sr1_12 = {
        'line': PB_N01_ISSUE_LINE,
        'criterion': 'hinh_anh',
        'problem': '16 cảnh cơ chế chưa hợp lệ.',
        'fix': 'Chuyển sang visual hợp lệ cho 16 cảnh cơ chế.',
        'issue_id': 'SR1-12',
        'blocking_safety': False,
        'related_lines': list(PB_N01_RELATED_LINES),
    }
    rounds = [
        {
            'round': idx,
            'script_sha256': f'legacy-hash-{idx}',
            'passed': False,
            'scores': dict(scores_fail),
            'summary': f'Vòng {idx}.',
            'issues': [dict(sr1_12)],
        }
        for idx in range(1, 6)
    ]
    rounds.append({
        'round': 6,
        'script_sha256': canonical_json_hash(snapshot_dict),
        'passed': False,
        'scores': dict(scores_fail),
        'summary': 'SR1-12 còn mở tại N21.',
        'issues': [dict(sr1_12)],
        'issue_statuses': {'SR1-12': 'still_open'},
        'snapshot': {'script/script.yaml': snapshot_text},
    })
    write_yaml_atomic(rev / script_review.LOG, {
        'version': 1,
        'rounds': rounds,
        'submitted': 3,
        'cycles': 1,
        'cycle_start': 5,
        'guidance_start': 5,
        'doctor_guidance_id': 'pb-n01-guidance',
        'guidance_baseline': None,
    })
    if with_r5_budget:
        write_yaml_atomic(rev / 'workflow/standards.yaml', {'quality_standard': {'profile': 'r5_v1'}})
        for idx in range(5):
            review_budget.grant_extra_round(
                rev, 'script', source='doctor', issue_key='SR1-12', grant_id=f'doc:{idx}',
            )
        ledger = read_yaml(rev / review_budget.LEDGER)
        ledger['stages']['script'] = [
            {'event_id': f'legacy:{idx}', 'evidence': {'passed': False}}
            for idx in range(6)
        ]
        write_yaml_atomic(rev / review_budget.LEDGER, ledger)
    return project


def _write_review_report(project: Path, *, passed: bool = True, **overrides) -> None:
    scores = dict.fromkeys(script_review.CRITERIA, 8)
    issues = []
    if not passed:
        scores['hinh_anh'] = 6
        issues = [{
            'line': PB_N01_ISSUE_LINE,
            'criterion': 'hinh_anh',
            'problem': 'Cần chỉnh hình cơ chế.',
            'fix': 'Cập nhật storyboard.',
            'issue_id': 'SR1-12',
            'blocking_safety': False,
            'related_lines': list(PB_N01_RELATED_LINES),
        }]
    payload = {
        'scores': scores,
        'summary': 'Đã chấm bản sửa.',
        'issues': issues,
        'issue_statuses': {'SR1-12': 'resolved' if passed else 'still_open'},
        **overrides,
    }
    write_yaml_atomic(project / 'revisions/001' / script_review.REPORT, payload)


def test_pb_n01_without_recorded_edit_still_fails_on_n17(tmp_path):
    # PB-N01 2026-12-15 (a): không ghi edit → vẫn lỗi N17 như cũ.
    project = _pb_n01_project(tmp_path)
    _write_review_report(project, passed=True)
    with pytest.raises(ValueError, match=r'Repair scope violation: out-of-scope node N17 modified'):
        script_review.record_review(project, script_review.script_hash(project))
    log = read_yaml(project / 'revisions/001' / script_review.LOG)
    assert len(log['rounds']) == 6


@pytest.mark.parametrize('declared_lines', [PB_N01_ALL_CHANGED, PB_N01_OUT_OF_SCOPE_CHANGED])
def test_pb_n01_recorded_edit_passes_review_and_exposes_context(tmp_path, declared_lines):
    # PB-N01 2026-12-15 (b): ghi đúng các dòng → check qua, không đổi rounds cũ hay budget/cycles.
    project = _pb_n01_project(tmp_path, with_r5_budget=True)
    rev = project / 'revisions/001'
    log_before = deepcopy(read_yaml(rev / script_review.LOG))
    budget_before = deepcopy(read_yaml(rev / review_budget.LEDGER))
    reason = 'Cập nhật source_marker theo ledger và rút gọn câu kết N76 cho CL01 outro dưới 8 giây.'

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            'step', 'record-script-edit', str(project),
            '--lines', ','.join(declared_lines),
            '--reason', reason,
        ],
    )
    assert result.exit_code == 0, result.output

    log_after = read_yaml(rev / script_review.LOG)
    assert log_after['rounds'] == log_before['rounds']
    assert log_after['cycles'] == log_before['cycles'] == 1
    assert log_after['cycle_start'] == log_before['cycle_start'] == 5
    assert log_after['guidance_start'] == log_before['guidance_start'] == 5
    assert log_after['submitted'] == log_before['submitted'] == 3
    assert read_yaml(rev / review_budget.LEDGER) == budget_before

    edits = log_after['coordinator_edits']
    assert len(edits) == 1
    assert edits[0]['lines'] == declared_lines
    assert edits[0]['reason'] == reason
    assert edits[0]['script_sha256'] == script_review.script_hash(project)
    assert edits[0]['base_round'] == 6
    assert isinstance(edits[0]['at'], str) and edits[0]['at']

    # Critic packet includes diff and recorded coordinator edit scope + reason.
    critic_packet = script_review.incremental_context(project, writer=False)
    assert 'N17' in critic_packet and 'N76' in critic_packet
    assert reason in critic_packet
    assert "source_marker: '[11, 4]'" in critic_packet
    assert 'vì sao tự uống ở nhà' in critic_packet
    assert 'Dòng được giao thêm trong phạm vi sửa:' in critic_packet

    # Writer incremental context does NOT widen writer's editable scope.
    writer_packet = script_review.incremental_context(project, writer=True)
    assert 'id: N17' not in writer_packet
    assert 'id: N76' not in writer_packet

    # Critic can report a new issue on coordinator-edited N76 while untouched N01 stays dropped.
    _write_review_report(
        project,
        passed=False,
        scores={**dict.fromkeys(script_review.CRITERIA, 8), 'hinh_anh': 6, 'giong_nguoi_that': 6},
        issues=[
            {
                'line': PB_N01_ISSUE_LINE,
                'criterion': 'hinh_anh',
                'problem': 'Cần chỉnh hình cơ chế.',
                'fix': 'Cập nhật storyboard.',
                'issue_id': 'SR1-12',
                'blocking_safety': False,
                'related_lines': list(PB_N01_RELATED_LINES),
            },
            {
                'line': 'N76',
                'criterion': 'giong_nguoi_that',
                'problem': 'Câu kết hơi gấp sau khi rút.',
                'fix': 'Nối mượt hơn.',
                'issue_id': 'SR7-01',
                'blocking_safety': False,
            },
            {
                'line': 'N01',
                'criterion': 'ca_tinh',
                'problem': 'Lỗi tự phát trên dòng không đổi.',
                'fix': 'Không được giữ.',
                'issue_id': 'SR7-UNSOLICITED',
                'blocking_safety': False,
            },
        ],
    )
    event_id = 'r7-test'
    review_budget.consume_review_budget(rev, 'script', event_id)
    review_budget.finish_attempt(
        rev, 'script', event_id, outcome='reported', detail='Test', report=rev / script_review.REPORT,
    )
    entry = script_review.record_review(project, script_review.script_hash(project), event_id=event_id)
    assert entry['round'] == 7
    assert {item['issue_id'] for item in entry['issues']} == {'SR1-12', 'SR7-01'}
    assert entry['scores']['giong_nguoi_that'] == 6
    assert any(d['issue']['issue_id'] == 'SR7-UNSOLICITED' for d in entry['dropped_issues'])


def test_pb_n01_cli_rejects_missing_or_unchanged_lines(tmp_path):
    # PB-N01 2026-12-15 (c): khai thiếu dòng hoặc khai dòng không đổi → lệnh từ chối.
    project = _pb_n01_project(tmp_path)
    rev = project / 'revisions/001'
    log_before = read_yaml(rev / script_review.LOG)
    runner = CliRunner()

    # Missing N76 (changed out-of-scope line).
    missing_n76 = runner.invoke(
        app,
        [
            'step', 'record-script-edit', str(project),
            '--lines', ','.join(PB_N01_MARKER_EDITS),
            '--reason', 'Khai thiếu N76.',
        ],
    )
    assert missing_n76.exit_code == 1
    assert 'N76' in missing_n76.output
    assert read_yaml(rev / script_review.LOG) == log_before

    # Missing N17 (changed out-of-scope line).
    without_n17 = [line_id for line_id in PB_N01_ALL_CHANGED if line_id != 'N17']
    missing_n17 = runner.invoke(
        app,
        [
            'step', 'record-script-edit', str(project),
            '--lines', ','.join(without_n17),
            '--reason', 'Khai thiếu N17.',
        ],
    )
    assert missing_n17.exit_code == 1
    assert 'N17' in missing_n17.output
    assert read_yaml(rev / script_review.LOG) == log_before

    # Includes unchanged line N34.
    with_unchanged = runner.invoke(
        app,
        [
            'step', 'record-script-edit', str(project),
            '--lines', ','.join([*PB_N01_ALL_CHANGED, 'N34']),
            '--reason', 'Khai thừa dòng không đổi.',
        ],
    )
    assert with_unchanged.exit_code == 1
    assert 'N34' in with_unchanged.output
    assert read_yaml(rev / script_review.LOG) == log_before


def test_pb_n01_further_script_edit_after_recording_reverts_to_strict_check(tmp_path):
    # PB-N01 2026-12-15 (d): script đổi thêm sau khi ghi → kiểm lại như cũ.
    project = _pb_n01_project(tmp_path)
    script_review.record_coordinator_edit(
        project,
        PB_N01_ALL_CHANGED,
        'Cập nhật source_marker và rút N76 dưới 8 giây.',
    )
    # Modify script again after recording without re-recording.
    script_file = script_review.script_path(project)
    data = read_yaml(script_file)
    for line in data['lines']:
        if line['id'] == 'N76':
            line['text'] = line['text'] + ' Thêm chữ ngoài khai báo.'
            line['delivery'] = line['text'] + '[pause]'
    script_file.write_bytes(yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode('utf-8'))

    packet = script_review.incremental_context(project, writer=False)
    assert 'Thay đổi có chủ đích đã ghi nhận' not in packet
    assert 'Dòng được giao thêm trong phạm vi sửa' not in packet

    _write_review_report(project, passed=True)
    with pytest.raises(ValueError, match=r'Repair scope violation: out-of-scope node N17 modified'):
        script_review.record_review(project, script_review.script_hash(project))


def test_record_coordinator_edit_rejects_after_medical_approval(tmp_path):
    project = _pb_n01_project(tmp_path)
    rev = project / 'revisions/001'
    write_yaml_atomic(rev / 'reviews/medical-approval.yaml', {'kind': 'medical', 'reviewer': 'Dr'})

    with pytest.raises(ValueError, match='duyệt y khoa'):
        script_review.record_coordinator_edit(project, PB_N01_ALL_CHANGED, 'Sửa sau cổng.')

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            'step', 'record-script-edit', str(project),
            '--lines', ','.join(PB_N01_ALL_CHANGED),
            '--reason', 'Sửa sau cổng.',
        ],
    )
    assert result.exit_code == 1
    assert 'duyệt y khoa' in result.output


def test_added_and_removed_lines_require_explicit_declaration_and_do_not_relax_default_check(tmp_path):
    project = _pb_n01_project(tmp_path)
    script_file = script_review.script_path(project)
    base_data = read_yaml(script_file)

    # Add N77 and remove N75 (plus PB-N01 modifications).
    mutated = deepcopy(base_data)
    mutated['lines'] = [line for line in mutated['lines'] if line['id'] != 'N75']
    mutated['lines'].append({
        'schema_version': '1.0',
        'id': 'N77',
        'text': 'Dòng bổ sung có chủ đích.',
        'purpose': 'content',
        'claim_id': 'C04',
        'source_marker': '[6]',
        'delivery': 'Dòng bổ sung có chủ đích.[pause]',
    })
    script_file.write_bytes(yaml.safe_dump(mutated, allow_unicode=True, sort_keys=False).encode('utf-8'))

    # Default check_script without allow_add_remove still rejects add/remove even when in allowed.
    snapshot_bytes = read_yaml(project / 'revisions/001' / script_review.LOG)['rounds'][-1]['snapshot'][
        'script/script.yaml'
    ].encode('utf-8')
    with pytest.raises(ValueError, match=r'node N75 removed'):
        scoped_review.check_script(
            snapshot_bytes, script_file.read_bytes(), {*PB_N01_ALL_CHANGED, 'N75', 'N77'},
        )

    # Omitting added N77 or removed N75 is rejected by record_coordinator_edit.
    with pytest.raises(ValueError, match=r'thêm N77; xóa N75'):
        script_review.record_coordinator_edit(project, PB_N01_ALL_CHANGED, 'Quên khai thêm/xóa.')

    # Declaring both N75 and N77 succeeds and lets record_review pass.
    script_review.record_coordinator_edit(
        project, [*PB_N01_ALL_CHANGED, 'N75', 'N77'], 'Xóa N75 thừa và thêm N77.',
    )
    _write_review_report(project, passed=True)
    entry = script_review.record_review(project, script_review.script_hash(project))
    assert entry['passed'] is True
    assert entry['round'] == 7


def test_record_coordinator_edit_rejects_metadata_crlf_empty_reason_and_no_diff(tmp_path):
    project = _pb_n01_project(tmp_path)
    script_file = script_review.script_path(project)
    original_bytes = script_file.read_bytes()

    with pytest.raises(ValueError, match='--reason'):
        script_review.record_coordinator_edit(project, PB_N01_ALL_CHANGED, '   ')

    with pytest.raises(ValueError, match='--lines'):
        script_review.record_coordinator_edit(project, [], 'Lý do hợp lệ.')

    # Metadata modification rejected.
    meta_changed = read_yaml(script_file)
    meta_changed['title'] = 'Tiêu đề bị đổi ngoài phạm vi'
    script_file.write_bytes(yaml.safe_dump(meta_changed, allow_unicode=True, sort_keys=False).encode('utf-8'))
    with pytest.raises(ValueError, match='metadata title modified'):
        script_review.record_coordinator_edit(project, PB_N01_ALL_CHANGED, 'Đổi tiêu đề.')

    # Line ending mismatch rejected.
    script_file.write_bytes(original_bytes.replace(b'\n', b'\r\n'))
    with pytest.raises(ValueError, match='line endings must remain exact'):
        script_review.record_coordinator_edit(project, PB_N01_ALL_CHANGED, 'Đổi CRLF.')

    # Restoring exact snapshot (zero diff) rejected.
    snapshot_bytes = read_yaml(project / 'revisions/001' / script_review.LOG)['rounds'][-1]['snapshot'][
        'script/script.yaml'
    ].encode('utf-8')
    script_file.write_bytes(snapshot_bytes)
    with pytest.raises(ValueError, match='không có dòng nào thay đổi'):
        script_review.record_coordinator_edit(project, ['N17'], 'Không có thay đổi.')


def test_mismatched_base_round_coordinator_edit_is_ignored(tmp_path):
    project = _pb_n01_project(tmp_path)
    rev = project / 'revisions/001'
    log = read_yaml(rev / script_review.LOG)
    # Valid hash for current script, but wrong base_round (5 instead of 6).
    log['coordinator_edits'] = [{
        'lines': list(PB_N01_ALL_CHANGED),
        'reason': 'Ghi từ vòng trước.',
        'at': '2026-12-15T07:00:00+07:00',
        'script_sha256': script_review.script_hash(project),
        'base_round': 5,
    }]
    write_yaml_atomic(rev / script_review.LOG, log)

    packet = script_review.incremental_context(project, writer=False)
    assert 'Thay đổi có chủ đích đã ghi nhận' not in packet

    _write_review_report(project, passed=True)
    with pytest.raises(ValueError, match=r'Repair scope violation: out-of-scope node N17 modified'):
        script_review.record_review(project, script_review.script_hash(project))


def test_writer_in_scope_edit_and_coordinator_out_of_scope_edit_work_together(tmp_path):
    project = _pb_n01_project(tmp_path)
    rev = project / 'revisions/001'
    snapshot_text = read_yaml(rev / script_review.LOG)['rounds'][-1]['snapshot']['script/script.yaml']
    data = yaml.safe_load(snapshot_text)
    for line in data['lines']:
        if line['id'] == 'N21':  # Writer fixes open issue SR1-12 line N21.
            line['text'] = 'Than hoạt tính có mạng lỗ xốp dày đặc giữ phân tử trong lòng ruột.'
            line['delivery'] = line['text'] + '[pause]'
        elif line['id'] == 'N76':  # Coordinator shortens outro N76 outside SR1-12.
            line['text'] = 'Nghi ngộ độc, gọi cấp cứu ngay. Xem bản đầy đủ trên kênh nhé.'
            line['delivery'] = line['text'] + '[pause]'
    script_review.script_path(project).write_bytes(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode('utf-8')
    )

    entry = script_review.record_coordinator_edit(project, ['N76'], 'Rút gọn câu kết N76 dưới 8 giây.')
    assert entry['lines'] == ['N76']
    _write_review_report(project, passed=True)
    recorded = script_review.record_review(project, script_review.script_hash(project))
    assert recorded['passed'] is True
    assert recorded['round'] == 7
