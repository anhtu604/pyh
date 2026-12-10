"""3D.56: factory roles call the official agy/codex CLIs directly instead of OmniRoute."""

import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from healthvideo import agents, omniroute
from healthvideo.agents import (
    ACCOUNT_BLOCK_FILE,
    AgentAccountBlocked,
    QuotaBook,
    account_block,
    argv_for,
    clear_account_block,
    invoke_with_failover,
)
from healthvideo.company import COMPANY_PATH, REPO_ROOT, ModelSlot, load_company
from healthvideo.workflows import doctor_questions, holds, incidents, production_retry

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=timezone(timedelta(hours=7)))
NEON = ModelSlot(cli='agy', model='gemini-4-neon-medium')
HYDROGEN = ModelSlot(cli='agy', model='gemini-4-hydrogen-medium')
TERRA = ModelSlot(cli='codex', model='gpt-6.1-terra')
SOL = ModelSlot(cli='codex', model='gpt-6.2-sol')
# Real agy output seen 2026-12 when the 5-hour limit is hit.
AGY_QUOTA = ('AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): 5-hour third-party usage limit '
             'reached. Please try again later."}')
AGY_TOS = ('AGY_ERROR: {"short_error":"PERMISSION_DENIED (code 403): This service has been disabled in this '
           'account for violation of Terms of Service."}')

# company.yaml before 3D.56 (master b710a2e): every chain that routed through OmniRoute.
BEFORE = {
    'tiers.hard': ['codex:gpt-6.2-sol', 'omniroute:codex/gpt-6.2-sol'],
    'tiers.medium': ['agy:gemini-4-neon-medium', 'omniroute:agy/gemini-4-hydrogen-medium',
                     'agy:gemini-4-hydrogen-medium'],
    'tiers.bulk': ['agy:gemini-4-neon-medium', 'omniroute:agy/gemini-4-hydrogen-medium',
                   'agy:gemini-4-hydrogen-medium'],
    'coordinator_senior.models': ['codex:gpt-6.1-terra', 'omniroute:codex/gpt-6.1-terra',
                                  'agy:gemini-4-carbon-medium', 'omniroute:agy/gemini-4-carbon-medium',
                                  'omniroute:codex/gpt-6.2-sol'],
    'medical_expert.models': ['codex:gpt-6.2-sol', 'omniroute:codex/gpt-6.2-sol', 'codex:gpt-6.1-terra',
                              'omniroute:codex/gpt-6.1-terra', 'agy:claude-sonnet-5-5-medium'],
    'writer.rework_models': ['agy:gemini-4-neon-medium', 'omniroute:agy/gemini-4-hydrogen-medium'],
    'writer.models': ['codex:gpt-6.2-sol', 'omniroute:codex/gpt-6.2-sol', 'agy:claude-sonnet-5-5-medium'],
    'script_critic.models': ['agy:gemini-4-carbon-medium', 'codex:gpt-6.1-terra',
                             'omniroute:codex/gpt-6.1-terra'],
    'art_director.models': ['agy:gemini-4-carbon-medium', 'codex:gpt-6.1-terra',
                            'omniroute:codex/gpt-6.1-terra'],
    'fixer.models': ['agy:gemini-4-neon-medium', 'omniroute:agy/gemini-4-neon-medium', 'codex:gpt-6.1-terra',
                     'omniroute:codex/gpt-6.1-terra', 'omniroute:codex/gpt-6.2-sol'],
    'product_critic.models': ['agy:gemini-4-carbon-medium', 'codex:gpt-6.1-terra',
                              'omniroute:codex/gpt-6.1-terra'],
}


def _direct(entry: str) -> str:
    """OmniRoute ``provider/model`` becomes the provider's own CLI with the bare model."""
    cli, _, model = entry.partition(':')
    if cli == 'omniroute':
        provider, _, model = model.partition('/')
        cli = {'cx': 'codex', 'antigravity': 'agy'}.get(provider, provider)
    return f'{cli}:{model}'


def _chains(data: dict) -> dict[str, list[dict]]:
    chains = {f'tiers.{name}': chain for name, chain in data['tiers'].items()}
    for role_id, role in data['roles'].items():
        for key in ('models', 'rework_models'):
            if role.get(key) is not None:
                chains[f'{role_id}.{key}'] = role[key]
    return chains


def _completed(returncode: int = 0, stdout: str = '') -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr='')


@pytest.fixture(autouse=True)
def isolated_executables(monkeypatch):
    monkeypatch.setattr('healthvideo.process.shutil.which', lambda command: None)


def test_company_yaml_has_no_omniroute_role():
    data = yaml.safe_load(COMPANY_PATH.read_text(encoding='utf-8'))
    for name, chain in _chains(data).items():
        assert all(slot['cli'] != 'omniroute' for slot in chain), name
    assert not omniroute.agents_use_router(REPO_ROOT)


def test_migrated_chains_keep_models_and_fallback_order():
    data = yaml.safe_load(COMPANY_PATH.read_text(encoding='utf-8'))
    after = {name: [f"{slot['cli']}:{slot['model']}" for slot in chain] for name, chain in _chains(data).items()}
    for name, before in BEFORE.items():
        # Same models in the same order; an alias that now equals an earlier slot is merged.
        assert after[name] == list(dict.fromkeys(_direct(entry) for entry in before)), name


def test_every_migrated_role_builds_a_direct_cli_command():
    company = load_company()
    chains = [*company.tiers.values()]
    for role in company.roles.values():
        chains.append(company.chain(role.id))
        if role.rework_models is not None:
            chains.append(company.chain(role.id, rework=True))
    seen = set()
    for chain in chains:
        for slot in chain:
            cli, argv = argv_for(slot)
            assert cli.name == slot.cli and argv[0] == slot.cli
            assert not any('omniroute' in token.lower() for token in argv)
            if slot.cli == 'codex':
                assert argv == ['codex', 'exec', '--dangerously-bypass-approvals-and-sandbox',
                                '-m', slot.model, '-']
                assert cli.prompt_via_stdin
            else:
                assert slot.cli == 'agy'
                assert argv[argv.index('--model') + 1] == slot.model
                assert '--dangerously-skip-permissions' in argv and not cli.prompt_via_stdin
            seen.add(slot.model_identity)
    assert {SOL.model_identity, TERRA.model_identity, NEON.model_identity, HYDROGEN.model_identity} <= seen


@pytest.mark.parametrize('slot', [TERRA, NEON])
def test_direct_cli_runs_hidden_without_shell_and_with_timeout(tmp_path, monkeypatch, slot):
    seen = {}

    class FakePopen:
        pid = 0
        returncode = 0

        def __init__(self, argv, **kwargs):
            seen.update(kwargs, argv=argv)

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(agents.subprocess, 'Popen', FakePopen)
    monkeypatch.setattr(agents, 'prepare_subprocess_argv', list)
    result = invoke_with_failover([slot], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs', role='fixer',
                                  slug='chung', step='revise_production', now=lambda: NOW, idle_timeout=60)
    assert result.ok and result.log_path.is_file()
    assert seen['shell'] is False
    assert seen['argv'][0] == slot.cli
    if slot.cli == 'codex':
        assert seen['argv'][:2] == ['codex', 'exec']
    else:
        assert '--log-file' in seen['argv']
        assert seen['argv'][seen['argv'].index('--model') + 1] == slot.model
    if agents.os.name == 'nt':
        assert seen['creationflags'] & subprocess.CREATE_NO_WINDOW


def test_agy_quota_moves_to_the_next_model(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv[argv.index('--model') + 1])
        return _completed(1, AGY_QUOTA) if len(calls) == 1 else _completed(0, 'done')

    result = invoke_with_failover([NEON, HYDROGEN], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs',
                                  role='storyboard_director', slug='chung', step='storyboard_design',
                                  runner=runner, now=lambda: NOW)
    assert result.ok and result.model == HYDROGEN.model
    assert calls == [NEON.model, HYDROGEN.model]
    book = QuotaBook(tmp_path / agents.QUOTA_FILE)
    assert book.resting(NEON, NOW) and not book.resting(HYDROGEN, NOW)
    assert account_block(tmp_path, 'agy') is None


def test_codex_usage_limit_moves_to_the_next_cli(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv[0])
        return _completed(1, "ERROR: You've hit your usage limit. Try again in 3 hours.") if argv[0] == 'codex' \
            else _completed(0, 'ok')

    result = invoke_with_failover([TERRA, NEON], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs',
                                  role='coordinator_senior', slug='chung', step='chat_deep',
                                  runner=runner, now=lambda: NOW)
    assert result.ok and calls == ['codex', 'agy']


def test_tos_lock_stops_the_chain_and_blocks_the_cli(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv[0])
        return _completed(1, AGY_TOS)

    with pytest.raises(AgentAccountBlocked) as caught:
        invoke_with_failover([NEON, HYDROGEN, TERRA], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs',
                             role='scout', slug='chung', step='scout', runner=runner, now=lambda: NOW)
    assert calls == ['agy']  # no other agy model, no switch to the codex account
    assert caught.value.cli == 'agy'
    incident = caught.value.incident
    assert incident.klass == 'doctor_decision'
    assert incident.target.field == incidents.AGENT_ACCOUNT_FIELD
    assert incident.details['requires_doctor'] == 'account'
    block = account_block(tmp_path, 'agy')
    assert block and 'Terms of Service' in block['reason'] and block['role'] == 'scout'
    assert not QuotaBook(tmp_path / agents.QUOTA_FILE).snapshot(NOW)
    rows = [json.loads(line) for line in (tmp_path / 'topics/logs/activity.jsonl').read_text().splitlines()]
    assert rows[-1]['event'] == 'account_blocked'

    # Later turns never call the locked CLI and never skip past it to another account.
    with pytest.raises(AgentAccountBlocked):
        invoke_with_failover([NEON, TERRA], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs',
                             role='fixer', slug='chung', step='revise_product', runner=runner, now=lambda: NOW)
    assert calls == ['agy']
    # A chain that reaches the locked CLI after an unrelated codex failure stops there too.

    def codex_transient(argv, **kwargs):
        calls.append(argv[0])
        return _completed(1, '')

    with pytest.raises(AgentAccountBlocked):
        invoke_with_failover([TERRA, NEON], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs',
                             role='fixer', slug='chung', step='revise_product', runner=codex_transient,
                             now=lambda: NOW)
    assert calls == ['agy', 'codex']


def test_codex_tos_lock_stops_chain_without_switching_to_agy(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv[0])
        return _completed(1, 'ERROR: unexpected status 403 Forbidden: account suspended for violation of Terms of Service.')

    with pytest.raises(AgentAccountBlocked) as caught:
        invoke_with_failover([SOL, TERRA, NEON], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs',
                             role='medical_expert', slug='chung', step='research', runner=runner, now=lambda: NOW)
    assert calls == ['codex']
    assert caught.value.cli == 'codex'
    assert account_block(tmp_path, 'codex') is not None
    assert account_block(tmp_path, 'agy') is None


def test_tos_lock_opens_a_doctor_question_and_the_answer_lifts_the_block(tmp_path):
    slug = 'men-gan'
    project_dir = tmp_path / 'projects' / slug
    project_dir.mkdir(parents=True)
    (project_dir / 'project.yaml').write_text('active_revision: "001"\n', encoding='utf-8')
    with pytest.raises(AgentAccountBlocked) as caught:
        invoke_with_failover([NEON], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs', role='storyboard_director',
                             slug=slug, step='storyboard_design',
                             runner=lambda argv, **kwargs: _completed(1, AGY_TOS), now=lambda: NOW)
    incident = caught.value.incident
    # Simulate the runner persisting the failure hold and block for the stopped step.
    production_retry.record_agent_failure(
        tmp_path, project_dir, 'storyboard_design', 'fp-1', 'validation', caught.value, failure=incident,
    )
    holds.write_block(holds.path_for(tmp_path, slug), {
        'reason': str(caught.value),
        'incident': {
            'revision': incident.revision, 'station': incident.station, 'code': incident.code,
            'target': {'file': None, 'scene': None, 'shot': None, 'clip': None, 'field': incident.target.field},
            'input_hash': incident.input_hash, 'klass': incident.klass, 'message': incident.message,
            'evidence': list(incident.evidence), 'details': incident.details,
        },
    })
    question = doctor_questions.open_question(tmp_path, slug)
    assert question and question['incident_key'] == incident.key()
    assert [option['id'] for option in question['options']] == ['agent_account_restored', 'agent_account_changed']
    assert incidents.preview_decision(tmp_path, slug, incident).action == 'ask_doctor'
    assert incidents.open_tickets(tmp_path) == []
    assert not production_retry.agent_retry_status(tmp_path, project_dir, 'storyboard_design', 'fp-1')['allowed']

    doctor_questions.answer(tmp_path, slug, question['id'], 'agent_account_restored')
    # Answering immediately clears the CLI lock, the agent retry hold, and the project block.
    assert account_block(tmp_path, 'agy') is None
    assert production_retry.agent_retry_status(tmp_path, project_dir, 'storyboard_design', 'fp-1')['allowed']
    assert holds.block(tmp_path, slug) is None
    assert incidents.preview_decision(tmp_path, slug, incident).action == 'run'


def test_a_newer_block_survives_an_older_answer(tmp_path):
    agents.record_account_block(tmp_path, 'agy', reason='403', at=NOW)
    assert not clear_account_block(tmp_path, 'agy', answered_at=NOW - timedelta(minutes=1))
    assert (tmp_path / ACCOUNT_BLOCK_FILE).is_file() and account_block(tmp_path, 'agy')
    assert clear_account_block(tmp_path, 'agy', answered_at=NOW + timedelta(minutes=1))
    assert account_block(tmp_path, 'agy') is None


def test_web_403_inside_agent_work_is_not_an_account_lock(tmp_path):
    output = 'Fetching https://journal.example/article\n  HTTP status 403 Forbidden\nERROR: turn failed\n'
    result = invoke_with_failover([TERRA], 'prompt', cwd=tmp_path, log_dir=tmp_path / 'logs', role='medical_expert',
                                  slug='chung', step='research', runner=lambda argv, **kwargs: _completed(1, output),
                                  now=lambda: NOW)
    assert not result.ok and result.failure_kind != 'account_blocked'
    assert account_block(tmp_path, 'codex') is None


def test_factory_does_not_start_omniroute_when_disabled(tmp_path, monkeypatch):
    from healthvideo.workflows import factory

    (tmp_path / 'profiles').mkdir()
    (tmp_path / 'profiles/omniroute.yaml').write_text('enabled: false\n', encoding='utf-8')
    monkeypatch.setattr(omniroute, 'ensure_ready', lambda *a, **k: pytest.fail('OmniRoute must stay off'))
    monkeypatch.setattr(factory, 'running_pid', lambda root: 123)
    assert factory.start_background(tmp_path) == 123


def test_factory_and_cli_skip_omniroute_when_no_role_uses_it(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from healthvideo import cli
    from healthvideo.workflows import factory

    (tmp_path / 'profiles').mkdir()
    # Even if OmniRoute is enabled in yaml, factory/CLI must not start it when company.yaml has no omniroute role.
    (tmp_path / 'profiles/omniroute.yaml').write_text('enabled: true\n', encoding='utf-8')
    (tmp_path / 'profiles/company.yaml').write_text(COMPANY_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    monkeypatch.setattr(omniroute, 'ensure_ready', lambda *a, **k: pytest.fail('OmniRoute unused by agents'))
    monkeypatch.setattr(factory, 'running_pid', lambda root: 123)
    assert factory.start_background(tmp_path) == 123

    ran = []
    monkeypatch.setattr(cli, 'default_run_deps', lambda root: object())
    monkeypatch.setattr(factory, 'run_factory', lambda root, deps, **kwargs: ran.append(root))
    result = CliRunner().invoke(cli.app, ['xuong', '--root', str(tmp_path), '--once'])
    assert result.exit_code == 0, result.output
    assert ran == [tmp_path]


def test_repository_profile_keeps_omniroute_off():
    assert omniroute.configuration(REPO_ROOT).enabled is False
    assert not omniroute.needed_by_agents(REPO_ROOT)


def test_doctor_does_not_fail_when_omniroute_is_off(tmp_path, monkeypatch):
    from healthvideo.workflows import doctor
    from healthvideo.workflows.doctor import _agent_router_check, check_environment

    (tmp_path / 'profiles').mkdir()
    (tmp_path / 'profiles/omniroute.yaml').write_text('enabled: false\n', encoding='utf-8')
    (tmp_path / 'profiles/company.yaml').write_text(COMPANY_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    assert _agent_router_check(tmp_path).ok

    monkeypatch.setattr(doctor, 'REPO_ROOT', tmp_path)
    checks = {item.name: item for item in check_environment(lambda _: (0, '24.14.0'))}
    assert checks['agent_router'].ok
    assert 'illustration_omniroute' not in checks

    data = yaml.safe_load(COMPANY_PATH.read_text(encoding='utf-8'))
    data['tiers']['bulk'].append({'cli': 'omniroute', 'model': 'agy/gemini-4-neon-medium'})
    (tmp_path / 'profiles/company.yaml').write_text(yaml.safe_dump(data, allow_unicode=True), encoding='utf-8')
    assert not _agent_router_check(tmp_path).ok


def test_illustration_omniroute_source_only_warns_when_router_is_off(monkeypatch):
    from healthvideo.workflows import doctor

    monkeypatch.setattr(doctor, 'select_provider', lambda root: type('P', (), {'name': 'nano_banana'})())
    monkeypatch.setattr(omniroute, 'configuration', lambda root: omniroute.RouterConfig(enabled=False))
    [check] = doctor._illustration_checks()
    assert check.name == 'illustration_omniroute' and check.required == 'optional'
