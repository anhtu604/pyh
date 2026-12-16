"""FX.19: post-gate storyboard parts after revise_product, and no re-review of an unchanged product.

PYH-006 (2026-12-16): Station 12 marked part S02 invalid with review issue PR5-02, the
repair turn changed nothing, nobody re-checked the part, and the factory rendered and
graded the identical storyboard again (round 7 = round 6, product budget spent).
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from healthvideo.agents import AgentResult
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows import (
    incidents,
    product_review,
    review_budget,
    runner,
    storyboard_parts,
)
from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT
from tests.workflows.test_runner import _setup_station12_revise_project

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'fx19'
SLUG = 'nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang'
BOARD = 'storyboard/storyboard.yaml'


def _project_006(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / 'projects' / SLUG
    rev = project / 'revisions/001'
    write_yaml_atomic(project / 'project.yaml', {
        'schema_version': '2.0', 'slug': SLUG, 'language': 'vi',
        'state': WorkflowState.PRODUCTION_IN_PROGRESS.value, 'active_revision': '001', 'artifact_hashes': {},
    })
    (rev / 'script').mkdir(parents=True)
    shutil.copyfile(FIXTURE / 'script.yaml', rev / 'script/script.yaml')
    (rev / 'storyboard/parts').mkdir(parents=True)
    shutil.copyfile(FIXTURE / 'storyboard.yaml', rev / BOARD)
    write_yaml_atomic(rev / MEDICAL_APPROVAL_ARTIFACT, {
        'kind': 'medical', 'reviewer': 'Fixture', 'reviewed_at': '2026-12-16T05:37:51Z', 'artifact_hashes': {},
    })
    # The real parts were bound to the full revision inputs; rebind them like record_checkpoint does.
    input_hash = storyboard_parts.checkpoint_input_hash(rev)
    for source in sorted((FIXTURE / 'parts').glob('*.yaml')):
        write_yaml_atomic(rev / 'storyboard/parts' / source.name, {**read_yaml(source), 'input_hash': input_hash})
    return project, rev


def _review_failure(rev: Path) -> incidents.Incident:
    return incidents.Incident('001', '12', 'r5.presentation', incidents.Target(file=BOARD), 'fx19', 'content_quality')


def _pr5_02() -> dict:
    row = read_yaml(FIXTURE / 'product-review-round6.yaml')
    return next(issue for issue in row['issues'] if issue['issue_id'] == 'PR5-02')


def _record_failed_round6(project: Path, rev: Path) -> dict:
    row = read_yaml(FIXTURE / 'product-review-round6.yaml')
    # Rounds before FX.19 carry only the reviewed snapshot, as in the real log.
    row['snapshot'] = product_review.snapshot(project)
    row['rubric_version'] = product_review.rubric_version(rev)
    write_yaml_atomic(rev / product_review.LOG, {'version': 1, 'rounds': [row], 'submitted': 0})
    return row


def _invalidate_s02(rev: Path) -> None:
    issue = _pr5_02()
    message = f"{issue['issue_id']} [{issue['criterion']}]: {issue['problem']}\nHướng sửa: {issue['fix']}"
    assert storyboard_parts.invalidate_scene(rev, _review_failure(rev), scene_errors={'S02': message}, post_gate=True)


def _edit_board(rev: Path, scene_id: str, **changes) -> None:
    board = read_yaml(rev / BOARD)
    for scene in board['scenes']:
        if scene['id'] == scene_id:
            scene.update(changes)
    write_yaml_atomic(rev / BOARD, board)


def test_post_gate_invalidation_checkpoints_the_reviewed_scene(tmp_path: Path) -> None:
    _, rev = _project_006(tmp_path)
    reviewed = next(scene for scene in read_yaml(rev / BOARD)['scenes'] if scene['id'] == 'S02')
    # 006: the S02 checkpoint still held the older ScaleChain version, not what Station 12 graded.
    assert storyboard_parts._scene(read_yaml(rev / 'storyboard/parts/S02.yaml')) != reviewed

    _invalidate_s02(rev)

    part = read_yaml(rev / 'storyboard/parts/S02.yaml')
    assert storyboard_parts._scene(part) == reviewed
    assert part['status'] == 'invalid' and 'PR5-02' in part['validation_error']
    assert part['script_sha256'] == storyboard_parts.script_hashes(rev)['S02']


def test_unchanged_repair_keeps_part_invalid_and_stops_product_review(tmp_path: Path) -> None:
    project, rev = _project_006(tmp_path)
    _invalidate_s02(rev)
    board_before = (rev / BOARD).read_bytes()
    _record_failed_round6(project, rev)

    # The repair turn left the reviewed scene as it was.
    assert storyboard_parts.post_gate_sync(rev, board_before) == {}
    assert storyboard_parts.part_status(rev)['S02'] == 'invalid'
    assert 'PR5-02' in read_yaml(rev / 'storyboard/parts/S02.yaml')['validation_error']

    failure = product_review.unchanged_review_incident(project)
    assert failure is not None
    assert failure.code == product_review.UNCHANGED_PRODUCT_CODE
    assert failure.klass == 'deterministic_data'
    assert incidents.deterministic_owner(failure) == 'storyboard_director'
    assert failure.details['round'] == 6
    assert 'PR5-02' in failure.details['issues']
    assert 'vòng 6' in failure.message
    # A doctor or dev-lead re-review request is still honoured.
    assert product_review.unchanged_review_incident(project, allow_rereview=True) is None


def test_repaired_scene_is_validated_marked_ok_and_may_be_reviewed(tmp_path: Path) -> None:
    project, rev = _project_006(tmp_path)
    _invalidate_s02(rev)
    board_before = (rev / BOARD).read_bytes()
    _record_failed_round6(project, rev)

    _edit_board(rev, 'S02', on_screen_text='Hàng rào bề mặt → Vị trí tiếp xúc')
    updates = storyboard_parts.post_gate_sync(rev, board_before)
    assert list(updates) == ['S02']
    assert 'S02' in storyboard_parts.part_status(rev) and storyboard_parts.part_status(rev)['S02'] == 'invalid'

    storyboard_parts.apply_post_gate_sync(rev, updates)
    part = read_yaml(rev / 'storyboard/parts/S02.yaml')
    assert part['status'] == 'ok' and 'validation_error' not in part
    assert part['on_screen_text'] == 'Hàng rào bề mặt → Vị trí tiếp xúc'
    assert storyboard_parts.part_details(rev)['S02'] == ('ok', '')
    assert product_review.unchanged_review_incident(project) is None


def test_repaired_scene_failing_part_validator_returns_owned_error(tmp_path: Path) -> None:
    _, rev = _project_006(tmp_path)
    _invalidate_s02(rev)
    board_before = (rev / BOARD).read_bytes()
    part_before = (rev / 'storyboard/parts/S02.yaml').read_bytes()

    _edit_board(rev, 'S02', on_screen_text='assets/r5/servier-skin-cross-section.png')
    with pytest.raises(incidents.ValidationIncidentError) as raised:
        storyboard_parts.post_gate_sync(rev, board_before)

    failure = raised.value.incident
    assert failure.code == 'storyboard_parts.post_gate_invalid'
    assert incidents.deterministic_owner(failure) == 'storyboard_director'
    assert failure.details['scenes'] == ['S02']
    assert 'S02' in failure.message and 'servier-skin-cross-section' in failure.message
    assert (rev / 'storyboard/parts/S02.yaml').read_bytes() == part_before


def _with_post_gate_parts(rev: Path) -> None:
    hashes = storyboard_parts.script_hashes(rev)
    input_hash = storyboard_parts.checkpoint_input_hash(rev)
    for scene in read_yaml(rev / BOARD)['scenes']:
        if scene['id'] in hashes:
            write_yaml_atomic(rev / f"storyboard/parts/{scene['id']}.yaml", {
                **scene, 'script_sha256': hashes[scene['id']], 'input_hash': input_hash,
                'contract_version': storyboard_parts.CONTRACT_VERSION, 'status': 'ok',
            })
    assert storyboard_parts.invalidate_scene(
        rev, _review_failure(rev), scene_errors={'S02': 'PR1-01 [nhip_dung]: Nhịp chậm.'}, post_gate=True,
    )


def _motion_edit(board: Path) -> bytes:
    raw = board.read_bytes().replace(b'\r\n', b'\n')
    start = raw.index(b'id: S02')
    offset = raw.index(b'motion:', start)
    end = raw.index(b'\n', offset)
    return raw[:offset] + b'motion: Updated S02 motion' + raw[end:]


def _deps(project: Path, invoke, produced: list) -> runner.RunDeps:
    return runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': produced.append},
        changed_code_paths=lambda _: [],
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )


def _keep_old_mtime(path: Path, stat: os.stat_result) -> None:
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def test_revise_product_accepted_repair_marks_part_ok_then_produces(tmp_path: Path) -> None:
    project, rev, _ = _setup_station12_revise_project(tmp_path)
    board = rev / BOARD
    stat = board.stat()
    _with_post_gate_parts(rev)
    _keep_old_mtime(board, stat)
    edited = _motion_edit(board)
    produced: list = []

    def invoke(slots, prompt, *, log_dir, step, **_):
        assert step == 'revise_product'
        board.write_bytes(edited)
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    report = runner.run_queue(tmp_path, _deps(project, invoke, produced), once=True)

    assert report.blocked == []
    assert produced == [project]
    part = read_yaml(rev / 'storyboard/parts/S02.yaml')
    assert part['status'] == 'ok' and 'validation_error' not in part
    assert part['anatomy']['motion'] == 'Updated S02 motion'
    assert storyboard_parts.part_details(rev)['S02'] == ('ok', '')


def test_revise_product_part_still_invalid_returns_turn_without_produce(tmp_path: Path, monkeypatch) -> None:
    project, rev, _ = _setup_station12_revise_project(tmp_path)
    board = rev / BOARD
    stat = board.stat()
    _with_post_gate_parts(rev)
    _keep_old_mtime(board, stat)
    original = board.read_bytes()
    edited = _motion_edit(board)
    rounds_before = len(read_yaml(rev / product_review.LOG)['rounds'])
    real_validate = storyboard_parts._validate_part_scene

    def broken_validator(data, root, scene_id):
        if scene_id == 'S02' and data.get('status') == 'ok':
            raise ValueError('Scene S02 shot S02_SH01: validator part báo lỗi')
        return real_validate(data, root, scene_id)

    monkeypatch.setattr(storyboard_parts, '_validate_part_scene', broken_validator)
    prompts: list[str] = []
    produced: list = []

    def invoke(slots, prompt, *, log_dir, step, **_):
        assert step == 'revise_product'
        prompts.append(prompt)
        board.write_bytes(edited)
        return AgentResult(slots[0].cli, True, False, log_dir / f'agent-{len(prompts)}.log')

    report = runner.run_queue(tmp_path, _deps(project, invoke, produced), once=True)

    # One bounded in-round correction carries the real validator error, then the turn stops.
    assert len(prompts) == 2
    assert 'validator part báo lỗi' in prompts[1]
    assert report.blocked == [project.name]
    assert produced == []
    assert board.read_bytes() == original
    assert len(read_yaml(rev / product_review.LOG)['rounds']) == rounds_before
    blocked = incidents.read_blocked_incident(tmp_path / 'topics/logs' / project.name / 'blocked.txt', '001')
    assert blocked is not None and blocked.code == 'storyboard_parts.post_gate_invalid'
    assert incidents.deterministic_owner(blocked) == 'storyboard_director'
    part = read_yaml(rev / 'storyboard/parts/S02.yaml')
    assert part['status'] == 'invalid' and 'PR1-01' in part['validation_error']


def _rerender_same_inputs(rev: Path) -> None:
    manifest = rev / product_review.RENDER_MANIFEST
    data = json.loads(manifest.read_text(encoding='utf-8'))
    manifest.write_text(json.dumps({**data, 'input_hash': '2' * 64}), encoding='utf-8')
    (rev / 'renders/video.mp4').write_bytes(b'rendered-mp4-v2')
    newer = time.time_ns() - 30_000_000_000
    for path in (manifest, rev / 'renders/video.mp4'):
        os.utime(path, ns=(newer, newer))


@pytest.mark.parametrize('legacy_round', [False, True], ids=['recorded-inputs', 'snapshot-only'])
def test_product_review_is_not_dispatched_for_an_unchanged_storyboard(tmp_path: Path, legacy_round: bool) -> None:
    project, rev, _ = _setup_station12_revise_project(tmp_path)
    log_path = rev / product_review.LOG
    if legacy_round:
        log = read_yaml(log_path)
        for row in log['rounds']:
            row.pop('product_inputs', None)
        stat = log_path.stat()
        write_yaml_atomic(log_path, log)
        _keep_old_mtime(log_path, stat)
    _rerender_same_inputs(rev)
    assert product_review.render_is_stale(project) is False
    assert product_review.dispatch_review_block_reason(project) is not None
    rounds_before = read_yaml(log_path)['rounds']
    budget_before = review_budget.review_budget_status(rev, 'product')['used']

    def invoke(*_, **__):
        pytest.fail('Trạm 12 không được chấm lại storyboard đã chấm trượt')

    entry = runner.load_queue(tmp_path)[0]
    outcome, _, _, meta = runner._run_agent_invocation(
        tmp_path, _deps(project, invoke, []), entry, project, runner.RunReport(),
        step='product_review', brief_context='ctx', log_dir=tmp_path / 'topics/logs' / project.name,
    )

    assert outcome == 'blocked'
    assert meta['incident'].code == product_review.UNCHANGED_PRODUCT_CODE
    assert incidents.deterministic_owner(meta['incident'])
    assert read_yaml(log_path)['rounds'] == rounds_before
    assert review_budget.review_budget_status(rev, 'product')['used'] == budget_before
    blocked = incidents.read_blocked_incident(tmp_path / 'topics/logs' / project.name / 'blocked.txt', '001')
    assert blocked is not None and blocked.code == product_review.UNCHANGED_PRODUCT_CODE


def test_changed_board_or_posts_is_a_new_review_round(tmp_path: Path) -> None:
    project, rev, _ = _setup_station12_revise_project(tmp_path)
    _rerender_same_inputs(rev)
    assert product_review.unchanged_review_incident(project) is not None

    posts = rev / 'posts/posts.yaml'
    original = posts.read_bytes()
    write_yaml_atomic(posts, {**read_yaml(posts), 'youtube_tags': ['fx19']})
    assert product_review.unchanged_review_incident(project) is None

    posts.write_bytes(original)
    board = rev / BOARD
    board.write_bytes(_motion_edit(board))
    assert product_review.unchanged_review_incident(project) is None
