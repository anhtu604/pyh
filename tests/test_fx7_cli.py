import json
from datetime import UTC, date, datetime

from typer.testing import CliRunner

from healthvideo.agents import QUOTA_FILE, QuotaBook
from healthvideo.cli import app
from healthvideo.domain.queue import QueueEntry
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import holds


def test_restore_quota_only_releases_matching_cli(tmp_path):
    codex_deadline = '2099-01-01T10:00:00+00:00'
    claude_deadline = '2099-01-01T11:00:00+00:00'
    quota = tmp_path / QUOTA_FILE
    write_yaml_atomic(quota, {'version': 1, 'entries': [
        {'cli': 'codex', 'model': '*', 'resting_until': codex_deadline},
        {'cli': 'codex', 'model': 'other', 'resting_until': claude_deadline},
        {'cli': 'claude', 'model': '*', 'resting_until': claude_deadline},
    ]})
    for slug, cli, deadline in (
        ('explicit', 'codex', claude_deadline), ('legacy', None, codex_deadline),
        ('other-cli', 'claude', claude_deadline), ('unbound', None, claude_deadline),
    ):
        path = holds.path_for(tmp_path, slug)
        dispatch = {'kind': 'wait_model', 'exit': {'deadline': deadline}}
        if cli:
            dispatch['cli'] = cli
        holds.set_section(path, 'dispatch', dispatch)
        holds.set_section(path, 'model_until', deadline)
        holds.set_section(path, 'model_resume', {'step': 'script_review'})
    in_flight = holds.path_for(tmp_path, 'in-flight')
    holds.set_section(in_flight, 'dispatch', {'kind': 'run', 'step': 'script_review'})
    holds.set_section(in_flight, 'model_until', codex_deadline)
    result = CliRunner().invoke(app, ['quota', 'restore', 'codex', '--root', str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert '3 dự án' in result.output
    assert holds.read(in_flight, 'dispatch')['kind'] == 'run'
    assert not holds.read(in_flight, 'model_until')
    for slug in ('explicit', 'legacy', 'other-cli', 'unbound'):
        path = holds.path_for(tmp_path, slug)
        assert bool(holds.read(path, 'dispatch')) == (slug in {'other-cli', 'unbound'})
        assert bool(holds.read(path, 'model_until')) == (slug in {'other-cli', 'unbound'})
        assert holds.read(path, 'model_resume')['step'] == 'script_review'
    assert [(row['cli'], row['model']) for row in read_yaml(quota)['entries']] == [
        ('codex', 'other'), ('claude', '*'),
    ]
    assert QuotaBook(quota).restore('codex', 'other') == frozenset()
    assert [row['cli'] for row in QuotaBook(quota).snapshot(datetime(2026, 12, 15, tzinfo=UTC))] == ['claude']


def test_status_by_slug_for_uncreated_queued_project(tmp_path):
    for slug in ('first-topic', 'queued-topic'):
        add_to_queue(tmp_path, QueueEntry(slug=slug, title=slug, question='Câu hỏi?', added=date(2026, 12, 14)))
    args = ['status', 'queued-topic', '--root', str(tmp_path)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert 'vị trí 2' in result.output and 'chưa có project' in result.output
    result = CliRunner().invoke(app, [*args, '--json'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {'slug': 'queued-topic', 'queue_position': 2, 'has_project': False}
