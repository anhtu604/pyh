"""Tests for workflow state to factory step mapping."""

import os
import typing
from pathlib import Path

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.workflows.runner import AGENT_STEPS, StepKind, next_step
from tests.helpers import (
    hold_fixture_bytes,
    hold_fixture_exists,
    legacy_doctor_question,
    read_hold_yaml,
    write_block_fixture,
    write_hold_yaml,
)

EXPECTED_STEPS: dict[WorkflowState | None, StepKind] = {
    None: "create",
    WorkflowState.TOPIC_SELECTED: "research",
    WorkflowState.RESEARCH_IN_PROGRESS: "research",
    WorkflowState.EVIDENCE_READY: "draft",
    WorkflowState.DRAFT_READY: "script_review",
    WorkflowState.MEDICALLY_APPROVED: "produce",
    WorkflowState.PRODUCTION_IN_PROGRESS: "produce",
    WorkflowState.NEEDS_MEDICAL_REVISION: "revise_medical",
    WorkflowState.NEEDS_PRODUCTION_REVISION: "revise_production",
}


@pytest.mark.parametrize("state", [None, *WorkflowState])
def test_next_step_mapping(state: WorkflowState | None) -> None:
    assert next_step(state) == EXPECTED_STEPS.get(state)


def test_gates_never_have_a_step() -> None:
    assert next_step(WorkflowState.AWAITING_MEDICAL_REVIEW) is None
    assert next_step(WorkflowState.AWAITING_VIDEO_REVIEW) is None


def test_agent_steps_subset_of_step_kinds() -> None:
    assert AGENT_STEPS <= set(typing.get_args(StepKind))


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('plan_status', ['missing', 'valid', 'invalid'])
@pytest.mark.parametrize('repaired', [False, True])
@pytest.mark.parametrize('held_step', ['visual_review', 'produce'])
@pytest.mark.parametrize('rewrite_invalid', [False, True])
def test_run_topic_shorts_repair_through_all_hold_layers(
    tmp_path, parallel, plan_status, repaired, held_step, rewrite_invalid,
):
    """Exercise selection, invocation gating, validation and subsequent queue scans."""
    import json
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import incidents, production_retry, runner
    from healthvideo.workflows.gate_review import approve_gate
    from healthvideo.workflows.shorts_plan import save_shorts_plan, shorts_plan_ready
    from tests.helpers import create_long_form_project_fixture

    project = create_long_form_project_fixture(tmp_path / 'projects')
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    revision = project / 'revisions/001'
    approval = revision / 'reviews/medical-approval.yaml'
    approval_bytes = approval.read_bytes()
    plan = revision / 'posts/shorts-plan.yaml'
    plan_input = tmp_path / 'shorts-input.yaml'
    write_yaml_atomic(plan_input, {'schema_version': '1.0', 'clips': [{
        'id': 'CL01', 'title': 'Synthetic clip', 'hook_text': 'Synthetic hook',
        'start_scene_id': 'S01', 'end_scene_id': 'S02', 'target_seconds': 70,
        'caption': 'Synthetic caption [claim:C01].',
        'safety_caveat': 'Synthetic caveat [claim:C02].', 'safe_zone_checked': True,
    }]})
    save_shorts_plan(project, plan_input)
    valid_plan = plan.read_bytes()
    if plan_status == 'missing':
        plan.unlink()
    elif plan_status == 'invalid':
        data = read_yaml(plan)
        data['clips'][0]['end_scene_id'] = 'S01'  # drops the required caveat scene
        write_yaml_atomic(plan, data)
    assert shorts_plan_ready(project) == (plan_status == 'valid')
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    brief = json.dumps({'title': entry.title, 'question': entry.question,
                        'doctor_note': entry.doctor_note}, sort_keys=True)
    state = WorkflowState.MEDICALLY_APPROVED
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, held_step, brief)
    target = incidents.Target(file="posts/shorts-plan.yaml")
    production_retry.record_agent_failure(
        tmp_path, project, held_step, fingerprint, 'validation',
        incidents.validation_error(held_step, "shorts_plan.invalid", target, 'invalid clip input'),
    )
    production_retry.record_failure(tmp_path, project, state, incidents.validation_error(
        "produce", "shorts_plan.invalid", target, 'invalid clip input',
    ))
    logs = tmp_path / 'topics/logs' / project.name
    write_block_fixture(logs / 'blocked.txt', 'invalid clip input', encoding='utf-8')
    write_hold_yaml(logs / 'leader-repair.yaml', {
        'revision': '001', 'phase': 'needs_attention', 'attempts': 20,
    })
    leader_bytes = hold_fixture_bytes(logs / 'leader-repair.yaml')
    production_bytes = hold_fixture_bytes(logs / 'production-retry.yaml')
    agent_bytes = hold_fixture_bytes(logs / 'agent-retry.yaml')
    steps = []

    def invoke(slots, prompt, **kwargs):
        step = kwargs['step']
        steps.append(step)
        if step == 'shorts_plan':
            # Selection must preserve every hold until the repair actually succeeds.
            assert hold_fixture_bytes(logs / 'agent-retry.yaml') == agent_bytes
            assert hold_fixture_bytes(logs / 'production-retry.yaml') == production_bytes
            assert (logs / 'blocked.txt').is_file()
            if repaired:
                plan.write_bytes(valid_plan)
            elif rewrite_invalid:
                plan.write_text(plan.read_text(encoding='utf-8') + '\n# failed repair\n', encoding='utf-8')
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    def produce(_):
        nonlocal state
        assert shorts_plan_ready(project)
        steps.append('produce')
        state = WorkflowState.AWAITING_VIDEO_REVIEW

    deps = runner.RunDeps(
        create_project=lambda *a: pytest.fail('project already exists'),
        read_state=lambda _: state, reject_note=lambda _: None,
        python_steps={'produce': produce}, invoke=invoke, changed_code_paths=lambda _: [],
        shorts_plan_ready=shorts_plan_ready, visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert steps == (['shorts_plan'] if plan_status == 'invalid' else [])
    assert hold_fixture_bytes(logs / 'production-retry.yaml') == production_bytes
    assert hold_fixture_bytes(logs / 'leader-repair.yaml') == leader_bytes
    assert approval.read_bytes() == approval_bytes
    if plan_status == 'invalid' and repaired:
        assert not report.blocked
        assert production_retry.agent_fingerprint(tmp_path, project, held_step, brief) != fingerprint
        assert production_retry.outstanding_agent_retry(tmp_path, project, brief) is None
        assert production_retry.retry_status(tmp_path, project, state)['allowed']
        runner._run_topic(tmp_path, deps, entry, runner.RunReport())
        assert steps == ['shorts_plan', 'visual_review', 'produce']
    else:
        assert report.blocked == [project.name]
        for _ in range(3):
            again = runner.RunReport()
            runner._run_topic(tmp_path, deps, entry, again, once=True)
            assert again.blocked == [project.name]
        assert steps == (['shorts_plan'] if plan_status == 'invalid' else [])
        if plan_status == 'invalid':
            record = read_hold_yaml(logs / 'agent-retry.yaml')['steps']['shorts_plan']
            assert record['kind'] == 'validation' and record['attempts'] == 1
            assert 'shorts-plan.yaml' in (logs / 'blocked.txt').read_text(encoding='utf-8')
        else:
            assert hold_fixture_bytes(logs / 'agent-retry.yaml') == agent_bytes
    assert approval.read_bytes() == approval_bytes


@pytest.mark.parametrize('held_step,kind', [
    ('visual_review', 'configuration'), ('visual_review', 'agent_error'),
    ('visual_review', 'transient'), ('posts', 'validation'),
])
def test_invalid_shorts_does_not_bypass_other_agent_holds(tmp_path, held_step, kind):
    import json

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import production_retry, runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text('clips: []\n', encoding='utf-8')
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    brief = json.dumps({'title': entry.title, 'question': entry.question,
                        'doctor_note': entry.doctor_note}, sort_keys=True)
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, held_step, brief)
    production_retry.record_agent_failure(
        tmp_path, project, held_step, fingerprint, kind, ValueError('held input'),
    )
    deps = runner.RunDeps(
        create_project=lambda *a: project, read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None, python_steps={}, changed_code_paths=lambda _: [],
        invoke=lambda *a, **kw: pytest.fail('unrelated hold must remain effective'),
        shorts_plan_ready=lambda _: False,
    )
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert report.blocked == [project.name]


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('plan_status', ['missing', 'valid', 'invalid'])
@pytest.mark.parametrize('repaired', [False, True])
def test_existing_invalid_shorts_plan_precedes_visual_review(
    tmp_path, monkeypatch, parallel, plan_status, repaired,
):
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(
        tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    if plan_status != 'missing':
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text('clips: []\n', encoding='utf-8')
    ready = plan_status == 'valid'
    state = WorkflowState.MEDICALLY_APPROVED
    steps = []
    prompts = []
    problem = 'CL02: clip dọc cần ít nhất 2 anatomy.subject khác nhau'
    monkeypatch.setattr(runner, '_shorts_plan_validation_problem', lambda _: problem)

    def invoke(slots, prompt, **kwargs):
        nonlocal ready
        steps.append(kwargs['step'])
        prompts.append(prompt)
        if kwargs['step'] == 'shorts_plan' and repaired:
            ready = True
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    def produce(_):
        nonlocal state
        state = WorkflowState.AWAITING_VIDEO_REVIEW

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': produce},
        invoke=invoke,
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: ready,
        visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, max_steps_per_topic=2)

    expected = 'shorts_plan' if plan_status == 'invalid' else 'visual_review'
    assert steps == ([expected, 'visual_review'] if plan_status == 'invalid' and repaired else [expected])
    if plan_status == 'invalid':
        assert problem in prompts[0]
        assert prompts[0].index(problem) < prompts[0].index('## Quy tắc cứng')
        if not repaired:
            assert report.blocked == [project.name]
            log_dir = tmp_path / 'topics/logs' / project.name
            assert problem in (log_dir / 'blocked.txt').read_text(encoding='utf-8')
            retry = read_hold_yaml(log_dir / 'agent-retry.yaml')['steps']['shorts_plan']
            assert retry['kind'] == 'validation'
            assert problem in retry['reason']
        else:
            assert report.blocked == []


@pytest.mark.parametrize('control', ['forced', 'production_retry', 'step_limit'])
@pytest.mark.parametrize('parallel', [False, True])
def test_shorts_repair_preserves_runner_controls(tmp_path, monkeypatch, control, parallel):
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text('clips: []\n', encoding='utf-8')
    steps = []
    monkeypatch.setattr(runner, 'retry_status', lambda *a: {
        'allowed': True, 'attempts': int(control == 'production_retry'),
    })
    monkeypatch.setattr(runner, 'model_resume_step', lambda *a: 'posts' if control == 'forced' else None)

    def invoke(*args, **kwargs):
        steps.append(kwargs['step'])
        return 'ok', None, None, {}

    monkeypatch.setattr(runner, '_run_agent_invocation', invoke)
    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: steps.append('produce')},
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: False,
        visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    report = runner.RunReport()
    runner._run_topic(
        tmp_path, deps, entry, report, once=True,
        max_steps_per_topic=0 if control == 'step_limit' else 1,
    )
    assert steps == {'forced': ['posts'], 'production_retry': ['produce'], 'step_limit': []}[control]
    assert report.blocked == ([project.name] if control == 'step_limit' else [])


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('plan_status', ['missing', 'valid', 'invalid'])
@pytest.mark.parametrize('repaired', [False, True])
def test_production_validation_hold_allows_only_invalid_shorts_repair(
    tmp_path, monkeypatch, parallel, plan_status, repaired,
):
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner
    from healthvideo.workflows.gate_review import approve_gate
    from healthvideo.workflows.production_retry import record_failure, retry_status
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(
        tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    state = WorkflowState.MEDICALLY_APPROVED
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    if plan_status != 'missing':
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text('clips: []\n', encoding='utf-8')
    ready = plan_status == 'valid'
    problem = 'CL02: clip dọc cần ít nhất 2 anatomy.subject khác nhau'
    monkeypatch.setattr(runner, '_shorts_plan_validation_problem', lambda _: problem)
    from healthvideo.workflows import incidents

    record_failure(tmp_path, project, state, incidents.validation_error(
        "produce", "shorts_plan.invalid", incidents.Target(file="posts/shorts-plan.yaml"), problem,
    ))
    assert not retry_status(tmp_path, project, state)['allowed']
    retry_path = tmp_path / 'topics/logs' / project.name / 'production-retry.yaml'
    original_retry = hold_fixture_bytes(retry_path)
    steps = []
    prompts = []

    def invoke(slots, prompt, **kwargs):
        nonlocal ready
        steps.append(kwargs['step'])
        prompts.append(prompt)
        if repaired:
            ready = True
            plan.write_text('clips: [repaired]\n', encoding='utf-8')
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: pytest.fail('production must remain held')},
        invoke=invoke,
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: ready,
        visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert steps == (['shorts_plan'] if plan_status == 'invalid' else [])
    assert hold_fixture_bytes(retry_path) == original_retry
    if plan_status == 'invalid':
        assert problem in prompts[0]
        assert report.blocked == ([] if repaired else [project.name])
        assert retry_status(tmp_path, project, state)['allowed'] == repaired
        if not repaired:
            # One validation attempt per agent input fingerprint, persisted across scans.
            log_dir = retry_path.parent
            record = read_hold_yaml(log_dir / 'agent-retry.yaml')['steps']['shorts_plan']
            assert record['kind'] == 'validation'
            assert record['attempts'] == 1
            for _ in range(3):
                again = runner.RunReport()
                runner._run_topic(tmp_path, deps, entry, again, once=True)
                assert again.blocked == [project.name]
            assert steps == ['shorts_plan']
            assert problem in (log_dir / 'blocked.txt').read_text(encoding='utf-8')
    else:
        assert report.blocked == [project.name]


@pytest.mark.parametrize('returned_result', [False, True])
@pytest.mark.parametrize('error,kind', [
    (ConnectionError('offline'), 'transient'),
    (TimeoutError('late'), 'transient'),
    (PermissionError('sharing violation'), 'transient'),
    (FileNotFoundError('binary'), 'configuration'),
])
def test_runner_persists_shared_exception_classification(tmp_path, monkeypatch, error, kind, returned_result):
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    monkeypatch.setattr(runner, '_build_step_prompt', lambda *a, **kw: 'fixture prompt')

    def fail(*args, **kwargs):
        if returned_result:
            from healthvideo.agents import AgentResult

            log = tmp_path / 'agent.log'
            log.write_text(str(error), encoding='utf-8')
            return AgentResult('fixture', False, False, log, failure_kind=kind)
        raise error

    deps = runner.RunDeps(create_project=lambda *a: project, read_state=lambda _: None,
                          reject_note=lambda _: None, python_steps={}, invoke=fail,
                          changed_code_paths=lambda _: [])
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    status, *_ = runner._run_agent_invocation(tmp_path, deps, entry, project,
        runner.RunReport(), step='research', brief_context='fixture', log_dir=tmp_path / 'logs')
    assert status == 'blocked'
    record = read_hold_yaml(tmp_path / 'topics/logs' / project.name / 'agent-retry.yaml')['steps']['research']
    expected_kind = kind if returned_result else 'configuration'
    assert record['kind'] == expected_kind
    if returned_result and isinstance(error, PermissionError):
        assert 'sharing violation' in record['reason']
    assert bool(record['retry_after']) == (expected_kind == 'transient')

@pytest.fixture
def critic_job(tmp_path, monkeypatch):
    import json

    from healthvideo.agents import ACTIVITY_FILE, AgentResult
    from healthvideo.company import Company, ModelSlot, Role
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import runner, script_review
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    revision = project / 'revisions/001'
    (revision / script_review.LOG).unlink(missing_ok=True)
    (revision / 'reviews/product-review-log.yaml').unlink(missing_ok=True)
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    (revision / 'renders').mkdir(exist_ok=True)
    (revision / 'renders/render-manifest.json').write_text('{}', encoding='utf-8')
    slots = (ModelSlot(cli='agy', model='maker-a'), ModelSlot(cli='codex', model='maker-b'),
             ModelSlot(cli='agy', model='independent'))
    roles = {}
    for role_id, step, skill in [('script_critic', 'script_review', 'pyh-script-critic'),
                                 ('product_critic', 'product_review', 'pyh-product-critic'),
                                 ('art_director', 'visual_review', 'pyh-art-director')]:
        roles[role_id] = Role(id=role_id, name=role_id, tier='hard', skills=(skill,),
                              steps=(step,), models=slots)
    company = Company(roles=roles, tiers={'hard': slots})
    activity = tmp_path / ACTIVITY_FILE
    activity.parent.mkdir(parents=True, exist_ok=True)
    activity.write_text('\n'.join(json.dumps({'slug': project.name, 'role': role, 'ok': True,
                         'cli': slot.cli, 'model': slot.model})
                         for role, slot in zip(('writer', 'storyboard_director'), slots)) + '\n',
                        encoding='utf-8')
    calls = []

    def invoke(chain, prompt, **kwargs):
        calls.append(tuple(chain))
        step = kwargs['step']
        report = {'summary': 'Fixture pass'}
        if step == 'script_review':
            report['scores'] = dict.fromkeys(script_review.CRITERIA, 8)
        write_yaml_atomic(revision / f'reviews/{step.replace("_", "-")}.yaml', report)
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    deps = runner.RunDeps(create_project=lambda *a: project,
                          read_state=lambda _: WorkflowState.DRAFT_READY,
                          reject_note=lambda _: None, python_steps={}, invoke=invoke,
                          changed_code_paths=lambda _: [], company=company)
    monkeypatch.setattr(runner, '_build_step_prompt', lambda *a, **kw: 'fixture prompt')
    monkeypatch.setattr(runner, '_validate_agent_step_files', lambda *a: None)
    monkeypatch.setattr(runner, 'agent_fingerprint', lambda *a: 'fixture-fingerprint')
    monkeypatch.setattr(runner, 'agent_retry_status', lambda *a: {'allowed': True})
    entry = QueueEntry(slug=project.name, title='Fixture', question='Fixture?', added='2026-11-24')

    def run(step='script_review', *, invoke=None):
        from dataclasses import replace

        active = replace(deps, invoke=invoke) if invoke is not None else deps
        return runner._run_agent_invocation(tmp_path, active, entry, project, runner.RunReport(),
                    step=step, brief_context='fixture', log_dir=tmp_path / 'topics/logs' / project.name,
                    defer_validation_record=True)

    return project, revision, deps, slots, calls, run


@pytest.fixture
def pb_n01_parts_validation(critic_job):
    from healthvideo.storage.files import write_yaml_atomic

    _, revision, _, _, _, _ = critic_job
    # PB-N01 2026-12-14: localized assembly report and the 16 invalid part markers.
    scenes = [f'S{i:02}' for i in (*range(12, 17), *range(18, 29))]
    error = "Scene S12: unsupported anatomy subject 'small_intestinal_epithelium_and_capillaries'"
    write_yaml_atomic(revision / 'storyboard/parts-validation.yaml', {
        'error': error,
        'incident': {
            'revision': '001', 'station': 'storyboard_design', 'code': 'agent.validation.storyboard',
            'target': {'file': 'storyboard/storyboard.yaml', 'scene': None}, 'input_hash': '',
            'klass': 'deterministic_data', 'message': error,
            'details': {'findings': [{'scenes': scenes, 'message': error}]},
        },
    })

    def write_parts(status):
        for index in range(1, 29):
            scene = f'S{index:02}'
            part = {'id': scene, 'status': 'ok'}
            if scene in scenes and status == 'invalid':
                part.update(status=status, validation_error=error)
            write_yaml_atomic(revision / 'storyboard/parts' / f'{scene}.yaml', part)

    return scenes, error, write_parts


@pytest.mark.parametrize('after_doctor_answer', [False, True])
def test_runner_script_review_returns_invalid_parts_to_storyboard_director(
    critic_job, pb_n01_parts_validation, monkeypatch, after_doctor_answer,
):
    from healthvideo.domain.storyboard import supported_anatomy_subjects
    from healthvideo.workflows import (
        doctor_questions,
        incidents,
        production_retry,
        runner,
    )
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, deps, _, calls, run = critic_job
    scenes, error, write_parts = pb_n01_parts_validation
    write_parts('invalid')
    budget_before = review_budget_status(revision, 'script')
    root = project.parents[1]
    production_retry.record_model_resume(root, project, 'script_review', 'fixture')
    if after_doctor_answer:
        answer = doctor_questions.ScriptAnswer(
            incident=incidents.Incident('001', '07', 'stuck_issue', incidents.Target(), '', 'doctor_decision'),
            row={}, writer=[], visual={'S12': {'SR1-12'}}, pending_scenes={}, released=True, wrong_owner_at=None,
        )
        monkeypatch.setattr(doctor_questions, 'pending_script_answer', lambda *_: answer)

    assert run()[0] == 'rerouted'

    assert review_budget_status(revision, 'script') == budget_before
    assert calls == []
    guide = runner._active_leader_guidance(root, project)
    assert guide['scenes'] == scenes
    assert all(scene in guide['brief'] for scene in scenes)
    assert error in guide['brief']
    assert ', '.join(supported_anatomy_subjects()) in guide['brief']
    action = runner._queue_action(root, project.name, runner.RunReport(), deps, 'fixture', WorkflowState.DRAFT_READY)
    assert (action.kind, action.step, action.role) == ('run', 'storyboard_design', 'storyboard_director')


def test_runner_script_review_charges_normally_when_parts_are_ok(critic_job, pb_n01_parts_validation):
    from healthvideo.workflows import runner, script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    _, _, write_parts = pb_n01_parts_validation
    write_parts('ok')

    outcome = run()

    assert outcome[0] == 'ok'
    result = script_review.record_review(
        project, script_review.script_hash(project), event_id=outcome[3]['review_event_id'],
    )
    assert result['passed']
    assert review_budget_status(revision, 'script')['used'] == 1
    assert len(calls) == 1
    assert runner._active_leader_guidance(project.parents[1], project) is None


def test_r5_cooldown_probe_does_not_consume_budget(critic_job, monkeypatch):
    from healthvideo.workflows import holds, runner
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    monkeypatch.setattr(runner, 'agent_retry_status', lambda *a:
                        {'allowed': False, 'retry_after': 'later', 'reason': 'cooldown'})
    for _ in range(24):
        assert run()[0] == 'waiting'
    assert calls == []
    assert holds.block(project.parents[1], project.name) is None
    assert review_budget_status(revision, 'script')['used'] == 0


def test_r5_reservation_precedes_call_and_report_does_not_charge_again(critic_job):
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, deps, slots, calls, run = critic_job
    original = deps.invoke

    def invoke(chain, prompt, **kwargs):
        status = review_budget_status(revision, 'script')
        assert status['used'] == 0
        assert len(status['events']) == 1
        assert status['events'][0]['event_id']
        assert tuple(chain) == (slots[2],)
        return original(chain, prompt, **kwargs)

    outcome = run(invoke=invoke)
    assert outcome[0] == 'ok'
    event_id = outcome[3]['review_event_id']
    result = script_review.record_review(project, script_review.script_hash(project), event_id=event_id)
    assert result['passed']
    assert script_review.record_review(project, script_review.script_hash(project), event_id=event_id) == result
    assert review_budget_status(revision, 'script')['used'] == 1
    assert len(calls) == 1


@pytest.mark.parametrize('r5', [True, False])
def test_critic_with_no_independent_fallback_stops_before_budget(critic_job, r5):
    from healthvideo.workflows.review_budget import review_budget_status

    _, revision, deps, slots, calls, run = critic_job
    deps.company.roles['script_critic'].models = slots[:2]
    if not r5:
        (revision / 'workflow/standards.yaml').unlink()
    result = run()
    assert result[0] == 'blocked'
    assert 'No independent critic model' in result[3]['error']
    assert calls == []
    assert review_budget_status(revision, 'script')['used'] == 0


@pytest.mark.parametrize('stage', ['script', 'product', 'visual'])
def test_r5_interrupted_calls_back_off_without_using_budget(critic_job, stage):
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    root = project.parents[1]
    step = f'{stage}_review'

    def fail(*args, **kwargs):
        calls.append(kwargs['step'])
        raise ConnectionError('fixture interrupted invocation')

    for _ in range(24):
        assert run(step, invoke=fail)[0] == 'blocked'
    # Technical interruptions obey incident backoff, and remain in the ledger for audit.
    assert len(calls) == 1
    status = review_budget_status(revision, stage)
    assert status['used'] == 0
    assert status['events'][0]['evidence']['outcome'] == 'failed'
    journal = read_hold_yaml(root / 'topics/logs' / project.name / 'incidents.yaml')
    station_rows = [row for row in journal['incidents'] if row['incident']['station'] == step]
    assert any(a['outcome'] == 'failed' for row in station_rows for a in row['attempts'])


@pytest.mark.parametrize('stage', ['script', 'product', 'visual'])
def test_r5_successful_exit_without_fresh_report_is_retryable(critic_job, stage):
    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, _, run = critic_job
    step = f'{stage}_review'
    review = revision / 'reviews' / f'{stage}-review.yaml'
    write_yaml_atomic(review, {'summary': 'Previous invocation'})
    previous = review.read_bytes()

    def invoke(*args, log_dir, **kwargs):
        if stage == 'script':
            assert not review.exists()
        else:
            assert review.read_bytes() == previous
        log = log_dir / 'agent.log'
        log.write_text('Agent finished without writing a review.', encoding='utf-8')
        return AgentResult('fixture', True, False, log)

    assert run(step, invoke=invoke)[0] == 'blocked'
    if stage != 'script':
        assert review.read_bytes() == previous
    retry = read_hold_yaml(project.parents[1] / 'topics/logs' / project.name / 'agent-retry.yaml')['steps'][step]
    assert retry['kind'] == 'transient'
    assert f'{stage}-review.yaml' in retry['reason']
    status = review_budget_status(revision, stage)
    assert status['used'] == 0
    assert status['events'][0]['evidence']['outcome'] == 'failed'
    assert 'report_sha256' not in status['events'][0]


def test_legacy_invocations_do_not_create_quality_budget(critic_job):
    from healthvideo.workflows.review_budget import LEDGER

    _, revision, _, _, calls, run = critic_job
    (revision / 'workflow/standards.yaml').unlink()
    for _ in range(4):
        assert run()[0] == 'ok'
    assert len(calls) == 4
    assert not (revision / LEDGER).exists()


def test_context_building_is_read_only_for_quality_budget(critic_job):
    from healthvideo.workflows import product_review, script_review, visual_review
    from healthvideo.workflows.review_budget import LEDGER

    project, revision, _, _, _, _ = critic_job
    for _ in range(24):
        script_review.incremental_context(project)
        product_review.incremental_context(project)
        visual_review.prepare_stale_review(revision)
    assert not (revision / LEDGER).exists()


def test_critic_adapter_without_exclude_support_receives_only_independent_slots(critic_job):
    from healthvideo.agents import AgentResult

    _, revision, _, slots, calls, run = critic_job

    def invoke(chain, prompt, *, cwd, log_dir, role, slug, step):
        # Any adapter's fallback iterates a prefiltered chain, without maker slots.
        assert tuple(chain) == (slots[2],)
        calls.extend(chain)
        (revision / 'reviews/script-review.yaml').write_text('summary: Fixture\n', encoding='utf-8')
        return AgentResult('fixture', True, False, log_dir / 'agent.log')

    assert run(invoke=invoke)[0] == 'ok'
    assert calls == [slots[2]]


def test_r5_model_quota_wait_does_not_reserve_quality_budget(critic_job):
    from datetime import UTC, datetime, timedelta

    from healthvideo.agents import QUOTA_FILE, QuotaBook
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, slots, calls, run = critic_job
    root = project.parent.parent
    quota = QuotaBook(root / QUOTA_FILE)
    for slot in slots:
        quota.rest(slot, datetime.now(UTC) + timedelta(hours=1), 'Fixture quota')
    for _ in range(24):
        assert run()[0] == 'waiting_model'
    assert calls == []
    assert review_budget_status(revision, 'script')['used'] == 0


def test_r5_recovers_result_if_history_write_is_interrupted(critic_job, monkeypatch):
    from healthvideo.storage.files import read_yaml
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, _, run = critic_job
    result = run()
    event_id = result[3]['review_event_id']
    original = script_review.write_yaml_atomic

    def fail_history(path, value):
        if path == revision / script_review.LOG:
            raise OSError('Fixture interrupted canonical history write')
        return original(path, value)

    monkeypatch.setattr(script_review, 'write_yaml_atomic', fail_history)
    with pytest.raises(OSError):
        script_review.record_review(project, script_review.script_hash(project), event_id=event_id)
    monkeypatch.setattr(script_review, 'write_yaml_atomic', original)
    assert script_review.next_script_action(project, create_question=False) == 'submit_medical'
    assert len(read_yaml(revision / script_review.LOG)['rounds']) == 1
    assert script_review.record_review(project, script_review.script_hash(project), event_id=event_id)['passed']
    assert len(read_yaml(revision / script_review.LOG)['rounds']) == 1
    assert review_budget_status(revision, 'script')['used'] == 1


def test_research_blocked_reason_is_not_missing_output(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Research blocked', question='Test?', added='2026-11-28'))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.TOPIC_SELECTED)
    (project / 'revisions/001/evidence/expert-brief.md').unlink(missing_ok=True)

    def invoke(slots, prompt, *, log_dir, step, **kwargs):
        assert step == 'research'
        (project / 'blocked-reason.md').write_text(
            'Thiếu toàn văn RCT gốc để xác minh cơ chế.', encoding='utf-8',
        )
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.TOPIC_SELECTED,
        reject_note=lambda _: None,
        python_steps={},
        invoke=invoke,
        changed_code_paths=lambda _: [],
        expert_brief_ready=lambda _: False,
    )
    report = run_queue(tmp_path, deps, once=True)
    assert report.blocked == [project.name]
    assert report.outcomes[project.name] == ['blocked_with_reason']
    logs = tmp_path / 'topics/logs' / project.name
    blocked = (logs / 'blocked.txt').read_text(encoding='utf-8')
    assert 'Thiếu toàn văn RCT gốc' in blocked
    assert 'expert-brief' not in blocked
    assert 'không làm đổi trạng thái' not in blocked
    assert not hold_fixture_exists(logs / 'agent-retry.yaml')
    journal = read_hold_yaml(logs / 'incidents.yaml')
    assert any(
        a['outcome'] == 'blocked_with_reason'
        for row in journal['incidents']
        for a in row['attempts']
    )


def test_writer_keep_script_is_submitted_unchanged(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(
        slug='muoi-va-huyet-ap-v2', title='Keep script', question='Test?', added='2026-11-28',
        doctor_note='Giữ nguyên kịch bản đã duyệt, không sửa lời.',
    ))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    script_file = project / 'revisions/001/script/script.yaml'
    before_bytes = script_file.read_bytes()

    def invoke(slots, prompt, *, log_dir, step, **kwargs):
        assert step == 'revise_medical'
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.NEEDS_MEDICAL_REVISION,
        reject_note=lambda _: 'L01: giữ nguyên kịch bản đã duyệt, không sửa lời.',
        python_steps={},
        invoke=invoke,
        changed_code_paths=lambda _: [],
    )
    report = run_queue(tmp_path, deps, once=True)
    assert report.blocked == []
    assert report.advanced == [project.name]
    assert report.outcomes[project.name] == ['submitted']
    assert script_file.read_bytes() == before_bytes
    journal = read_hold_yaml(tmp_path / 'topics/logs' / project.name / 'incidents.yaml')
    assert any(
        row['incident']['station'] == 'revise_medical'
        and any(a['outcome'] == 'submitted' for a in row['attempts'])
        for row in journal['incidents']
    )


def test_out_of_scope_target_routes_before_invoke(tmp_path):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Out of scope', question='Test?', added='2026-11-28'))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    write_yaml_atomic(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml', {
        'revision': '001',
        'step': 'storyboard_design',
        'brief': 'Sửa script/script.yaml để rút ngắn lời đọc.',
    })
    calls = []

    def unexpected_invoke(*args, **kwargs):
        calls.append(kwargs.get('step'))
        raise AssertionError('Agent must not be invoked when target belongs to another role')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=unexpected_invoke,
        changed_code_paths=lambda _: [],
        storyboard_ready=lambda _: False,
        voice_prep_ready=lambda _: True,
    )
    report = run_queue(tmp_path, deps, once=True)
    assert calls == []
    assert report.blocked == [project.name]
    assert report.outcomes[project.name] == ['returned_out_of_scope']
    blocked = (tmp_path / 'topics/logs' / project.name / 'blocked.txt').read_text(encoding='utf-8')
    assert 'writer' in blocked


def test_revise_product_dispatch_uses_storyboard_guidance_role(tmp_path):
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import runner
    from healthvideo.workflows.gate_review import GateKind, approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    entry = QueueEntry(slug=project.name, title='Storyboard repair', question='Test?', added='2026-12-01')
    logs = tmp_path / 'topics/logs' / project.name
    brief = 'Chỉnh bố cục S01 trong storyboard/storyboard.yaml.'
    write_yaml_atomic(logs / 'leader-guidance.yaml', {
        'revision': '001', 'step': 'revise_product', 'role': 'storyboard_director', 'brief': brief,
    })
    calls = []

    def invoke(slots, prompt, *, role, **kwargs):
        calls.append((slots, prompt, role))
        return AgentResult(slots[0].cli, True, False, logs / 'agent.log')

    deps = runner.RunDeps(
        create_project=lambda *args: project,
        read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None,
        python_steps={},
        changed_code_paths=lambda _: [],
        invoke=invoke,
    )
    status, *_ = runner._run_agent_invocation(
        tmp_path, deps, entry, project, runner.RunReport(),
        step='revise_product', brief_context='', log_dir=logs,
    )
    assert status == 'ok'
    slots, prompt, role = calls[0]
    assert role == 'fixer'
    assert slots == deps.company.chain('fixer')
    assert brief in prompt
    assert 'pyh-fixer' in prompt
    assert 'pyh-storyboard-director' in prompt
    assert 'Chỉ chỉnh cách trình bày trong storyboard/storyboard.yaml' in prompt
    assert 'cùng phạm vi skill pyh-editor' not in prompt


def test_missing_shorts_handoff_waits(tmp_path):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Missing shorts', question='Test?', added='2026-11-28'))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    (project / 'revisions/001/posts/shorts-plan.yaml').unlink(missing_ok=True)
    write_yaml_atomic(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml', {
        'revision': '001',
        'step': 'storyboard_design',
        'brief': 'Nối cut range clip CL01 theo posts/shorts-plan.yaml.',
    })
    calls = []

    def unexpected_invoke(*args, **kwargs):
        calls.append(kwargs.get('step'))
        raise AssertionError('storyboard_design must wait when shorts-plan.yaml handoff is missing')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=unexpected_invoke,
        changed_code_paths=lambda _: [],
        storyboard_ready=lambda _: False,
        voice_prep_ready=lambda _: True,
    )
    report = run_queue(tmp_path, deps, once=True)
    assert calls == []
    assert report.blocked == [project.name]
    assert report.outcomes[project.name] == ['waiting_dependency']
    blocked = (tmp_path / 'topics/logs' / project.name / 'blocked.txt').read_text(encoding='utf-8')
    assert 'posts/shorts-plan.yaml' in blocked


def test_timeout_resumes_missing_parts_only(tmp_path, monkeypatch):
    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import runner
    from healthvideo.workflows import storyboard_parts as parts
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    rev = project / 'revisions/001'
    (rev / 'storyboard/storyboard.yaml').unlink(missing_ok=True)
    lines = [{'id': f'L{i:02}', 'text': f'Lời cảnh {i}.'} for i in (1, 2)]
    write_yaml_atomic(rev / 'script/script.yaml', {'title': 'Test', 'lines': lines})
    monkeypatch.setattr(parts, '_validation_error', lambda _: None)
    monkeypatch.setattr(runner, '_validate_agent_step_files', lambda *a: None)
    prompts = []
    hashes = parts.script_hashes(rev)

    def _scene_part(idx: int) -> dict:
        return {
            'id': f'S{idx:02}',
            'script_line_id': f'L{idx:02}',
            'narration': lines[idx - 1]['text'],
            'start_frame': (idx - 1) * 100,
            'duration_frames': 100,
            'visual': 'whiteboard',
            'on_screen_text': f'Nhãn {idx}',
            'script_sha256': hashes[f'S{idx:02}'],
        }

    def invoke(slots, prompt, *, log_dir, step, **kwargs):
        prompts.append(prompt)
        if len(prompts) == 1:
            write_yaml_atomic(rev / 'storyboard/parts/S01.yaml', _scene_part(1))
            return AgentResult(slots[0].cli, False, False, log_dir / 'p1.log',
                               failure_kind='transient', timed_out=True)
        assert 'đã khoá, không sửa: S01' in prompt
        write_yaml_atomic(rev / 'storyboard/parts/S02.yaml', _scene_part(2))
        return AgentResult(slots[0].cli, True, False, log_dir / 'p2.log')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=invoke,
        changed_code_paths=lambda _: [],
    )
    entry = QueueEntry(slug=project.name, title='Parts resume', question='Q?', added='2026-11-28')
    report = runner.RunReport()
    log_dir = tmp_path / 'topics/logs' / project.name

    res1 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True, mark_blocked_on_failure=False,
    )
    assert res1[0] == 'partial'
    cp = read_yaml(rev / parts.CHECKPOINT_FILE)
    assert cp['verified_parts'] == ['S01']
    assert parts.part_status(rev) == {'S01': 'ok', 'S02': 'missing'}

    res2 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True, mark_blocked_on_failure=False,
    )
    assert res2[0] == 'ok'
    assert not (rev / parts.CHECKPOINT_FILE).exists()
    assert [s['id'] for s in read_yaml(rev / 'storyboard/storyboard.yaml')['scenes']] == ['S01', 'S02']


def test_two_timeouts_without_progress_ticket(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import production_retry, runner
    from healthvideo.workflows import storyboard_parts as parts
    from tests.helpers import create_v2_project_fixture

    clock = {'now': datetime(2026, 11, 28, 9, 0, tzinfo=UTC)}
    monkeypatch.setattr(production_retry, '_now', lambda: clock['now'])
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    rev = project / 'revisions/001'
    (rev / 'storyboard/storyboard.yaml').unlink(missing_ok=True)
    lines = [{'id': f'L{i:02}', 'text': f'Lời cảnh {i}.'} for i in (1, 2)]
    write_yaml_atomic(rev / 'script/script.yaml', {'title': 'Test', 'lines': lines})
    monkeypatch.setattr(parts, '_validation_error', lambda _: None)
    monkeypatch.setattr(runner, '_validate_agent_step_files', lambda *a: None)

    def timeout_invoke(slots, prompt, *, log_dir, step, **kwargs):
        return AgentResult(slots[0].cli, False, False, log_dir / 'timeout.log',
                           failure_kind='transient', timed_out=True)

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=timeout_invoke,
        changed_code_paths=lambda _: [],
    )
    entry = QueueEntry(slug=project.name, title='Two timeouts', question='Q?', added='2026-11-28')
    report = runner.RunReport()
    log_dir = tmp_path / 'topics/logs' / project.name

    res1 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True,
    )
    assert res1[0] == 'blocked'
    assert read_yaml(rev / parts.CHECKPOINT_FILE)['consecutive_timeouts_without_progress'] == 1
    assert list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml')) == []

    # Advance past the 120s transient cooldown so the second timeout runs and opens a ticket.
    clock['now'] += timedelta(seconds=121)
    res2 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True,
    )
    assert res2[0] == 'blocked'
    assert res2[3]['decision'].action == 'ticket'
    tickets = list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml'))
    assert len(tickets) == 1


def test_same_bundle_hash_reuses_review(critic_job):
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    first = run()
    assert first[0] == 'ok'
    assert len(calls) == 1
    script_review.record_review(
        project,
        script_review.script_hash(project),
        event_id=first[3]['review_event_id'],
    )
    assert review_budget_status(revision, 'script')['used'] == 1

    # Same bundle hash + rubric version reuses valid review without calling critic or charging budget.
    second = run()
    assert second[0] == 'ok'
    assert second[3]['reused_review']['passed'] is True
    assert len(calls) == 1
    assert review_budget_status(revision, 'script')['used'] == 1


def test_explicit_rereview_with_reason_runs(critic_job):
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    first = run()
    assert first[0] == 'ok'
    script_review.record_review(
        project,
        script_review.script_hash(project),
        event_id=first[3]['review_event_id'],
    )
    assert len(calls) == 1
    assert review_budget_status(revision, 'script')['used'] == 1

    script_review.request_rereview(project, reason='Kiểm lại sau khi đối chiếu ghi chú mới')
    second = run()
    assert second[0] == 'ok'
    assert 'reused_review' not in second[3]
    assert len(calls) == 2
    script_review.record_review(
        project,
        script_review.script_hash(project),
        event_id=second[3]['review_event_id'],
    )
    assert review_budget_status(revision, 'script')['used'] == 2


def test_runner_skips_project_with_open_dev_ticket(tmp_path):
    """An open dev ticket for (slug, rev) skips dispatch without logging run or overwriting blocked.txt."""
    import json

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import incidents, runner
    from tests.helpers import create_long_form_project_fixture

    project = create_long_form_project_fixture(tmp_path / 'projects')
    logs_dir = tmp_path / 'topics/logs' / project.name
    logs_dir.mkdir(parents=True, exist_ok=True)
    blocked_path = logs_dir / 'blocked.txt'
    sentinel_blocked = 'Chờ dev lead sửa code: lỗi dựng đã mở phiếu kỹ thuật.'
    write_block_fixture(blocked_path, sentinel_blocked, encoding='utf-8')

    incident = incidents.Incident(
        revision='001',
        station='product_review',
        code='code_defect.render',
        target=incidents.Target(file='renders/render-manifest.json'),
        input_hash='hash-001',
        klass='code_defect',
        message='Lỗi dựng cần dev sửa.',
    )
    incidents.open_ticket(tmp_path, project.name, incident, cause=incident.message)

    assert runner._has_open_dev_ticket(tmp_path, project.name, '001') is True
    assert runner._has_open_dev_ticket(tmp_path, project.name, '') is True
    assert runner._has_open_dev_ticket(tmp_path, project.name, '002') is False

    calls: list[str] = []

    def fail_invoke(*args, **kwargs):
        calls.append('invoke')
        raise AssertionError('agent/critic should not be invoked when a dev ticket is open')

    def fail_python(*args, **kwargs):
        calls.append('python')
        raise AssertionError('python step should not run when a dev ticket is open')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': fail_python},
        invoke=fail_invoke,
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: True,
    )
    entry = QueueEntry(slug=project.name, title='Open ticket', question='Q?', added='2026-11-29')
    report = runner.RunReport()

    advanced = runner._run_topic(tmp_path, deps, entry, report)
    assert advanced is False
    assert calls == []
    assert project.name in report.blocked
    assert blocked_path.read_text(encoding='utf-8') == sentinel_blocked

    activity_path = tmp_path / incidents.ACTIVITY_FILE
    if activity_path.is_file():
        events = [
            json.loads(line)
            for line in activity_path.read_text(encoding='utf-8').splitlines()
            if line.strip()
        ]
        assert not any(
            ev.get('event') == 'incident_decision' and ev.get('action') == 'run'
            for ev in events
        )


def test_reused_failed_review_records_failed_attempt_and_skips_next_poll(tmp_path, monkeypatch):
    """Reusing a failed product_review records a failed attempt so the next poll returns skip_no_change."""
    import json
    from datetime import UTC, datetime, timedelta

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import (
        incidents,
        product_review,
        production_retry,
        runner,
    )
    from tests.helpers import create_long_form_project_fixture

    clock = {'now': datetime(2026, 11, 29, 9, 0, tzinfo=UTC)}
    monkeypatch.setattr(production_retry, '_now', lambda: clock['now'])
    monkeypatch.setattr(incidents, '_now', lambda: clock['now'])

    project = create_long_form_project_fixture(tmp_path / 'projects')
    monkeypatch.setattr(product_review, 'reconcile_doctor_question', lambda *a, **kw: None)
    monkeypatch.setattr(product_review, 'next_product_action', lambda _: 'product_review')
    monkeypatch.setattr(product_review, 'render_hash', lambda _: 'render-hash-same')
    monkeypatch.setattr(
        product_review,
        'reusable_review',
        lambda _: {'passed': False, 'render_hash': 'render-hash-same'},
    )

    calls: list[str] = []

    def fail_invoke(*args, **kwargs):
        calls.append('invoke')
        raise AssertionError('critic should not be invoked when reusing a review')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        invoke=fail_invoke,
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: True,
    )
    entry = QueueEntry(slug=project.name, title='Reused fail', question='Q?', added='2026-11-29')

    # First poll: incidents._decide returns 'run', runner reuses the failed review and records a failed attempt.
    report1 = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report1)
    assert calls == []
    assert project.name in report1.blocked

    # Second poll (2 minutes later, same hash): incidents._decide must return 'skip_no_change', not 'run'.
    clock['now'] += timedelta(minutes=2)
    report2 = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report2)
    assert calls == []
    assert project.name in report2.blocked

    activity_path = tmp_path / incidents.ACTIVITY_FILE
    events = [
        json.loads(line)
        for line in activity_path.read_text(encoding='utf-8').splitlines()
        if line.strip()
    ]
    decisions = [ev['action'] for ev in events if ev.get('event') == 'incident_decision']
    assert decisions == ['run', 'skip_no_change']


def test_execute_produce_and_orchestration_respect_package_hash_mismatch_and_retry_on_change(tmp_path):
    """Whole-package hash != target hash must still hold produce until the real target changes."""
    from datetime import UTC, datetime

    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import incidents, production_retry, runner
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    board_path = project / 'revisions/001/storyboard/storyboard.yaml'
    board_data = read_yaml(board_path)
    board_data['scenes'].append({**board_data['scenes'][0], 'id': 'S43'})
    write_yaml_atomic(board_path, board_data)

    state = WorkflowState.MEDICALLY_APPROVED
    pkg_hash = 'whole-package-hash-different-from-target-s43'
    failure = incidents.Incident(
        revision='001',
        station='produce',
        code='component.CreditCard.missing_assets',
        target=incidents.Target(file='storyboard/storyboard.yaml', scene='S43'),
        input_hash=pkg_hash,
        klass='deterministic_data',
        message='CreditCard missing asset metadata',
    )
    assert production_retry._target_hash(project, failure) != pkg_hash
    production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(failure))
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is False

    produce_calls = 0

    def fake_produce(_project_dir):
        nonlocal produce_calls
        produce_calls += 1

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': fake_produce},
        invoke=lambda *a, **kw: pytest.fail('no agent should run'),
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
    )
    entry = QueueEntry(slug=project.name, title='CreditCard S43', question='Q?', added='2026-11-30')

    # Unchanged target: both direct _execute_produce and full _run_topic must NOT invoke produce.
    ok, _, _ = runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())
    assert ok is False
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert produce_calls == 0
    assert project.name in report.blocked

    # Editing an unrelated scene does not change S43 target hash -> produce still held.
    board_data['scenes'][0]['visual'] = 'unrelated_change'
    write_yaml_atomic(board_path, board_data)
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is False
    ok_unrelated, _, _ = runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())
    assert ok_unrelated is False
    assert produce_calls == 0

    # Editing real target scene S43 changes target hash -> evaluated and retried properly.
    board_data['scenes'][-1]['visual'] = 'fixed_s43_visual'
    write_yaml_atomic(board_path, board_data)
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    retry_report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, retry_report, once=True)
    assert produce_calls == 1
    assert project.name not in retry_report.blocked


def test_execute_produce_resume_and_code_defect_paths_preserve_incident_key(tmp_path):
    """Resume releases and code_defect tickets stay bound to the recorded package-hash key."""
    from datetime import UTC, datetime

    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import incidents, production_retry, runner
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    state = WorkflowState.MEDICALLY_APPROVED

    produce_calls = 0

    def fake_produce(_project_dir):
        nonlocal produce_calls
        produce_calls += 1

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': fake_produce},
        invoke=lambda *a, **kw: pytest.fail('no agent should run'),
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
    )
    entry = QueueEntry(slug=project.name, title='Resume and defect', question='Q?', added='2026-11-30')

    # 1. Resume path (doctor_decision release on deterministic_data with whole-package hash != target hash).
    det_inc = incidents.Incident(
        revision='001',
        station='produce',
        code='component.CreditCard.missing_assets',
        target=incidents.Target(file='storyboard/storyboard.yaml', scene='S01'),
        input_hash='pkg-hash-resume-001',
        klass='deterministic_data',
        message='CreditCard missing asset metadata',
    )
    production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(det_inc))
    incidents.record_release(tmp_path, project.name, det_inc.key(), 'doctor_decision')
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    runner._run_topic(tmp_path, deps, entry, runner.RunReport(), once=True)
    assert produce_calls == 1
    # Release on det_inc.key() was consumed (not left unspent on a different key).
    assert incidents.preview_decision(tmp_path, project.name, det_inc).action == 'skip_no_change'

    # 2. code_defect path with whole-package hash != target hash: open ticket blocks without duplicating,
    #    and close_ticket resumes produce once even if storyboard was also edited.
    defect_inc = incidents.Incident(
        revision='001',
        station='produce',
        code='io.validator_error',
        target=incidents.Target(file='storyboard/storyboard.yaml', scene='S01'),
        input_hash='pkg-hash-defect-001',
        klass='code_defect',
        message='TS validator returned empty stdout',
    )
    production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(defect_inc))
    open_before = incidents.open_tickets(tmp_path)
    assert len(open_before) == 1 and open_before[0]['incident_key'] == defect_inc.key()

    ok_open, _, _ = runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())
    assert ok_open is False
    assert produce_calls == 1
    assert len(incidents.open_tickets(tmp_path)) == 1

    board_path = project / 'revisions/001/storyboard/storyboard.yaml'
    board_data = read_yaml(board_path)
    board_data['scenes'][0]['visual'] = 'edited_during_ticket'
    write_yaml_atomic(board_path, board_data)
    incidents.close_ticket(tmp_path, open_before[0]['id'], commit='abc1234')
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    runner._run_topic(tmp_path, deps, entry, runner.RunReport(), once=True)
    assert produce_calls == 2


@pytest.mark.parametrize('legacy_release', [False, True])
def test_closed_ticket_dispatches_same_production_hold_once(tmp_path, legacy_release):
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import incidents, production_retry, runner
    from tests.helpers import create_v2_project_fixture

    state = WorkflowState.MEDICALLY_APPROVED
    project = create_v2_project_fixture(tmp_path / 'projects')
    error = incidents.validation_error("produce", "visual_review.render_packet",
        incidents.Target(file="storyboard/storyboard.yaml"),
        'Visual review exhausted: topic-specific SVG overview is required')
    production_retry.record_failure(tmp_path, project, state, error)
    held = production_retry.production_incident(tmp_path, project.name)
    ticket = incidents.open_ticket(tmp_path, project.name, held, cause=str(error))
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is False
    incidents.close_ticket(tmp_path, ticket.stem, commit='760d42e')
    if legacy_release:
        assert incidents.decide(tmp_path, project.name, held).action == 'run'

    calls = []

    def fail_again(project_dir):
        calls.append(project_dir)
        raise error

    deps = runner.RunDeps(create_project=lambda *_: project, read_state=lambda _: state,
                          reject_note=lambda _: None, changed_code_paths=lambda _: [],
                          python_steps={'produce': fail_again})
    entry = QueueEntry(slug=project.name, title='Fixture', question='Q?', added='2026-12-02')
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    assert runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())[2] is error
    status = production_retry.retry_status(tmp_path, project, state)
    assert status['attempts'] == 2
    assert status['allowed'] is False
    assert runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())[2] is None
    assert calls == [project]


def test_closed_production_ticket_survives_pause_before_gpu_dispatch(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows import (
        decision,
        holds,
        incidents,
        production_retry,
        runner,
    )
    from tests.helpers import create_v2_project_fixture

    slug = 'muoi-va-huyet-ap-v2'
    entry = QueueEntry(slug=slug, title='Fixture', question='Q?', added='2026-12-05')
    add_to_queue(tmp_path, entry)
    state = WorkflowState.MEDICALLY_APPROVED
    project = create_v2_project_fixture(tmp_path / 'projects')
    manifest = project / 'project.yaml'
    write_yaml_atomic(manifest, {**read_yaml(manifest), 'state': state.value})
    failure = incidents.RuntimeIncidentError(incidents.Incident(
        '001', 'produce', 'remotion.render_failed', incidents.Target(), '', 'code_defect', 'Fixture',
    ))
    production_retry.record_failure(tmp_path, project, state, failure)
    incident = production_retry.production_incident(tmp_path, slug)
    ticket = incidents.open_ticket(tmp_path, slug, incident, cause=str(failure)).stem
    incidents.close_ticket(tmp_path, ticket, commit='760d42e')

    pause = holds.path_for(tmp_path, slug).with_name(runner.PAUSED_FILE)
    calls = []
    deps = runner.RunDeps(create_project=lambda *_: project, read_state=lambda _: state,
                          reject_note=lambda _: None, python_steps={'produce': calls.append},
                          changed_code_paths=lambda _: [])
    with monkeypatch.context() as waiting:
        @contextmanager
        def pause_while_waiting(_, *, wait):
            assert not wait
            pause.write_text('reason: Fixture\n', encoding='utf-8')
            yield True

        waiting.setattr(runner, 'gpu_mutex', pause_while_waiting)
        runner.run_queue(tmp_path, deps, once=True)

    assert not calls
    journal = holds.read(holds.path_for(tmp_path, slug), 'journal')
    releases = next(row['releases'] for row in journal['incidents'] if row['key'] == incident.key())
    assert len(releases) == 1 and 'used_at' not in releases[0]
    assert decision.next_action(tmp_path, slug).owner == 'doctor'
    pause.unlink()
    runner.run_queue(tmp_path, deps, once=True)
    assert calls == [project]
    assert incidents.read_ticket(tmp_path, ticket)['status'] == 'fixed'
    assert not incidents.production_ticket_retry_pending(tmp_path, slug, incident.key())


def _setup_station12_revise_project(tmp_path: Path):
    """Create a medically approved production project held at Station 12 with a fixable S02 round."""
    import json
    import time
    from datetime import UTC, date, datetime

    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows import product_review as pr
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture, write_critic_review_fixture

    add_to_queue(
        tmp_path,
        QueueEntry(slug='muoi-va-huyet-ap-v2', title='Fixture', question='Q?', added=date(2026, 11, 20)),
    )
    project = create_v2_project_fixture(
        tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW
    )
    rev = project / 'revisions/001'
    write_critic_review_fixture(project)
    approve_gate(
        project, GateKind.MEDICAL, reviewer='BS An', now=datetime(2026, 11, 20, tzinfo=UTC)
    )

    video_src = tmp_path / 'video/src/scenes/OutroScene.tsx'
    video_src.parent.mkdir(parents=True, exist_ok=True)
    video_src.write_text('export const OutroScene = () => null;\n', encoding='utf-8')

    (rev / 'renders').mkdir(parents=True, exist_ok=True)
    pron_sha = pr.current_pronunciation_sha256(rev) or 'pron-sha'
    (rev / pr.RENDER_MANIFEST).write_text(
        json.dumps({'version': 1, 'input_hash': '1' * 64, 'pronunciation_sha256': pron_sha}),
        encoding='utf-8',
    )
    (rev / 'renders/video.mp4').write_bytes(b'rendered-mp4-v1')
    pr.hold(rev, '1' * 64)

    write_yaml_atomic(
        rev / pr.REPORT,
        {
            'scores': {**dict.fromkeys(pr.CRITERIA, 8), 'nhip_dung': 5},
            'summary': 'S02 cần chỉnh nhịp.',
            'issues': [{
                'at': 'S02',
                'criterion': 'nhip_dung',
                'problem': 'Nhịp chậm.',
                'fix': 'Chỉnh motion S02.',
                'fixable': True,
            }],
        },
    )
    pr.record_review(project, pr.render_hash(project))

    # Set source timestamps older than the render so render_is_stale is cleanly False.
    t_source_ns = time.time_ns() - 600_000_000_000
    t_render_ns = time.time_ns() - 60_000_000_000
    for p in [*rev.rglob('*.yaml'), project / 'project.yaml', video_src]:
        if p.is_file():
            os.utime(p, ns=(t_source_ns, t_source_ns))
    for p in (rev / 'renders/video.mp4', rev / pr.RENDER_MANIFEST):
        os.utime(p, ns=(t_render_ns, t_render_ns))

    assert read_yaml(rev / pr.PENDING)['input_hash'] == '1' * 64
    assert pr.render_is_stale(project) is False
    assert pr.pending(project) is True
    return project, rev, video_src


def test_restore_repair_preserves_untouched_files_and_original_timestamps_avoiding_false_stale_rebuild(
    tmp_path: Path, monkeypatch
) -> None:
    """Ticket 02d54af76dcb: rejected edits restore original mtimes and never rewrite untouched files."""
    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import incidents, runner
    from healthvideo.workflows import product_review as pr

    project, rev, video_src = _setup_station12_revise_project(tmp_path)
    sb_path = rev / 'storyboard/storyboard.yaml'
    script_path = rev / 'script/script.yaml'
    assets_path = rev / 'assets/asset-manifest.yaml'
    pending_path = rev / pr.PENDING

    orig_sb_bytes = sb_path.read_bytes()
    orig_sb_mtime_ns = sb_path.stat().st_mtime_ns
    orig_script_mtime_ns = script_path.stat().st_mtime_ns
    orig_assets_mtime_ns = assets_path.stat().st_mtime_ns
    orig_video_src_mtime_ns = video_src.stat().st_mtime_ns
    orig_pending_mtime_ns = pending_path.stat().st_mtime_ns

    written_during_restore: list[Path] = []
    real_write_bytes = Path.write_bytes
    in_agent = {'active': False}

    def tracked_write_bytes(self: Path, data: bytes) -> int:
        if not in_agent['active']:
            written_during_restore.append(self.resolve())
        return real_write_bytes(self, data)

    monkeypatch.setattr(Path, 'write_bytes', tracked_write_bytes)

    calls = 0

    def bad_editor(agents, prompt, *, cwd, log_dir, step, role, **_):
        nonlocal calls
        del cwd
        assert step == 'revise_product'
        assert role == 'fixer'
        calls += 1
        assert ('Repair scope violation: unchanged script lines/metadata must remain exact'
                in prompt) == (calls == 2)
        assert not incidents.open_tickets(tmp_path)
        log_dir.mkdir(parents=True, exist_ok=True)
        in_agent['active'] = True
        try:
            # Edit locked S01 narration inside storyboard (rejected by check_repair),
            # leaving script.yaml, asset-manifest.yaml, and OutroScene.tsx untouched.
            sb = read_yaml(sb_path)
            sb['scenes'][0]['narration'] = f'Invalid locked edit attempt {calls}'
            write_yaml_atomic(sb_path, sb)
        finally:
            in_agent['active'] = False
        return AgentResult(agents[0].cli, True, False, log_dir / f'revise-{calls}.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: pytest.fail('produce must not run after rejected revise_product')},
        changed_code_paths=lambda _: [],
        invoke=bad_editor,
        visual_review_pending=lambda _: False,
    )

    report = runner.run_queue(tmp_path, deps, once=True)
    assert calls == 2
    assert report.blocked == [project.name]
    assert 'Repair scope violation' in (tmp_path / 'topics/logs' / project.name / 'blocked.txt').read_text(
        encoding='utf-8',
    )

    # Untouched files were NOT rewritten and kept their exact original timestamps.
    for untouched, expected_mtime in (
        (script_path, orig_script_mtime_ns),
        (assets_path, orig_assets_mtime_ns),
        (video_src, orig_video_src_mtime_ns),
        (pending_path, orig_pending_mtime_ns),
    ):
        assert untouched.resolve() not in written_during_restore
        assert untouched.stat().st_mtime_ns == expected_mtime

    # Rejected storyboard edit was restored with original bytes AND original mtime.
    assert sb_path.read_bytes() == orig_sb_bytes
    assert sb_path.stat().st_mtime_ns == orig_sb_mtime_ns

    # No false stale rebuild was triggered.
    assert pr.render_is_stale(project) is False
    assert pr.pending(project) is True
    assert pending_path.is_file()
    assert not (rev / pr.REBUILD_MARKER).exists()

    # Running reconcile_doctor_question on a free step boundary still keeps pending intact.
    pr.reconcile_doctor_question(tmp_path, project)
    assert pending_path.is_file()
    assert not (rev / pr.REBUILD_MARKER).exists()


@pytest.mark.usefixtures("fake_factory_wake")
def test_revise_product_checkpoint_defers_cooperating_writers_across_invoke_and_correction(
    tmp_path: Path, monkeypatch
) -> None:
    """Ticket 02d54af76dcb: dashboard answer & reconcile cannot mutate pending during revise_product."""
    import subprocess
    import sys
    import threading
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import chat, doctor_questions, runner
    from healthvideo.workflows import product_review as pr

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    sb_path = rev / 'storyboard/storyboard.yaml'
    pending_path = rev / pr.PENDING
    rebuild_path = rev / pr.REBUILD_MARKER

    # Seed an open Station 12 stuck_issue question before revise_product runs.
    q = legacy_doctor_question(
        tmp_path,
        project.name,
        station='12',
        kind='stuck_issue',
        question='Trạm 12 cần hướng xử lý.',
        context=[{'code': 'PR-1', 'location': 'S02', 'summary': 'Nhịp chậm.'}],
        options=[
            {'id': 'fix_visuals', 'label': 'Sửa hình', 'detail': 'Sửa hình S02.'},
            {'id': 'split_long_scenes', 'label': 'Tách cảnh', 'detail': 'Tách cảnh dài.'},
        ],
        now=datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC),
    )
    monkeypatch.setattr(chat, 'start', lambda root, msg_id: None)

    calls = 0
    thread_errors: list[BaseException] = []
    dashboard_response: dict = {}

    def overlapping_invoke(agents, prompt, *, cwd, log_dir, step, **_):
        nonlocal calls
        del cwd, prompt
        assert step == 'revise_product'
        calls += 1
        log_dir.mkdir(parents=True, exist_ok=True)

        # Write a rejected edit so storyboard.yaml mtime > render mtime mid-invoke!
        sb = read_yaml(sb_path)
        sb['scenes'][0]['narration'] = f'Rejected edit {calls}'
        write_yaml_atomic(sb_path, sb)
        assert pr.render_is_stale(project) is True

        if calls == 1:
            # First invoke: overlapping dashboard answer (from another thread) + reconcile.
            def run_dashboard_answer() -> None:
                try:
                    answer = doctor_questions.answer(tmp_path, project.name, q['id'], 'fix_visuals')
                    pr.apply_doctor_answer(project, answer)
                    dashboard_response['res'] = {'answered': answer}
                except BaseException as exc:  # noqa: BLE001
                    thread_errors.append(exc)

            worker = threading.Thread(target=run_dashboard_answer)
            worker.start()
            worker.join(timeout=5)
            assert not worker.is_alive(), 'dashboard answer deadlocked on revise_product lock'
            assert not thread_errors, thread_errors
            pr.reconcile_doctor_question(tmp_path, project)
            assert pending_path.is_file()
            assert not rebuild_path.exists()
        else:
            # Correction invoke: checkpoint lock must STILL block reconcile & cross-process writers!
            pr.reconcile_doctor_question(tmp_path, project)
            pr.reset_cycle_for_rebuild(project, reason='should-defer-during-correction')
            child_code = (
                'import pathlib; '
                'from healthvideo.workflows import product_review as pr; '
                f'pr.reset_cycle_for_rebuild(pathlib.Path({str(project)!r}), reason="cross-proc")'
            )
            child_env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[2] / 'src')}
            proc = subprocess.run(
                [sys.executable, '-c', child_code],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
                env=child_env,
            )
            assert proc.returncode == 0
            assert pending_path.is_file()
            assert not rebuild_path.exists()

        return AgentResult(agents[0].cli, True, False, log_dir / f'revise-{calls}.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: pytest.fail('produce must not run inside rejected revise_product')},
        changed_code_paths=lambda _: [],
        invoke=overlapping_invoke,
        visual_review_pending=lambda _: False,
    )
    entry = runner.load_queue(tmp_path)[0]
    outcome, _, _, _ = runner._run_agent_invocation(
        tmp_path,
        deps,
        entry,
        project,
        runner.RunReport(),
        step='revise_product',
        brief_context='ctx',
        log_dir=tmp_path / 'topics/logs' / project.name,
        defer_validation_record=True,
    )
    assert outcome == 'blocked'
    assert calls == 2

    # Authored answer was durably stored by dashboard, while pending stayed intact during checkpoint.
    assert dashboard_response['res']['answered']['status'] == 'answered'
    assert doctor_questions.open_question(tmp_path, project.name) is None
    assert any(
        item.get('id') == q['id'] and item.get('status') == 'answered'
        for item in doctor_questions.history(tmp_path, project.name)
    )
    assert pending_path.is_file()
    assert not rebuild_path.exists()
    assert pr.render_is_stale(project) is False

    # On a free step boundary, reconcile_doctor_question applies the stored answer cleanly.
    pr.reconcile_doctor_question(tmp_path, project)
    assert not pending_path.exists()
    assert rebuild_path.is_file()
    assert pr.rebuild_requested(rev) is True
    assert pr.next_product_action(project, root=tmp_path) == 'produce'


def test_revise_product_preserves_detection_when_agent_mutates_protected_files(tmp_path: Path) -> None:
    """Agent deleting pending.yaml / creating rebuild-requested.yaml must still be rejected & restored."""
    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import product_review as pr
    from healthvideo.workflows import runner

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    pending_path = rev / pr.PENDING
    rebuild_path = rev / pr.REBUILD_MARKER
    rogue_path = rev / 'storyboard/rogue.yaml'
    orig_pending_bytes = pending_path.read_bytes()
    orig_pending_mtime_ns = pending_path.stat().st_mtime_ns

    calls = 0

    def rogue_agent(agents, prompt, *, cwd, log_dir, step, **_):
        nonlocal calls
        del cwd, prompt, step
        calls += 1
        log_dir.mkdir(parents=True, exist_ok=True)
        pending_path.unlink()
        write_yaml_atomic(rebuild_path, {'version': 1, 'reason': 'agent-tamper'})
        write_yaml_atomic(rogue_path, {'bad': True})
        return AgentResult(agents[0].cli, True, False, log_dir / f'rogue-{calls}.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: pytest.fail('produce must not run after scope violation')},
        changed_code_paths=lambda _: [],
        invoke=rogue_agent,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert calls == 2
    assert report.blocked == [project.name]
    rejection = (tmp_path / 'topics/logs' / project.name / 'repair-scope-rejection.txt').read_text(
        encoding='utf-8'
    )
    assert 'file creation/deletion' in rejection
    assert pending_path.read_bytes() == orig_pending_bytes
    assert pending_path.stat().st_mtime_ns == orig_pending_mtime_ns
    assert not rebuild_path.exists()
    assert not rogue_path.exists()
    assert pr.render_is_stale(project) is False


@pytest.mark.parametrize('outside_scope', [False, True])
def test_revise_product_restores_crlf_before_checking_scope(tmp_path, outside_scope):
    from healthvideo.agents import AgentResult
    from healthvideo.workflows import runner

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    board = rev / 'storyboard/storyboard.yaml'
    original = board.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
    source_stat = board.stat()
    board.write_bytes(original)
    os.utime(board, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
    allowed = original.replace(b'\r\n', b'\n')
    start = allowed.index(b'id: S02')
    offset = allowed.index(b'motion:', start)
    end = allowed.index(b'\n', offset)
    allowed = allowed[:offset] + b'motion: Updated S02 motion' + allowed[end:]
    produced = []

    def invoke(slots, prompt, *, log_dir, step, **_):
        assert step == 'revise_product'
        edited = allowed
        if outside_scope:
            edited = edited.replace(b'id: S01', b'id: S99', 1)
        board.write_bytes(edited)
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': produced.append},
        changed_code_paths=lambda _: [],
        invoke=invoke,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    if outside_scope:
        assert report.blocked == [project.name]
        assert produced == []
        assert board.read_bytes() == original
        rejection = tmp_path / 'topics/logs' / project.name / 'repair-scope-rejection.txt'
        assert 'out-of-scope node S01 removed' in rejection.read_text(encoding='utf-8')
    else:
        assert report.blocked == []
        assert produced == [project]
        assert board.read_bytes() == allowed.replace(b'\n', b'\r\n')


def test_revise_product_valid_correction_succeeds_under_overlapping_reconcile(tmp_path: Path) -> None:
    """Overlapping reconcile_doctor_question during rejected first invoke + valid correction cannot break check_repair."""
    import json

    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import product_review as pr
    from healthvideo.workflows import runner

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    sb_path = rev / 'storyboard/storyboard.yaml'
    pending_path = rev / pr.PENDING
    rebuild_path = rev / pr.REBUILD_MARKER
    produced: list[bool] = []
    calls = 0

    def fake_produce(proj: Path) -> None:
        produced.append(True)
        r = proj / 'revisions/001'
        pron_sha = pr.current_pronunciation_sha256(r) or 'pron-sha'
        (r / pr.RENDER_MANIFEST).write_text(
            json.dumps({'version': 2, 'input_hash': '2' * 64, 'pronunciation_sha256': pron_sha}),
            encoding='utf-8',
        )
        (r / 'renders/video.mp4').write_bytes(b'rendered-mp4-v2')
        pr.hold(r, '2' * 64)

    def invoke_with_correction(agents, prompt, *, cwd, log_dir, step, **_):
        nonlocal calls
        del cwd, prompt
        assert step == 'revise_product'
        calls += 1
        log_dir.mkdir(parents=True, exist_ok=True)
        sb = read_yaml(sb_path)
        if calls == 1:
            # First invoke: illegal edit makes render_is_stale transiently True; overlapping reconcile defers.
            sb['scenes'][0]['narration'] = 'Illegal S01 narration edit'
            write_yaml_atomic(sb_path, sb)
            pr.reconcile_doctor_question(tmp_path, project)
            assert pending_path.is_file()
            assert not rebuild_path.exists()
        else:
            # Correction invoke: valid S02 edit + overlapping reconcile still defers -> check_repair passes.
            sb['scenes'][1]['anatomy']['motion'] = 'Updated valid S02 motion'
            write_yaml_atomic(sb_path, sb)
            pr.reconcile_doctor_question(tmp_path, project)
            assert pending_path.is_file()
            assert not rebuild_path.exists()
        return AgentResult(agents[0].cli, True, False, log_dir / f'corr-{calls}.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': fake_produce},
        changed_code_paths=lambda _: [],
        invoke=invoke_with_correction,
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert calls == 2
    assert report.blocked == []
    assert produced == [True]
    assert (rev / pr.MEDICAL_HASH_SYNC_LOG).is_file()


@pytest.mark.parametrize('unavailable', [False, True])
def test_doctor_review_retry_waits_for_provider_without_consuming_decision(
    critic_job, monkeypatch, unavailable, fake_coordinator,
):
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from healthvideo.agents import AgentResult, AllAgentsExhausted
    from healthvideo.storage.files import write_text_atomic
    from healthvideo.workflows import (
        factory,
        incidents,
        repair_service,
        review_budget,
    )

    project, revision, _, _, _, run = critic_job
    root, slug = project.parent.parent, project.name
    logs = root / 'topics/logs' / slug
    detail = 'bước visual_review lỗi: ReviewBudgetExhausted: Review budget exhausted: visual; 3/3'
    write_text_atomic(logs / 'blocked.txt', detail)
    layout = repair_service.resolve_project_layout(project)
    failure = replace(repair_service._blocked_incident(root, slug, layout, detail), klass='doctor_decision')
    question = legacy_doctor_question(
        root, slug, station='repair', kind='escalation', question='Chấm lại bộ ảnh?',
        options=[{'id': 'retry', 'label': 'Chấm lại', 'action': 'retry_cycle', 'direction': 'Chấm bộ ảnh.'},
                 {'id': 'pause_project', 'label': 'Tạm dừng'}],
        incident=failure,
    )
    monkeypatch.setattr(factory, 'wake_background', lambda *_: None)
    from healthvideo.workflows import doctor_questions

    doctor_questions.answer(root, slug, question['id'], 'retry')
    repair_service._recover_doctor_answer(root, slug, layout, logs, detail=detail, failure=failure)
    deadline = datetime.now(UTC) + timedelta(hours=1)

    def invoke(slots, prompt, **kwargs):
        if not unavailable:
            raise AllAgentsExhausted(deadline)
        log = logs / 'unavailable.log'
        write_text_atomic(log, 'provider receipt')
        return AgentResult('fixture', False, False, log, failure_kind='model_unavailable')

    outcome, *_ = run('visual_review', invoke=invoke)
    assert outcome == 'waiting_model'
    assert hold_fixture_exists(logs / 'waiting-model-step.yaml')
    assert not (logs / 'blocked.txt').is_file()
    assert incidents.attempts_for(root, slug, failure.key()) == []
    budget = review_budget.review_budget_status(revision, 'visual')
    assert (budget['used'], budget['limit']) == (0, 3)
    outcome, *_ = run('visual_review')
    assert outcome == 'ok'
    assert [row['outcome'] for row in incidents.attempts_for(root, slug, failure.key())] == [
        f'doctor:{question["id"]}',
    ]


def test_storyboard_repair_prompt_is_loaded_from_template(tmp_path, monkeypatch):
    from healthvideo.workflows import runner

    role = runner.load_company().roles['storyboard_director']
    (tmp_path / 'revise_product_storyboard.md').write_text('Brief for {title} in {project}', encoding='utf-8')
    monkeypatch.setattr(runner, 'PROMPTS_DIR', tmp_path)
    prompt = runner.render_prompt('revise_product', role=role, project='demo', title='A title')
    assert prompt.startswith('Brief for A title in demo')

def test_changed_storyboard_supersedes_old_review_across_worker_runs(tmp_path):
    import json

    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import incidents, runner
    from healthvideo.workflows import product_review as pr

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    logs = tmp_path / 'topics/logs' / project.name
    log = read_yaml(rev / pr.LOG)
    log['rounds'][-1]['issues'][0]['fixable'] = False
    write_yaml_atomic(rev / pr.LOG, log)
    write_yaml_atomic(logs / 'leader-guidance.yaml', {
        'revision': '001', 'step': 'revise_product', 'role': 'storyboard_director',
        'brief': 'Sửa nhịp S02 trong storyboard/storyboard.yaml.',
    })
    calls = []

    def invoke(agents, prompt, *, log_dir, step, role, **_):
        calls.append((step, role))
        assert step == 'revise_product'
        board = rev / 'storyboard/storyboard.yaml'
        data = read_yaml(board)
        data['scenes'][1]['anatomy']['motion'] = 'Updated S02 motion'
        write_yaml_atomic(board, data)
        return AgentResult(agents[0].cli, True, False, log_dir / 'revise.log')

    def produce(_):
        # Production can yield while preparing visual candidates, leaving the old render intact.
        calls.append(('produce', None))
        (rev / 'renders/scene-timing.json').write_text('{}', encoding='utf-8')
        if calls.count(('produce', None)) == 2:
            (rev / pr.RENDER_MANIFEST).write_text(json.dumps({'input_hash': '2' * 64}), encoding='utf-8')
            (rev / 'renders/video.mp4').write_bytes(b'rendered-mp4-v2')
            pr.hold(rev, '2' * 64)

    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None, python_steps={'produce': produce}, changed_code_paths=lambda _: [],
        invoke=invoke, visual_review_pending=lambda _: False,
    )
    first = runner.run_queue(tmp_path, deps, once=True)
    assert not first.blocked
    assert (rev / pr.REBUILD_MARKER).exists()
    assert read_yaml(rev / pr.LOG) == log
    second = runner.run_queue(tmp_path, deps, once=True)
    assert not second.blocked
    assert calls == [('revise_product', 'fixer'), ('produce', None), ('produce', None)]
    assert not (logs / 'leader-guidance.yaml').exists()
    assert not incidents.open_tickets(tmp_path)
    assert pr.next_product_action(project) == 'product_review'


def test_unchanged_storyboard_still_routes_open_issue_to_owner(tmp_path):
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import product_review as pr
    from healthvideo.workflows import runner

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    log = read_yaml(rev / pr.LOG)
    log['rounds'][-1]['issues'][0]['fixable'] = False
    write_yaml_atomic(rev / pr.LOG, log)
    pr.mark_fix_attempted(project)
    deps = runner.RunDeps(
        create_project=lambda *_: project, read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None, python_steps={}, changed_code_paths=lambda _: [],
        invoke=lambda *_, **__: pytest.fail('the editor cannot repair the unfixable issue'),
        visual_review_pending=lambda _: False,
    )
    report = runner.run_queue(tmp_path, deps, once=True)
    assert report.blocked == [project.name]
    assert '-> storyboard_director' in (tmp_path / 'topics/logs' / project.name / 'blocked.txt').read_text(
        encoding='utf-8',
    )
    assert not (rev / pr.REBUILD_MARKER).exists()

def test_style_a_storyboard_director_prompt_lists_chapter_opening_poses(tmp_path, monkeypatch):
    from healthvideo.domain.storyboard import MascotPose
    from healthvideo.storage.queue import load_queue
    from healthvideo.workflows import runner

    project, _, _ = _setup_station12_revise_project(tmp_path)
    entry = load_queue(tmp_path)[0]
    monkeypatch.setattr(runner, 'style_a_active', lambda _: True)
    deps = runner.RunDeps(create_project=lambda *_: project, read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
                          reject_note=lambda _: None, python_steps={}, changed_code_paths=lambda _: [])
    role = deps.company.roles['storyboard_director']
    prompt = runner._build_step_prompt(tmp_path, deps, entry, project, 'revise_product', role=role)
    assert 'cảnh mở chương' in prompt
    assert ', '.join(pose.value for pose in MascotPose) in prompt
@pytest.mark.parametrize('edit', ['no_edit', 'text_only', 'one_visual', 'both_visuals'])
def test_existing_asset_repair_opens_ticket_only_for_unreplaced_scenes(tmp_path, edit):
    from healthvideo.agents import AgentResult
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import doctor_questions, repair_service, runner
    from tests.workflows.test_repair_service import _answered_existing_asset_repair

    project, rev, _ = _setup_station12_revise_project(tmp_path)
    guide = _answered_existing_asset_repair(tmp_path, project)
    logs = tmp_path / 'topics/logs' / project.name
    write_yaml_atomic(logs / 'leader-guidance.yaml', guide)
    board_path = rev / 'storyboard/storyboard.yaml'
    before = board_path.read_bytes()
    calls = []

    def invoke(slots, prompt, *, step, log_dir, **kwargs):
        calls.append(step)
        if edit == 'no_edit':
            return AgentResult(slots[0].cli, True, False, log_dir / 'fix.log')
        data = read_yaml(board_path)
        scene = next(row for row in data['scenes'] if row['id'] == 'S02')
        if edit in {'one_visual', 'both_visuals'}:
            scene['visual'] = 'anatomy_animation'
            if edit == 'both_visuals':
                next(row for row in data['scenes'] if row['id'] == 'S03')['visual'] = 'anatomy_animation'
        else:
            scene['on_screen_text'] = 'Chỉnh chữ minh họa.'
        write_yaml_atomic(board_path, data)
        return AgentResult(slots[0].cli, True, False, log_dir / 'fix.log')

    def stop_after_produce(_):
        calls.append('produce')
        raise RuntimeError('Synthetic stop after dispatch')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        changed_code_paths=lambda _: [],
        python_steps={'produce': stop_after_produce},
        invoke=invoke,
        visual_review_pending=lambda _: False,
    )
    runner.run_queue(tmp_path, deps, once=True)
    assert doctor_questions.open_question(tmp_path, project.name) is None
    # PYH-006 2026-12-12: one replaced scene is enough; the rebuilt video's visual review
    # judges the scene left alone (it may have been misattributed) instead of a dev ticket.
    if edit in {'one_visual', 'both_visuals'}:
        assert calls == ['revise_product', 'produce']
        return
    assert calls == ['revise_product']
    ticket, = repair_service.incidents.open_tickets(tmp_path)
    assert ticket['klass'] == 'content_quality'
    assert 'S02' in ticket['cause'] and 'S03' in ticket['cause']
    assert repair_service.repair_once(tmp_path, project.name, invoke=invoke) in {'idle', 'needs_attention'}
    assert calls == ['revise_product']
    if edit in {'no_edit', 'text_only'}:
        assert board_path.read_bytes() == before


@pytest.mark.parametrize('failure_mode', ['invalid', 'paused'])
def test_product_review_preserves_prior_report_until_valid_replacement(tmp_path, monkeypatch, failure_mode):
    from healthvideo.agents import AgentResult
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import product_review, runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    revision = project / 'revisions/001'
    (revision / product_review.LOG).unlink(missing_ok=True)
    (revision / 'renders').mkdir(exist_ok=True)
    (revision / 'renders/render-manifest.json').write_text('{}', encoding='utf-8')
    report_path = revision / product_review.REPORT
    write_yaml_atomic(report_path, {
        'scores': dict.fromkeys(product_review.CRITERIA, 8),
        'summary': 'Prior valid product review.',
        'issues': [],
    })
    prior_bytes = report_path.read_bytes()
    monkeypatch.setattr(runner, 'next_step', lambda _: 'product_review')
    pause_file = tmp_path / 'topics/logs' / project.name / runner.PAUSED_FILE
    attempts = []

    def invoke(slots, prompt, *, log_dir, step, **_):
        attempts.append(step)
        if failure_mode == 'paused':
            write_yaml_atomic(report_path, {'summary': 'Interrupted partial report'})
            write_yaml_atomic(pause_file, {'reason': 'Doctor paused'})
        else:
            write_yaml_atomic(report_path, {
                'scores': {**dict.fromkeys(product_review.CRITERIA, 8), 'nhip_dung': 6},
                'summary': 'Missing issue details.',
                'issues': [],
            })
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    deps = runner.RunDeps(
        create_project=lambda *_: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        invoke=invoke,
        changed_code_paths=lambda _: [],
        storyboard_ready=lambda _: True,
        voice_prep_ready=lambda _: True,
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        product_review_pending=lambda _: True,
    )
    entry = QueueEntry(slug=project.name, title='Fixture', question='Q?', added='2026-12-06')
    first = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, first, once=True)

    assert report_path.read_bytes() == prior_bytes
    assert not (revision / product_review.LOG).exists()
    if failure_mode == 'paused':
        assert first.blocked == []
        pause_file.unlink(missing_ok=True)
    else:
        assert first.blocked == [project.name]
        # Valid replacement succeeds on a new render and consumes the canonical report.
        (revision / 'renders/render-manifest.json').write_text('{"render": 2}', encoding='utf-8')
        from healthvideo.workflows import holds

        holds.clear_block(tmp_path, project.name)
        valid_deps = runner.RunDeps(
            create_project=deps.create_project,
            read_state=deps.read_state,
            reject_note=deps.reject_note,
            python_steps={},
            invoke=lambda slots, prompt, *, log_dir, step, **_: (
                write_yaml_atomic(report_path, {
                    'scores': dict.fromkeys(product_review.CRITERIA, 8),
                    'summary': 'Replacement valid review.',
                    'issues': [],
                }),
                AgentResult(slots[0].cli, True, False, log_dir / 'agent.log'),
            )[1],
            changed_code_paths=lambda _: [],
            storyboard_ready=lambda _: True,
            voice_prep_ready=lambda _: True,
            posts_ready=lambda _: True,
            shorts_plan_ready=lambda _: True,
            product_review_pending=lambda _: True,
        )
        second = runner.RunReport()
        runner._run_topic(tmp_path, valid_deps, entry, second, once=True)
        assert second.blocked == []
        assert not report_path.exists()
        assert read_yaml(revision / product_review.LOG)['rounds'][-1]['summary'] == 'Replacement valid review.'
